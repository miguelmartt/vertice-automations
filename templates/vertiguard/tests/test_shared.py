"""Tests for the shared modules (config, telegram, scheduler, state, gemini, check)."""

import contextlib
import http.client
import io
import json
import os
import string
import tempfile
import threading
import time
import unittest
import urllib.error
from datetime import datetime, timedelta
from unittest import mock
from zoneinfo import ZoneInfo

import check
import config
import gemini
import messages
import scheduler
import telegram
from state import State

TZ = ZoneInfo("Europe/Madrid")


class ConfigTest(unittest.TestCase):
    def load(self, text):
        with tempfile.NamedTemporaryFile("w", suffix=".env", delete=False, encoding="utf-8") as f:
            f.write(text)
        self.addCleanup(os.remove, f.name)
        return config.load(f.name)

    def test_parsing(self):
        cfg = self.load("# comment\nA=1\nB = two=2\n\nEMPTY=\nLIST=a, b,,c\n")
        self.assertEqual(cfg.need("A"), "1")
        self.assertEqual(cfg["B"], " two=2")
        self.assertEqual(cfg.get_int("A", 0), 1)
        self.assertEqual(cfg.get_int("EMPTY", 7), 7)
        self.assertEqual(cfg.get_list("LIST"), ["a", "b", "c"])
        self.assertEqual(cfg.get_str("MISSING", "x"), "x")

    def test_errors(self):
        cfg = self.load("EMPTY=\nN=abc\n")
        with self.assertRaises(config.ConfigError):
            cfg.need("EMPTY")
        with self.assertRaises(config.ConfigError):
            cfg.get_int("N", 0)


    def test_a_file_saved_by_a_windows_editor(self):
        cfg = self.load("\ufeffA=1\r\nB=2\r\n")
        self.assertEqual((cfg.need("A"), cfg.need("B")), ("1", "2"))

    def test_numbers_out_of_range(self):
        cfg = self.load("HOUR=25\nPORT=0\nCHAT=YOUR_CHAT_ID\nOK=23\n")
        self.assertEqual(cfg.get_int("OK", 9, 0, 23), 23)
        self.assertEqual(cfg.get_int("MISSING", 9, 10, 23), 9)
        with self.assertRaisesRegex(config.ConfigError, "HOUR must be from 0 to 23, not 25"):
            cfg.get_int("HOUR", 9, 0, 23)
        with self.assertRaisesRegex(config.ConfigError, "PORT must be 1 or more, not 0"):
            cfg.get_int("PORT", 9, 1)
        with self.assertRaisesRegex(config.ConfigError, "CHAT must be a whole number"):
            cfg.need_int("CHAT")
        with self.assertRaisesRegex(config.ConfigError, "MISSING is not set"):
            cfg.need_int("MISSING")

    def test_time_zones(self):
        cfg = self.load("GOOD=Europe/Madrid\nTYPO=Europe/Madird\nFOLDER=Europe\nPATH=../etc/passwd\n")
        self.assertEqual(str(cfg.get_zone("GOOD")), "Europe/Madrid")
        self.assertIsNone(cfg.get_zone("MISSING"))
        self.assertEqual(str(cfg.get_zone("MISSING", "UTC")), "UTC")
        for key in ("TYPO", "FOLDER", "PATH"):
            with self.assertRaisesRegex(config.ConfigError, "not a known time zone", msg=key):
                cfg.get_zone(key)

    def test_odd_lines_are_noted_without_showing_them(self):
        cfg = self.load('A=1\nhalf of a password\nA=2\nTOKEN="123:abc"\n')
        self.assertEqual(cfg["A"], "2")
        self.assertEqual(cfg["TOKEN"], '"123:abc"')  # still literal
        self.assertEqual(len(cfg.notes), 3)
        self.assertIn("line 2", cfg.notes[0])
        self.assertIn("lines 1 and 3", cfg.notes[1])
        self.assertIn("TOKEN is between quotes", cfg.notes[2])
        self.assertNotIn("password", "".join(cfg.notes))
        self.assertNotIn("abc", "".join(cfg.notes))

    def test_unknown_keys(self):
        cfg = self.load("BOT_TOKEN=x\nWEBHOK_PORT=1\nOFF_BY_DEFAULT=1\nOLD_NAME=1\n")
        example = os.path.join(tempfile.mkdtemp(), "x.env.example")
        with open(example, "w", encoding="utf-8") as f:
            f.write("# The bot.\nBOT_TOKEN=REPLACE_ME\nWEBHOOK_PORT=\n# OFF_BY_DEFAULT=\n")
        self.assertEqual(cfg.unknown(example, also=("OLD_NAME",)), ["WEBHOK_PORT"])
        self.assertEqual(cfg.unknown(example + ".missing"), [])

    def test_a_file_that_cannot_be_read(self):
        with self.assertRaisesRegex(config.ConfigError, "Cannot read .*missing.env"):
            config.load(os.path.join(tempfile.mkdtemp(), "missing.env"))
        with tempfile.NamedTemporaryFile("wb", suffix=".env", delete=False) as f:
            f.write("LANGUAGE=es\nSITE_NAME=Diseño\n".encode("latin-1"))
        self.addCleanup(os.remove, f.name)
        with self.assertRaisesRegex(config.ConfigError, "not UTF-8"):
            config.load(f.name)


class Clock:
    """Stands in for the time and for the stop event: waiting just moves the time forward."""

    def __init__(self, start, **length):
        self.now = start.timestamp()
        self.end = self.now + timedelta(**length).total_seconds()

    def time(self):
        return self.now

    def is_set(self):
        return self.now >= self.end

    def wait(self, seconds):
        self.now += seconds


class SchedulerTest(unittest.TestCase):
    def play(self, sched, start, **length):
        """Runs the loop from start for that long, in no time."""
        clock = Clock(start, **length)
        with mock.patch("scheduler.time.time", clock.time):
            sched.loop(clock)

    def job(self, runs, fail=lambda: False):
        """A job that writes down when it runs, and fails while fail() says so."""
        def run():
            runs.append(datetime.fromtimestamp(scheduler.time.time(), TZ).strftime("%a %H:%M"))
            if fail():
                raise RuntimeError("boom")
        return run

    def test_every_aligns_to_the_clock(self):
        nxt = scheduler.every(300)(datetime(2026, 10, 30, 10, 2, 30, tzinfo=TZ))
        self.assertEqual((nxt.hour, nxt.minute, nxt.second), (10, 5, 0))

    def test_daily_at(self):
        at9 = scheduler.daily_at(9)
        self.assertEqual(at9(datetime(2026, 10, 30, 8, 0, tzinfo=TZ)), datetime(2026, 10, 30, 9, 0, tzinfo=TZ))
        self.assertEqual(at9(datetime(2026, 10, 30, 9, 0, tzinfo=TZ)), datetime(2026, 10, 31, 9, 0, tzinfo=TZ))
        monday = scheduler.daily_at(9, weekday=0)(datetime(2026, 10, 30, 12, 0, tzinfo=TZ))  # a Friday
        self.assertEqual((monday.weekday(), monday.day, monday.month), (0, 2, 11))

    def test_failure_and_recovery_reported_once(self):
        events = []
        s = scheduler.Scheduler(TZ, on_failure=lambda n, e: events.append(("fail", n, str(e))),
                                on_recovery=lambda n: events.append(("ok", n)))

        def broken():
            raise RuntimeError("boom")

        with self.assertLogs("scheduler", level="ERROR"):
            s.run("job", broken)
            s.run("job", broken)
        s.run("job", lambda: None)
        s.run("job", lambda: None)
        self.assertEqual(events, [("fail", "job", "boom"), ("ok", "job")])


    def test_the_last_time_of_a_daily_job(self):
        friday = datetime(2026, 10, 30, 8, 0, tzinfo=TZ)
        self.assertEqual(scheduler.daily_at(9).last(friday), datetime(2026, 10, 29, 9, 0, tzinfo=TZ))
        self.assertEqual(scheduler.daily_at(8).last(friday), friday)
        self.assertEqual(scheduler.daily_at(9, weekday=0).last(friday), datetime(2026, 10, 26, 9, 0, tzinfo=TZ))

    def test_the_night_the_clocks_go_back(self):
        # 03:00 becomes 02:00 again: the hour that shows twice must not make jobs run on every turn of the loop.
        hourly, often, daily = [], [], []
        s = scheduler.Scheduler(TZ)
        s.add("hourly", scheduler.every(3600), self.job(hourly))
        s.add("often", scheduler.every(300), self.job(often))
        s.add("daily", scheduler.daily_at(2, 30), self.job(daily))
        self.play(s, datetime(2026, 10, 25, 1, 59, 50, tzinfo=TZ), hours=3)
        self.assertEqual(hourly, ["Sun 02:00", "Sun 02:00", "Sun 03:00"])
        self.assertEqual(len(often), 36)
        self.assertEqual(daily, ["Sun 02:30"])

    def test_the_night_the_clocks_go_forward(self):
        runs = []
        s = scheduler.Scheduler(TZ)
        s.add("daily", scheduler.daily_at(2, 30), self.job(runs))  # 02:30 does not exist that day
        self.play(s, datetime(2026, 3, 28, 12, 0, tzinfo=TZ), days=2)
        self.assertEqual(runs, ["Sun 03:30", "Mon 02:30"])

    def test_a_daily_job_that_fails_is_tried_again(self):
        runs = []
        s = scheduler.Scheduler(TZ)
        s.add("report", scheduler.daily_at(9), self.job(runs, fail=lambda: len(runs) < 3))
        with self.assertLogs("scheduler", level="ERROR"):
            self.play(s, datetime(2026, 10, 27, 8, 0, tzinfo=TZ), days=2)
        self.assertEqual(runs, ["Tue 09:00", "Tue 09:05", "Tue 09:20", "Wed 09:00"])

    def test_a_daily_job_that_keeps_failing_waits_for_its_next_day(self):
        runs, told = [], []
        s = scheduler.Scheduler(TZ, on_failure=lambda name, error: told.append(name))
        s.add("report", scheduler.daily_at(9), self.job(runs, fail=lambda: True))
        with self.assertLogs("scheduler", level="ERROR"):
            self.play(s, datetime(2026, 10, 27, 8, 0, tzinfo=TZ), hours=25, minutes=10)
        self.assertEqual(runs, ["Tue 09:00", "Tue 09:05", "Tue 09:20", "Tue 10:20", "Tue 13:20", "Wed 09:00", "Wed 09:05"])
        self.assertEqual(told, ["report"])

    def restart(self, path, runs, fail=lambda: False, when=scheduler.daily_at(9), **callbacks):
        s = scheduler.Scheduler(TZ, state=State(path), **callbacks)
        s.add("report", when, self.job(runs, fail))
        return s

    def test_a_daily_job_missed_while_stopped_runs_on_the_way_back(self):
        path, runs = os.path.join(tempfile.mkdtemp(), "state.json"), []
        # The very first start: yesterday's time is not a missed one.
        self.play(self.restart(path, runs), datetime(2026, 10, 27, 12, 0, tzinfo=TZ), hours=1)
        self.assertEqual(runs, [])
        # Down from 13:00 to 09:40 the next day.
        self.play(self.restart(path, runs), datetime(2026, 10, 28, 9, 40, tzinfo=TZ), hours=1)
        self.assertEqual(runs, ["Wed 09:40"])
        # Another restart: it is done already.
        self.play(self.restart(path, runs), datetime(2026, 10, 28, 11, 0, tzinfo=TZ), hours=1)
        self.assertEqual(runs, ["Wed 09:40"])
        # Down until the evening after: too late for a morning report.
        self.play(self.restart(path, runs), datetime(2026, 10, 29, 21, 30, tzinfo=TZ), hours=12)
        self.assertEqual(runs, ["Wed 09:40", "Fri 09:00"])

    def test_a_weekly_job_can_be_days_late(self):
        path, runs, monday = os.path.join(tempfile.mkdtemp(), "state.json"), [], scheduler.daily_at(9, weekday=0)
        self.play(self.restart(path, runs, when=monday), datetime(2026, 10, 25, 12, 0, tzinfo=TZ), hours=1)
        self.play(self.restart(path, runs, when=monday), datetime(2026, 10, 28, 8, 0, tzinfo=TZ), hours=1)
        self.assertEqual(runs, ["Wed 08:00"])

    def test_a_job_that_brings_the_service_down_is_not_run_on_every_start(self):
        path, runs = os.path.join(tempfile.mkdtemp(), "state.json"), []

        class Killed(BaseException):
            pass

        def killer():
            runs.append("run")
            raise Killed

        def start(moment):
            s = scheduler.Scheduler(TZ, state=State(path))
            s.add("report", scheduler.daily_at(9), killer)
            with contextlib.suppress(Killed):
                self.play(s, moment, seconds=5)

        start(datetime(2026, 10, 27, 8, 0, tzinfo=TZ))
        for second in range(0, 600, 10):  # systemd starts it again every 10 seconds
            start(datetime(2026, 10, 27, 9, 0, tzinfo=TZ) + timedelta(seconds=second))
        self.assertEqual(len(runs), 1 + len(scheduler.RETRIES))

    def test_jobs_that_were_failing_are_remembered(self):
        path, runs, events = os.path.join(tempfile.mkdtemp(), "state.json"), [], []
        tell = {"on_failure": lambda name, error: events.append("fail"), "on_recovery": lambda name: events.append("ok")}
        five = scheduler.every(300)
        with self.assertLogs("scheduler", level="ERROR"):
            for hour in (10, 11):
                self.play(self.restart(path, runs, lambda: True, five, **tell),
                          datetime(2026, 10, 27, hour, 0, tzinfo=TZ), minutes=11)
        self.assertEqual(events, ["fail"])  # once, even after a restart
        self.play(self.restart(path, runs, when=five, **tell), datetime(2026, 10, 27, 12, 0, tzinfo=TZ), minutes=11)
        self.assertEqual(events, ["fail", "ok"])

    def test_another_part_of_a_job_that_starts_failing_is_told(self):
        class Trouble(RuntimeError):
            def __init__(self, *parts):
                super().__init__(" and ".join(parts))
                self.parts = parts

        path, events = os.path.join(tempfile.mkdtemp(), "state.json"), []

        def run(*parts):
            def job():
                if parts:
                    raise Trouble(*parts)

            s = scheduler.Scheduler(TZ, on_failure=lambda name, e: events.append(str(e)),
                                    on_recovery=lambda name: events.append("ok"), state=State(path))
            s.run("job", job)

        with self.assertLogs("scheduler", level="ERROR"):
            for parts in (["a"], ["a"], ["a", "b"], ["a", "b"], ["b"], ["a", "b"], []):
                run(*parts)
        # "a" was working again for one turn, so it is new the second time.
        self.assertEqual(events, ["a", "a and b", "a and b", "ok"])

    def test_another_day_or_hour_in_the_settings_is_not_a_missed_time(self):
        path, runs = os.path.join(tempfile.mkdtemp(), "state.json"), []
        monday, daily = scheduler.daily_at(9, weekday=0), scheduler.daily_at(9)
        self.play(self.restart(path, runs, when=monday), datetime(2026, 10, 25, 12, 0, tzinfo=TZ), days=1)
        self.assertEqual(runs, ["Mon 09:00"])
        # On Thursday it is changed to Wednesdays: the next one is in six days, not right now.
        wednesday = scheduler.daily_at(9, weekday=2)
        self.play(self.restart(path, runs, when=wednesday), datetime(2026, 10, 29, 12, 0, tzinfo=TZ), days=7)
        self.assertEqual(runs, ["Mon 09:00", "Wed 09:00"])

        path, runs = os.path.join(tempfile.mkdtemp(), "state.json"), []
        self.play(self.restart(path, runs, when=daily), datetime(2026, 10, 27, 8, 0, tzinfo=TZ), hours=2)
        noon = scheduler.daily_at(12)
        self.play(self.restart(path, runs, when=noon), datetime(2026, 10, 27, 13, 0, tzinfo=TZ), days=1)
        self.assertEqual(runs, ["Tue 09:00", "Wed 12:00"])

    def test_a_clock_that_is_set_back(self):
        class Fast(Clock):
            """An hour fast until it says 10:30."""
            fixed = False

            def wait(self, seconds):
                super().wait(seconds)
                if not self.fixed and self.now >= start.timestamp() + 1800:
                    self.fixed, self.now = True, self.now - 3600

        often, daily, start = [], [], datetime(2026, 10, 27, 10, 0, tzinfo=TZ)
        s = scheduler.Scheduler(TZ)
        s.add("often", scheduler.every(600), self.job(often))
        s.add("daily", scheduler.daily_at(10, 5), self.job(daily))
        clock = Fast(start, minutes=55)
        with mock.patch("scheduler.time.time", clock.time):
            s.loop(clock)
        self.assertEqual(often, ["Tue " + at for at in ("10:10", "10:20", "09:40", "09:50", "10:00", "10:10", "10:20",
                                                        "10:30", "10:40", "10:50")])
        self.assertEqual(daily, ["Tue 10:05"])

    def test_a_clock_that_was_days_ahead(self):
        class Ahead(Clock):
            """That many days ahead of start until, a while later, it is put right."""

            def __init__(self, start, ahead, after, **length):
                super().__init__(start, **length)
                self.right = self.now + after.total_seconds()
                self.ahead = ahead.total_seconds()

            def time(self):
                return self.now + (self.ahead if self.now < self.right else 0)

        sunday, minute, daily, monday = (datetime(2026, 10, 25, 7, 0, tzinfo=TZ), timedelta(minutes=1),
                                         scheduler.daily_at(9), scheduler.daily_at(9, weekday=0))
        for when, ahead, after, expected in (
                (daily, timedelta(days=20), minute, ["Sun 09:00", "Mon 09:00", "Tue 09:00"]),
                (daily, timedelta(days=20), timedelta(hours=3), ["Sat 09:00", "Mon 09:00", "Tue 09:00"]),
                (daily, timedelta(hours=2, minutes=30), minute, ["Sun 09:30", "Mon 09:00", "Tue 09:00"]),  # not twice
                (monday, timedelta(days=20), minute, ["Mon 09:00"]),
                (monday, timedelta(days=5), minute, ["Mon 09:00"]),
                (monday, timedelta(days=1, hours=1), timedelta(hours=2), ["Mon 09:00"])):  # on Sunday, for the clock
            with self.subTest(when=when.weekday, ahead=ahead, after=after):
                path, runs = os.path.join(tempfile.mkdtemp(), "state.json"), []
                self.play(self.restart(path, [], when=when), sunday - timedelta(days=1, hours=1), minutes=5)
                clock = Ahead(sunday, ahead, after, days=2, hours=3)
                with mock.patch("scheduler.time.time", clock.time):
                    self.restart(path, runs, when=when).loop(clock)
                self.assertEqual(runs, expected)

    def test_a_day_is_not_repeated_after_starting_with_a_wrong_clock(self):
        """As in a machine without a clock of its own, which has the time of before until the network gives it."""
        class Wrong(Clock):
            def __init__(self, start, by, after, **length):
                super().__init__(start, **length)
                self.by, self.right = by.total_seconds(), self.now + after.total_seconds()

            def time(self):
                return self.now + (self.by if self.now < self.right else 0)

        tuesday, minutes = datetime(2026, 10, 27, tzinfo=TZ), timedelta(minutes=2)
        for before, boot, by in ((8, 9.75, timedelta(minutes=-88)), (8, 9.75, timedelta(days=-300)),  # it was done at 9
                                 (6, 7.3, timedelta(hours=2))):  # it is done at 9 by that clock, which are 7
            with self.subTest(by=by):
                path, runs = os.path.join(tempfile.mkdtemp(), "state.json"), []
                self.play(self.restart(path, []), tuesday - timedelta(days=1), hours=20)
                self.play(self.restart(path, runs), tuesday + timedelta(hours=before), minutes=70)
                clock = Wrong(tuesday + timedelta(hours=boot), by, minutes, minutes=30)
                with mock.patch("scheduler.time.time", clock.time):
                    self.restart(path, runs).loop(clock)
                self.play(self.restart(path, runs), tuesday + timedelta(hours=boot + 0.5), days=1, hours=2)
                self.assertEqual(runs, ["Tue 09:00" if by.days < 0 else "Tue 09:18", "Wed 09:00"])

    def test_a_clock_that_is_set_back_a_little_before_a_retry(self):
        runs, start = [], datetime(2026, 10, 27, 9, 0, tzinfo=TZ) - timedelta(seconds=10)
        s = scheduler.Scheduler(TZ)
        s.add("report", scheduler.daily_at(9), self.job(runs, fail=lambda: len(runs) < 2))

        class Back(Clock):
            fixed = False

            def wait(self, seconds):
                super().wait(seconds)
                if not self.fixed and self.now > start.timestamp() + 240:
                    self.fixed, self.now = True, self.now - 15

        clock = Back(start, hours=2)
        with mock.patch("scheduler.time.time", clock.time), self.assertLogs("scheduler", level="ERROR"):
            s.loop(clock)
        self.assertEqual(runs, ["Tue 09:00", "Tue 09:05"])

    def test_a_message_that_could_not_be_sent_is_tried_again(self):
        events, reachable = [], []

        def tell(event):
            if not reachable:
                raise OSError("no network")
            events.append(event)

        def broken():
            raise RuntimeError("boom")

        s = scheduler.Scheduler(TZ, on_failure=lambda n, e: tell("fail"), on_recovery=lambda n: tell("ok"))
        with self.assertLogs("scheduler", level="ERROR"):
            s.run("job", broken)
            s.run("job", lambda: None)  # nobody heard it was failing, so nobody hears it works again
            self.assertEqual((events, s.failing), ([], {}))
            s.run("job", broken)
            reachable.append(True)
            s.run("job", broken)
            self.assertEqual(events, ["fail"])
            reachable.clear()
            s.run("job", lambda: None)
        reachable.append(True)
        s.run("job", lambda: None)
        s.run("job", lambda: None)
        self.assertEqual(events, ["fail", "ok"])

    def test_a_full_disk_does_not_stop_the_jobs(self):
        class Full(dict):
            def set(self, key, value):
                raise OSError(28, "No space left on device")

        runs = []
        s = scheduler.Scheduler(TZ, state=Full(x=1))
        s.add("report", scheduler.daily_at(9), self.job(runs))
        with self.assertLogs("scheduler", level="ERROR"):
            self.play(s, datetime(2026, 10, 27, 8, 0, tzinfo=TZ), days=2)
        self.assertEqual(runs, ["Tue 09:00", "Wed 09:00"])


class StateTest(unittest.TestCase):
    def setUp(self):
        self.path = os.path.join(tempfile.mkdtemp(), "state.json")

    def test_survives_a_restart(self):
        State(self.path).set("k", [1, "ñ"])
        self.assertEqual(State(self.path).get("k"), [1, "ñ"])
        self.assertEqual(State(self.path + ".missing").get("k", "default"), "default")

    def test_a_damaged_file_is_set_aside(self):
        for content in (b'{"offset": 12', b"", b"[1, 2]", b"\xff\xfe\x00"):
            with open(self.path, "wb") as f:
                f.write(content)
            with self.assertLogs("state", level="ERROR"):
                state = State(self.path)
            self.assertEqual(state.data, {}, content)
            with open(self.path + ".damaged", "rb") as f:
                self.assertEqual(f.read(), content)
            state.set("k", 1)
            self.assertEqual(State(self.path).get("k"), 1)

    def test_a_value_counts_even_if_it_cannot_be_written(self):
        state = State(os.path.join(self.path, "no", "such", "folder.json"))
        with self.assertRaises(OSError):
            state.set("k", 1)
        self.assertEqual(state.get("k"), 1)


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def http_error(code, body):
    return urllib.error.HTTPError("https://api.telegram.org/botSECRET/x", code, "err", {}, io.BytesIO(body.encode()))


class TelegramTest(unittest.TestCase):
    def test_markdown_falls_back_to_plain_text(self):
        sent = []

        def urlopen(req, timeout):
            body = json.loads(req.data)
            sent.append(body)
            if "parse_mode" in body:
                raise http_error(400, '{"description":"Bad Request: can\'t parse entities"}')
            return FakeResponse(b'{"ok":true,"result":{}}')

        with mock.patch("urllib.request.urlopen", urlopen), self.assertLogs("telegram", level="WARNING"):
            telegram.Telegram("123:SECRET").send(1, "a_b", markdown=True)
        self.assertEqual(len(sent), 2)
        self.assertNotIn("parse_mode", sent[1])

    def test_html_falls_back_to_plain_text_without_tags(self):
        sent = []

        def urlopen(req, timeout):
            body = json.loads(req.data)
            sent.append(body)
            if "parse_mode" in body:
                raise http_error(400, '{"description":"Bad Request: can\'t parse entities"}')
            return FakeResponse(b'{"ok":true,"result":{}}')

        with mock.patch("urllib.request.urlopen", urlopen), self.assertLogs("telegram", level="WARNING"):
            telegram.Telegram("123:SECRET").send(1, "<b>a &amp; b</b>", html=True)
        self.assertEqual(sent[0]["parse_mode"], "HTML")
        self.assertEqual(sent[1]["text"], "a & b")

    def test_editing_to_the_same_text_is_not_an_error(self):
        with mock.patch("urllib.request.urlopen", side_effect=http_error(400, "Bad Request: message is not modified")):
            self.assertIsNone(telegram.Telegram("123:SECRET").edit(1, 2, "same", html=True))

    def test_errors_do_not_leak_the_token(self):
        with mock.patch("urllib.request.urlopen", side_effect=http_error(401, "Unauthorized")):
            with self.assertRaises(telegram.TelegramError) as ctx:
                telegram.Telegram("123:SECRET").call("getMe")
        self.assertNotIn("SECRET", str(ctx.exception))

    def test_updates_removes_a_leftover_webhook(self):
        calls = []

        def urlopen(req, timeout):
            calls.append(req.full_url.rsplit("/", 1)[1])
            if calls[-1] == "getUpdates":
                raise http_error(409, "Conflict: can't use getUpdates method while webhook is active")
            return FakeResponse(b'{"ok":true,"result":true}')

        with mock.patch("urllib.request.urlopen", urlopen), self.assertLogs("telegram", level="INFO"):
            self.assertEqual(telegram.Telegram("123:SECRET").updates(0), [])
        self.assertEqual(calls, ["getUpdates", "deleteWebhook"])

    def listen(self, answers, handle=None, state=None):
        """Runs listen() with these answers to getUpdates. Returns the offsets asked for and the waits."""
        offsets, waits, stop = [], [], threading.Event()

        def updates(tg, offset, timeout=50, allowed=()):
            offsets.append(offset)
            answer = answers.pop(0)
            if not answers:
                stop.set()
            if isinstance(answer, Exception):
                raise answer
            return [{"update_id": n} for n in answer]

        with mock.patch("telegram.Telegram.updates", updates), mock.patch.object(stop, "wait", waits.append):
            telegram.Telegram("123:SECRET").listen(handle or (lambda update: None), stop, state)
        return offsets, waits

    def test_listening_keeps_its_place(self):
        class Store(dict):
            def set(self, key, value):
                self[key] = value

        store, seen = Store(telegram_offset=7), []

        def handle(update):
            seen.append((update["update_id"], store["telegram_offset"]))
            if update["update_id"] == 8:
                raise RuntimeError("boom")

        with self.assertLogs("telegram", level="ERROR"):
            offsets, _ = self.listen([[7, 8], [9], [], [3], []], handle, store)
        # Written down before handling each one; after an empty answer, any number will do.
        self.assertEqual(seen, [(7, 8), (8, 9), (9, 10), (3, 4)])
        self.assertEqual(offsets, [7, 9, 10, 0, 4])
        self.assertEqual(store, {"telegram_offset": 0})  # so it is after a restart too

    def test_listening_waits_longer_each_time_telegram_fails(self):
        def error(wait=None):
            return telegram.TelegramError("getUpdates: down", retry_after=wait)

        with self.assertLogs("telegram", level="WARNING"):
            offsets, waits = self.listen([error() for _ in range(6)] + [[], error(), error(30), error(9999), []])
        self.assertEqual(waits, [5, 10, 20, 40, 60, 60, 5, 30, 60])
        self.assertEqual(set(offsets), {0})

    def test_listening_with_a_full_disk(self):
        class Full(dict):
            def set(self, key, value):
                raise OSError(28, "No space left on device")

        seen = []
        with self.assertLogs("telegram", level="ERROR"):
            offsets, _ = self.listen([[1], []], seen.append, Full())
        self.assertEqual((offsets, len(seen)), ([0, 2], 1))

    def test_md_escapes(self):
        self.assertEqual(telegram.md("a_b*c`d[e"), "a\\_b\\*c\\`d\\[e")

    def test_token_must_look_like_one(self):
        for token in ("", "REPLACE_ME", "123:abc def", "123:abc\n", "123:abc/../x", "123:abc?x=1"):
            with self.assertRaises(telegram.TelegramError, msg=repr(token)) as ctx:
                telegram.Telegram(token)
            self.assertNotIn("abc", str(ctx.exception))
        telegram.Telegram("123456:AAE-x_y")

    def test_invalid_url_does_not_leak_the_token(self):
        # The message of http.client.InvalidURL holds the whole URL.
        for kind in (http.client.InvalidURL, ValueError):
            problem = kind("URL can't contain control characters: /bot123:SECRET/x")
            with mock.patch("urllib.request.urlopen", side_effect=problem), mock.patch("time.sleep"):
                with self.assertRaises(telegram.TelegramError) as ctx:
                    telegram.Telegram("123:SECRET").call("getMe")
            self.assertNotIn("SECRET", str(ctx.exception))
            self.assertIn(kind.__name__, str(ctx.exception))

    def test_too_many_requests_waits_and_tries_once_more(self):
        answers = [http_error(429, '{"ok":false,"description":"Too Many Requests: retry after 7","parameters":{"retry_after":7}}'),
                   FakeResponse(b'{"ok":true,"result":{"message_id":1}}')]
        with mock.patch("urllib.request.urlopen", side_effect=answers), mock.patch("time.sleep") as sleep, \
                self.assertLogs("telegram", level="WARNING"):
            self.assertEqual(telegram.Telegram("123:SECRET").send(1, "hi"), {"message_id": 1})
        sleep.assert_called_once_with(7)

    def test_a_long_wait_or_a_second_429_is_an_error(self):
        too_long = http_error(429, '{"parameters":{"retry_after":3600}}')
        with mock.patch("urllib.request.urlopen", side_effect=[too_long]), mock.patch("time.sleep") as sleep:
            with self.assertRaises(telegram.TelegramError) as ctx:
                telegram.Telegram("123:SECRET").send(1, "hi")
        self.assertEqual(ctx.exception.retry_after, 3600)
        sleep.assert_not_called()
        twice = [http_error(429, '{"parameters":{"retry_after":1}}'), http_error(429, '{"parameters":{"retry_after":1}}')]
        with mock.patch("urllib.request.urlopen", side_effect=twice), mock.patch("time.sleep") as sleep, \
                self.assertLogs("telegram", level="WARNING"):
            with self.assertRaises(telegram.TelegramError):
                telegram.Telegram("123:SECRET").send(1, "hi")
        sleep.assert_called_once_with(1)

    def answers(self, *answers):
        """What each request gets, in order; self.sent keeps the requests."""
        self.sent, left = [], list(answers)

        def urlopen(req, timeout):
            self.sent.append((req.full_url.rsplit("/", 1)[1], json.loads(req.data)))
            answer = left.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return FakeResponse(answer)

        self.enterContext_(mock.patch("urllib.request.urlopen", urlopen))
        self.sleep = self.enterContext_(mock.patch("time.sleep"))

    def enterContext_(self, manager):  # unittest has it since Python 3.11
        value = manager.__enter__()
        self.addCleanup(manager.__exit__, None, None, None)
        return value

    def test_a_network_problem_is_tried_once_more(self):
        class Cut(FakeResponse):
            def read(self, *args):
                raise http.client.IncompleteRead(b"{")

        ok = b'{"ok":true,"result":{"message_id":1}}'
        for problem in (urllib.error.URLError("no route"), TimeoutError("timed out"), http_error(502, "Bad Gateway"),
                        http.client.RemoteDisconnected("closed"), http.client.BadStatusLine("")):
            self.answers(problem, ok)
            with self.assertLogs("telegram", level="WARNING"):
                self.assertEqual(telegram.Telegram("123:SECRET").send(1, "hi"), {"message_id": 1}, problem)
            self.sleep.assert_called_once_with(telegram.RETRY_WAIT)
        self.answers(urllib.error.URLError("no route"), urllib.error.URLError("no route"))
        with self.assertRaises(telegram.TelegramError) as ctx, self.assertLogs("telegram", level="WARNING"):
            telegram.Telegram("123:SECRET").send(1, "hi")
        self.assertTrue(ctx.exception.temporary)
        self.assertIsNone(ctx.exception.status)
        with mock.patch("urllib.request.urlopen", side_effect=lambda *a, **k: Cut()), mock.patch("time.sleep"), \
                self.assertRaises(telegram.TelegramError) as ctx, self.assertLogs("telegram", level="WARNING"):
            telegram.Telegram("123:SECRET").send(1, "hi")
        self.assertIn("IncompleteRead", str(ctx.exception))

    def test_a_refusal_is_not_tried_again(self):
        self.answers(http_error(400, '{"description":"Bad Request: chat not found"}'))
        with self.assertRaises(telegram.TelegramError) as ctx:
            telegram.Telegram("123:SECRET").send(1, "hi")
        self.assertEqual((ctx.exception.status, ctx.exception.temporary), (400, False))
        self.assertEqual(len(self.sent), 1)

    def test_long_polling_is_left_to_the_bot(self):
        self.answers(urllib.error.URLError("no route"))
        with self.assertRaises(telegram.TelegramError):
            telegram.Telegram("123:SECRET").updates(0)
        self.sleep.assert_not_called()

    def test_tags_do_not_count_towards_the_limit(self):
        text = "\n".join(f"<b>{i:04}</b>" for i in range(800))  # 9,599 characters, 3,999 without the tags
        self.answers(b'{"ok":true,"result":{}}')
        telegram.Telegram("123:SECRET").send(1, text, html=True)
        self.assertEqual(self.sent[0][1]["text"], text)

    def test_a_message_that_is_too_long_loses_whole_lines(self):
        text = "\n".join(f"<b>line {i}</b> &amp; more" for i in range(1000))
        sent = telegram.fit_html(text)
        self.assertLessEqual(len(telegram.plain(sent)), telegram.MAX_TEXT)
        self.assertGreater(len(telegram.plain(sent)), telegram.MAX_TEXT - 40)
        self.assertEqual(sent.split("\n")[-1], "…")
        self.assertTrue(all(line.endswith("</b> &amp; more") for line in sent.split("\n")[:-1]))
        self.assertEqual(len(telegram.fit_html("x" * 5000)), telegram.MAX_TEXT)

    def test_long_texts_are_cut_between_lines_or_words(self):
        lines = "\n".join("word " * 10 + str(i) for i in range(300))
        pieces = telegram.split(lines)
        self.assertGreater(len(pieces), 1)
        self.assertTrue(all(len(p) <= telegram.MAX_TEXT for p in pieces))
        self.assertEqual("\n".join(pieces), lines)
        words = "word " * 2000
        self.assertEqual(" ".join(telegram.split(words)), words)
        self.assertEqual([len(p) for p in telegram.split("x" * 5000)], [4096, 904])
        self.assertEqual(telegram.split("short"), ["short"])

    def test_plain_takes_linear_time(self):
        self.assertEqual(telegram.plain("<b>a</b> &lt;3 <i>b"), "a <3 b")
        started = time.monotonic()
        telegram.plain("<" * 200000)
        telegram.plain("<a " * 70000)
        self.assertLess(time.monotonic() - started, 2)  # quadratic with the old <[^>]+>: half a minute


class GeminiTest(unittest.TestCase):
    def test_blocked_response(self):
        with self.assertRaises(gemini.GeminiError):
            gemini.answer_text({"promptFeedback": {"blockReason": "SAFETY"}})

    def test_answer_skips_thoughts(self):
        response = {"candidates": [{"content": {"parts": [{"text": "hidden", "thought": True}, {"text": " hi "}]}}]}
        self.assertEqual(gemini.answer_text(response), "hi")


    def answers(self, *answers):
        left = list(answers)

        def urlopen(req, timeout):
            self.requests.append(req)
            answer = left.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return FakeResponse(answer)

        self.requests, waits = [], []
        with mock.patch("urllib.request.urlopen", urlopen), mock.patch("time.sleep", waits.append):
            try:
                return gemini.Gemini("KEY").ask("hi"), waits
            except gemini.GeminiError as e:
                return e, waits

    HELLO = b'{"candidates":[{"content":{"parts":[{"text":"hello"}]}}]}'

    def test_an_empty_answer_is_an_error(self):
        empty = {"candidates": [{"content": {"role": "model", "parts": [{"text": "hmm", "thought": True}]},
                                 "finishReason": "MAX_TOKENS"}]}
        with mock.patch.object(gemini.Gemini, "generate", return_value=empty):
            with self.assertRaisesRegex(gemini.GeminiError, r"empty answer \(MAX_TOKENS\)"):
                gemini.Gemini("KEY").ask("hello")

    def test_a_temporary_problem_is_tried_again(self):
        overloaded = '{"error":{"code":503,"message":"The model is overloaded. Please try again later."}}'
        with self.assertLogs("gemini", level="WARNING"):
            self.assertEqual(self.answers(http_error(503, overloaded), urllib.error.URLError("reset"), self.HELLO),
                             ("hello", [2, 8]))
            error, waits = self.answers(*[http_error(503, overloaded) for _ in range(3)])
        self.assertEqual(str(error), "HTTP 503: The model is overloaded. Please try again later.")
        self.assertEqual(waits, [2, 8])

    def test_a_refusal_is_not_tried_again(self):
        for code in (400, 402, 403):
            error, waits = self.answers(http_error(code, '{"error":{"message":"API key not valid."}}'))
            self.assertEqual((str(error), waits), (f"HTTP {code}: API key not valid.", []))

    def test_too_many_requests(self):
        body = '{"error":{"message":"Quota exceeded.","details":[{"@type":"RetryInfo","retryDelay":"%s"}]}}'
        with self.assertLogs("gemini", level="WARNING"):
            self.assertEqual(self.answers(http_error(429, body % "17.2s"), self.HELLO), ("hello", [18]))
        error, waits = self.answers(http_error(429, body % "3600s"))
        self.assertEqual((str(error), waits), ("HTTP 429: Quota exceeded.", []))

    def test_an_answer_that_is_not_json(self):
        with self.assertLogs("gemini", level="WARNING"):
            error, _ = self.answers(b"<html>", b"", b'{"candidates":')
        self.assertIsInstance(error, gemini.GeminiError)

    def test_model_name_only_reads(self):
        with mock.patch("urllib.request.urlopen", return_value=FakeResponse(b'{"displayName":"Gemini Flash"}')) as urlopen:
            self.assertEqual(gemini.Gemini("KEY").model_name(), "Gemini Flash")
        self.assertEqual(urlopen.call_args[0][0].get_method(), "GET")


class CheckTest(unittest.TestCase):
    def run_checks(self, **tests):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            report = check.Check("Thing", "/etc/thing.env")
            for name, test in tests.items():
                report.run(name, test)
            code = report.finish()
        return out.getvalue(), code

    def test_command_line(self):
        self.assertEqual(check.arguments("x.py", "/etc/x.env", []), ("/etc/x.env", False))
        self.assertEqual(check.arguments("x.py", "/etc/x.env", ["my.env", "--check"]), ("my.env", True))
        self.assertEqual(check.arguments("x.py", "/etc/x.env", ["--check"]), ("/etc/x.env", True))
        for wrong in (["a", "b"], ["--chekc"]):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as ctx:
                check.arguments("x.py", "/etc/x.env", wrong)
            self.assertEqual(ctx.exception.code, 2)

    def test_what_is_off_is_not_a_failure(self):
        def off():
            raise check.Off("not set up")

        text, code = self.run_checks(One=lambda: "fine", Two=off)
        self.assertEqual(code, 0)
        self.assertIn("ok   One: fine", text)
        self.assertIn("off  Two: not set up", text)

    def test_a_failure_does_not_stop_the_rest(self):
        text, code = self.run_checks(One=lambda: 1 / 0, Two=lambda: "fine")
        self.assertEqual(code, 1)
        self.assertIn("FAIL One: division by zero", text)
        self.assertIn("ok   Two: fine", text)
        self.assertIn("1 thing to fix", text)

    def test_nothing_that_a_terminal_would_obey(self):
        text, _ = self.run_checks(One=lambda: "from \x1b[2J\x07\udce9@example.com,\nEspaña ✔")
        self.assertIn("ok   One: from ?[2J??@example.com, España ✔\n", text)

    def test_telegram_problems_say_what_to_do(self):
        class Bot:
            def __init__(self, fails=None, status=None):
                self.fails, self.status, self.calls = fails, status, []

            def call(self, method, params=None):
                self.calls.append(method)
                if method == self.fails:
                    raise telegram.TelegramError(f"{method}: HTTP {self.status}", status=self.status)
                return {"username": "my_bot"}

        good = Bot()
        self.assertEqual(check.telegram(good, 5), "@my_bot can write to the chat 5")
        self.assertEqual(good.calls, ["getMe", "sendChatAction"])  # nothing that leaves a message
        with self.assertRaisesRegex(RuntimeError, "copy it again from @BotFather"):
            check.telegram(Bot("getMe", 401), 5)
        with self.assertRaisesRegex(RuntimeError, "press Start"):
            check.telegram(Bot("sendChatAction", 403), 5)
        with self.assertRaises(telegram.TelegramError):
            check.telegram(Bot("getMe", None), 5)

    def test_the_state_folder(self):
        folder = tempfile.mkdtemp()
        self.assertEqual(check.folder(folder), folder)
        self.assertEqual(os.listdir(folder), [])
        with self.assertRaises(check.Off):
            check.folder(os.path.join(folder, "missing"))


class MessagesTest(unittest.TestCase):
    def test_same_keys_and_placeholders_in_every_language(self):
        def fields(text):
            return {name for _, name, _, _ in string.Formatter().parse(text) if name}

        english = messages.TEXTS["en"]
        for language, texts in messages.TEXTS.items():
            self.assertEqual(set(texts), set(english), language)
            for key, text in texts.items():
                self.assertEqual(fields(text), fields(english[key]), f"{language}.{key}")

    def test_unknown_language(self):
        with self.assertRaises(config.ConfigError):
            messages.set_language("fr")


if __name__ == "__main__":
    unittest.main()
