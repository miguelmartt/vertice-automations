import contextlib
import io
import os
import re
import socket
import tempfile
import threading
import unittest
from unittest import mock

import check
import config
import messages
import telegram
import vertiguard
from tests.fakes import FakeProbes, sample

TOKEN = "a" * 32


class Case(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.addCleanup(messages.set_language, "en")
        self.folder = folder.name

    def cfg(self, **values):
        c = config.Config({"TELEGRAM_CHAT_ID": "42", "BOT_TOKEN": "123:TEST", "STATE_DIR": self.folder})
        c.update(values)
        return c

    def file(self, **values):
        path = os.path.join(self.folder, "vertiguard.env")
        with open(path, "w", encoding="utf-8") as f:
            f.writelines(f"{key}={value}\n" for key, value in self.cfg(**values).items())
        return path


class BuildTest(Case):

    def test_alerts_and_commands_by_default(self):
        parts, webhook = vertiguard.build(self.cfg())
        self.assertEqual(list(parts), ["alerts", "bot"])
        self.assertIsNone(webhook)

    def test_commands_off(self):
        parts, _ = vertiguard.build(self.cfg(COMMANDS="off", REPORT_HOUR="off"))
        self.assertEqual(list(parts), ["alerts"])

    def test_first_release_token_name_still_works(self):
        c = self.cfg()
        c["ALERTS_BOT_TOKEN"] = c.pop("BOT_TOKEN")
        self.assertIn("alerts", vertiguard.build(c)[0])

    def test_bot_and_webhook_when_configured(self):
        parts, webhook = vertiguard.build(self.cfg(WEBHOOK_PORT="0", WEBHOOK_TOKEN=TOKEN, LANGUAGE="es"))
        try:
            self.assertEqual(list(parts), ["alerts", "bot", "uptimerobot"])
            self.assertEqual(messages.t("btn_cancel"), "✖️ Cancelar")
        finally:
            webhook.server_close()

    def test_webhook_stays_off_without_a_token(self):
        for token in ("", "too-short"):
            with self.assertLogs("vertiguard", level="ERROR") as logs:
                parts, webhook = vertiguard.build(self.cfg(WEBHOOK_PORT="0", WEBHOOK_TOKEN=token))
            self.assertIsNone(webhook)
            self.assertNotIn("uptimerobot", parts)
            self.assertIn("WEBHOOK_TOKEN", logs.output[0])

    def test_malformed_bot_token(self):
        with self.assertRaises(telegram.TelegramError) as ctx:
            vertiguard.build(self.cfg(BOT_TOKEN="123:abc def"))
        self.assertNotIn("abc", str(ctx.exception))

    def test_missing_chat_id_or_token(self):
        for key in ("TELEGRAM_CHAT_ID", "BOT_TOKEN"):
            c = self.cfg()
            del c[key]
            with self.assertRaises(config.ConfigError):
                vertiguard.build(c)

    def test_settings_that_make_no_sense(self):
        for key, value in (("REPORT_HOUR", "24"), ("REPORT_HOUR", "nine"), ("BACKUP_CHECK_HOUR", "-1"),
                           ("RESOURCE_ALERT_PCT", "0"), ("TIMEZONE", "Madrid"), ("LANGUAGE", "fr"),
                           ("TELEGRAM_CHAT_ID", "@me"), ("WEBHOOK_PORT", "70000"), ("HEARTBEAT_URL", "example.com/x")):
            with self.assertRaises(config.ConfigError, msg=key) as ctx:
                vertiguard.build(self.cfg(**{key: value}))
            self.assertIn(key, str(ctx.exception))

    def test_a_webhook_port_in_use_does_not_stop_the_rest(self):
        with socket.socket() as busy:
            busy.bind(("127.0.0.1", 0))
            busy.listen()
            # On Windows SO_REUSEADDR lets two programs share a port, hence the patch.
            with mock.patch("http.server.HTTPServer.allow_reuse_address", 0), \
                    self.assertLogs("vertiguard", level="ERROR") as logs:
                parts, webhook = vertiguard.build(
                    self.cfg(WEBHOOK_PORT=str(busy.getsockname()[1]), WEBHOOK_TOKEN=TOKEN))
        self.assertEqual((list(parts), webhook), (["alerts", "bot"], None))
        self.assertIn("stays off", logs.output[0])

    def test_wrong_settings_end_with_their_own_exit_code(self):
        # The systemd unit does not start it again after that one.
        for path in (self.file(BOT_TOKEN="REPLACE_ME"), self.file(REPORT_HOUR="24"), os.path.join(self.folder, "nope")):
            with self.assertLogs("vertiguard", level="ERROR"), mock.patch("logging.basicConfig"):
                self.assertEqual(vertiguard.main([path]), config.EXIT_CODE)


class CheckTest(Case):
    """--check, with the probes and Telegram faked."""

    def check(self, outputs=(), fails=(), **values):
        probes, calls = sample(), []
        probes.update(outputs)

        def call(tg, method, params=None, timeout=30):
            calls.append(method)
            if method in dict(fails):
                raise dict(fails)[method]
            return {"username": "test_bot"}

        out = io.StringIO()
        with mock.patch("probes.Probes.run", lambda _, *args, **kwargs: FakeProbes(probes).run(*args, **kwargs)), \
                mock.patch("telegram.Telegram.call", call), contextlib.redirect_stdout(out):
            code = vertiguard.main(["--check", self.file(**values)])
        self.assertLessEqual(set(calls), {"getMe", "sendChatAction"})  # it sends nothing
        return code, out.getvalue()

    def test_a_healthy_server(self):
        code, out = self.check(LANGUAGE="es", SERVER_NAME="vps1")
        self.assertEqual(code, 0, out)
        self.assertIn(f"VertiGuard {check.VERSION} · ", out)
        self.assertIn("ok   Telegram: @test_bot can write to the chat 42", out)
        self.assertIn("ok   Probe check_services.sh: 3 services, containers and websites watched", out)
        self.assertIn("ok   Probe restart_service.sh: the bot may restart nginx, mariadb", out)
        self.assertIn("off  Gemini: GEMINI_API_KEY is empty", out)
        self.assertIn("off  UptimeRobot webhook", out)
        self.assertNotIn("Settings: STATE_DIR", out)
        self.assertNotIn("FAIL", out)
        self.assertNotIn("123:TEST", out)

    def test_what_is_wrong(self):
        code, out = self.check(
            {"check_services.sh": {"ts": "t", "checks": {"nginx": "FAIL", "https://example.com": "OK"}},
             "backup_watchdog.sh": {"ts": "t", "configured": False},
             "ssh_logins.sh": telegram.TelegramError("sudo: a password is required")},
            {"sendChatAction": telegram.TelegramError("sendChatAction: HTTP 400 chat not found", status=400)},
            REPORT_HUOR="9", LANGUAGE="es", WEBHOOK_PORT="5678", WEBHOOK_TOKEN="short")
        self.assertEqual(code, 1)
        self.assertIn("!!   Settings: REPORT_HUOR is not one of the settings", out)
        self.assertIn("FAIL Telegram: @test_bot can't write to the chat 42", out)
        self.assertIn("FAIL Probe ssh_logins.sh: sudo: a password is required", out)
        self.assertIn("!!   Server: nginx is down", out)
        self.assertIn("off  Probe backup_watchdog.sh: BACKUP_REMOTE is empty", out)
        self.assertIn("FAIL UptimeRobot webhook: it stays off until WEBHOOK_TOKEN", out)
        self.assertIn("3 things to fix", out)

    def test_settings_that_are_wrong_stop_it_there(self):
        code, out = self.check(TIMEZONE="Madrid")
        self.assertEqual(code, 1)
        self.assertIn("FAIL Settings: TIMEZONE 'Madrid' is not a known time zone", out)
        self.assertNotIn("Telegram", out)

    def test_every_probe_has_its_summary(self):
        for name, probe in vertiguard.PROBES.items():
            self.assertTrue(vertiguard.probe_summary(name, sample()[probe]))
            with self.assertRaises(check.Off):
                vertiguard.probe_summary(name, {"configured": False})
            with self.assertRaisesRegex(RuntimeError, "boom"):
                vertiguard.probe_summary(name, {"error": "boom"})

    def test_webhook_port(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        settings = vertiguard.Settings(self.cfg(WEBHOOK_PORT=str(port), WEBHOOK_TOKEN=TOKEN))
        self.assertIn("is free", vertiguard.webhook_port(settings))
        _, webhook = vertiguard.build(self.cfg(WEBHOOK_PORT=str(port), WEBHOOK_TOKEN=TOKEN))
        self.serve(webhook)
        self.assertIn("already listening", vertiguard.webhook_port(settings))

        class Other(vertiguard.uptimerobot.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.end_headers()

            def log_message(self, *args):
                pass

        other = vertiguard.uptimerobot.ThreadingHTTPServer(("127.0.0.1", 0), Other)
        self.serve(other)
        settings.webhook_port = other.server_address[1]
        with self.assertRaisesRegex(RuntimeError, "another program"):
            vertiguard.webhook_port(settings)

    def serve(self, server):
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)


class ExampleTest(unittest.TestCase):
    def test_every_setting_is_in_the_example_file(self):
        with open(vertiguard.EXAMPLE, encoding="utf-8") as f:
            example = f.read()
        with open(vertiguard.__file__, encoding="utf-8") as f:
            used = set(re.findall(r'cfg\.[a-z_]+\("([A-Z_]+)"', f.read()))
        self.assertGreater(len(used), 10)
        for key in used - set(vertiguard.OTHER_KEYS):
            self.assertRegex(example, rf"(?m)^{key}=", key)


if __name__ == "__main__":
    unittest.main()
