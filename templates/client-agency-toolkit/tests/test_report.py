import contextlib
import http.client
import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error
import urllib.parse
from datetime import date, datetime, timedelta, timezone
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

import files  # noqa: E402
import messages  # noqa: E402
import report  # noqa: E402
from config import Config, ConfigError  # noqa: E402
from mailer import MailError  # noqa: E402
from state import State  # noqa: E402

MONDAY = datetime(2026, 11, 2, 9, 0)

PLAUSIBLE = Config(
    PLAUSIBLE_SITE_ID="example.com",
    PLAUSIBLE_API_KEY="TEST_KEY",
    REPORT_TO="client@example.com",
)


class Response(io.BytesIO):
    status = 200


def query(req):
    return dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(req.full_url).query))


class FakeAPI:
    """Answers like the analytics API would, and keeps every request."""

    def __init__(self, answers):
        self.answers = answers
        self.requests = []

    def __call__(self, req, timeout=None):
        self.requests.append(req)
        for match, answer in self.answers:
            if match(req):
                if isinstance(answer, Exception):
                    raise answer
                return Response(json.dumps(answer).encode())
        raise AssertionError(f"unexpected request {req.full_url}")


def plausible_api(pages=None, sources=None, before=(1000, 5000)):
    return FakeAPI([
        (lambda r: "/aggregate" in r.full_url and "bounce_rate" not in r.full_url, {"results": {
            "visitors": {"value": before[0]}, "pageviews": {"value": before[1]},
        }}),
        (lambda r: "/aggregate" in r.full_url, {"results": {
            "visitors": {"value": 1234}, "pageviews": {"value": 4321},
            "bounce_rate": {"value": 47}, "visit_duration": {"value": 95},
        }}),
        (lambda r: query(r).get("property") == "event:page", {"results": pages if pages is not None else [
            {"page": "/", "visitors": 900}, {"page": "/blog/<script>alert(1)</script>", "visitors": 12},
        ]}),
        (lambda r: query(r).get("property") == "visit:source", {"results": sources if sources is not None else [
            {"source": "Google", "visitors": 500}, {"source": "Direct / None", "visitors": 300},
        ]}),
    ])


class PlausibleTest(unittest.TestCase):
    def build(self, api, language="en", settings=PLAUSIBLE, state=None):
        with mock.patch("urllib.request.urlopen", api):
            return report.build(Config(settings, LANGUAGE=language), MONDAY, state)

    def test_report_html(self):
        subject, page, text = self.build(plausible_api())
        self.assertEqual(subject, "Weekly report — example.com")
        for expected in ("Weekly report · example.com", "Period: 2026-10-26 – 2026-11-01",
                         "1,234", "4,321", "47%", "1m 35s", "Google", "Direct / None", "900"):
            self.assertIn(expected, page)
        self.assertIn("/blog/&lt;script&gt;alert(1)&lt;/script&gt;", page)
        self.assertNotIn("<script>", page)
        self.assertNotIn("$", page)  # Every placeholder was filled.
        self.assertIn("Visitors: 1,234", text)
        self.assertIn("- Google: 500", text)

    def test_requests(self):
        api = plausible_api()
        self.build(api)
        self.assertEqual(len(api.requests), 4)
        first, before = api.requests[:2]
        self.assertTrue(first.full_url.startswith("https://plausible.io/api/v1/stats/aggregate?"))
        self.assertEqual(first.get_header("Authorization"), "Bearer TEST_KEY")
        self.assertEqual(query(first), {
            "site_id": "example.com", "period": "custom", "date": "2026-10-26,2026-11-01",
            "metrics": "visitors,pageviews,bounce_rate,visit_duration",
        })
        self.assertEqual((query(before)["date"], query(before)["metrics"]),
                         ("2026-10-19,2026-10-25", "visitors,pageviews"))
        self.assertEqual(query(api.requests[2])["limit"], "5")

    def test_compared_with_the_days_before(self):
        _, page, text = self.build(plausible_api())
        self.assertIn("▲ 23%", page)  # 1000 -> 1234 visitors
        self.assertIn("▼ 14%", page)  # 5000 -> 4321 pageviews
        self.assertIn("▲ ▼ compared with the previous 7 days", page)
        self.assertIn("Visitors: 1,234 (▲ 23%)\nPageviews: 4,321 (▼ 14%)\nBounce rate: 47%", text)
        for before, shown in (((1234, 4321), ("= 0%", "= 0%")), ((0, 1), ("", "▲ 432000%"))):
            _, page, _ = self.build(plausible_api(before=before))
            for change in shown:
                self.assertIn(f'<div class="c">{change}</div>', page)
        _, page, text = self.build(plausible_api(before=(0, 0)))  # A new site: nothing to compare with.
        self.assertNotIn("compared", page + text)

    def test_self_hosted_url_and_site_name(self):
        api = plausible_api()
        settings = Config(PLAUSIBLE, PLAUSIBLE_URL="https://stats.example.com/", REPORT_SITE_NAME="Client A")
        subject, _, _ = self.build(api, settings=settings)
        self.assertTrue(api.requests[0].full_url.startswith("https://stats.example.com/api/v1/stats/aggregate?"))
        self.assertEqual(subject, "Weekly report — Client A")

    def test_no_data(self):
        _, page, _ = self.build(plausible_api(pages=[], sources=[]))
        self.assertEqual(page.count("No data"), 2)

    def test_spanish(self):
        subject, page, _ = self.build(plausible_api(), language="es")
        self.assertEqual(subject, "Informe semanal — example.com")
        self.assertIn("Periodo: del 26/10/2026 al 01/11/2026", page)
        self.assertIn("Páginas más vistas", page)
        self.assertIn(">1234<", page)

    def test_api_error(self):
        error = urllib.error.HTTPError("https://plausible.io", 401, "Unauthorized", {}, io.BytesIO(b"bad key"))
        with self.assertRaises(report.ReportError) as raised:
            self.build(FakeAPI([(lambda r: True, error)]))
        self.assertIn("HTTP 401", str(raised.exception))
        self.assertNotIn("TEST_KEY", str(raised.exception))

    def test_an_answer_cut_halfway(self):
        with self.assertRaises(report.ReportError):
            self.build(FakeAPI([(lambda r: True, http.client.IncompleteRead(b""))]))

    def test_send(self):
        settings = Config(PLAUSIBLE, REPORT_TO="Ana López <a@example.com>, b@example.com")
        with mock.patch("urllib.request.urlopen", plausible_api()), \
                mock.patch.object(report.mailer, "send", return_value={}) as send:
            report.send(settings, MONDAY)
            _, to, subject, text, page = send.call_args[0]
            send.return_value = {"b@example.com": "550 No such user"}
            with self.assertRaises(report.ReportError) as raised:
                report.send(settings, MONDAY)
        self.assertEqual([str(address) for address in to], ["Ana López <a@example.com>", "b@example.com"])
        self.assertEqual(subject, "Weekly report — example.com")
        self.assertIn("<html", page)
        self.assertEqual(str(raised.exception), "sent, but not to b@example.com (550 No such user)")


class AvailabilityTest(unittest.TestCase):
    """The availability of the client's site, from what the uptime monitor has seen."""

    build = PlausibleTest.build

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = State(os.path.join(tmp.name, "state.json"))
        start = datetime(2026, 10, 28, 12, 0).timestamp()
        self.state.set("uptime", {
            "https://example.com": {"label": "Client A", "status": "up", "told": "up", "since": start + 720,
                                    "days": {"2026-10-25": [288, 288], "2026-10-28": [288, 3], "2026-10-29": [288, 0]},
                                    "outages": [[start, start + 720, "HTTP 503"]]},
            "https://shop.example.org": {"label": "Shop <b>", "days": {"2026-10-29": [288, 0]}},
            "https://old.example.com": {"label": "Client A", "days": {"2026-10-26": [288, 288]}, "watched": False},
        })

    def test_in_the_report(self):
        settings = Config(PLAUSIBLE, REPORT_UPTIME="client a, shop <b>")
        _, page, text = self.build(plausible_api(), settings=settings, state=self.state)
        self.assertIn("<h3>Availability</h3>", page)
        self.assertIn("<td>Client A</td><td class=\"r\">99.47% (1 outage, 12 min)</td>", page)
        self.assertIn("<td>Shop &lt;b&gt;</td><td class=\"r\">100% (no outages)</td>", page)
        self.assertIn("Availability\n- Client A: 99.47% (1 outage, 12 min)", text)
        self.assertEqual(text.count("Client A"), 1)  # not its old address, which is no longer watched

    def test_only_what_is_asked(self):
        for uptime, state in (("", self.state), ("Client B", self.state), ("Client A", None)):
            _, page, _ = self.build(plausible_api(), settings=Config(PLAUSIBLE, REPORT_UPTIME=uptime), state=state)
            self.assertNotIn("Availability", page)

    def test_a_template_of_your_own_without_it(self):
        with mock.patch.object(files, "template", return_value="<p>$visitors</p>"), self.assertLogs("report", "WARNING"):
            _, page, _ = self.build(plausible_api(), settings=Config(PLAUSIBLE, REPORT_UPTIME="Client A"),
                                    state=self.state)
        self.assertEqual(page, "<p>1,234</p>")

    def test_a_mistake_in_a_template_of_your_own(self):
        for own, problem in (("<p>$visitor</p>", "there is no $visitor"), ("\n<p>5 $</p>", "line 2, col 6")):
            with mock.patch.object(files, "template", return_value=own), self.assertRaises(ConfigError) as raised:
                self.build(plausible_api())
            self.assertIn(problem, str(raised.exception))


class UmamiTest(unittest.TestCase):
    SETTINGS = Config(
        ANALYTICS_PROVIDER="umami",
        UMAMI_API_URL="https://umami.example.com/api",
        UMAMI_WEBSITE_ID="WEBSITE_ID",
        UMAMI_API_KEY="TEST_KEY",
        REPORT_TO="client@example.com",
        REPORT_SITE_NAME="example.com",
    )

    BEFORE = str(int(datetime(2026, 10, 19, tzinfo=timezone.utc).timestamp() * 1000))

    def api(self, old_umami=False):
        path_answer = (
            urllib.error.HTTPError("https://umami.example.com", 400, "Bad Request", {}, io.BytesIO())
            if old_umami else [{"x": "/", "y": 40}]
        )
        return FakeAPI([
            (lambda r: "/auth/login" in r.full_url, {"token": "LOGIN_TOKEN"}),
            (lambda r: "/websites/WEBSITE_ID/stats" in r.full_url and query(r)["startAt"] == self.BEFORE,
             {"pageviews": 400, "visitors": 80}),
            (lambda r: "/websites/WEBSITE_ID/stats" in r.full_url, {
                "pageviews": 300, "visitors": 100, "visits": 120, "bounces": 60, "totaltime": 7200,
                "comparison": {},
            }),
            (lambda r: query(r).get("type") == "path", path_answer),
            (lambda r: query(r).get("type") == "url", [{"x": "/old", "y": 40}]),
            (lambda r: query(r).get("type") == "referrer", [{"x": "google.com", "y": 30}, {"x": "", "y": 5}]),
        ])

    def build(self, api, settings=None):
        start, end = date(2026, 10, 26), date(2026, 11, 1)
        with mock.patch("urllib.request.urlopen", api):
            stats = report.fetch(settings or self.SETTINGS, start, end, timezone.utc)
        return stats, report.render(stats, "example.com", start, end, messages.load("en"), "Umami")[1]

    def test_report(self):
        api = self.api()
        stats, page = self.build(api)
        self.assertEqual(stats["bounce_rate"], 50)
        self.assertEqual(stats["visit_duration"], 60)
        for expected in ("300", "100", "50%", "1m 0s", "google.com", "(direct)", "▲ 25%", "▼ 25%"):
            self.assertIn(expected, page)
        self.assertEqual(query(api.requests[0]), {
            "startAt": str(int(datetime(2026, 10, 26, tzinfo=timezone.utc).timestamp() * 1000)),
            "endAt": str(int(datetime(2026, 11, 2, tzinfo=timezone.utc).timestamp() * 1000) - 1),
        })
        self.assertEqual(api.requests[0].get_header("Authorization"), "Bearer TEST_KEY")
        self.assertEqual(query(api.requests[1])["endAt"],
                         str(int(datetime(2026, 10, 26, tzinfo=timezone.utc).timestamp() * 1000) - 1))

    def test_older_umami_uses_url_for_pages(self):
        stats, _ = self.build(self.api(old_umami=True))
        self.assertEqual(stats["pages"], [("/old", 40.0)])

    def test_login_with_username_and_password(self):
        api = self.api()
        settings = Config(self.SETTINGS, UMAMI_API_KEY="", UMAMI_USERNAME="admin", UMAMI_PASSWORD="secret")
        self.build(api, settings)
        login = api.requests[0]
        self.assertEqual(login.full_url, "https://umami.example.com/api/auth/login")
        self.assertEqual(json.loads(login.data), {"username": "admin", "password": "secret"})
        self.assertEqual(api.requests[1].get_header("Authorization"), "Bearer LOGIN_TOKEN")


class ScheduledTest(unittest.TestCase):
    """The report that the service sends: once to each address, whatever happens."""

    SETTINGS = Config(PLAUSIBLE, REPORT_TO="a@example.com, b@example.com")

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path, self.told, self.telegram_works = os.path.join(tmp.name, "state.json"), [], True

    def tell(self, *what):
        if not self.telegram_works:
            raise OSError("Telegram is unreachable")
        self.told.append(what)

    def send(self, when=MONDAY, answer=None, settings=SETTINGS, name="acme"):
        """The addresses it goes to, None if it is not sent."""
        send = mock.Mock(**answer if isinstance(answer, dict) and "side_effect" in answer else
                         {"return_value": answer or {}})
        with mock.patch("urllib.request.urlopen", plausible_api()), mock.patch.object(report.mailer, "send", send):
            try:
                report.send_scheduled(settings, name, when, State(self.path), self.tell)
            finally:
                self.reference = send.call_args and send.call_args[1]["reference"]
        return send.call_args and [address.addr_spec for address in send.call_args[0][1]]

    def test_once_a_week(self):
        self.assertEqual(self.send(), ["a@example.com", "b@example.com"])
        self.assertEqual(self.reference, "report acme 2026-11-01")
        self.assertIsNone(self.send())
        self.assertIsNone(self.send(MONDAY + timedelta(hours=3)))  # A retry, or a restart: the same week.
        self.assertEqual(self.send(name="other"), ["a@example.com", "b@example.com"])
        self.assertEqual(self.send(MONDAY + timedelta(days=7)), ["a@example.com", "b@example.com"])

    def test_one_address_that_fails_is_the_only_one_tried_again(self):
        with self.assertRaises(report.ReportError) as raised:
            self.send(answer={"b@example.com": "450 Try later"})
        self.assertEqual(str(raised.exception), "sent, but not to b@example.com (450 Try later)")
        self.assertEqual(self.send(), ["b@example.com"])
        self.assertIsNone(self.send())

    def test_if_it_fails_it_is_sent_to_everybody_later(self):
        with self.assertRaises(MailError):
            self.send(answer={"side_effect": MailError("smtp.example.com:587: refused")})
        self.assertEqual(self.send(), ["a@example.com", "b@example.com"])
        self.assertEqual(self.told, [])

    def test_if_nobody_knows_whether_it_arrived_it_is_not_sent_again(self):
        with self.assertLogs("report", "WARNING"):
            self.send(answer={"side_effect": MailError("the server stopped answering", maybe=True)})
        self.assertEqual(self.told, [("a@example.com, b@example.com", "2026-11-01")])
        self.assertIsNone(self.send())
        self.assertEqual(self.send(MONDAY + timedelta(days=7)), ["a@example.com", "b@example.com"])
        self.assertEqual(len(self.told), 1)

    def test_a_doubt_is_told_as_soon_as_it_can_be(self):
        self.telegram_works = False
        lost = {"side_effect": MailError("the server stopped answering", maybe=True)}
        with self.assertRaises(OSError), self.assertLogs("report", "WARNING"):
            self.send(answer=lost)
        with self.assertRaises(OSError):
            self.assertIsNone(self.send())
        # It is still out of reach the week after, and that does not stop the report.
        with self.assertRaises(OSError), self.assertLogs("report", "WARNING"):
            self.send(MONDAY + timedelta(days=7), answer=lost)
        self.telegram_works = True
        self.assertIsNone(self.send(MONDAY + timedelta(days=7)))
        self.assertIsNone(self.send(MONDAY + timedelta(days=7)))
        self.assertEqual(self.told, [("a@example.com, b@example.com", "2026-11-01"),
                                     ("a@example.com, b@example.com", "2026-11-08")])

    def test_two_doubts_about_the_same_report(self):
        """With an address that was added while Telegram was out of reach."""
        self.telegram_works = False
        lost = {"side_effect": MailError("the server stopped answering", maybe=True)}
        more = Config(PLAUSIBLE, REPORT_TO="a@example.com, b@example.com, c@example.com")
        for settings in (self.SETTINGS, more):
            with self.assertRaises(OSError), self.assertLogs("report", "WARNING"):
                self.send(settings=settings, answer=lost)
        self.telegram_works = True
        self.assertIsNone(self.send(settings=more))
        self.assertEqual(self.told, [("a@example.com, b@example.com, c@example.com", "2026-11-01")])

    def test_a_new_address_gets_it_too(self):
        self.send()
        settings = Config(PLAUSIBLE, REPORT_TO="a@example.com, c@example.com")
        self.assertEqual(self.send(settings=settings), ["c@example.com"])

    def test_a_full_disk(self):
        state = State(self.path)
        with mock.patch("state.os.replace", side_effect=OSError("No space left")), self.assertLogs("report", "ERROR"), \
                mock.patch("urllib.request.urlopen", plausible_api()), mock.patch.object(report.mailer, "send") as send:
            send.return_value = {}
            report.send_scheduled(self.SETTINGS, "", MONDAY, state, self.tell)
            report.send_scheduled(self.SETTINGS, "", MONDAY, state, self.tell)
        self.assertEqual(send.call_count, 1)


class ClientsTest(unittest.TestCase):
    """A file for each client in the reports folder."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = tmp.name
        self.write("agency-toolkit.env", REPORT_TO="first@example.com", REPORT_SITE_NAME="First", REPORT_UPTIME="First",
                   PLAUSIBLE_SITE_ID="first.example", PLAUSIBLE_API_KEY="TEST_KEY", REPORT_DAY="friday", LANGUAGE="es")

    def write(self, name, **settings):
        with open(os.path.join(self.folder, name), "w", encoding="utf-8") as f:
            f.writelines(f"{key}={value}\n" for key, value in settings.items())

    def load(self):
        return files.load(os.path.join(self.folder, "agency-toolkit.env"))

    def test_no_folder(self):
        self.assertEqual(report.clients(self.load()), [])

    def test_its_own_settings_and_the_shared_ones(self):
        os.mkdir(os.path.join(self.folder, "reports"))
        self.write("reports/acme.env", REPORT_TO="client@acme.example", PLAUSIBLE_SITE_ID="acme.example", REPORT_DAY="monday")
        self.write("reports/beta.env.off", REPORT_TO="client@beta.example")
        ((name, settings),) = report.clients(self.load())
        self.assertEqual(name, "acme")
        self.assertEqual(settings, {"REPORT_TO": "client@acme.example", "PLAUSIBLE_SITE_ID": "acme.example",
                                    "PLAUSIBLE_API_KEY": "TEST_KEY", "REPORT_DAY": "monday", "LANGUAGE": "es"})
        self.assertEqual(settings.folder, self.folder)

    def test_what_is_of_one_client_never_reaches_another(self):
        os.mkdir(os.path.join(self.folder, "reports"))
        self.write("reports/acme.env", REPORT_SITE_NAME="Acme")
        ((_, settings),) = report.clients(self.load())
        self.assertEqual(report.missing_settings(settings), ["PLAUSIBLE_SITE_ID", "REPORT_TO"])
        self.assertEqual(settings.get_list("REPORT_UPTIME"), [])

    def test_the_command(self):
        os.mkdir(os.path.join(self.folder, "reports"))
        self.write("reports/acme.env", PLAUSIBLE_SITE_ID="acme.example", REPORT_SITE_NAME="Acme")
        out, main = io.StringIO(), os.path.join(self.folder, "agency-toolkit.env")
        with mock.patch("urllib.request.urlopen", plausible_api()), mock.patch("logging.basicConfig"), \
                contextlib.redirect_stdout(out), mock.patch.dict(os.environ, STATE_DIRECTORY=self.folder):
            self.assertEqual(report.main(["--config", main, "--client", "acme", "--dry-run"]), 0)
            self.assertIn("Informe semanal · Acme", out.getvalue())
            for args, reason in ((["--client", "beta", "--dry-run"], "There is no"), (["--client", "acme"], "REPORT_TO")):
                with self.assertLogs("report", "ERROR") as logs:
                    self.assertEqual(report.main(["--config", main, *args]), 1)
                self.assertIn(reason, logs.output[0])

    def test_the_command_for_one_from_before(self):
        self.write("agency-toolkit.env", REPORT_TO="a@example.com, b@example.com", PLAUSIBLE_SITE_ID="first.example",
                   PLAUSIBLE_API_KEY="TEST_KEY", SMTP_HOST="127.0.0.1", SMTP_FROM="me@example.com")
        main, api = os.path.join(self.folder, "agency-toolkit.env"), plausible_api()
        with mock.patch("urllib.request.urlopen", api), mock.patch("logging.basicConfig"), \
                mock.patch.object(report.mailer, "send", return_value={}) as send, \
                mock.patch.dict(os.environ, STATE_DIRECTORY=self.folder):
            self.assertEqual(report.main(["--config", main, "--until", "2026-11-01", "--to", "b@example.com"]), 0)
            with self.assertLogs("report", "ERROR") as logs:
                self.assertEqual(report.main(["--config", main, "--to", "b"]), 1)
        self.assertIn("'b' is not an email address", logs.output[0])
        self.assertEqual(report.mailer.listed(send.call_args[0][1]), "b@example.com")
        self.assertIn("Period: 2026-10-26 – 2026-11-01", send.call_args[0][3])
        self.assertEqual(query(api.requests[0])["date"], "2026-10-26,2026-11-01")


class SettingsTest(unittest.TestCase):
    def test_period_is_the_full_days_before_today(self):
        self.assertEqual(report.period(date(2026, 11, 2), 7), (date(2026, 10, 26), date(2026, 11, 1)))
        self.assertEqual(report.period(date(2026, 11, 2), 1), (date(2026, 11, 1), date(2026, 11, 1)))
        with self.assertRaises(ConfigError):
            report.period(date(2026, 11, 2), 0)

    def test_schedule(self):
        self.assertEqual(report.schedule(Config()), (0, 9, 0))
        self.assertEqual(report.schedule(Config(REPORT_DAY="Friday", REPORT_TIME="17:30")), (4, 17, 30))
        self.assertEqual(report.schedule(Config(REPORT_DAY="mon", REPORT_TIME="9:05")), (0, 9, 5))
        for bad in (Config(REPORT_DAY="someday"), Config(REPORT_TIME="25:00"), Config(REPORT_TIME="9")):
            with self.assertRaises(ConfigError):
                report.schedule(bad)

    def test_missing_settings(self):
        self.assertEqual(report.missing_settings(Config()), ["PLAUSIBLE_SITE_ID", "PLAUSIBLE_API_KEY", "REPORT_TO"])
        self.assertEqual(report.missing_settings(PLAUSIBLE), [])
        self.assertEqual(
            report.missing_settings(Config(ANALYTICS_PROVIDER="umami", REPORT_TO="client@example.com")),
            ["UMAMI_API_URL", "UMAMI_WEBSITE_ID", "UMAMI_API_KEY"],
        )
        self.assertEqual(report.missing_settings(UmamiTest.SETTINGS), [])

    def test_unknown_provider(self):
        with self.assertRaises(ConfigError):
            report.provider(Config(ANALYTICS_PROVIDER="matomo"))


if __name__ == "__main__":
    unittest.main()
