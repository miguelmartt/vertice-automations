import contextlib
import gzip
import http.server
import io
import os
import socket
import sys
import tempfile
import threading
import time
import unittest
from datetime import date, datetime
from unittest import mock
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

import messages  # noqa: E402
import uptime  # noqa: E402
from config import Config, ConfigError  # noqa: E402
from state import State  # noqa: E402
from uptime import DAY, DOWN, UP, WARNING, Result, Site  # noqa: E402

MADRID = ZoneInfo("Europe/Madrid")
A, B = Site("Client A", "https://example.com", ""), Site("Client B", "https://shop.example.org", "")


class ClassifyTest(unittest.TestCase):
    def test_no_response_or_5xx_is_down(self):
        for status in (None, 500, 502, 503):
            self.assertEqual(uptime.classify(status), DOWN, status)

    def test_4xx_is_a_warning(self):
        for status in (400, 403, 404, 429):
            self.assertEqual(uptime.classify(status), WARNING, status)

    def test_anything_else_is_up(self):
        for status in (200, 204, 301, 399):
            self.assertEqual(uptime.classify(status), UP, status)


class SitesTest(unittest.TestCase):
    def test_labels_bare_urls_and_texts(self):
        settings = Config(UPTIME_SITES="Client A|https://example.com, https://example.net/health ,"
                                       "Client B | https://shop.example.org | Opening hours")
        self.assertEqual(uptime.parse_sites(settings), [
            A, Site("https://example.net/health", "https://example.net/health", ""),
            Site("Client B", "https://shop.example.org", "Opening hours"),
        ])

    def test_a_site_that_is_there_twice_is_watched_once(self):
        settings = Config(UPTIME_SITES="Client A|https://example.com, https://example.com")
        self.assertEqual(uptime.parse_sites(settings), [A])

    def test_rejects_something_that_is_not_a_url(self):
        for value in ("Client A|example.com", "Client A", "https://example.com/a b"):
            with self.assertRaises(ConfigError, msg=value):
                uptime.parse_sites(Config(UPTIME_SITES=value))


class Pages(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        path = self.path.strip("/")
        if path == "hang-up":
            return
        if path == "cookie" and "seen=yes" not in self.headers.get("Cookie", ""):
            self.send_response(302)
            self.send_header("Set-Cookie", "seen=yes; Path=/")
            self.send_header("Location", "/cookie")
            self.end_headers()
            return
        self.send_response(int(path) if path.isdigit() else 200)
        if path in ("302", "308"):
            self.send_header("Location", "/302" if path == "302" else "/hours")
        charset = "" if path.startswith("meta") else "; charset=" + ("no-such" if path == "charset" else "iso-8859-1")
        self.send_header("Content-Type", "text/html" + charset)
        self.end_headers()
        page = "<p>Horario\n de apertura &amp; caf\xe9</p>".encode("latin-1")
        if path in ("hours", "charset", "a%C3%B1o"):
            self.wfile.write(page)
        elif path == "meta":
            self.wfile.write(b'<meta http-equiv="Content-Type" content="text/html; charset=ISO-8859-1">' + page)
        elif path == "meta-utf-16":
            self.wfile.write(b'<META charset="UTF-16">' + page.decode("latin-1").encode())
        elif path == "gzip":
            self.wfile.write(gzip.compress(page))
        elif path == "drops":
            with contextlib.suppress(OSError):
                for _ in range(50):
                    self.wfile.write(b"<br>")
                    time.sleep(0.1)

    def log_message(self, *args):
        pass


class CheckTest(unittest.TestCase):
    """Against a real web server, on this machine."""

    @classmethod
    def setUpClass(cls):
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Pages)
        cls.url = f"http://127.0.0.1:{cls.server.server_port}/"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def check(self, path, text=""):
        return uptime.check(Site("Client A", self.url + path, text), 5)

    def test_answers(self):
        self.assertEqual(self.check("200"), Result(UP, 200, None))
        self.assertEqual(self.check("404"), Result(WARNING, 404, "HTTP 404"))
        self.assertEqual(self.check("503"), Result(DOWN, 503, "HTTP 503"))

    def test_the_text_that_the_page_must_have(self):
        self.assertEqual(self.check("hours", "horario de apertura & CAFÉ"), Result(UP, 200, None))
        self.assertEqual(self.check("hours", "Contacto"), Result(DOWN, 200, "text missing"))
        self.assertEqual(self.check("200", "Horario"), Result(DOWN, 200, "text missing"))
        for path in ("gzip", "charset", "año"):  # compressed without asking, a charset that does not exist, and accents
            self.assertEqual(self.check(path, "Horario de apertura"), Result(UP, 200, None), path)
        for path in ("meta", "meta-utf-16"):  # it says its charset in the page itself, and the second one is wrong
            self.assertEqual(self.check(path, "café"), Result(UP, 200, None), path)

    def test_a_page_that_wants_cookies(self):
        self.assertEqual([self.check("cookie") for _ in range(2)], [Result(UP, 200, None)] * 2)

    def test_redirects(self):
        self.assertEqual(self.check("308", "Horario"), Result(UP, 200, None))
        # A site that redirects to itself for ever is as good as down. 1.0.0 took it for a good one.
        self.assertEqual(self.check("302"), Result(DOWN, None, "redirects that lead nowhere"))

    def test_no_answer(self):
        result = self.check("hang-up")
        self.assertEqual((result.state, result.status), (DOWN, None))
        self.assertIn("closed connection without response", result.reason)
        with socket.create_server(("127.0.0.1", 0)) as nobody:
            port = nobody.getsockname()[1]
        result = uptime.check(Site("Client A", f"http://127.0.0.1:{port}/", ""), 5)
        self.assertEqual((result.state, result.status), (DOWN, None))
        self.assertTrue(result.reason)

    def test_too_slow(self):
        with socket.create_server(("127.0.0.1", 0)) as silent:
            result = uptime.check(Site("Client A", f"http://127.0.0.1:{silent.getsockname()[1]}/", ""), 0.2)
        self.assertEqual(result, Result(DOWN, None, "timed out"))
        started = time.monotonic()  # drop by drop, always in time for the next one
        result = uptime.check(Site("Client A", self.url + "drops", "Horario"), 0.5)
        self.assertEqual(result, Result(DOWN, None, "timed out"))
        self.assertLess(time.monotonic() - started, 3)

    def test_a_domain_with_accents(self):
        self.assertEqual(uptime.ascii_url("https://peluquería.example/año?q=1"),
                         "https://xn--peluquera-n5a.example/a%C3%B1o?q=1")


class World(unittest.TestCase):
    """Two sites whose status each test decides, a clock that it moves, and what gets to Telegram."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = os.path.join(tmp.name, "state.json")
        self.now = datetime(2027, 1, 11, 12, 0, tzinfo=MADRID).timestamp()  # a Monday
        self.status = {"Client A": 200, "Client B": 200}  # one, or a list of them, one for each check
        self.expires = {A.url: self.now + 500 * DAY, B.url: self.now + 500 * DAY}
        self.sent, self.checked, self.waits, self.certificates = [], [], [], []
        self.telegram_works = self.online = True
        self.stopping = False

    def check(self, site, timeout):
        self.checked.append(site.label)
        status = self.status[site.label]
        if isinstance(status, list):
            status = status.pop(0) if len(status) > 1 else status[0]
        return Result(uptime.classify(status), status,
                      "timed out" if status is None else f"HTTP {status}" if status >= 400 else None)

    def certificate(self, url, timeout):
        self.certificates.append(url)
        if self.expires[url] is None:
            raise OSError("connection reset")
        return self.expires[url] - 90 * DAY, self.expires[url]

    def alert(self, text):
        if not self.telegram_works:
            raise OSError("Telegram is unreachable")
        self.sent.append(text)

    def wait(self, seconds):
        self.waits.append(seconds)
        return self.stopping

    def monitor(self, sites=(A, B), language="en", **options):
        """A new one every time, as after a restart."""
        return uptime.Monitor(
            list(sites), self.alert, State(self.path), messages.load(language), tz=MADRID, wait=self.wait,
            online=lambda: self.online, check=self.check, certificate=self.certificate, clock=lambda: self.now, **options)

    def run_for(self, minutes, **options):
        """The checks of that long, every 5 minutes."""
        for _ in range(minutes // 5):
            self.monitor(**options).run()
            self.now += 300

    def saved(self, site=A):
        return State(self.path).get("uptime")[site.url]


class MonitorTest(World):
    def test_healthy_sites_are_silent(self):
        self.run_for(30)
        self.assertEqual((self.sent, self.waits), ([], []))

    def test_alerts_only_when_the_status_changes(self):
        self.status["Client A"] = 503
        self.run_for(10)
        self.status["Client A"] = 502  # Still down: no new alert.
        self.run_for(80)
        self.assertEqual(self.sent, ["⛔ Client A is down: HTTP 503\nhttps://example.com"])
        self.status["Client A"] = 200
        self.run_for(10)
        self.assertEqual(self.sent[1:], ["✅ Client A is back up (HTTP 200) after 1 h 30 min\nhttps://example.com"])

    def test_a_failure_that_lasts_a_moment_is_not_told(self):
        self.status["Client A"] = [503, 200]
        self.run_for(5)
        self.assertEqual((self.sent, self.waits), ([], [10]))
        self.assertEqual(self.saved()["days"], {"2027-01-11": [1, 0]})

    def test_it_is_checked_twice_more_before_saying_so(self):
        self.status["Client A"] = [503, None, 502]
        self.run_for(5)
        self.assertEqual(self.waits, [10, 30])
        self.assertEqual(self.checked, ["Client A", "Client B", "Client A", "Client A"])
        self.assertEqual(self.sent, ["⛔ Client A is down: HTTP 502\nhttps://example.com"])
        self.run_for(5)
        self.assertEqual(self.waits, [10, 30])  # It is known already: nothing to confirm.

    def test_warning_then_down_then_warning(self):
        for status in (404, 404, 500, 403):
            self.status["Client B"] = status
            self.run_for(5)
        self.assertEqual(self.sent, [
            "⚠️ Client B responds with HTTP 404\nhttps://shop.example.org",
            "⛔ Client B is down: HTTP 500\nhttps://shop.example.org",
            "⚠️ Client B responds with HTTP 403\nhttps://shop.example.org",
        ])

    def test_no_response(self):
        self.status["Client A"] = None
        self.run_for(5)
        self.assertEqual(self.sent, ["⛔ Client A is not responding (timed out)\nhttps://example.com"])

    def test_a_page_without_its_text(self):
        site = Site("Client A", A.url, "Opening hours")
        with mock.patch.object(self, "check", lambda site, timeout: Result(DOWN, 200, "text missing")):
            self.monitor([site]).run()
        self.assertEqual(self.sent, [
            "⛔ Client A answers, but its page does not say «Opening hours»\nhttps://example.com"])

    def test_an_alert_that_could_not_be_sent_is_tried_again(self):
        self.status["Client A"], self.telegram_works = 503, False
        with self.assertRaises(OSError):
            self.monitor().run()
        self.telegram_works = True
        self.run_for(10)
        self.assertEqual(self.sent, ["⛔ Client A is down: HTTP 503\nhttps://example.com"])

    def test_without_a_connection_nothing_is_down(self):
        self.status = {"Client A": None, "Client B": None}
        self.online = False
        with self.assertLogs("uptime", "WARNING"):
            self.monitor().run()
        self.assertIsNone(State(self.path).get("uptime"))
        self.online = True
        self.run_for(5)
        self.assertEqual(len(self.sent), 2)

    def test_without_a_connection_the_ones_on_this_server_still_answer(self):
        self.status["Client B"], self.online = None, False
        with self.assertLogs("uptime", "WARNING") as logs:
            self.run_for(10)
        self.assertIn("Client B: no answer", logs.output[0])
        self.assertEqual((self.sent, self.saved()["days"]), ([], {"2027-01-11": [2, 0]}))
        self.assertNotIn(B.url, State(self.path).get("uptime"))
        self.online = True
        self.run_for(5)
        self.assertEqual(self.sent, ["⛔ Client B is not responding (timed out)\nhttps://shop.example.org"])
        self.assertEqual(self.saved(B)["days"], {"2027-01-11": [1, 1]})

    def test_stopping_does_not_wait(self):
        self.status["Client A"], self.stopping = 503, True
        self.monitor().run()
        self.assertEqual((self.sent, self.waits), ([], [10]))
        self.assertIsNone(State(self.path).get("uptime"))

    def test_the_state_of_1_0_0(self):
        State(self.path).set("uptime", {A.url: "down", B.url: "up"})
        self.run_for(5)
        self.assertEqual(self.sent, ["✅ Client A is back up (HTTP 200)\nhttps://example.com"])  # Since when, who knows.
        self.assertEqual(self.saved()["outages"], [])

    def test_a_full_disk_does_not_stop_the_alerts(self):
        self.status["Client A"] = 503
        monitor = self.monitor()
        with mock.patch("state.os.replace", side_effect=OSError("No space left")), self.assertLogs("uptime", "ERROR"):
            monitor.run()
            monitor.run()
        self.assertEqual(len(self.sent), 1)

    def test_spanish(self):
        self.status["Client A"] = 502
        self.run_for(5, language="es")
        self.status["Client A"] = 200
        self.run_for(5, language="es")
        self.assertEqual(self.sent, [
            "⛔ Client A caído: HTTP 502\nhttps://example.com",
            "✅ Client A vuelve a funcionar (HTTP 200) después de 5 min\nhttps://example.com",
        ])


class CertificateTest(World):
    def test_one_that_is_not_being_renewed(self):
        self.expires[A.url] = self.now + 14 * DAY + 600
        self.run_for(30)
        self.assertEqual(self.sent, [])
        self.now += 11.5 * 3600  # They are looked at twice a day.
        self.run_for(60)
        self.assertEqual(self.sent, ["🔒 The certificate of Client A expires in 13 d 12 h, on 2027-01-25, and it has "
                                     "not been renewed.\nhttps://example.com"])
        self.assertEqual(self.certificates.count(A.url), 2)

        for _ in range(26):  # Once with 14 days left and again with three and a half, not every day.
            self.now += DAY / 2
            self.monitor().run()
        self.assertEqual(len(self.sent), 2)
        self.assertIn("expires in 3 d", self.sent[1])

    def test_once_it_is_renewed_it_starts_again(self):
        self.expires[A.url] = self.now + 5 * DAY
        self.run_for(5)
        self.expires[A.url] += 90 * DAY
        self.now += DAY
        self.run_for(5)
        self.assertEqual(len(self.sent), 1)
        self.now += 85 * DAY
        self.run_for(5)
        self.assertEqual(len(self.sent), 2)

    def test_a_short_one(self):
        """Those of 6 days are renewed every couple of days: 14 days left would always be too few."""
        with mock.patch.object(self, "certificate", lambda url, timeout: (self.now - 3 * DAY, self.now + 3 * DAY)):
            self.monitor([A]).run()
            self.assertEqual(self.sent, [])
        self.now += DAY
        with mock.patch.object(self, "certificate", lambda url, timeout: (self.now - 4.5 * DAY, self.now + 1.5 * DAY)):
            self.monitor([A]).run()
        self.assertEqual(len(self.sent), 1)

    def test_not_looked_at(self):
        self.expires[A.url] = self.now + DAY
        self.monitor(certificate_days=0).run()
        self.monitor([Site("Client A", "http://example.com", "")]).run()
        self.status = {"Client A": 503, "Client B": 503}
        self.monitor().run()
        self.assertEqual(self.certificates, [])

    def test_one_that_can_not_be_read(self):
        self.expires[A.url] = None
        with self.assertLogs("uptime", "INFO"):
            self.monitor().run()
        self.assertEqual(self.sent, [])


class HistoryTest(World):
    def history(self, language="en"):
        return uptime.History(State(self.path), messages.load(language), MADRID, clock=lambda: self.now)

    def describe(self, first, last):
        (entry, *_) = self.history().sites()
        return self.history().describe(entry, first, last, "quiet")

    def test_checks_and_outages(self):
        self.run_for(50)
        self.status["Client A"] = None
        self.run_for(20)
        self.status["Client A"] = 404  # It answers: for a percentage of availability it is there.
        self.run_for(30)
        today = date(2027, 1, 11)
        self.assertEqual(self.saved()["days"], {"2027-01-11": [20, 4]})
        self.assertEqual(self.saved(B)["days"], {"2027-01-11": [20, 0]})
        self.assertEqual(self.describe(today, today), ("80%", "1 outage, 20 min"))
        self.assertEqual(self.describe(date(2027, 1, 4), date(2027, 1, 10)), ("no checks", ""))

    def test_an_outage_that_goes_on_for_days(self):
        self.status["Client A"] = 503
        self.monitor().run()
        self.now += 2 * DAY
        self.assertEqual(self.describe(date(2027, 1, 11), date(2027, 1, 13)), ("0%", "1 outage, 2 d 0 h"))
        self.assertEqual(self.describe(date(2027, 1, 11), date(2027, 1, 11))[1], "1 outage, 12 h 0 min")
        (entry, _) = self.history().sites()
        second = date(2027, 1, 12)  # with this server off that day: no checks, but the site was already down
        self.assertEqual(self.describe(second, second), ("no checks", ""))
        ((start, end, reason),) = self.history().availability(entry, second, second)[1]
        self.assertEqual((end - start, reason), (DAY, "HTTP 503"))

    def test_a_single_failure_is_never_100(self):
        self.status["Client A"] = 503
        self.run_for(5)
        self.status["Client A"] = 200
        self.run_for(5)
        entries = State(self.path).get("uptime")
        entries[A.url]["days"]["2027-01-11"] = [100_000, 1]
        State(self.path).set("uptime", entries)
        self.assertEqual(self.describe(date(2027, 1, 11), date(2027, 1, 11))[0], "99.99%")

    def test_old_days_are_forgotten(self):
        self.status["Client A"] = 503
        self.run_for(5)
        self.status["Client A"] = 200
        self.run_for(5)
        self.now += uptime.KEEP_DAYS * DAY
        self.run_for(5)
        self.assertEqual(list(self.saved()["days"]), ["2027-01-11", "2027-04-13"])
        self.now += DAY
        self.run_for(5)
        self.assertEqual(list(self.saved()["days"]), ["2027-04-13", "2027-04-14"])
        self.assertEqual(self.saved()["outages"], [])

    def test_its_history_goes_on_with_a_text_added_later(self):
        self.run_for(10)
        self.run_for(5, sites=[A._replace(text="Opening hours"), B])
        self.assertEqual([sum(done for done, _ in entry["days"].values()) for entry in self.history().sites()], [3, 3])
        self.status["A, contact"] = 200
        self.run_for(5, sites=[A._replace(text="Opening hours"), A._replace(label="A, contact", text="Phone")])
        self.assertEqual([entry["label"] for entry in self.history().sites() if entry["watched"]],
                         ["Client A", "A, contact"])

    def test_a_site_that_is_no_longer_watched(self):
        self.status["Client B"] = 503
        self.run_for(5)
        self.run_for(5, sites=[A])
        self.assertEqual([entry["label"] for entry in self.history().sites()], ["Client A", "Client B"])
        self.assertNotIn("Client B", self.history().summary(date(2027, 1, 12)))
        self.now += (uptime.KEEP_DAYS + 1) * DAY
        self.run_for(5, sites=[A])
        self.assertEqual([entry["label"] for entry in self.history().sites()], ["Client A"])
        self.assertEqual(len(self.sent), 1)

    def test_summary(self):
        self.run_for(50)
        self.status["Client A"] = 503
        self.run_for(10)
        self.status["Client A"] = 200
        self.run_for(40)
        self.now += 6 * DAY
        self.status["Client B"] = 503
        self.run_for(5)
        self.now = datetime(2027, 1, 18, 9, 0, tzinfo=MADRID).timestamp()
        self.assertEqual(self.history().summary(date(2027, 1, 18)), "\n".join([
            "📈 Availability of the sites, 2027-01-11 – 2027-01-17",
            "",
            "⚠️ Client A: 90.47% · 1 outage, 10 min · 30 days: 90.47%",
            "⛔ Client B: 95.23% · 1 outage, 10 h 20 min · 30 days: 95.23%",
        ]))
        self.assertIn("⚠️ Client A: 90,47% · 1 caída, 10 min · 30 días: 90,47%",
                      self.history("es").summary(date(2027, 1, 18)))


class CommandTest(World):
    def run_command(self, *args):
        config = os.path.join(os.path.dirname(self.path), "settings.env")
        with open(config, "w", encoding="utf-8") as f:
            f.write("TIMEZONE=Europe/Madrid\n")
        out, clock = io.StringIO(), datetime.fromtimestamp(self.now, MADRID)
        with mock.patch.dict(os.environ, STATE_DIRECTORY=os.path.dirname(self.path)), mock.patch("logging.basicConfig"), \
                mock.patch.object(uptime, "datetime", mock.Mock(wraps=datetime, now=lambda tz: clock)), \
                contextlib.redirect_stdout(out):
            code = uptime.main(["--config", config, *args])
        return code, out.getvalue()

    def test_the_history_on_screen(self):
        self.run_for(50)
        self.status["Client A"] = 503
        self.run_for(10)
        self.status["Client A"] = 200
        self.run_for(40)
        code, out = self.run_command("--days", "7")
        self.assertEqual(code, 0)
        self.assertEqual(out.splitlines(), [
            "Availability: 2027-01-05 – 2027-01-11",
            "",
            "       90%  Client A (1 outage, 10 min)",
            "      100%  Client B (no outages)",
            "",
            "  2027-01-11 12:50  Client A: 10 min (HTTP 503)",
        ])

    def test_nothing_to_show_yet(self):
        with self.assertLogs("uptime", "ERROR") as logs:
            self.assertEqual(self.run_command()[0], 1)
        self.assertIn("run this with sudo", logs.output[0])


if __name__ == "__main__":
    unittest.main()
