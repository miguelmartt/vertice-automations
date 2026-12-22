"""Invoices from the command line: invoice data (JSON) -> PDF (Gotenberg) -> email to the client.

  python3 invoice.py invoice.json              sends it, and keeps a copy
  python3 invoice.py invoice.json --dry-run    writes invoice.html and invoice.pdf next to the JSON, sends nothing
  python3 invoice.py --list                    the ones already sent
  python3 invoice.py --again 2026-001          sends one of those again, the same PDF (--to: to another address)
  python3 invoice.py recurring/client-a.json --due 2027-01-01    sends one of a recurring invoice by hand

With sudo, to read the settings. See invoice.example.json and recurring.example.json for the fields.
"""

import argparse
import logging
import os
import sys
from datetime import date, datetime, timedelta

import billing
import config
import files
import gotenberg
import mailer
import recurring
from issued import SENT, Issued, InvoiceError, NotKept

log = logging.getLogger("invoice")


def run(path, settings, dry_run=False, due=None):
    data = billing.load(path)
    today = datetime.now(settings.get_zone()).date()
    about = key = None
    if "every" in data:
        about = which_date(recurring.load(path), due, dry_run, today)
        key = recurring.key(os.path.splitext(os.path.basename(path))[0], about)
    elif due:
        raise InvoiceError("--due is for the recurring invoices, and this one is not")
    if dry_run:
        return preview(path, data, settings, about or today, about)

    need(billing.missing_settings(settings) + mailer.missing_settings(settings))
    record = billing.issue(data, settings, open_issued(settings), today, about, key)
    log.info("Invoice %s sent to %s: %s", record["number"], billing.reached(record), record["total"])


def which_date(data, due, dry_run, today):
    """The date of a recurring invoice to preview or to send by hand."""
    if due is None:
        if not dry_run:
            raise InvoiceError("this is a recurring invoice: the service sends it on its day. --dry-run shows the next "
                               "one, and --due 2027-01-01 sends the one of that date now")
        upcoming = recurring.next_date(data, today - timedelta(days=1))
        if upcoming is None:
            raise InvoiceError("this recurring invoice has no more dates")
        return upcoming
    if recurring.next_date(data, due - timedelta(days=1)) != due:
        raise InvoiceError(f"{due} is not one of the dates of this recurring invoice")
    return due


def preview(path, data, settings, issued_on, about):
    issued = Issued(files.state_dir()) if os.path.isdir(files.state_dir()) else NotKept()
    texts = billing.language(settings, data)
    data = billing.prepare(data, texts, issued, issued_on, about)
    stem = os.path.splitext(path)[0]
    if not settings.get_str("GOTENBERG_URL"):
        write(stem + ".html", billing.render(data, texts, files.template(settings, "invoice_template.html")).encode())
        log.warning("GOTENBERG_URL is not set: no PDF")
        return
    page, pdf = billing.make_pdf(settings, data, texts)
    write(stem + ".html", page.encode())
    write(stem + ".pdf", pdf)
    log.info("Dry run: nothing sent. Invoice %s of %s: %s", data["invoice_number"], data["date"],
             billing.total(data, texts))


def write(path, content):
    with open(path, "wb") as f:
        f.write(content)
    log.info("Wrote %s", path)


def again(number, settings, to=None):
    need(mailer.missing_settings(settings))
    issued = open_issued(settings)
    with issued.locked():
        record = issued.get(number)
        if record is None:
            raise InvoiceError(f"there is no copy of the invoice {number}: --list shows the ones there are")
        sent = {**record, "to": to or record["to"]}
        billing.send(settings, sent, issued.pdf(number), billing.language(settings, record["data"]))
        if not to:
            issued.keep(sent)
        elif record.get("refused"):  # what may change for the client is only who did not get it the other time
            got_it = {address.addr_spec for address in billing.recipients(to)} - set(sent["refused"])
            left = {who: why for who, why in record["refused"].items() if who not in got_it}
            issued.keep({**record, "refused": left})
    log.info("Invoice %s sent again to %s", number, billing.reached(sent))


def show_all(settings):
    records = open_issued(settings).all()
    for record in records:
        note = "" if record["status"] == SENT else "  (may not have arrived)"
        if record.get("refused"):
            note = f"  (not to {', '.join(record['refused'])})"
        print(f"{record['date']}  {record['number']:<16} {record['total']:>14}  "
              f"{record['client']} <{record['to']}>{note}")
    print(f"{len(records)} invoice(s)")


def need(missing):
    if missing:
        raise config.ConfigError(f"Invoices are off: set {', '.join(missing)} in the config file")


def open_issued(settings):
    folder = files.state_dir()
    if not os.path.isdir(folder):
        log.warning("There is no %s (install.sh creates it): no copy is kept, and nothing says if an invoice was "
                    "already sent", folder)
        return NotKept()
    files.step_down(folder, settings)
    return Issued(folder)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Invoice data (JSON) -> PDF -> email to the client.")
    parser.add_argument("invoice", nargs="?", help="the invoice data, a JSON file like invoice.example.json")
    parser.add_argument("--dry-run", action="store_true", help="write the HTML and PDF next to the JSON, send nothing")
    parser.add_argument("--due", type=date.fromisoformat, metavar="YYYY-MM-DD",
                        help="for a recurring invoice: the one of this date")
    parser.add_argument("--list", action="store_true", help="show the invoices already sent")
    parser.add_argument("--again", metavar="NUMBER", help="send an invoice again, the same PDF")
    parser.add_argument("--to", metavar="ADDRESS", help="with --again: to this address instead")
    parser.add_argument("--config", default=files.DEFAULT_CONFIG, help=f"config file (default {files.DEFAULT_CONFIG})")
    args = parser.parse_args(argv)
    if sum(map(bool, (args.invoice, args.list, args.again))) != 1:
        parser.error("say one thing: the JSON file of an invoice, --list or --again NUMBER")
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    try:
        settings = files.load(args.config)
        if args.list:
            show_all(settings)
        elif args.again:
            again(args.again, settings, args.to)
        else:
            run(args.invoice, settings, args.dry_run, args.due)
    except (OSError, config.ConfigError, InvoiceError, gotenberg.GotenbergError, mailer.MailError) as e:
        log.error("%s", e)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
