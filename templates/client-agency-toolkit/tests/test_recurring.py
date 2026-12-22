import itertools
import json
import os
import sys
import tempfile
import time
import unittest
from datetime import date, datetime, timedelta, timezone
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
        self.today, self.zone = date(2026, 12, 28), None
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
                                lambda: datetime(*self.today.timetuple()[:3], 9, tzinfo=self.zone)).run()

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
        self.assertEqual((len(self.sent()), len(self.told)), (1, 1))
        self.run_job(date(2027, 1, 28))
        self.assertEqual(self.sent()[1], ("2027-001", "2027-01-28", "client-z 2027-01-28"))

    def test_saved_with_another_name(self):
        """The same day it went out, so it looks like a new one. It could be another one, though."""
        path = self.write(start="2026-12-28")
        self.run_job()
        os.remove(path)
        path = self.write("client-z", start="2026-12-28", written=self.today)
        self.telegram_works = False
        with self.assertRaises(InvoiceError), self.assertLogs("recurring", "ERROR"):
            self.run_job(date(2026, 12, 29))
        self.telegram_works = True
        self.run_job(date(2026, 12, 29), date(2026, 12, 30))
        self.assertEqual((len(self.sent()), len(self.smtp.received)), (1, 1))
        self.assertEqual(self.told[1:], ["❓ client-z: Client Name already has an invoice for 2026-12-28, 2026-001, from a "
                                         "file that is no longer here. If this is another one, send it with:\n"
                                         + files.command("invoice.py", path, "--due", "2026-12-28")])

    def test_two_for_the_same_client(self):
        self.write("hosting")
        self.write("support")
        self.run_job(date(2026, 12, 31), date(2027, 1, 1))
        self.assertEqual([about for _, _, about in self.sent()], ["hosting 2027-01-01", "support 2027-01-01"])

    def test_a_client_that_comes_back(self):
        """The file was deleted, and there is one with the same name again. Its old invoices are not where to go on."""
        path = self.write()
        self.run_job(date(2026, 12, 31), date(2027, 1, 1))
        os.remove(path)
        self.run_job(date(2027, 1, 20), date(2027, 5, 1))
        self.told.clear()
        self.write(written=date(2027, 5, 3))
        self.run_job(date(2027, 5, 4), date(2027, 5, 5))
        self.assertEqual(len(self.sent()), 1)
        (text,) = self.told
        self.assertIn("the invoices of 2027-02-01, 2027-03-01, 2027-04-01, 2027-05-01 went out", text)
        self.run_job(date(2027, 6, 1))
        self.assertEqual(self.sent()[1], ("2027-002", "2027-06-01", "client-a 2027-06-01"))

    def test_from_another_server_the_day_it_went_out(self):
        """Copied after the job of that day, and the date of the file is the one of the copy."""
        self.write(start="2026-01-28", written=date(2026, 12, 28))
        self.run_job(date(2026, 12, 29), date(2026, 12, 30))
        self.assertEqual(self.sent(), [])
        (text,) = self.told
        self.assertIn(", 2026-12-28 went out", text)

    def test_wrong_the_day_it_is_due(self):
        self.write(start="2026-12-27", written=date(2026, 12, 27), every="fortnight")
        with self.assertRaises(InvoiceError), self.assertLogs("recurring", "ERROR"):
            self.run_job()
        self.write(start="2026-12-27", written=date(2026, 12, 28))
        self.run_job(date(2026, 12, 29))
        self.assertEqual(self.sent(), [("2026-001", "2026-12-29", "client-a 2026-12-27")])

    def test_dates_from_before_it_was_seen(self):
        """The file was there, but the service was not running."""
        path = self.write(start="2026-10-05", written=date(2026, 10, 1))
        self.telegram_works = False
        with self.assertRaises(InvoiceError), self.assertLogs("recurring", "ERROR"):
            self.run_job()
        self.telegram_works = True
        self.run_job(date(2026, 12, 30), date(2026, 12, 31))
        self.assertEqual(self.sent(), [])
        self.assertEqual(self.told, ["❓ client-a: I can't tell whether the invoices of 2026-10-05, 2026-11-05, 2026-12-05 "
                                     "went out, because I did not have this file then. If one did not, send it with "
                                     "its date:\n"
                                     + files.command("invoice.py", path, "--due", "2026-12-05")])
        self.run_job(date(2027, 1, 5))
        self.assertEqual(self.sent(), [("2027-001", "2027-01-05", "client-a 2027-01-05")])

    def test_a_new_file_that_starts_long_ago(self):
        self.write(start="2025-01-15", written=self.today)
        self.run_job(self.today, date(2026, 12, 29))
        (text,) = self.told
        self.assertIn("the invoices of … 2026-01-15, 2026-02-15, ", text)
        self.assertIn(", 2026-12-15 went out", text)

    def test_the_question_is_asked_once(self):
        self.write(start="2026-11-28", written=self.today)
        self.pdfs.side_effect = GotenbergError("Could not reach Gotenberg")
        for _ in range(3):
            with self.assertRaises(InvoiceError), self.assertLogs("recurring", "ERROR"):
                self.run_job()
        self.pdfs.side_effect = None
        self.run_job()
        self.assertEqual([text[0] for text in self.told], ["❓", "🧾"])

    def test_corrected_before_it_was_seen(self):
        """Written on its day, after the job, and touched the morning after: the date of the file says nothing."""
        self.write(start="2026-12-28", written=date(2026, 12, 29))
        self.run_job(date(2026, 12, 29), date(2026, 12, 30))
        self.assertEqual(self.sent(), [])
        self.assertEqual(len(self.told), 1)
        self.assertIn("the invoices of 2026-12-28 went out", self.told[0])

    def test_a_change_counts_from_its_day_on(self):
        for before, after, first in (
                (dict(every="year", start="2026-06-01"), dict(every="month"), "2027-02-01"),
                (dict(every="quarter", start="2026-12-29"), dict(every="month", start="2026-10-29"), "2027-01-29"),
                (dict(start="2026-10-20", end="2026-11-30"), dict(end=""), "2027-01-20")):
            with self.subTest(before):
                self.setUp()
                self.write(**before)
                days = [self.today + timedelta(days=n) for n in range(40)]
                self.run_job(*days[:12])
                self.told.clear()
                count = len(self.sent())
                self.write(**{**before, **after})
                self.run_job(*days[12:])
                self.assertEqual([about[-10:] for _, _, about in self.sent()[count:]], [first])
                self.assertEqual(len(self.told), 1)  # the one that says it was sent

    def test_what_is_due_the_day_it_is_seen(self):
        self.write(start="2026-11-28", written=date(2026, 11, 20))
        self.run_job()
        self.assertEqual(self.sent(), [("2026-001", "2026-12-28", "client-a 2026-12-28")])
        self.assertIn("the invoices of 2026-11-28 went out", self.told[0])

    def test_wrong_when_it_was_first_seen(self):
        self.write(start="2026-12-20", written=date(2026, 12, 15), every="fortnight")
        with self.assertRaises(InvoiceError), self.assertLogs("recurring", "ERROR"):
            self.run_job()
        self.write(start="2026-12-20", written=date(2026, 12, 28))
        self.run_job(date(2026, 12, 29), date(2026, 12, 30))
        (text,) = self.told
        self.assertTrue(text.endswith("--due 2026-12-20"))

    def test_the_day_it_was_written_is_the_one_where_i_am(self):
        """At eight in the evening of the 31st there, the server says that it is already the 1st."""
        path = self.write(start="2026-12-31")
        written = datetime(2027, 1, 1, 2, tzinfo=timezone.utc).timestamp()
        os.utime(path, (written, written))
        self.zone = timezone(timedelta(hours=-6))
        self.run_job(date(2027, 1, 1))
        self.assertEqual(self.sent(), [("2027-001", "2027-01-01", "client-a 2026-12-31")])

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
                                     + files.command("invoice.py", path, "--due", "2027-01-01")])
        self.assertTrue(self.told[0].endswith("--due 2027-01-01"))
        self.run_job(date(2027, 2, 1))
        self.assertEqual(len(self.sent()), 1)

    def test_the_state_got_lost(self):
        self.write()
        self.run_job(date(2026, 12, 31), date(2027, 1, 1))
        os.remove(self.state)
        self.run_job(date(2027, 1, 1), date(2027, 1, 2))
        self.assertEqual((len(self.sent()), len(self.smtp.received), len(self.told)), (1, 1, 1))

    def test_the_state_got_lost_with_one_to_send(self):
        self.write()
        self.run_job(date(2026, 12, 31), date(2027, 1, 1))
        self.pdfs.side_effect = GotenbergError("Could not reach Gotenberg")
        with self.assertRaises(InvoiceError), self.assertLogs("recurring", "ERROR"):
            self.run_job(date(2027, 2, 1))
        self.pdfs.side_effect = None
        os.remove(self.state)
        self.run_job(date(2027, 2, 2))
        self.assertEqual(self.sent()[1:], [("2027-002", "2027-02-02", "client-a 2027-02-01")])

    def test_the_state_got_lost_after_sending_one_ahead(self):
        path = self.write()
        self.run_job(date(2026, 12, 31), date(2027, 1, 1))
        billing.issue(recurring.load(path), self.settings, Issued(self.folder), date(2027, 1, 10), date(2027, 3, 1),
                      "client-a 2027-03-01")
        os.remove(self.state)
        self.run_job(date(2027, 1, 11), date(2027, 2, 1), date(2027, 3, 1), date(2027, 4, 1))
        self.assertEqual([about for _, _, about in self.sent()],
                         [f"client-a 2027-0{month}-01" for month in (1, 3, 2, 4)])

    def test_sent_by_hand(self):
        self.write()
        self.run_job(date(2026, 12, 31))
        data = recurring.load(self.write())
        billing.issue(data, self.settings, Issued(self.folder), date(2026, 12, 31), date(2027, 1, 1),
                      "client-a 2027-01-01")
        self.run_job(date(2027, 1, 1))
        self.assertEqual((len(self.sent()), self.told), (1, []))

    def test_by_hand_at_the_same_time(self):
        self.write()
        self.run_job()
        first = billing.issue

        def slower(*args):
            first(*args)  # the command, that was there before
            return first(*args)

        with mock.patch.object(billing, "issue", slower):
            self.run_job(date(2027, 1, 1))
        self.run_job(date(2027, 1, 2))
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

    def test_one_of_the_addresses_is_refused(self):
        self.write(client_email="Ana <ana@example.com>, luis@example.com")
        self.run_job()
        self.server(**{"rcpt TO:<luis": "550 No such user"})
        self.telegram_works = False
        with self.assertRaises(InvoiceError), self.assertLogs("recurring", "WARNING"), \
                self.assertLogs("invoice", "WARNING"):
            self.run_job(date(2027, 1, 1))
        self.telegram_works = True
        with self.assertLogs("invoice", "WARNING"):
            self.run_job(date(2027, 1, 1), date(2027, 1, 2), date(2027, 2, 1))
        self.assertEqual(self.told[:2], [
            "⚠️ Invoice 2027-001 for Client Name did not go out to luis@example.com (550 No such user). To send it there, "
            "or to another address:\n" + files.command("invoice.py", "--again", "2027-001", "--to", "luis@example.com"),
            "🧾 Invoice 2027-002 sent to Client Name (ana@example.com): €108.90"])
        self.assertEqual(len(self.told), 3)
        self.assertEqual([to for _, to, _ in self.smtp.received], [["ana@example.com"]] * 2)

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
        self.assertEqual(raised.exception.parts, ["client-a", "client-c", "client-d"])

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
