"""Recurring invoices: the service sends them on their day.

Each one is a JSON file in the "recurring" folder next to the settings, with the fields of any invoice (see
invoice.example.json) plus "every" (month, quarter or year), "start" (the date of the first one) and, if it does
not go on forever, "end". They are read every day: a new file, or a change in one, needs no restart.
"""

import calendar
import itertools
import logging
import os
import shlex
from datetime import date, timedelta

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


class Recurring:
    """The job of every day. tell(text) sends a Telegram message, and today() is the date where I am.

    Nothing goes out twice: the state has the last date that was dealt with for each file and, if the state got
    lost, the copy of each invoice says which date it was for. Nothing goes out for the past either: a new
    file counts from the day it was written, and what could not be sent in LATE days is left for me to decide.
    """

    def __init__(self, settings, state, issued, tell, today):
        self.settings = settings
        self.state = state
        self.issued = issued
        self.tell = tell
        self.today = today

    def run(self):
        found, broken = in_folder(self.settings), []
        seen = self.state.get("recurring") or {}
        seen = {name: seen.get(name) or self._since(path) for name, path in found}
        self._save(seen)
        for name, path in found:
            try:
                data = load(path)
                while True:
                    day = next_date(data, date.fromisoformat(seen[name]))
                    if day is None or day > self.today():
                        break
                    self._deal_with(name, path, data, day)
                    seen[name] = day.isoformat()
                    self._save(seen)
            except Exception as e:  # one that is wrong must not stop the others
                log.exception("Recurring invoice %s", name)
                broken.append(f"{name}: {e}")
        if broken:
            raise InvoiceError(" · ".join(broken))

    def _since(self, path):
        """A new file counts from the day it was written, which was yesterday if it missed the job of the day. One
        that is older (it had another name, or came from another server) counts from today."""
        yesterday = self.today() - timedelta(days=1)
        new = date.fromtimestamp(os.path.getmtime(path)) == yesterday
        return (yesterday - timedelta(days=new)).isoformat()

    def _deal_with(self, name, path, data, day):
        texts = billing.language(self.settings, {})
        record = self.issued.find(key(name, day))
        if record is None:
            if (self.today() - day).days > LATE:
                self.tell(texts["invoice_missed"].format(
                    name=name, date=day.strftime(texts["date_format"]), days=LATE,
                    command=command(path, "--due", str(day))))
                return
            try:
                record = billing.issue(data, self.settings, self.issued, self.today(), day, key(name, day))
            except mailer.MailError as e:
                if not e.maybe:
                    raise
                record = self.issued.find(key(name, day))
            else:
                log.info("Invoice %s sent to %s", record["number"], record["to"])
                try:
                    self.tell(texts["invoice_sent"].format(**_shown(record)))
                except Exception as e:  # it is sent, and that is what counts
                    log.warning("Could not say on Telegram that the invoice was sent: %s", e)
        if record["status"] == SENDING:
            self.tell(texts["invoice_maybe"].format(command=command("--again", record["number"]), **_shown(record)))

    def _save(self, seen):
        try:
            self.state.set("recurring", dict(seen))
        except OSError as e:
            log.error("Could not save the dates of the recurring invoices: %s", e)


def _shown(record):
    return {name: record[name] for name in ("number", "client", "to", "total")}


def command(*args):
    """The command to do it by hand."""
    return " ".join(["sudo python3", *map(shlex.quote, (os.path.join(files.APP, "invoice.py"), *args))])
