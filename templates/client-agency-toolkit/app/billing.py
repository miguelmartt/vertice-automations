"""Invoices: the data (JSON) -> totals -> HTML -> PDF (Gotenberg) -> email to the client, and a copy kept.

The command is invoice.py; the recurring ones, which the service sends, are in recurring.py.
"""

import html
import json
import logging
import re
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

import files
import gotenberg
import mailer
import messages
from issued import NEXT, SENDING, SENT, InvoiceError

log = logging.getLogger("invoice")

CENT = Decimal("0.01")


def missing_settings(settings):
    return [] if settings.get_str("GOTENBERG_URL") else ["GOTENBERG_URL"]


def load(path):
    with open(path, encoding="utf-8-sig") as f:
        try:
            data = json.load(f, parse_float=Decimal)
        except ValueError as e:
            raise InvoiceError(f"{path} is not valid JSON: {e}") from None
    if not isinstance(data, dict):
        raise InvoiceError(f"{path} must hold a JSON object")
    return data


def text(data, key, required=False):
    value = data.get(key) or ""
    if isinstance(value, (list, dict)):
        raise InvoiceError(f"{key} must be a text")
    value = " ".join(str(value).split())
    if required and not value:
        raise InvoiceError(f"{key} is missing from the invoice data")
    return value


def lines(data, key):
    """A text of several lines: "one\\ntwo" or ["one", "two"]."""
    value = data.get(key) or ""
    return "\n".join(map(str, value)).strip() if isinstance(value, list) else str(value).strip()


def recipients(client_email):
    try:
        return mailer.addresses(client_email)
    except ValueError as e:
        raise InvoiceError(f"client_email: {e}") from None


def amount(value, field):
    if value is None or isinstance(value, bool):
        raise InvoiceError(f"{field} must be a number")
    try:
        result = Decimal(str(value).strip())
    except InvalidOperation:
        raise InvoiceError(f"{field} must be a number, not {value!r}") from None
    if not result.is_finite():
        raise InvoiceError(f"{field} must be a number, not {value!r}")
    return result


def compute(data):
    """Each line rounded to cents, then VAT and the withholding on the subtotal (half up), then the total."""
    items = data.get("items")
    if not isinstance(items, list) or not items:
        raise InvoiceError("items must be a list with at least one line")
    rows = []
    for n, item in enumerate(items, 1):
        if not isinstance(item, dict):
            raise InvoiceError(f"items[{n}] must be an object with desc, qty and price")
        qty = amount(item.get("qty"), f"items[{n}].qty")
        price = amount(item.get("price"), f"items[{n}].price")
        rows.append({
            "desc": text(item, "desc"),
            "qty": qty,
            "price": price,
            "amount": (qty * price).quantize(CENT, ROUND_HALF_UP),
        })
    subtotal = sum((row["amount"] for row in rows), Decimal("0"))

    def part(key):
        rate = amount(data.get(key) or 0, key)
        return rate, (subtotal * rate / 100).quantize(CENT, ROUND_HALF_UP)

    (tax_rate, tax), (withholding_rate, withholding) = part("tax_rate"), part("withholding_rate")
    return {"lines": rows, "subtotal": subtotal, "tax_rate": tax_rate, "tax": tax,
            "withholding_rate": withholding_rate, "withholding": withholding, "total": subtotal + tax - withholding}


def plain(value, texts):
    """A quantity or rate as written: 10, 1.5 (1,5 in Spanish), 21."""
    places = max(0, -value.normalize().as_tuple().exponent)
    return messages.number(value, texts, places)


def day(data, key):
    """A date of the invoice, or None if it does not have it."""
    value = text(data, key)
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        raise InvoiceError(f"{key} must look like 2026-01-31, not {value!r}") from None


def due_date(data, issued_on):
    """The day it has to be paid by: due_date, or due_days after the date of the invoice. None if it has neither."""
    if data.get("due_days") is None:
        return day(data, "due_date")
    try:
        return issued_on + timedelta(days=int(str(data["due_days"])))
    except (ValueError, OverflowError):
        raise InvoiceError(f"due_days must be a whole number, not {data['due_days']!r}") from None


def prepare(data, texts, issued, issued_on=None, about=None):
    """A copy of the data with everything decided: the date, the number, and the months in its texts.

    issued_on is the date for the ones that have none. In invoice_number, {year} is the year of the invoice and
    {n} (or {n:03}) the next free number; first_number is where that series starts, if not at 1. In the lines and
    the notes, {month}, {last_month} and {year} are those of about, a day: the date of the invoice or, in a
    recurring one, the day it was due.
    """
    issued_on = day(data, "date") or issued_on or date.today()
    about = about or issued_on
    month = messages.month_year(about, texts)
    last_month = messages.month_year(about.replace(day=1) - timedelta(days=1), texts)

    def fill(value):
        return (value.replace("{month}", month).replace("{last_month}", last_month)
                .replace("{year}", str(about.year)))

    pattern = text(data, "invoice_number", required=True)
    number = pattern.replace("{year}", str(issued_on.year))
    if NEXT.search(number):
        first = text(data, "first_number")
        if first and not _looks_like(pattern).fullmatch(first):
            raise InvoiceError(f"first_number must be a whole number of the series {pattern}, not {first!r}")
        number = issued.next_number(number, first)
    ready = {**data, "invoice_number": number, "date": issued_on.isoformat()}
    if isinstance(data.get("items"), list):
        ready["items"] = [{**item, "desc": fill(text(item, "desc"))} if isinstance(item, dict) else item
                          for item in data["items"]]
    for key in ("notes", "payment"):
        if data.get(key):
            ready[key] = fill(lines(data, key))
    return ready


def _looks_like(pattern):
    """The numbers that a pattern gives, any year: "{year}-{n:03}" -> 2026-015."""
    before, _, after = NEXT.split(pattern, maxsplit=1)
    return re.compile(r"\d+".join(re.escape(part).replace(re.escape("{year}"), r"\d{4}") for part in (before, after)))


def total(data, texts):
    """€786.50"""
    return messages.money(compute(data)["total"], text(data, "currency"), texts)


def render(data, texts, template=None):
    """The invoice as an HTML page. Every value from the JSON is escaped."""
    totals = compute(data)
    currency = text(data, "currency") or "EUR"
    issued_on = day(data, "date") or date.today()
    due = due_date(data, issued_on)
    esc = html.escape

    def money(value):
        return esc(messages.money(value, currency, texts))

    rows = "".join(
        f'<tr><td>{esc(line["desc"])}</td><td class="r">{esc(plain(line["qty"], texts))}</td>'
        f'<td class="r">{money(line["price"])}</td><td class="r">{money(line["amount"])}</td></tr>'
        for line in totals["lines"]
    )
    number = text(data, "invoice_number", required=True)
    client_taxid = text(data, "client_taxid")
    values = {
        "lang": texts["lang"],
        "title": texts["invoice_title"],
        "number": number,
        "number_line": texts["invoice_number"].format(
            number=number, date=issued_on.strftime(texts["date_format"])
        ),
        "seller_name": text(data, "seller_name", required=True),
        "seller_taxid": text(data, "seller_taxid"),
        "seller_address": text(data, "seller_address"),
        "bill_to": texts["bill_to"],
        "client_name": text(data, "client_name", required=True),
        "client_taxid": f" · {client_taxid}" if client_taxid else "",
        "client_email": text(data, "client_email"),
        "col_item": texts["col_item"],
        "col_qty": texts["col_qty"],
        "col_price": texts["col_price"],
        "col_amount": texts["col_amount"],
        "subtotal_label": texts["subtotal"],
        "subtotal": messages.money(totals["subtotal"], currency, texts),
        "tax_label": texts["tax"].format(rate=plain(totals["tax_rate"], texts)),
        "tax": messages.money(totals["tax"], currency, texts),
        "total_label": texts["total"],
        "total": messages.money(totals["total"], currency, texts),
        "footer": texts["invoice_footer_due" if due else "invoice_footer"],
    }
    values = {key: esc(value) for key, value in values.items()}
    address = text(data, "client_address")
    values["client_address"] = f'<span class="muted">{esc(address)}</span><br>' if address else ""
    values["withholding_row"] = values["details"] = ""
    if totals["withholding"]:
        label = texts["withholding"].format(rate=plain(totals["withholding_rate"], texts))
        values["withholding_row"] = (f'<tr><td>{esc(label)}</td>'
                                     f'<td class="r">{money(-totals["withholding"])}</td></tr>')
    if due:
        when = texts["due_date"].format(date=due.strftime(texts["date_format"]))
        values["details"] = f"<p><strong>{esc(when)}</strong></p>"
    for key in ("payment", "notes"):
        if lines(data, key):
            values["details"] += f'<p><strong>{esc(texts[key])}</strong>\n{esc(lines(data, key))}</p>'
    values["rows"] = rows
    template = template or files.template(None, "invoice_template.html")
    for key in ("client_address", "withholding_row", "details"):
        if values[key] and "$" + key not in template:  # your own template, from before there was such a thing
            raise InvoiceError(f"this invoice needs ${key} in your invoice_template.html: see how the one that comes "
                               f"with the toolkit uses it")
    return files.fill("invoice_template.html", template, values)


def file_name(texts, number):
    return texts["invoice_file"].format(number=re.sub(r"[^A-Za-z0-9._-]+", "-", number).strip("-") or "invoice")


def make_pdf(settings, data, texts):
    page = render(data, texts, files.template(settings, "invoice_template.html"))
    return page, gotenberg.html_to_pdf(settings.need("GOTENBERG_URL"), page)


def language(settings, data):
    return messages.load(text(data, "language") or settings.get_str("LANGUAGE", "en"))


class Already(InvoiceError):
    """There is a copy of this invoice, so it is not sent."""

    def __init__(self, record, hint=""):
        super().__init__(already(record) + hint)
        self.record = record


def issue(data, settings, issued, issued_on=None, about=None, recurring=None):
    """Makes the PDF, emails it to the client and keeps a copy of both. Returns the record of the copy.

    The copy is there before the email goes out, as "sending". If the server says no, it goes away, as if
    nothing had happened. If the connection is lost halfway nobody knows, so it stays: an invoice with a copy
    is never sent again without someone asking for it.
    """
    texts = language(settings, data)
    with issued.locked():
        kept = issued.find(recurring) if recurring else None  # by hand and by the service, at the same time
        if kept:
            raise Already(kept)
        own, data = data, prepare(data, texts, issued, issued_on, about)
        number, to = data["invoice_number"], text(data, "client_email", required=True)
        recipients(to)
        kept = issued.get(number)
        if kept:
            raise Already(kept)
        if NEXT.search(text(own, "invoice_number")) and not recurring:
            _not_in_doubt(data, issued, dated=text(own, "date"))
        _, pdf = make_pdf(settings, data, texts)
        record = {"number": number, "date": data["date"], "client": text(data, "client_name"), "to": to,
                  "total": total(data, texts), "status": SENDING, "sent": None, "recurring": recurring, "data": data}
        issued.keep(record, pdf)
        try:
            send(settings, record, pdf, texts)
        except Exception as e:
            if not getattr(e, "maybe", False):
                issued.forget(number)
            elif issued.get(number):
                raise mailer.MailError(f"{e}: {already(record)}", True) from None
            raise
        issued.keep(record)
        return record


def _not_in_doubt(data, issued, dated):
    """Raises Already if this same invoice may have gone out before: with {n} the second try has a number of its own,
    and the client would get two. Without a date in the JSON the days may differ."""
    def what(data):
        return json.dumps({**data, "invoice_number": None, "date": data.get("date") if dated else None}, sort_keys=True,
                          default=str)
    for record in issued.all():
        if record["status"] == SENDING and not record.get("recurring") and what(record["data"]) == what(data):
            raise Already(record, "" if dated else ". If this is another one, give it a date in the JSON")


def already(record):
    """Why it is not sent again, and how to do it."""
    if record["status"] == SENT:
        what = f"was already sent to {record['to']} on {record['sent'][:10]}"
    else:
        what = f"may have reached {record['to']} already: the connection was lost while it was being sent"
    return f"the invoice {record['number']} {what}. To send it again: --again {record['number']}"


def reached(record):
    """The addresses of the client that the mail server took."""
    refused = record.get("refused") or {}
    return mailer.listed(address for address in recipients(record["to"]) if address.addr_spec not in refused)


def send(settings, record, pdf, texts):
    """Once the server takes it, the record says so, and who it did not take it for: {address: why}."""
    number = record["number"]
    refused = mailer.send(
        settings,
        recipients(record["to"]),
        texts["invoice_subject"].format(number=number),
        texts["invoice_body"].format(client=record["client"], number=number),
        attachments=[(file_name(texts, number), pdf, "application/pdf")],
        copy_to=mailer.recipients(settings, "INVOICE_COPY_TO"),
        # While nobody knows whether they have it, they must not see it twice. If they lost it, they have to.
        reference=f"invoice {number}" if record["status"] == SENDING else None,
    )
    record.update(status=SENT, sent=datetime.now().astimezone().isoformat(timespec="seconds"), refused=refused)
    if refused:
        log.warning("The invoice %s did not go out to %s", number, mailer.reasons(refused))
