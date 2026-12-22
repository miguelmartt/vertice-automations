"""Recurring invoices: the service sends them on their day.

Each one is a JSON file in the "recurring" folder next to the settings, with the fields of any invoice (see
invoice.example.json) plus "every" (month, quarter or year), "start" (the date of the first one) and, if it does
not go on forever, "end". They are read every day: a new file, or a change in one, needs no restart.
"""

import calendar
import itertools
import logging
import os
from datetime import date, datetime, timedelta

import billing
import files
import mailer
from issued import NEXT, SENDING, InvoiceError

log = logging.getLogger("recurring")

EVERY = {"month": 1, "quarter": 3, "year": 12}
LATE = 7  # days: after so long without being able to send one, better ask


def in_folder(settings):
    """[(name, path)] of the recurring invoices."""
    folder = files.beside(settings, "recurring")
    try:
        names = sorted(name for name in os.listdir(folder) if name.endswith(".json"))
    except FileNotFoundError:
        return []
    return [(name[:-len(".json")], os.path.join(folder, name)) for name in names]


def load(path):
    """The data of a recurring invoice, once it is sure that it can be repeated."""
    data = billing.load(path)
    for field in ("date", "due_date"):
        if data.get(field):
            raise InvoiceError(f"{field} does not go in a recurring invoice: each one has the date of the day it is "
                               f"sent, and due_days says when it has to be paid")
    if not NEXT.search(billing.text(data, "invoice_number", required=True)):
        raise InvoiceError('invoice_number must have {n}, the next number, as in "{year}-{n:03}"')
    next_date(data, date.min)
    return data


def dates(data):
    """Every date it is due on, the first one first."""
    every = billing.text(data, "every", required=True).lower()
    if every not in EVERY:
        raise InvoiceError(f"every must be {', '.join(EVERY)}, not {every!r}")
    start, end = billing.day(data, "start"), billing.day(data, "end")
    if start is None:
        raise InvoiceError("start is missing: the date of the first invoice, like 2027-01-01")
    for n in itertools.count():
        year, month = divmod(start.year * 12 + start.month - 1 + n * EVERY[every], 12)
        # On the 31st: the last day of the shorter months.
        day = date(year, month + 1, min(start.day, calendar.monthrange(year, month + 1)[1]))
        if (end and day > end) or year >= date.max.year:
            return
        yield day


def next_date(data, after):
    """The first date after a day, or None if there are no more."""
    return next((day for day in dates(data) if day > after), None)


def key(name, day):
    return f"{name} {day}"


def about(record):
    """The (name, date) of a recurring invoice already issued. (None, None) if it is not one."""
    name, _, day = (record.get("recurring") or "").rpartition(" ")
    return (name, date.fromisoformat(day)) if name else (None, None)


class Recurring:
    """The job of every day. tell(text) sends a Telegram message, and now() is the time where I am.

    The state has a date for each file: what was due up to that day is dealt with. It follows the calendar, so
    a new file, or a change in one, counts from then on: nothing goes out for the past. And nothing goes out
    twice: if the state got lost, the copy of each invoice says which date it was for.

    What I can't be sure of is for me to decide, and never skipped in silence: the dates from before a file was
    seen here, what could not be sent in LATE days, and an invoice that may be the one of a file that is gone.
    """

    def __init__(self, settings, state, issued, tell, now):
        self.settings = settings
        self.state = state
        self.issued = issued
        self.tell = tell
        self.now = now

    def today(self):
        return self.now().date()

    def run(self):
        found, broken = in_folder(self.settings), {}
        saved = self.state.get("recurring")  # {name: {"after": the last date dealt with}}
        seen = {name: saved[name] for name, _ in found if name in (saved or {})}
        self._save(seen)
        for name, path in found:
            try:
                if name not in seen:
                    seen[name] = self._first_look(name, path, lost=saved is None)
                    self._save(seen)
                self._deal_with(name, path, seen)
            except Exception as e:  # one that is wrong must not stop the others
                log.exception("Recurring invoice %s", name)
                broken[name] = str(e)
        if broken:
            error = InvoiceError(" · ".join(f"{name}: {why}" for name, why in broken.items()))
            error.parts = list(broken)  # for the scheduler: I am told again when it is another one that fails
            raise error

    def _first_look(self, name, path, lost):
        """Where to start with a file that is not in the state: today, or yesterday if that is its first date and it
        was written then, too late for the job of that day. If it is the state that got lost, at its last invoice
        (not at one sent by hand ahead of its date). "ask": what is before that is for me to say."""
        today, yesterday = self.today(), self.today() - timedelta(days=1)
        sent = [day for day in self._sent(name) if day <= today] if lost else []
        written = datetime.fromtimestamp(os.path.getmtime(path), self.now().tzinfo).date()
        # With an older start, the invoice of yesterday may have gone out from the server where the file was.
        new = written == yesterday and _first_date(path) in (yesterday, None)
        first = max(sent) if sent else yesterday if new else today
        return {"after": str(first - timedelta(days=1)), "ask": True}

    def _deal_with(self, name, path, seen):
        data, today = load(path), self.today()
        after = date.fromisoformat(seen[name]["after"])
        if seen[name].get("ask"):
            self._ask(name, path, data, after)
            seen[name] = {"after": str(after)}  # once, whatever happens with the invoice of today
            self._save(seen)
        for day in itertools.takewhile(lambda day: day <= today, dates(data)):
            if day > after:
                self._send(name, path, data, day)
                seen[name] = {"after": str(day)}
                self._save(seen)
        # Not today, in case the file is changed later on.
        seen[name] = {"after": max(seen[name]["after"], str(today - timedelta(days=1)))}
        self._save(seen)

    def _ask(self, name, path, data, until):
        """About the dates up to that one that have no invoice, in a single message."""
        known = {*self._sent(name), *self._gone(data)}
        days = [day for day in itertools.takewhile(lambda day: day <= until, dates(data)) if day not in known]
        if days:
            texts = billing.language(self.settings, {})
            shown = ("… " if len(days) > 12 else "") + ", ".join(day.strftime(texts["date_format"]) for day in days[-12:])
            by_hand = files.command("invoice.py", path, "--due", str(days[-1]))
            self.tell(texts["invoice_unknown"].format(name=name, dates=shown, command=by_hand))

    def _sent(self, name):
        """The dates of this recurring invoice that have a copy."""
        return [day for sent_as, day in map(about, self.issued.all()) if sent_as == name]

    def _gone(self, data):
        """{date: record} of the invoices of this client whose file is no longer here. It may be this one, that had
        another name."""
        here, client = {name for name, _ in in_folder(self.settings)}, billing.text(data, "client_email")
        records = [record for record in self.issued.all() if record.get("to") == client]
        return {day: record for record in records for name, day in [about(record)] if name and name not in here}

    def _send(self, name, path, data, day):
        texts = billing.language(self.settings, {})
        by_hand = files.command("invoice.py", path, "--due", str(day))
        record = self.issued.find(key(name, day))
        if record is None:
            other = self._gone(data).get(day)
            if other:  # the same one with another name, or another one: better ask than send it twice
                self.tell(texts["invoice_other"].format(name=name, date=day.strftime(texts["date_format"]),
                                                        command=by_hand, **_shown(other)))
                return
            if (self.today() - day).days > LATE:
                self.tell(texts["invoice_missed"].format(name=name, date=day.strftime(texts["date_format"]),
                                                         days=LATE, command=by_hand))
                return
            try:
                record = billing.issue(data, self.settings, self.issued, self.today(), day, key(name, day))
            except billing.Already as e:  # by hand, at this very moment
                record = e.record
            except mailer.MailError as e:
                if not e.maybe:
                    raise
                record = self.issued.find(key(name, day))
            else:
                log.info("Invoice %s sent to %s", record["number"], billing.reached(record))
                try:
                    self.tell(texts["invoice_sent"].format(**_shown(record)))
                except Exception as e:  # it is sent, and that is what counts
                    log.warning("Could not say on Telegram that the invoice was sent: %s", e)
        if record["status"] == SENDING:
            again = files.command("invoice.py", "--again", record["number"])
            self.tell(texts["invoice_maybe"].format(command=again, **_shown(record)))
        elif record.get("refused"):
            again = files.command("invoice.py", "--again", record["number"], "--to", ", ".join(record["refused"]))
            self.tell(texts["invoice_refused"].format(refused=mailer.reasons(record["refused"]), command=again,
                                                      **_shown(record)))

    def _save(self, seen):
        try:
            self.state.set("recurring", dict(seen))
        except OSError as e:
            log.error("Could not save the dates of the recurring invoices: %s", e)


def _first_date(path):
    """None if the file has something wrong: then it has not gone out from anywhere."""
    try:
        return next(dates(load(path)), None)
    except (InvoiceError, OSError):
        return None


def _shown(record):
    return {"to": billing.reached(record), **{name: record[name] for name in ("number", "client", "total")}}
