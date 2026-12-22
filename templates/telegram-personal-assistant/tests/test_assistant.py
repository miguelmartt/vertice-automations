import contextlib
import io
import json
import os
import re
import sys
import tempfile
import unittest
import urllib.error
from email.message import Message
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

import assistant  # noqa: E402
import config  # noqa: E402
import google  # noqa: E402
import web  # noqa: E402

ROOT = os.path.join(os.path.dirname(__file__), "..")
EXAMPLE = os.path.join(ROOT, "personal-assistant.env.example")
google.WAITS = (0, 0)  # the tests don't wait
web.RETRY_WAIT = 0

FULL = {
    "TELEGRAM_BOT_TOKEN": "REPLACE_ME",
    "TELEGRAM_CHAT_ID": "42",
    "LANGUAGE": "es",
    "GEMINI_API_KEY": "REPLACE_ME",
    "GOOGLE_CLIENT_ID": "REPLACE_ME",
    "GOOGLE_CLIENT_SECRET": "REPLACE_ME",
    "GOOGLE_REFRESH_TOKEN": "REPLACE_ME",
    "EMAIL_DIGEST_TIME": "08:00",
    "CALENDAR_DIGEST_TIME": "07:30",
    "NEWS_DIGEST_TIME": "08:15",
    "RSS_FEEDS": "https://example.com/feed.xml, https://example.org/rss",
    "SPREADSHEET_ID": "YOUR_SPREADSHEET_ID",
    "EXPENSES_SHEET": "Expenses",
    "READING_SHEET": "Reading list",
}


def make_config(**changes):
    cfg = config.Config(FULL)
    cfg.update(changes)
    return cfg


class FakeTelegram:
    def __init__(self):
        self.sent = []
        self.extra = []

    def send_long(self, chat_id, text, **extra):
        self.sent.append((chat_id, text))
        self.extra.append(extra)


class FakeResponse(io.BytesIO):
    headers = Message()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def build(cfg):
    tg = FakeTelegram()
    sched, bot = assistant.build(cfg, tg)
    return tg, sched, bot


class MissingSettingsTest(unittest.TestCase):
    def test_everything_set(self):
        self.assertEqual(assistant.missing_settings(make_config()),
                         {name: [] for name in assistant.FEATURES})

    def test_no_google_turns_off_email_calendar_and_sheets(self):
        missing = assistant.missing_settings(make_config(GOOGLE_CLIENT_ID="", GOOGLE_CLIENT_SECRET="  ",
                                                         GOOGLE_REFRESH_TOKEN=""))
        for name in ("email", "calendar", "expenses", "reading"):
            self.assertIn("GOOGLE_REFRESH_TOKEN", missing[name], name)
        self.assertEqual(missing["news"], [])

    def test_a_half_set_google_lists_what_is_left(self):
        missing = assistant.missing_settings(make_config(GOOGLE_REFRESH_TOKEN=""))
        self.assertEqual(missing["calendar"], ["GOOGLE_REFRESH_TOKEN"])

    def test_no_gemini_turns_off_the_ai_features(self):
        missing = assistant.missing_settings(make_config(GEMINI_API_KEY=""))
        self.assertEqual([name for name, keys in missing.items() if keys], ["email", "news", "reading"])

    def test_empty_feature_settings(self):
        missing = assistant.missing_settings(make_config(
            EMAIL_DIGEST_TIME="", RSS_FEEDS="", SPREADSHEET_ID="", CALENDAR_DIGEST_TIME="07:30"))
        self.assertEqual(missing["email"], ["EMAIL_DIGEST_TIME"])
        self.assertEqual(missing["news"], ["RSS_FEEDS"])
        self.assertEqual(missing["expenses"], ["SPREADSHEET_ID"])
        self.assertEqual(missing["reading"], ["SPREADSHEET_ID"])
        self.assertEqual(missing["calendar"], [])

    def test_only_telegram(self):
        cfg = config.Config(TELEGRAM_BOT_TOKEN="REPLACE_ME", TELEGRAM_CHAT_ID="YOUR_CHAT_ID")
        self.assertTrue(all(assistant.missing_settings(cfg).values()))

    def test_the_example_config_lists_every_setting_and_starts_with_everything_off(self):
        cfg = config.load(EXAMPLE)
        with open(assistant.__file__, encoding="utf-8") as f:
            used = set(re.findall(r'"([A-Z][A-Z_]+)"', f.read())) - {"STATE_DIRECTORY"}
        self.assertEqual(sorted(used - set(cfg)), [])
        self.assertTrue(all(assistant.missing_settings(cfg).values()))
        self.assertEqual(cfg["READING_SHEET"], "Reading list")
        self.assertEqual(cfg["EMAIL_QUERY"], assistant.DEFAULT_EMAIL_QUERY)


class BuildTest(unittest.TestCase):
    def test_everything_on(self):
        _, sched, bot = build(make_config())
        self.assertEqual([name for name, _, _ in sched.jobs], ["calendar", "email", "news"])
        self.assertIsNotNone(bot.expenses)
        self.assertIsNotNone(bot.reading)
        self.assertEqual(bot.daily, [("calendar", "07:30"), ("email", "08:00"), ("news", "08:15")])

    def test_features_off_are_not_built_and_are_logged(self):
        cfg = make_config(GOOGLE_CLIENT_ID="", GOOGLE_CLIENT_SECRET="", GOOGLE_REFRESH_TOKEN="")
        with self.assertLogs("assistant", "INFO") as logs:
            sched, bot = assistant.build(cfg, FakeTelegram())
        self.assertEqual([name for name, _, _ in sched.jobs], ["news"])
        self.assertIsNone(bot.expenses)
        self.assertIsNone(bot.reading)
        lines = [record.getMessage() for record in logs.records]
        self.assertIn("news digest: on, every day at 08:15", lines)
        self.assertIn("expense logger: off (not set: GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET, "
                      "GOOGLE_REFRESH_TOKEN)", lines)

    def test_nothing_on_is_a_warning(self):
        cfg = config.Config(TELEGRAM_BOT_TOKEN="REPLACE_ME", TELEGRAM_CHAT_ID="42")
        with self.assertLogs("assistant", "WARNING"):
            sched, bot = assistant.build(cfg, FakeTelegram())
        self.assertEqual(sched.jobs, [])

    def test_bad_settings(self):
        for key, value in (("LANGUAGE", "fr"), ("TIMEZONE", "Mars/Olympus"), ("EMAIL_DIGEST_TIME", "8am"),
                           ("CALENDAR_WORK_END", "25:00"), ("TELEGRAM_CHAT_ID", ""),
                           ("TELEGRAM_CHAT_ID", "YOUR_CHAT_ID"), ("EMAIL_MAX_MESSAGES", "0")):
            with self.subTest(key=key), self.assertRaises(config.ConfigError):
                build(make_config(**{key: value}))

    def test_parse_time(self):
        self.assertEqual(assistant.parse_time("07:30", "X"), (7, 30))
        self.assertEqual(assistant.parse_time("8:05", "X"), (8, 5))
        for value in ("0730", "07:30:00", "24:00", "07:60", "seven"):
            with self.assertRaises(config.ConfigError):
                assistant.parse_time(value, "X")

    def test_a_failing_job_is_reported_once_and_so_is_the_recovery(self):
        tg, sched, _ = build(make_config(TIMEZONE="", CALENDAR_ID="primary"))
        job = next(job for name, _, job in sched.jobs if name == "calendar")
        offline = urllib.error.URLError("Network is unreachable")
        with mock.patch("urllib.request.urlopen", side_effect=offline), self.assertLogs(level="WARNING"):
            self.assertFalse(sched.run("calendar", job))
            self.assertFalse(sched.run("calendar", job))
        self.assertEqual(tg.sent, [("42", "⚠️ Ha fallado la agenda del día: oauth2.googleapis.com/token: Network is "
                                          "unreachable\nLo intento unas veces más y te aviso cuando funcione.")])

        answers = [{"access_token": "x", "expires_in": 3600}, {"items": []}]
        with mock.patch("urllib.request.urlopen",
                        side_effect=lambda req, timeout: FakeResponse(json.dumps(answers.pop(0)).encode())):
            self.assertTrue(sched.run("calendar", job))
        self.assertTrue(tg.sent[1][1].startswith("🗓️ Agenda de hoy"))
        self.assertEqual(tg.sent[2][1], "✅ Vuelve a funcionar la agenda del día.")
        # No link previews: Telegram would open a link that an email has managed to put in the digest.
        self.assertEqual(tg.extra, [{"link_preview_options": {"is_disabled": True}}] * 3)

    def test_the_settings_of_a_digest_that_is_off(self):
        """They were not looked at before 1.1.0, so there can be anything in them. They must not stop the rest."""
        off = {"EMAIL_DIGEST_TIME": "", "CALENDAR_DIGEST_TIME": "", "EMAIL_MAX_MESSAGES": "all", "CALENDAR_WORK_START": "9"}
        self.assertEqual([name for name, _, _ in build(make_config(**off))[1].jobs], ["news"])
        for asked, limit in (("1000", 500), ("20", 20)):
            settings = assistant.Settings(make_config(EMAIL_MAX_MESSAGES=asked), FakeTelegram())
            self.assertEqual(settings.email_limit, limit)

    def test_what_the_bot_gets(self):
        store = mock.Mock(get=lambda key, default=None: default)
        sched, bot = assistant.build(make_config(), FakeTelegram(), store)
        self.assertIs(sched.state, store)  # a digest missed in a restart is sent on the way back
        self.assertIs(bot.expenses.undo, bot.undo)
        self.assertIs(bot.reading.undo, bot.undo)
        self.assertIsNone(assistant.build(make_config(SPREADSHEET_ID=""), FakeTelegram())[1].undo)


class World:
    """Stands in for urllib.request.urlopen: {part of the URL: answer}. An exception is raised."""

    def __init__(self, **answers):
        self.answers = {
            "getMe": {"ok": True, "result": {"username": "my_assistant_bot"}},
            "sendChatAction": {"ok": True, "result": True},
            "models/gemini-flash-latest": {"displayName": "Gemini Flash"},
            "oauth2.googleapis.com": {"access_token": "x", "expires_in": 3600},
            "gmail/v1": {"messages": [{"id": "1"}, {"id": "2"}]},
            "calendar/v3": {"items": [{}]},
            "Expenses": {"values": [["Date"], ["2026-10-30"]]},
            "Reading%20list": {"values": [["Date"]]},
            "example.com/feed.xml": b"<rss><item><title>a</title></item></rss>",
            "example.org/rss": b"<rss><item><title>b</title></item></rss>",
            **answers}
        self.requests = []

    def __call__(self, req, timeout=None):
        self.requests.append((req.get_method(), req.full_url))
        answer = next(answer for part, answer in self.answers.items() if part in req.full_url)
        if isinstance(answer, int):
            body = io.BytesIO(b'{"error": {"message": "no"}}')
            raise urllib.error.HTTPError(req.full_url, answer, "error", {}, body)
        if isinstance(answer, Exception):
            raise answer
        return FakeResponse(answer if isinstance(answer, bytes) else json.dumps(answer).encode())


class CommandLineTest(unittest.TestCase):
    """--check, and what the service does with wrong settings."""

    def run_main(self, *argv, world=None, **changes):
        self.world = world or World()
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "settings.env")
            settings = {**FULL, "TELEGRAM_BOT_TOKEN": "123:TEST", **changes}
            with open(path, "w", encoding="utf-8") as f:
                f.writelines(f"{key}={value}\n" for key, value in settings.items())
            out = io.StringIO()
            with mock.patch("urllib.request.urlopen", self.world), mock.patch.object(web.opener, "open", self.world), \
                    contextlib.redirect_stdout(out), mock.patch("logging.basicConfig"), \
                    mock.patch.dict(os.environ, STATE_DIRECTORY=folder):
                code = assistant.main([*argv, path])
        return code, out.getvalue()

    def test_everything_works(self):
        code, out = self.run_main("--check")
        self.assertEqual(code, 0, out)
        for line in ("ok   Telegram: @my_assistant_bot can write to the chat 42", "ok   Gemini: Gemini Flash",
                     "ok   Google: the refresh token works",
                     "ok   Email digest: every day at 08:00; 2 email(s) match EMAIL_QUERY now",
                     "ok   Calendar agenda: every day at 07:30; 1 event(s) today in primary",
                     "ok   Expense logger: 2 row(s) in the tab Expenses, header included",
                     "ok   Read-it-later: 1 row(s) in the tab Reading list, header included",
                     "ok   News digest: every day at 08:15, from 2 feed(s)",
                     "ok   Feed example.com/feed.xml: 1 item(s), 0 of the last 24 h"):
            self.assertIn(line, out)
        self.assertNotIn("sendMessage", str(self.world.requests))
        written = [url for method, url in self.world.requests if method == "POST" and "api.telegram.org" not in url]
        self.assertEqual(written, [google.TOKEN_URL])  # nothing in the spreadsheet

    def test_what_is_off(self):
        code, out = self.run_main("--check", GOOGLE_REFRESH_TOKEN="", GEMINI_API_KEY="")
        self.assertEqual(code, 0, out)
        self.assertIn("off  Google: GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET and GOOGLE_REFRESH_TOKEN", out)
        self.assertIn("off  Email digest: not set: GEMINI_API_KEY, GOOGLE_REFRESH_TOKEN", out)
        self.assertNotIn("Feed", out)

    def test_a_revoked_token_is_said_once(self):
        revoked = urllib.error.HTTPError(google.TOKEN_URL, 400, "error", {}, io.BytesIO(b'{"error": "invalid_grant"}'))
        code, out = self.run_main("--check", world=World(**{"oauth2.googleapis.com": revoked}))
        self.assertEqual((code, out.count("FAIL")), (1, 1), out)
        self.assertIn("Get a new refresh token with google_auth.py", out)

    def test_what_is_wrong_with_the_spreadsheet(self):
        no_tab = urllib.error.HTTPError("https://sheets.googleapis.com/", 400, "error", {}, io.BytesIO(
            b'{"error": {"message": "Unable to parse range: \'Expenses\'"}}'))
        world = World(Expenses=no_tab, **{"Reading%20list": 404, "example.org/rss": 404})
        code, out = self.run_main("--check", world=world)
        self.assertIn("FAIL Expense logger: the spreadsheet has no tab called 'Expenses'", out)
        self.assertIn("FAIL Read-it-later: that Google account can't open a spreadsheet with this SPREADSHEET_ID", out)
        self.assertIn("FAIL Feed example.org/rss: HTTP 404", out)
        self.assertIn("3 things to fix", out)

    def test_the_key_of_a_feed_is_not_shown(self):
        """The output of --check is what people paste when they ask for help."""
        code, out = self.run_main("--check", RSS_FEEDS="example.com/feed?key=SECRET,https://example.org:x/rss?key=SECRET")
        self.assertEqual(out.count("FAIL Feed"), 2, out)
        self.assertNotIn("SECRET", out)

    def test_wrong_settings(self):
        for broken in ({"LANGUAGE": "fr"}, {"TELEGRAM_BOT_TOKEN": "REPLACE_ME"}, {"NEWS_DIGEST_TIME": "8"}):
            code, out = self.run_main("--check", **broken)
            self.assertIn("FAIL Settings: ", out)
            self.assertEqual(code, 1)
            with self.assertLogs("assistant", "ERROR"):
                self.assertEqual(self.run_main(**broken)[0], 78)  # systemd does not try again

    def test_a_missing_config_file_is_an_error(self):
        with mock.patch("logging.basicConfig"), self.assertLogs("assistant", "ERROR"):
            self.assertEqual(assistant.main(["/nonexistent/personal-assistant.env"]), 78)

    def test_the_unit_knows_that_code(self):
        with open(os.path.join(ROOT, "systemd", "personal-assistant.service"), encoding="utf-8") as f:
            self.assertIn(f"RestartPreventExitStatus={config.EXIT_CODE}\n", f.read())


if __name__ == "__main__":
    unittest.main()
