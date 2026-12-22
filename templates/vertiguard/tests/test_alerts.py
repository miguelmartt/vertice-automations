import http.server
import os
import tempfile
import threading
import unittest
from unittest import mock

import alerts as alerts_module
import messages
from alerts import Alerts
from probes import ProbeError
from snapshot import Snapshot
from telegram import TelegramError
from tests.fakes import NOW, FakeProbes, FakeTelegram, MemoryState, context, sample


def make(**outputs):
    probes = sample()
    probes.update(outputs)
    tg, state = FakeTelegram(), MemoryState()
    return Alerts(tg, 42, state, Snapshot(FakeProbes(probes)), context), tg, state


class ServicesTest(unittest.TestCase):
    def setUp(self):
        messages.set_language("en")

    def test_alerts_only_when_something_changes(self):
        checks = {"nginx": "OK", "https://example.com": "OK"}
        alerts, tg, _ = make(**{"check_services.sh": lambda: {"ts": "t", "checks": dict(checks)}})
        alerts.services()
        self.assertEqual(tg.sent, [])

        checks["nginx"] = "FAIL"
        checks["https://example.com"] = "FAIL(503)"
        alerts.services()
        alerts.services()
        self.assertEqual(len(tg.sent), 1)
        text = tg.texts[0]
        self.assertTrue(tg.sent[0]["html"])
        self.assertIn("🔴 <b>vps1: something is down</b>", text)
        self.assertIn("• <b>nginx</b> is not running", text)
        self.assertIn("• <b>example.com</b> answers 503", text)
        self.assertIn("/services for the details", text)

        checks["nginx"] = "OK"
        with mock.patch("time.time", return_value=alerts_module.time.time() + 25 * 60):
            alerts.services()
        self.assertEqual(len(tg.sent), 2)
        self.assertIn("🟢 <b>vps1: working again</b>\n• <b>nginx</b> is back after about 25 min", tg.texts[1])

    def test_containers_and_what_is_wrong_with_each_website(self):
        messages.set_language("es")
        self.addCleanup(messages.set_language, "en")
        checks = {"container:app": "FAIL(exited)", "container:db": "FAIL(unhealthy)", "container:x": "FAIL(missing)",
                  "https://a.example.com": "FAIL(dns)", "https://b.example.com": "FAIL(tls)",
                  "https://c.example.com": "FAIL(000)"}
        alerts, tg, _ = make(**{"check_services.sh": lambda: {"ts": "t", "checks": dict(checks)}})
        alerts.services()
        for line in ("El contenedor <b>app</b> no está en marcha (exited)",
                     "El contenedor <b>db</b> tiene problemas (unhealthy)", "El contenedor <b>x</b> no existe",
                     "<b>a.example.com</b> no se encuentra (DNS)",
                     "<b>b.example.com</b> tiene un problema con su certificado", "<b>c.example.com</b> no responde"):
            self.assertIn("• " + line + "\n", tg.texts[0])
        checks["container:app"] = "OK"
        alerts.services()
        self.assertIn("• <b>app</b> vuelve a funcionar tras", tg.texts[1])

    def test_what_1_0_0_had_saved_is_not_told_again(self):
        checks = {"nginx": "FAIL", "https://example.com": "OK"}
        alerts, tg, state = make(**{"check_services.sh": lambda: {"ts": "t", "checks": dict(checks)}})
        state.set("services_down", ["nginx"])
        alerts.services()
        self.assertEqual(tg.sent, [])
        checks["nginx"] = "OK"
        alerts.services()
        self.assertIn("• <b>nginx</b> is back\n", tg.texts[0])  # since when is not known

    def test_what_is_no_longer_watched_is_not_back(self):
        alerts, tg, state = make()
        state.set("services_down", {"redis": 1})
        alerts.services()
        self.assertEqual(tg.sent, [])
        self.assertEqual(state.get("services_down"), {})

    def test_a_full_disk_does_not_turn_an_alert_into_a_failed_check(self):
        class Full(MemoryState):
            def set(self, key, value):
                super().set(key, value)  # as State does: it counts until a restart
                raise OSError(28, "No space left on device")

        checks = {"nginx": "FAIL"}
        alerts, tg, _ = make(**{"check_services.sh": lambda: {"ts": "t", "checks": dict(checks)}})
        alerts.state = Full()
        with self.assertLogs("alerts", level="ERROR"):
            alerts.services()
            alerts.services()
            checks["nginx"] = "OK"
            alerts.services()
        alerts.services()
        self.assertEqual([text.split("\n")[0] for text in tg.texts],
                         ["🔴 <b>vps1: something is down</b>", "🟢 <b>vps1: working again</b>"])

    def test_a_failing_probe_raises_for_the_scheduler(self):
        alerts, _, _ = make(**{"check_services.sh": ProbeError("sudo: a password is required")})
        with self.assertRaises(ProbeError):
            alerts.services()


class ResourcesAndSslTest(unittest.TestCase):
    def tearDown(self):
        messages.set_language("en")

    def test_disk_over_the_limit(self):
        messages.set_language("es")
        system = dict(sample()["system.sh"], disks=[{"mount": "/", "size": 1, "used": 1, "pct": 91}])
        alerts, tg, state = make(**{"system.sh": system})
        alerts.resources()
        self.assertIn("🟠 <b>vps1: recursos altos</b>", tg.texts[0])
        self.assertIn("• Disco /: 91 % (umbral 80 %)", tg.texts[0])
        self.assertEqual(list(state.get("resources_high")), ["disk:/"])

    def test_going_up_and_down_around_the_limit_is_one_alert(self):
        messages.set_language("en")
        disk = {"mount": "/", "size": 1, "used": 1, "pct": 79, "inodes_pct": 81}
        alerts, tg, _ = make(**{"system.sh": lambda: dict(sample()["system.sh"], disks=[dict(disk)])})
        for pct in (79, 80, 79, 81, 78, 77):
            disk["pct"] = pct
            alerts.resources()
        self.assertEqual(len(tg.sent), 2)
        self.assertIn("• Inodes /: 81% (limit 80%)", tg.texts[0])
        self.assertNotIn("• Disk", tg.texts[0])
        self.assertIn("• Disk /: 80% (limit 80%)", tg.texts[1])
        disk["pct"] = 76
        alerts.resources()
        self.assertIn("🟢 <b>vps1: resources back to normal</b>\n• Disk /: 76%", tg.texts[2])

    def test_a_disk_that_is_only_mounted_at_times(self):
        messages.set_language("en")
        root = {"mount": "/", "size": 1, "used": 1, "pct": 5}
        disks = [root, {"mount": "/mnt/backup", "size": 1, "used": 1, "pct": 91}]
        alerts, tg, _ = make(**{"system.sh": lambda: dict(sample()["system.sh"], disks=list(disks))})
        for _ in range(3):  # every night it is mounted for a while, just as full
            alerts.resources()
            backup = disks.pop()
            alerts.resources()
            disks.append(backup)
        self.assertEqual(len(tg.sent), 1)
        disks[1] = dict(disks[1], pct=40)
        alerts.resources()
        self.assertIn("🟢 <b>vps1: resources back to normal</b>\n• Disk /mnt/backup: 40%", tg.texts[1])

    def test_a_website_that_does_not_answer_still_has_its_certificate(self):
        # Two certificates of a website: one that only the website serves, and one that is not the one on the disk.
        only = {"name": "a.example.com", "days": 9}
        served = {"name": "b.example.com", "days": 12, "not_reloaded": True}
        found = {"certs": [only, served]}
        alerts, tg, state = make(**{"ssl_check.sh": lambda: {"ts": "t", **found}})
        alerts.ssl()
        self.assertEqual(len(tg.sent), 1)
        seen = dict(found)
        found.update(certs=[{"name": "b.example.com", "days": 89}], unanswered=["a.example.com", "b.example.com"])
        alerts.ssl()  # nobody has renewed the first, and the second is not in use
        self.assertEqual(set(state.get("ssl_expiring")), {"a.example.com", "b.example.com"})
        found.update(seen, unanswered=[])
        alerts.ssl()
        self.assertEqual(len(tg.sent), 1)
        found.update(certs=[dict(only, days=89), {"name": "b.example.com", "days": 89}])
        alerts.ssl()
        self.assertIn("🟢 <b>vps1: certificate renewed</b>", tg.texts[1])
        self.assertEqual(state.get("ssl_expiring"), {})

    def test_certificate_about_to_expire(self):
        alerts, tg, _ = make(**{"ssl_check.sh": {"ts": "t", "certs": [{"name": "example.com", "days": 10}]}})
        alerts.ssl()
        self.assertIn("🔶 <b>vps1: certificate about to expire</b>\n• <b>example.com</b>: 10 days left", tg.texts[0])

    def test_certificate_problems(self):
        certs = [{"name": "old.example.com", "days": -3}, {"name": "broken", "days": -1, "unreadable": True},
                 {"name": "www.example.com", "days": 12, "not_reloaded": True}, {"name": "fine", "days": 20}]
        alerts, tg, _ = make(**{"ssl_check.sh": lambda: {"ts": "t", "certs": list(certs)}})
        alerts.ssl()
        self.assertIn("🔴 <b>vps1: certificate problem</b>", tg.texts[0])
        self.assertIn("The <b>old.example.com</b> certificate has expired", tg.texts[0])
        self.assertIn("The <b>broken</b> certificate can't be read", tg.texts[0])
        self.assertIn("<b>www.example.com</b> still serves its old certificate (12 days left)", tg.texts[0])
        self.assertNotIn("fine", tg.texts[0])
        certs[2] = {"name": "www.example.com", "days": 89}
        alerts.ssl()
        self.assertIn("🟢 <b>vps1: certificate renewed</b>\n• <b>www.example.com</b>: 89 days left", tg.texts[1])


class BackupsTest(unittest.TestCase):
    def setUp(self):
        messages.set_language("en")

    def test_not_configured_is_silent(self):
        alerts, tg, _ = make(**{"backup_watchdog.sh": {"ts": "t", "configured": False}})
        alerts.backups()
        self.assertEqual(tg.sent, [])

    def test_missing_then_back(self):
        backups = dict(sample()["backup_watchdog.sh"])
        today = backups["files"]
        backups["files"] = today[:1]
        alerts, tg, _ = make(**{"backup_watchdog.sh": lambda: dict(backups)})
        alerts.backups()
        alerts.backups()
        self.assertEqual(len(tg.sent), 1)
        self.assertIn("no backup from today", tg.texts[0])
        self.assertIn("The last one is from yesterday at 04:30.", tg.texts[0])
        backups["files"] = today
        alerts.backups()
        self.assertIn("today's backup is there", tg.texts[1])
        self.assertIn("04:30 · 17 KB", tg.texts[1])

    def backups(self, *sizes):
        """One file a day, the last one from today."""
        files = [{"Name": f"backup-2026-10-{31 - len(sizes) + i:02d}_0430.tar.gz", "Size": size,
                  "ModTime": f"2026-10-{31 - len(sizes) + i:02d}T03:30:01Z"} for i, size in enumerate(sizes)]
        return {"backup_watchdog.sh": dict(sample()["backup_watchdog.sh"], files=files)}

    def test_a_backup_that_is_empty_or_far_too_small(self):
        alerts, tg, _ = make(**self.backups(16000, 17000, 18000, 0))
        alerts.backups()
        self.assertIn("🔴 <b>vps1: today's backup is empty</b>", tg.texts[0])
        alerts, tg, _ = make(**self.backups(16000, 17000, 18000, 900))
        alerts.backups()
        alerts.backups()
        self.assertEqual(len(tg.sent), 1)
        self.assertIn("🟠 <b>vps1: today's backup is much smaller than usual</b>\n900 B, usually 17 KB.", tg.texts[0])
        for sizes in ((16000, 17000, 18000, 9000), (16000, 17000, 900), (900,)):
            alerts, tg, _ = make(**self.backups(*sizes))
            alerts.backups()
            self.assertEqual(tg.sent, [], sizes)

    def test_a_late_try_after_midnight_says_nothing_about_the_new_day(self):
        alerts, tg, state = make(**self.backups(16000, 17000, 0))
        alerts.backups()
        self.assertEqual(len(tg.sent), 1)
        listing = dict(sample()["backup_watchdog.sh"], today="2026-10-31")
        alerts.snapshot = Snapshot(FakeProbes({"backup_watchdog.sh": listing}))
        alerts.context = lambda: context(NOW.replace(day=31, hour=0, minute=20), backup_hour=22)
        alerts.backups()
        self.assertEqual((len(tg.sent), state.get("backup_trouble")), (1, "empty"))
        alerts.context = lambda: context(NOW.replace(day=31, hour=22), backup_hour=22)
        alerts.backups()
        self.assertIn("no backup from today", tg.texts[1])

    def test_what_1_0_0_had_saved(self):
        alerts, tg, state = make(**self.backups(16000))
        state.set("backup_missing", True)
        alerts.backups()
        self.assertIn("today's backup is there", tg.texts[0])
        alerts.backups()
        self.assertEqual(len(tg.sent), 1)


class BootTest(unittest.TestCase):
    def setUp(self):
        messages.set_language("en")
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        for name, content in (("BOOT_ID", "one\n"), ("UPTIME", "3600.52 7000.10\n")):
            path = self.write(name, content)
            patch = mock.patch.object(alerts_module, name, path)
            patch.start()
            self.addCleanup(patch.stop)
        self.alerts, self.tg, self.state = make()
        self.alerts.alive = os.path.join(self.dir.name, "alive")

    def write(self, name, content):
        path = os.path.join(self.dir.name, name)
        with open(path, "w", encoding="ascii") as f:
            f.write(content)
        return path

    def test_tells_that_the_server_restarted_and_how_long_it_was_off(self):
        self.alerts.boot()
        self.alerts.boot()
        self.assertEqual(self.tg.sent, [])  # the first time, and while it is the same boot
        self.write("BOOT_ID", "two\n")
        last = NOW.timestamp() - 3600 - 7 * 60
        os.utime(self.alerts.alive, (last, last))
        self.tg.fails["sendMessage"] = TelegramError("sendMessage: Temporary failure in name resolution")
        with self.assertRaises(TelegramError):
            self.alerts.boot()  # the network is not there yet: nothing is lost
        self.tg.fails.clear()
        self.alerts.boot()
        self.alerts.boot()
        self.assertEqual(len(self.tg.sent), 1)
        self.assertIn("🔁 <b>vps1 has restarted</b>\nRunning again since today at 07:59.\nIt was off for 6 min at most.",
                      self.tg.texts[0])
        self.assertGreater(os.stat(self.alerts.alive).st_mtime, last)

    def test_without_knowing_since_when_it_was_off(self):
        self.state.set("boot_id", "zero")
        self.alerts.alive = None
        self.alerts.boot()
        self.assertIn("Running again since", self.tg.texts[0])
        self.assertNotIn("It was off", self.tg.texts[0])

    def test_not_on_linux(self):
        os.remove(os.path.join(self.dir.name, "BOOT_ID"))
        self.alerts.boot()
        self.assertEqual((self.tg.sent, self.state.data), ([], {}))


class HeartbeatTest(unittest.TestCase):
    def test_only_when_it_is_set(self):
        alerts, _, _ = make()
        self.assertNotIn("heartbeat", [name for name, _, _ in alerts.jobs()])
        alerts.heartbeat = "https://example.com/ping/SECRET"
        self.assertIn("heartbeat", [name for name, _, _ in alerts.jobs()])

    def test_requests_the_address_and_only_logs_a_problem(self):
        seen = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append(self.path)
                self.send_response(200 if self.path == "/ping/SECRET" else 500)
                self.end_headers()

            def log_message(self, *args):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        alerts, tg, _ = make()
        alerts.heartbeat = f"http://127.0.0.1:{server.server_address[1]}/ping/SECRET"
        alerts.beat()
        self.assertEqual(seen, ["/ping/SECRET"])
        with self.assertLogs("alerts", level="WARNING") as logs:
            alerts.heartbeat += "x"
            alerts.beat()
            server.shutdown()
            server.server_close()
            alerts.beat()
            for address in ("http://127.0.0.1/ SECRET\n", "http://127.0.0.1:1/SECRETñ", "http://a..example/SECRET"):
                alerts.heartbeat = address
                alerts.beat()
        self.assertEqual(len(logs.output), 5)
        self.assertIn("HTTP 500", logs.output[0])
        self.assertNotIn("SECRET", "".join(logs.output))
        self.assertEqual(tg.sent, [])


class ReportTest(unittest.TestCase):
    def setUp(self):
        messages.set_language("en")

    def test_daily_report_with_buttons(self):
        alerts, tg, _ = make()
        alerts.report()
        self.assertIn("🟢 <b>All good</b>", tg.texts[0])
        buttons = [b["callback_data"] for row in tg.sent[0]["reply_markup"]["inline_keyboard"] for b in row]
        self.assertEqual(buttons, ["r:report", "m"])

    def test_report_without_buttons_when_commands_are_off(self):
        alerts, tg, _ = make()
        alerts.buttons = False
        alerts.report()
        self.assertNotIn("reply_markup", tg.sent[0])

    def test_jobs_have_message_names(self):
        alerts, _, _ = make()
        alerts.heartbeat = "https://example.com/ping"
        names = [name for name, _, _ in alerts.jobs(report_hour=9)]
        self.assertEqual(names, ["boot", "services", "resources", "backups", "ssl", "report", "heartbeat"])
        self.assertNotIn("report", [name for name, _, _ in alerts.jobs(report_hour=None)])
        for language in messages.TEXTS:
            for name in names:
                self.assertIn("job_" + name, messages.TEXTS[language])


if __name__ == "__main__":
    unittest.main()
