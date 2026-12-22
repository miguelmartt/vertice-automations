import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

import check  # noqa: E402
import config  # noqa: E402
import files  # noqa: E402
import mailer  # noqa: E402
import report  # noqa: E402
import toolkit  # noqa: E402
import uptime  # noqa: E402
from config import Config, ConfigError  # noqa: E402
from state import State  # noqa: E402
from telegram import TelegramError  # noqa: E402

from tests import fakes  # noqa: E402

HERE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
TELEGRAM = dict(TELEGRAM_BOT_TOKEN="123456:TEST_TOKEN", TELEGRAM_CHAT_ID="1001")
SITES = dict(UPTIME_SITES="Client A|https://example.com")
PLAUSIBLE = dict(PLAUSIBLE_SITE_ID="example.com", PLAUSIBLE_API_KEY="TEST_KEY", REPORT_TO="client@example.com")
SMTP = dict(SMTP_HOST="smtp.example.com", SMTP_FROM="reports@example.com")
GOTENBERG = dict(GOTENBERG_URL="http://localhost:3000")
EVERYTHING = Config(**TELEGRAM, **SITES, **PLAUSIBLE, **SMTP, **GOTENBERG)


class FeaturesTest(unittest.TestCase):
    def test_everything_off_when_nothing_is_set(self):
        missing = toolkit.features(Config())
        self.assertEqual(missing["uptime"], ["UPTIME_SITES", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"])
        self.assertEqual(missing["report"], ["PLAUSIBLE_SITE_ID", "PLAUSIBLE_API_KEY", "REPORT_TO",
                                             "SMTP_HOST", "SMTP_FROM"])
        self.assertEqual(missing["invoices"], ["GOTENBERG_URL", "SMTP_HOST", "SMTP_FROM"])

    def test_everything_on(self):
        self.assertEqual(toolkit.features(EVERYTHING), {"uptime": [], "report": [], "invoices": []})

    def test_each_feature_needs_its_own_settings(self):
        missing = toolkit.features(Config(**SITES, **PLAUSIBLE, **GOTENBERG))
        self.assertEqual(missing["uptime"], ["TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"])
        self.assertEqual(missing["report"], ["SMTP_HOST", "SMTP_FROM"])
        self.assertEqual(missing["invoices"], ["SMTP_HOST", "SMTP_FROM"])

        missing = toolkit.features(Config(**TELEGRAM, **SMTP))
        self.assertEqual(missing["uptime"], ["UPTIME_SITES"])
        self.assertEqual(missing["report"], ["PLAUSIBLE_SITE_ID", "PLAUSIBLE_API_KEY", "REPORT_TO"])
        self.assertEqual(missing["invoices"], ["GOTENBERG_URL"])

    def test_blank_values_count_as_not_set(self):
        missing = toolkit.features(Config(EVERYTHING, UPTIME_SITES=" , ", SMTP_HOST="  "))
        self.assertEqual(missing["uptime"], ["UPTIME_SITES"])
        self.assertIn("SMTP_HOST", missing["report"])


class Installed(unittest.TestCase):
    """The settings and the state in a folder of their own, as install.sh leaves them."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = tmp.name
        self.path = os.path.join(tmp.name, "agency-toolkit.env")
        for name in ("reports", "recurring", "state"):
            os.mkdir(os.path.join(tmp.name, name))
        patch = mock.patch.dict(os.environ, STATE_DIRECTORY=os.path.join(tmp.name, "state"))
        patch.start()
        self.addCleanup(patch.stop)
        self.telegram = fakes.Telegram()
        self.state = State(os.path.join(tmp.name, "state", "state.json"))

    def write(self, name, settings):
        with open(os.path.join(self.folder, name), "w", encoding="utf-8") as f:
            f.writelines(f"{key}={value}\n" for key, value in settings.items())

    def settings(self, *base, **changes):
        self.write("agency-toolkit.env", {**(base[0] if base else EVERYTHING), **changes})
        return files.load(self.path)

    def build(self, *base, **changes):
        with self.assertLogs("toolkit", "INFO") as logs:
            jobs = toolkit.build(self.settings(*base, **changes), self.state, self.telegram)
        self.log = "\n".join(logs.output)
        return {name: (when, job) for name, when, job in jobs.jobs}, jobs


class BuildTest(Installed):
    def test_the_example_has_everything_off(self):
        missing = toolkit.features(config.load(toolkit.EXAMPLE))
        self.assertTrue(all(missing.values()), missing)

    def test_the_example_filled_in_turns_everything_on(self):
        jobs, _ = self.build({**config.load(toolkit.EXAMPLE), **EVERYTHING})
        self.assertEqual(list(jobs), ["uptime", "summary", "report", "recurring"])

    def test_the_settings_of_1_0_0(self):
        jobs, _ = self.build()
        self.assertEqual(list(jobs), ["uptime", "report", "recurring"])
        self.assertIn("Uptime monitor: on (1 site(s), every 5 min)", self.log)
        self.assertIn("Weekly report: on (plausible, Mon at 09:00, to client@example.com)", self.log)
        self.assertIn("Invoices (invoice.py): ready, and 0 recurring one(s), every day at 09:00", self.log)

    def test_nothing_set(self):
        self.telegram = None
        jobs, scheduler = self.build({})
        self.assertEqual(jobs, {})
        self.assertIsNone(scheduler.on_failure)
        self.assertIn("Uptime monitor: off (set UPTIME_SITES, TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID)", self.log)
        self.assertIn("Invoices (invoice.py): off (set GOTENBERG_URL, SMTP_HOST, SMTP_FROM)", self.log)
        self.assertIn("No scheduled feature is on", self.log)

    def test_recurring_invoices_that_will_not_go_out(self):
        shutil.copy(os.path.join(HERE, "recurring.example.json"), os.path.join(self.folder, "recurring", "a.json"))
        self.build(GOTENBERG_URL="")
        self.assertIn("1 recurring invoice(s) will not go out until invoices are on", self.log)

    def test_only_the_report(self):
        self.assertEqual(list(self.build({**PLAUSIBLE, **SMTP})[0]), ["report"])

    def test_wrong_settings_fail_at_startup(self):
        for change in (dict(LANGUAGE="fr"), dict(UPTIME_SITES="example.com"), dict(UPTIME_INTERVAL_MINUTES="0"),
                       dict(REPORT_DAY="someday"), dict(REPORT_DAYS="0"), dict(ANALYTICS_PROVIDER="matomo"),
                       dict(UPTIME_TIMEOUT_SECONDS="ten"), dict(UPTIME_TIMEOUT_SECONDS="0"), dict(TIMEZONE="Madrid"),
                       dict(TELEGRAM_CHAT_ID="YOUR_CHAT_ID"), dict(UPTIME_SUMMARY_DAY="1"), dict(INVOICE_TIME="9"),
                       dict(UPTIME_CERT_DAYS="-1"), dict(SMTP_SECURITY="tls"), dict(REPORT_UPTIME="Client B"),
                       dict(SMTP_FROM="Your Company"), dict(REPORT_TO="client"), dict(INVOICE_COPY_TO="me")):
            with self.assertRaises(ConfigError, msg=change):
                toolkit.build(self.settings(**change), self.state, self.telegram)

    def test_reports_of_other_clients(self):
        self.write("reports/acme.env", dict(REPORT_TO="acme@example.com", PLAUSIBLE_SITE_ID="acme.example",
                                            REPORT_DAY="friday", REPORT_UPTIME="client a"))
        jobs, _ = self.build()
        self.assertEqual(list(jobs), ["uptime", "report", "report:acme", "recurring"])
        self.assertIn("Weekly report of acme: on (plausible, Fri at 09:00, to acme@example.com)", self.log)
        with mock.patch.object(report, "send_scheduled") as send:
            for name in ("report", "report:acme"):
                jobs[name][1]()
        for call, (name, weekday, to) in zip(send.call_args_list, (("", 0, "client@"), ("acme", 4, "acme@"))):
            settings, of, when, state, _ = call[0]
            self.assertEqual((of, when.weekday(), when.hour), (name, weekday, 9))
            self.assertLess(datetime.now() - when, timedelta(days=7))
            self.assertTrue(settings["REPORT_TO"].startswith(to))
            self.assertIs(state, self.state)

    def test_a_report_that_may_not_have_arrived(self):
        self.write("reports/acme inc.env", dict(REPORT_TO="acme@example.com", PLAUSIBLE_SITE_ID="acme.example"))
        jobs, _ = self.build()
        with mock.patch.object(report, "deliver", side_effect=mailer.MailError("timed out", maybe=True)), \
                self.assertLogs("report", "WARNING"):
            jobs["report"][1]()
            jobs["report:acme inc"][1]()
        until = str((jobs["report"][0].last(datetime.now()) - timedelta(days=1)).date())  # the last Sunday
        self.assertEqual(self.telegram.sent, [
            f"❓ The {job} may not have reached {to}: the mail server stopped answering halfway. If it did not, send it "
            "again:\n" + files.command("report.py", *args, "--until", until, "--to", to) for job, to, args in (
                ("weekly report", "client@example.com", []),
                ("weekly report of acme inc", "acme@example.com", ["--client", "acme inc"]))])
        self.assertIn(" --client 'acme inc' --until 20", self.telegram.sent[1])

    def test_a_wrong_report_says_which_one(self):
        for changes, reason in ((dict(REPORT_TO="a@example.com"), "reports/acme.env: set PLAUSIBLE_SITE_ID"),
                                (dict(REPORT_TO="a@example.com", PLAUSIBLE_SITE_ID="a.example", REPORT_DAY="x"),
                                 "reports/acme.env: REPORT_DAY must be a weekday"),
                                (dict(REPORT_TO="a@example.com", PLAUSIBLE_SITE_ID="a.example", REPORT_UPTIME="Acme"),
                                 "reports/acme.env: REPORT_UPTIME: no site called 'Acme'")):
            self.write("reports/acme.env", changes)
            with self.assertRaises(ConfigError) as raised:
                toolkit.build(self.settings(), self.state, self.telegram)
            self.assertIn(reason, str(raised.exception))

    def test_job_failures_are_reported_once_per_change(self):
        def broken():
            raise RuntimeError("Plausible answered HTTP 500")

        _, jobs = self.build()
        with self.assertLogs("scheduler", "ERROR"):
            jobs.run("report", broken)
            jobs.run("report", broken)
            jobs.run("report:acme", broken)
            jobs.run("recurring", broken)
        jobs.run("report", lambda: None)
        jobs.run("report", lambda: None)
        self.assertEqual(self.telegram.sent, [
            "⚠️ Agency toolkit: the weekly report is failing.\nPlausible answered HTTP 500",
            "⚠️ Agency toolkit: the weekly report of acme is failing.\nPlausible answered HTTP 500",
            "⚠️ Agency toolkit: the recurring invoices job is failing.\nPlausible answered HTTP 500",
            "✅ Agency toolkit: the weekly report works again.",
        ])

    def test_the_uptime_job_alerts_on_telegram(self):
        jobs, _ = self.build(LANGUAGE="es", UPTIME_SUMMARY_DAY="monday")
        monitor = jobs["uptime"][1].__self__  # the job is the bound Monitor.run
        monitor.check = lambda site, timeout: uptime.Result(uptime.DOWN, None, "timed out")
        monitor.wait = lambda seconds: None
        jobs["uptime"][1]()
        self.assertEqual(self.telegram.sent, ["⛔ Client A no responde (timed out)\nhttps://example.com"])
        jobs["summary"][1]()
        self.assertIn("⛔ Client A: ", self.telegram.sent[1])

    def test_whether_there_is_a_connection(self):
        setup = toolkit.Setup(self.settings(), self.telegram)
        self.assertTrue(setup.online())
        for error, online in ((TelegramError("getMe: timed out", temporary=True), False),
                              (TelegramError("getMe: HTTP 502", status=502, temporary=True), True)):
            with mock.patch.object(self.telegram, "call", side_effect=error):
                self.assertEqual(setup.online(), online)


class CheckTest(Installed):
    def run_check(self, *base, **changes):
        self.settings(*base, **changes)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = toolkit.main([self.path, "--check"])
        return code, out.getvalue()

    def test_a_new_install(self):
        shutil.copy(toolkit.EXAMPLE, self.path)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(toolkit.main(["--check", self.path]), 0)
        text = out.getvalue()
        self.assertIn("  ok   Settings: valid", text)
        for off in ("Telegram: not set: TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID", "Uptime monitor: not set: UPTIME_SITES",
                    "SMTP: not set: SMTP_HOST, SMTP_FROM", "Weekly report: not set: ", "Gotenberg: GOTENBERG_URL is empty"):
            self.assertIn("  off  " + off, text)
        self.assertIn("Nothing was sent", text)

    def test_everything(self):
        server = fakes.SmtpServer()
        self.addCleanup(server.close)
        with open(os.path.join(HERE, "recurring.example.json"), encoding="utf-8") as f:
            invoice = json.load(f)
        start = date.today() + timedelta(days=3)
        for name, changes in (("client-a", {}), ("client-b", dict(end="2020-01-01")), ("client-c", dict(tax_rate="x"))):
            with open(os.path.join(self.folder, "recurring", name + ".json"), "w", encoding="utf-8") as f:
                json.dump({**invoice, "start": str(start), **changes}, f)
        self.write("reports/acme.env", dict(REPORT_TO="acme@example.com", PLAUSIBLE_SITE_ID="acme.example",
                                            SMTP_PORT="1", TELEGRAM_CHAT_ID="1"))
        up = uptime.Result(uptime.UP, 200, None)
        with mock.patch.object(check, "telegram", return_value="@test_bot can write to the chat 1001"), \
                mock.patch.object(uptime, "check", side_effect=[up, uptime.Result(uptime.WARNING, 404, "HTTP 404")]), \
                mock.patch.object(uptime, "certificate", return_value=(0, datetime(2027, 3, 1).timestamp())), \
                mock.patch.object(report, "fetch", return_value={"visitors": 1234.0}), \
                mock.patch.object(toolkit.gotenberg, "check", return_value="working at http://localhost:3000"):
            code, out = self.run_check(SMTP_HOST="127.0.0.1", SMTP_PORT=server.port, SMTP_SECURITY="none", SMTP_HOTS="x",
                                       UPTIME_SITES="Client A|https://example.com, Client B|http://example.org")
        self.assertEqual(code, 1)
        for line in ("!!   Settings: SMTP_HOTS is not one of the settings: is it a typo?",
                     "ok   Telegram: @test_bot can write to the chat 1001",
                     "ok   Site Client A: HTTP 200 in 0.0 s, certificate until 2027-03-01",
                     "FAIL Site Client B: http://example.org: HTTP 404",
                     "ok   SMTP: 127.0.0.1 takes a connection without login, and reports@example.com as the sender",
                     "ok   Weekly report: Mon at 09:00, to client@example.com; Plausible says 1234 visitor(s) from ",
                     "!!   Settings: TELEGRAM_CHAT_ID is not one of the settings",
                     "FAIL SMTP of acme: 127.0.0.1:1: ",
                     "ok   Weekly report of acme: Mon at 09:00, to acme@example.com",
                     "ok   Gotenberg: working at http://localhost:3000",
                     f"ok   Recurring invoice client-a: {start}, €108.90 to client@example.com",
                     "off  Recurring invoice client-b: it has no more dates",
                     "FAIL Recurring invoice client-c: tax_rate must be a number",
                     "3 things to fix. Nothing was sent."):
            self.assertIn(line, out)
        self.assertEqual(server.received, [])
        self.assertEqual(os.listdir(os.path.join(self.folder, "state")), [])

    def test_wrong_settings(self):
        code, out = self.run_check(REPORT_DAY="someday")
        self.assertEqual(code, 1)
        self.assertIn("FAIL Settings: REPORT_DAY must be a weekday name like monday, not 'someday'", out)
        self.assertNotIn("Telegram", out)

    def test_recurring_invoices_that_will_not_go_out(self):
        shutil.copy(os.path.join(HERE, "recurring.example.json"), os.path.join(self.folder, "recurring", "a.json"))
        code, out = self.run_check({})
        self.assertEqual(code, 1)
        self.assertIn("Recurring invoice a: it will not go out: set GOTENBERG_URL, SMTP_HOST, SMTP_FROM", out)


class MainTest(Installed):
    def run_main(self, *args):
        with self.assertLogs("toolkit", "INFO") as logs, mock.patch("logging.basicConfig"):
            code = toolkit.main(list(args))
        return code, "\n".join(logs.output)

    def test_wrong_settings_are_not_worth_another_try(self):
        code, log = self.run_main(os.path.join(self.folder, "nothing.env"))
        self.assertEqual(code, config.EXIT_CODE)
        self.assertIn("Cannot read", log)
        for change in (dict(LANGUAGE="fr"), dict(TELEGRAM_BOT_TOKEN="nonsense")):
            self.settings(**change)
            self.assertEqual(self.run_main(self.path)[0], config.EXIT_CODE)

    def test_it_runs_until_it_is_told_to_stop(self):
        self.settings({})
        with mock.patch.object(toolkit.scheduler.Scheduler, "loop") as loop, mock.patch("signal.signal"):
            code, log = self.run_main(self.path)
        self.assertEqual((code, loop.call_count), (0, 1))
        self.assertIn(f"Agency toolkit {check.VERSION} running", log)


if __name__ == "__main__":
    unittest.main()
