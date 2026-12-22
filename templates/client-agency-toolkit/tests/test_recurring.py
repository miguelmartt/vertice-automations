import itertools
import json
import os
import sys
import tempfile
import time
import unittest
from datetime import date, datetime
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

import billing  # noqa: E402
import files  # noqa: E402
import recurring  # noqa: E402
from gotenberg import GotenbergError  # noqa: E402
from issued import InvoiceError, Issued  # noqa: E402
from state import State  # noqa: E402

from tests.fakes import SmtpServer  # noqa: E402

EXAMPLE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "recurring.example.json")


class DatesTest(unittest.TestCase):
    def dates(self, how_many=4, **data):
        return [str(day) for day in itertools.islice(recurring.dates(data), how_many)]

    def test_every(self):
        self.assertEqual(self.dates(every="month", start="2026-11-15"),
                         ["2026-11-15", "2026-12-15", "2027-01-15", "2027-02-15"])
        self.assertEqual(self.dates(every="Quarter", start="2026-10-01"),
                         ["2026-10-01", "2027-01-01", "2027-04-01", "2027-07-01"])
        self.assertEqual(self.dates(every="year", start="2028-02-29"),
                         ["2028-02-29", "2029-02-28", "2030-02-28", "2031-02-28"])

    def test_the_end_of_the_month(self):
        self.assertEqual(self.dates(every="month", start="2027-01-31"),
                         ["2027-01-31", "2027-02-28", "2027-03-31", "2027-04-30"])

    def test_the_last_one(self):
        self.assertEqual(self.dates(every="month", start="2027-01-01", end="2027-02-28"), ["2027-01-01", "2027-02-01"])
        data = dict(every="month", start="2027-01-01", end="2027-02-28")
        self.assertEqual(recurring.next_date(data, date(2027, 1, 1)), date(2027, 2, 1))
        self.assertIsNone(recurring.next_date(data, date(2027, 2, 1)))

    def test_wrong_ones(self):
        with open(EXAMPLE, encoding="utf-8") as f:
            good = json.load(f)
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "client.json")
            for change in (dict(every="fortnight"), dict(every=""), dict(start=""), dict(start="01/01/2027"),
                           dict(end="never"), dict(date="2027-01-01"), dict(due_date="2027-01-31"),
                           dict(invoice_number="2027-001"), dict(invoice_number="")):
                with open(path, "w", encoding="utf-8") as f:
                    json.dump({**good, **change}, f)
                with self.assertRaises(InvoiceError, msg=change):
                    recurring.load(path)
        self.assertEqual(recurring.load(EXAMPLE)["every"], "month")


class RecurringTest(unittest.TestCase):
    """The job of every day, with a clock of its own."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = tmp.name
        self.state = os.path.join(tmp.name, "state.json")
        os.mkdir(os.path.join(tmp.name, "recurring"))
        self.today = date(2026, 12, 28)
        self.told, self.telegram_works = [], True
        self.server()
        patch = mock.patch("gotenberg.html_to_pdf", return_value=b"%PDF")
        self.pdfs = patch.start()
        self.addCleanup(patch.stop)

    def server(self, **answers):
        self.smtp = SmtpServer(answers)
        self.addCleanup(self.smtp.close)
        path = os.path.join(self.folder, "agency-toolkit.env")
        with open(path, "w", encoding="utf-8") as f:
            f.write(f"GOTENBERG_URL=http://localhost:3000\nSMTP_HOST=127.0.0.1\nSMTP_SECURITY=none\n"
                    f"SMTP_PORT={self.smtp.port}\nSMTP_FROM=billing@example.com\n")
        self.settings = files.load(path)

    def write(self, name="client-a", written=date(2026, 12, 1), **changes):
        path = os.path.join(self.folder, "recurring", name + ".json")
        with open(EXAMPLE, encoding="utf-8") as f:
            data = {**json.load(f), **changes}
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f)
        when = time.mktime(datetime(written.year, written.month, written.day, 12).timetuple())
        os.utime(path, (when, when))
        return path

    def tell(self, text):
        if not self.telegram_works:
            raise OSError("Telegram is unreachable")
        self.told.append(text)

    def run_job(self, *days):
        """On each of those days, with a new process every time."""
        for day in days or [self.today]:
            self.today = day
            recurring.Recurring(self.settings, State(self.state), Issued(self.folder), self.tell,
                                lambda: self.today).run()

    def sent(self):
        return [(record["number"], record["date"], record["recurring"]) for record in Issued(self.folder).all()]

    def test_the_day_it_is_due(self):
        self.write()
        self.run_job(*(date(2026, 12, day) for day in (28, 29, 30, 31)))
        self.assertEqual(self.sent(), [])
        self.run_job(date(2027, 1, 1))
        self.run_job(date(2027, 1, 1))
        self.run_job(date(2027, 1, 2))
        self.assertEqual(self.sent(), [("2027-001", "2027-01-01", "client-a 2027-01-01")])
        self.assertEqual(self.told, ["🧾 Invoice 2027-001 sent to Client Name (client@example.com): €108.90"])
        ((_, to, text),) = self.smtp.received
        self.assertEqual(to, ["client@example.com"])
        self.assertIn(b"Website maintenance, January 2027", self.pdfs.call_args[0][1].encode())
        self.run_job(date(2027, 2, 1), date(2027, 3, 1))
        self.assertEqual([number for number, _, _ in self.sent()], ["2027-001", "2027-002", "2027-003"])

    def test_several_share_the_numbers(self):
        self.write("client-a")
        self.write("client-b", client_email="b@example.com")
        self.run_job(date(2026, 12, 31), date(2027, 1, 1))
        self.assertEqual(self.sent(), [("2027-001", "2027-01-01", "client-a 2027-01-01"),
                                       ("2027-002", "2027-01-01", "client-b 2027-01-01")])

    def test_nothing_goes_out_for_the_past(self):
        self.write(start="2026-01-28", written=date(2026, 12, 27))
        self.run_job(date(2026, 12, 27))
        self.assertEqual(self.sent(), [])
        self.run_job(date(2026, 12, 28))
        self.assertEqual(self.sent(), [("2026-001", "2026-12-28", "client-a 2026-12-28")])

    def test_one_written_after_the_job_of_its_day(self):
        self.write(start="2026-12-27", written=date(2026, 12, 27))
        self.run_job(date(2026, 12, 28))
        self.assertEqual(self.sent(), [("2026-001", "2026-12-28", "client-a 2026-12-27")])

    def test_another_name_is_not_another_invoice(self):
        path = self.write(start="2026-12-28")
        self.run_job()
        os.rename(path, os.path.join(self.folder, "recurring", "client-z.json"))
        self.run_job(date(2026, 12, 29), date(2026, 12, 30))
        self.assertEqual(len(self.sent()), 1)

    def test_a_few_days_without_being_able_to(self):
        self.write()
        self.run_job()
        self.pdfs.side_effect = GotenbergError("Could not reach Gotenberg")
        for day in (1, 2, 5):
            with self.assertRaises(InvoiceError) as raised, self.assertLogs("recurring", "ERROR"):
                self.run_job(date(2027, 1, day))
            self.assertEqual(str(raised.exception), "client-a: Could not reach Gotenberg")
        self.pdfs.side_effect = None
        self.run_job(date(2027, 1, 6))
        # With the date of the day it goes out, and about the month it was due.
        self.assertEqual(self.sent(), [("2027-001", "2027-01-06", "client-a 2027-01-01")])
        self.assertIn("Website maintenance, January 2027", self.pdfs.call_args[0][1])

    def test_too_long_without_being_able_to(self):
        path = self.write()
        self.run_job()
        self.telegram_works = False
        with self.assertRaises(InvoiceError), self.assertLogs("recurring", "ERROR"):
            self.run_job(date(2027, 1, 9))
        self.telegram_works = True
        self.run_job(date(2027, 1, 9), date(2027, 1, 10))
        self.assertEqual(self.sent(), [])
        self.assertEqual(self.told, ["⚠️ client-a: the invoice of 2027-01-01 was not sent in 7 days, and now I won't send it "
                                     "on my own. If you have not sent it, do it with:\n"
                                     + recurring.command(path, "--due", "2027-01-01")])
        self.assertTrue(self.told[0].endswith("--due 2027-01-01"))
        self.run_job(date(2027, 2, 1))
        self.assertEqual(len(self.sent()), 1)

    def test_the_state_got_lost(self):
        self.write()
        self.run_job(date(2026, 12, 31), date(2027, 1, 1))
        os.remove(self.state)
        self.run_job(date(2027, 1, 1), date(2027, 1, 2))
        self.assertEqual((len(self.sent()), len(self.smtp.received)), (1, 1))

    def test_sent_by_hand(self):
        self.write()
        self.run_job(date(2026, 12, 31))
        data = recurring.load(self.write())
        billing.issue(data, self.settings, Issued(self.folder), date(2026, 12, 31), date(2027, 1, 1),
                      "client-a 2027-01-01")
        self.run_job(date(2027, 1, 1))
        self.assertEqual((len(self.sent()), self.told), (1, []))

    def test_when_nobody_knows_whether_it_was_sent(self):
        self.write()
        self.run_job()
        self.server(**{".": None})
        self.telegram_works = False
        with self.assertRaises(InvoiceError), self.assertLogs("recurring", "ERROR"):
            self.run_job(date(2027, 1, 1))
        self.server()
        self.telegram_works = True
        self.run_job(date(2027, 1, 1), date(2027, 1, 2))
        self.assertEqual(self.smtp.received, [])  # It may have arrived: that is for me to find out.
        (text,) = self.told
        self.assertIn("❓ Invoice 2027-001 may not have reached Client Name (client@example.com)", text)
        self.assertTrue(text.endswith("--again 2027-001"))

    def test_a_message_that_fails_does_not_send_it_twice(self):
        self.write()
        self.run_job()
        self.telegram_works = False
        with self.assertLogs("recurring", "WARNING"):
            self.run_job(date(2027, 1, 1))
        self.telegram_works = True
        self.run_job(date(2027, 1, 1), date(2027, 1, 2))
        self.assertEqual(len(self.smtp.received), 1)

    def test_a_wrong_one_does_not_stop_the_others(self):
        self.write("client-a", every="fortnight")
        self.write("client-b")
        self.write("client-c", tax_rate="21%")
        with open(os.path.join(self.folder, "recurring", "client-d.json"), "w") as f:
            f.write("{")
        with self.assertRaises(InvoiceError), self.assertLogs("recurring", "ERROR"):
            self.run_job()
        with self.assertRaises(InvoiceError) as raised, self.assertLogs("recurring", "ERROR"):
            self.run_job(date(2027, 1, 1))
        self.assertEqual(self.sent(), [("2027-001", "2027-01-01", "client-b 2027-01-01")])
        text = str(raised.exception)
        self.assertIn("client-a: every must be month, quarter, year, not 'fortnight'", text)
        self.assertIn("client-c: tax_rate must be a number", text)
        self.assertIn("client-d.json is not valid JSON", text)

    def test_the_last_one(self):
        self.write(end="2027-01-31")
        self.run_job(date(2026, 12, 31), date(2027, 1, 1), date(2027, 2, 1), date(2027, 3, 1))
        self.assertEqual(len(self.sent()), 1)

    def test_no_folder(self):
        os.rmdir(os.path.join(self.folder, "recurring"))
        self.run_job()
        self.assertEqual(self.told, [])


if __name__ == "__main__":
    unittest.main()
