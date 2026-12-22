import contextlib
import email
import email.policy
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from datetime import date, datetime
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

import billing  # noqa: E402
import files  # noqa: E402
import invoice  # noqa: E402
import mailer  # noqa: E402
from config import Config, ConfigError  # noqa: E402
from issued import SENDING, SENT, InvoiceError, Issued  # noqa: E402

from tests.fakes import SmtpServer  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
EXAMPLE, RECURRING = (os.path.join(HERE, "..", name) for name in ("invoice.example.json", "recurring.example.json"))
PDF = b"%PDF-1.7 fake pdf"


class CommandTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = tmp.name
        self.state = os.path.join(tmp.name, "state")
        os.mkdir(self.state)
        self.json = os.path.join(tmp.name, "invoice.json")
        shutil.copy(EXAMPLE, self.json)
        self.server()
        for patch in (mock.patch.dict(os.environ, STATE_DIRECTORY=self.state), mock.patch("logging.basicConfig"),
                      mock.patch("gotenberg.html_to_pdf", side_effect=lambda url, page: PDF + page.encode())):
            self.pdfs = patch.start()  # the last one, in the end
            self.addCleanup(patch.stop)

    def server(self, **answers):
        self.smtp = SmtpServer(answers)
        self.addCleanup(self.smtp.close)
        self.settings = Config(GOTENBERG_URL="http://localhost:3000", SMTP_HOST="127.0.0.1", SMTP_SECURITY="none",
                               SMTP_PORT=str(self.smtp.port), SMTP_FROM="billing@example.com", LANGUAGE="en",
                               TIMEZONE="Europe/Madrid")

    def change(self, **changes):
        with open(self.json, encoding="utf-8") as f:
            data = {**json.load(f), **changes}
        with open(self.json, "w", encoding="utf-8") as f:
            json.dump(data, f)

    def run_invoice(self, **options):
        invoice.run(self.json, self.settings, **options)

    def emails(self):
        return [(to, email.message_from_bytes(text, policy=email.policy.default)) for _, to, text in self.smtp.received]

    def kept(self, number="2026-001"):
        return Issued(self.state).get(number)

    def test_email_with_the_pdf(self):
        self.settings["INVOICE_COPY_TO"] = "me@example.com"
        self.run_invoice()
        (to, msg), (copy_to, copy) = self.emails()
        self.assertEqual((to, copy_to), (["client@example.com"], ["me@example.com"]))
        self.assertEqual(msg["To"], "client@example.com")
        self.assertEqual(msg["From"], "billing@example.com")
        self.assertEqual(msg["Subject"], "Invoice 2026-001")
        self.assertIn("Hello Client Name", msg.get_body(("plain",)).get_content())
        (attachment,) = list(msg.iter_attachments())
        self.assertEqual(attachment.get_filename(), "invoice-2026-001.pdf")
        self.assertEqual(attachment.get_content_type(), "application/pdf")
        self.assertTrue(attachment.get_content().startswith(PDF))
        self.assertEqual((copy["To"], copy["Message-ID"]), (msg["To"], msg["Message-ID"]))
        self.assertEqual(list(copy.iter_attachments())[0].get_content(), attachment.get_content())

    def test_more_than_one_address(self):
        self.change(client_email="Ana López <ana@example.com>, luis@example.com")
        self.run_invoice()
        ((to, msg),) = self.emails()
        self.assertEqual(to, ["ana@example.com", "luis@example.com"])
        self.assertEqual(msg["To"], "Ana López <ana@example.com>, luis@example.com")
        self.change(client_email="Ana López", invoice_number="2026-002")
        with self.assertRaises(InvoiceError) as raised:
            self.run_invoice()
        self.assertEqual(str(raised.exception), "client_email: 'Ana López' is not an email address")
        self.change(client_email=["ana@example.com", "luis@example.com"])
        with self.assertRaises(InvoiceError) as raised:
            self.run_invoice()
        self.assertEqual(str(raised.exception), "client_email must be a text")
        self.assertIsNone(self.kept("2026-002"))

    def test_one_of_the_addresses_is_refused(self):
        self.server(**{"rcpt TO:<luis": "550 No such user"})
        self.change(client_email="ana@example.com, luis@example.com")
        with self.assertLogs("invoice", "INFO") as logs:
            self.run_invoice()
        self.assertEqual(logs.output, ["WARNING:invoice:The invoice 2026-001 did not go out to luis@example.com (550 No "
                                       "such user)", "INFO:invoice:Invoice 2026-001 sent to ana@example.com: €786.50"])
        self.assertIn("(not to luis@example.com)\n", self.main("--list")[1])
        with self.assertRaises(mailer.MailError):
            invoice.again("2026-001", self.settings, "luis@example.com")
        self.server()
        invoice.again("2026-001", self.settings, "eva@example.com")
        self.assertIn("(not to luis@example.com)\n", self.main("--list")[1])
        invoice.again("2026-001", self.settings, "luis@example.com")
        out = self.main("--list")[1]
        self.assertIn("<ana@example.com, luis@example.com>\n", out)
        self.assertNotIn("(not to", out)

        self.change(invoice_number="2026-002")
        self.server(**{"rcpt TO:<luis": "550 No such user"})
        with self.assertLogs("invoice", "WARNING"):
            self.run_invoice()
        self.server()
        invoice.again("2026-002", self.settings)
        self.assertNotIn("(not to", self.main("--list")[1])

    def test_a_copy_is_kept(self):
        self.run_invoice()
        record = self.kept()
        self.assertEqual({key: record[key] for key in ("date", "client", "to", "total", "status")}, {
            "date": "2026-10-30", "client": "Client Name", "to": "client@example.com", "total": "€786.50",
            "status": SENT})
        self.assertEqual(record["data"]["items"][0]["price"], 50)
        (attachment,) = list(self.emails()[0][1].iter_attachments())
        self.assertEqual(Issued(self.state).pdf("2026-001"), attachment.get_content())

    def test_the_same_number_is_not_sent_twice(self):
        self.run_invoice()
        with self.assertRaises(InvoiceError) as raised:
            self.run_invoice()
        self.assertIn("the invoice 2026-001 was already sent to client@example.com on 20", str(raised.exception))
        self.assertIn("--again 2026-001", str(raised.exception))
        self.assertEqual(len(self.smtp.received), 1)

    def test_numbers_that_follow_on(self):
        self.change(invoice_number="{year}-{n:03}")
        self.run_invoice()
        self.run_invoice()
        self.assertEqual([msg["Subject"] for _, msg in self.emails()], ["Invoice 2026-001", "Invoice 2026-002"])

    def test_one_that_the_server_refuses_leaves_no_trace(self):
        self.server(rcpt="550 No such user")
        with self.assertRaises(mailer.MailError):
            self.run_invoice()
        self.assertEqual(os.listdir(os.path.join(self.state, "invoices")), [])
        self.server()
        self.run_invoice()
        self.assertEqual(self.kept()["status"], SENT)

    def test_refused_by_the_client_but_not_by_the_copy(self):
        self.server(**{"rcpt TO:<client": "550 No such user"})
        self.settings["INVOICE_COPY_TO"] = "me@example.com"
        with self.assertRaises(mailer.MailError) as raised:
            self.run_invoice()
        self.assertEqual(str(raised.exception), "client@example.com: 550 No such user")
        self.assertEqual((self.kept(), self.smtp.received), (None, []))

    def test_refused_by_the_copy_but_not_by_the_client(self):
        self.server(**{"rcpt TO:<me": "550 No such user"})
        self.settings["INVOICE_COPY_TO"] = "me@example.com"
        with self.assertLogs("invoice", "WARNING"):
            self.run_invoice()
        self.assertEqual(self.kept()["status"], SENT)

    def test_when_nobody_knows_whether_it_was_sent(self):
        self.server(**{".": None})
        with self.assertRaises(mailer.MailError):
            self.run_invoice()
        self.assertEqual(self.kept()["status"], SENDING)
        self.server()
        with self.assertRaises(InvoiceError) as raised:
            self.run_invoice()
        self.assertIn("may have reached client@example.com already", str(raised.exception))
        self.assertEqual(self.smtp.received, [])

    def test_when_nobody_knows_and_the_number_is_the_next_one(self):
        """Trying again does not make another invoice, with the next number, for the same work."""
        self.change(invoice_number="{year}-{n:03}", date="")
        self.server(**{".": None})
        with self.assertRaises(mailer.MailError) as raised:
            self.run_invoice()
        year = datetime.now(self.settings.get_zone()).year
        self.assertIn(f"the invoice {year}-001 may have reached client@example.com already", str(raised.exception))
        self.assertIn(f"--again {year}-001", str(raised.exception))
        self.server()
        with self.assertRaises(InvoiceError) as raised:
            self.run_invoice()
        self.assertIn(f"--again {year}-001", str(raised.exception))
        self.assertEqual(self.smtp.received, [])
        self.change(notes="Another job")
        self.run_invoice()
        with self.assertLogs("invoice", "INFO"):
            invoice.again(f"{year}-001", self.settings)
        self.change(notes="")
        self.run_invoice()
        self.assertEqual([msg["Subject"][-3:] for _, msg in self.emails()], ["002", "001", "003"])

    def test_one_in_doubt_does_not_stop_the_next_ones(self):
        self.server(**{".": None})
        with self.assertRaises(mailer.MailError):
            self.run_invoice()
        self.server()
        self.change(invoice_number="2026-002", date="2026-11-30")  # the same work, the month after
        self.run_invoice()
        self.change(invoice_number="{year}-{n:03}", date="2026-12-30")
        self.run_invoice()
        self.assertEqual([msg["Subject"][-3:] for _, msg in self.emails()], ["002", "003"])
        self.change(date="2026-10-30")
        with self.assertRaises(InvoiceError) as raised:
            self.run_invoice()
        self.assertTrue(str(raised.exception).endswith("--again 2026-001"))
        self.change(date="")  # who knows
        with self.assertRaises(InvoiceError) as raised:
            self.run_invoice()
        self.assertTrue(str(raised.exception).endswith("--again 2026-001. If this is another one, give it a date in the "
                                                       "JSON"))

    def test_the_service_and_the_command_at_the_same_time(self):
        """The service was making this very invoice while the command looked whether there was one."""
        self.json = os.path.join(self.folder, "client-a.json")
        shutil.copy(RECURRING, self.json)
        data, issued = billing.load(self.json), Issued(self.state)
        billing.issue(data, self.settings, issued, date(2027, 2, 1), date(2027, 2, 1), "client-a 2027-02-01")
        with self.assertRaises(billing.Already) as raised:
            self.run_invoice(due=date(2027, 2, 1))
        self.assertEqual(raised.exception.record["number"], "2027-001")
        self.assertEqual(len(self.smtp.received), 1)

    def test_a_design_in_a_private_folder(self):
        """The command stops being root before it gets to the page, and then it could not open it."""
        self.settings.folder = self.folder
        own = os.path.join(self.folder, "invoice_template.html")
        with open(own, "w", encoding="utf-8") as f:
            f.write("My own design: $number")
        with mock.patch.multiple(os, create=True, geteuid=lambda: 0, setgroups=mock.Mock(), setgid=mock.Mock(),
                                 setuid=lambda user: os.remove(own)):
            self.addCleanup(os.umask, os.umask(0o077))
            files.step_down(self.folder, self.settings)
        self.run_invoice()
        self.assertEqual(Issued(self.state).pdf("2026-001"), PDF + b"My own design: 2026-001")

    def test_again(self):
        self.run_invoice()
        self.pdfs.reset_mock()
        with self.assertLogs("invoice", "INFO"):
            invoice.again("2026-001", self.settings)
            invoice.again("2026-001", self.settings, "other@example.com")
        self.pdfs.assert_not_called()  # The PDF that was kept, not another one.
        first, second, third = self.emails()
        self.assertEqual((first[0], second[0], third[0]), (["client@example.com"], ["client@example.com"],
                                                           ["other@example.com"]))
        # They have it, and they want it again: Gmail does not show another one with the same ID.
        self.assertNotEqual(first[1]["Message-ID"], second[1]["Message-ID"])
        self.assertEqual([list(msg.iter_attachments())[0].get_content() for _, msg in (first, second)],
                         [Issued(self.state).pdf("2026-001")] * 2)
        with self.assertRaises(InvoiceError):
            invoice.again("2026-002", self.settings)

    def test_again_when_nobody_knows_whether_it_arrived(self):
        with mock.patch.object(billing, "SENT", SENDING):
            self.run_invoice()
        with self.assertLogs("invoice", "INFO"):
            invoice.again("2026-001", self.settings)
        first, second = self.emails()
        self.assertEqual(first[1]["Message-ID"], second[1]["Message-ID"])
        self.assertEqual(self.kept()["status"], SENT)

    def test_dry_run_writes_files_and_sends_nothing(self):
        self.run_invoice(dry_run=True)
        stem = self.json[:-len(".json")]
        with open(stem + ".html", encoding="utf-8", newline="") as f:
            page = f.read()
        self.assertIn("INVOICE", page)
        with open(stem + ".pdf", "rb") as f:
            self.assertEqual(f.read(), PDF + page.encode())
        self.assertEqual((self.smtp.commands, os.listdir(self.state)), ([], []))

    def test_dry_run_without_gotenberg_writes_the_html(self):
        with self.assertLogs("invoice", "WARNING"):
            invoice.run(self.json, Config(), dry_run=True)
        self.assertEqual(sorted(os.listdir(self.folder)), ["invoice.html", "invoice.json", "state"])
        self.pdfs.assert_not_called()

    def test_without_the_state_folder_it_works_as_before(self):
        os.rmdir(self.state)
        for _ in range(2):
            with self.assertLogs("invoice", "WARNING") as logs:
                self.run_invoice()
            self.assertIn("no copy is kept", logs.output[0])
        self.assertEqual(len(self.smtp.received), 2)
        self.assertFalse(os.path.exists(self.state))

    def test_language_from_the_invoice(self):
        self.change(language="es")
        self.run_invoice()
        self.assertEqual(self.emails()[0][1]["Subject"], "Factura 2026-001")

    def test_off_when_not_configured(self):
        for key in ("SMTP_HOST", "GOTENBERG_URL"):
            with self.assertRaises(ConfigError, msg=key):
                invoice.run(self.json, Config(self.settings, **{key: ""}))
        self.pdfs.assert_not_called()
        self.assertEqual(self.smtp.commands, [])

    def test_a_recurring_one_by_hand(self):
        self.json = os.path.join(self.folder, "client-a.json")
        shutil.copy(RECURRING, self.json)
        with self.assertRaises(InvoiceError):
            self.run_invoice()
        with self.assertRaises(InvoiceError) as raised:
            self.run_invoice(due=date(2027, 2, 2))
        self.assertIn("2027-02-02 is not one of the dates", str(raised.exception))
        self.run_invoice(due=date(2027, 2, 1))
        (record,) = Issued(self.state).all()
        self.assertEqual(record["recurring"], "client-a 2027-02-01")  # The service will know it is done.
        self.assertEqual(record["date"], datetime.now(self.settings.get_zone()).date().isoformat())
        self.assertEqual(record["data"]["items"][0]["desc"], "Website maintenance, February 2027")
        with self.assertRaises(InvoiceError) as raised:
            self.run_invoice(due=date(2027, 2, 1))
        self.assertIn("was already sent", str(raised.exception))
        self.assertEqual(len(self.smtp.received), 1)

    def test_preview_of_a_recurring_one(self):
        self.json = os.path.join(self.folder, "client-a.json")
        shutil.copy(RECURRING, self.json)
        self.run_invoice(dry_run=True, due=date(2027, 3, 1))
        with open(os.path.join(self.folder, "client-a.html"), encoding="utf-8") as f:
            page = f.read()
        self.assertIn("No. 2027-001 · 2027-03-01", page)
        self.assertIn("Website maintenance, March 2027", page)
        with self.assertRaises(InvoiceError):
            self.json = os.path.join(self.folder, "invoice.json")
            self.run_invoice(due=date(2027, 3, 1))

    def main(self, *args):
        out = io.StringIO()
        with mock.patch.object(invoice.files, "load", return_value=self.settings), contextlib.redirect_stdout(out):
            return invoice.main(list(args)), out.getvalue()

    def test_main(self):
        self.assertEqual(self.main(self.json)[0], 0)
        self.assertEqual(self.main("--list"), (0, "2026-10-30  2026-001                €786.50  "
                                                  "Client Name <client@example.com>\n1 invoice(s)\n"))
        self.assertEqual(self.main("--again", "2026-001", "--to", "other@example.com")[0], 0)
        self.assertEqual([to for to, _ in self.emails()], [["client@example.com"], ["other@example.com"]])
        self.assertIn("Client Name <client@example.com>\n", self.main("--list")[1])  # it is still the client's
        with self.assertLogs("invoice", "ERROR"):
            self.assertEqual(self.main(self.json)[0], 1)
        with self.assertLogs("invoice", "ERROR"):
            self.assertEqual(self.main(os.path.join(self.folder, "nothing.json"))[0], 1)
        for wrong in ((), (self.json, "--list"), ("--list", "--again", "1"), (self.json, "--due", "tomorrow")):
            with self.assertRaises(SystemExit), mock.patch("sys.stderr"):
                self.main(*wrong)


if __name__ == "__main__":
    unittest.main()
