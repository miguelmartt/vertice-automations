"""Telegram personal assistant: morning digests (email, calendar, news) and one bot that logs expenses and
saves links with a summary. Each feature turns itself on only when its settings are filled in.

systemd starts it as the personal-assistant user:
    python3 assistant.py /etc/personal-assistant/personal-assistant.env
With --check it tries the settings and every connection, sends and saves nothing, and exits.
"""

import logging
import os
import re
import signal
import sys
import threading
from datetime import datetime, timedelta

import check
import config
import digests
import gemini
import google
import messages
import rss
import scheduler
import state
import telegram
import web
from bot import NO_PREVIEW, Bot
from expenses import Expenses
from reading import ReadItLater
from undo import Undo

log = logging.getLogger("assistant")

DEFAULT_CONFIG = "/etc/personal-assistant/personal-assistant.env"
EXAMPLE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "personal-assistant.env.example")
GOOGLE_KEYS = ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "GOOGLE_REFRESH_TOKEN")
DEFAULT_EMAIL_QUERY = "newer_than:1d -category:promotions -category:social"

# Feature -> name in the logs.
FEATURES = {
    "email": "email digest",
    "calendar": "calendar agenda",
    "news": "news digest",
    "expenses": "expense logger",
    "reading": "read-it-later",
}


def missing_settings(cfg):
    """For each feature, the settings it still needs. A feature is on when that list is empty."""
    def need(*keys):
        return [key for key in keys if not cfg.get_str(key)]

    return {
        "email": need("EMAIL_DIGEST_TIME", "GEMINI_API_KEY", *GOOGLE_KEYS),
        "calendar": need("CALENDAR_DIGEST_TIME", *GOOGLE_KEYS),
        "news": need("NEWS_DIGEST_TIME", "RSS_FEEDS", "GEMINI_API_KEY"),
        "expenses": need("SPREADSHEET_ID", "EXPENSES_SHEET", *GOOGLE_KEYS),
        "reading": need("SPREADSHEET_ID", "READING_SHEET", "GEMINI_API_KEY", *GOOGLE_KEYS),
    }


def parse_time(value, key):
    """"08:00" -> (8, 0)."""
    try:
        hour, minute = (int(part) for part in value.split(":"))
        if 0 <= hour < 24 and 0 <= minute < 60:
            return hour, minute
    except ValueError:
        pass
    raise config.ConfigError(f"{key} must be a time like 08:00, not {value!r}")


class Settings:
    """The config file, read once. Raises ConfigError (or TelegramError, for the token) if something is wrong."""

    def __init__(self, cfg, tg=None):
        self.t = messages.Messages(cfg.get_str("LANGUAGE", "en"))
        self.tz = cfg.get_zone()  # None when TIMEZONE is empty: the server's local time
        self.chat_id = cfg.need("TELEGRAM_CHAT_ID")
        if not re.fullmatch(r"-?\d+|@\w+", self.chat_id):
            raise config.ConfigError(f"TELEGRAM_CHAT_ID must be a number, not {self.chat_id!r}")
        self.telegram = tg or telegram.Telegram(cfg.need("TELEGRAM_BOT_TOKEN"))
        self.missing = missing_settings(cfg)
        self.on = {name for name, keys in self.missing.items() if not keys}

        self.google = self.ai = self.sheets = None
        if all(cfg.get_str(key) for key in GOOGLE_KEYS):
            self.google = google.Google(*(cfg.get_str(key) for key in GOOGLE_KEYS))
        if cfg.get_str("GEMINI_API_KEY"):
            self.ai = gemini.Gemini(cfg.get_str("GEMINI_API_KEY"), cfg.get_str("GEMINI_MODEL", "gemini-flash-latest"))
        if self.on & {"expenses", "reading"}:
            self.sheets = google.Sheets(self.google, cfg.get_str("SPREADSHEET_ID"))

        self.times = {name: (cfg.get_str(key), parse_time(cfg.get_str(key), key))
                      for name, key in (("calendar", "CALENDAR_DIGEST_TIME"), ("email", "EMAIL_DIGEST_TIME"),
                                        ("news", "NEWS_DIGEST_TIME")) if name in self.on}
        # Those of a digest that is off are not looked at: a wrong one there must not stop the rest.
        if "calendar" in self.on:
            self.calendar_id = cfg.get_str("CALENDAR_ID", "primary")
            self.work_hours = (parse_time(cfg.get_str("CALENDAR_WORK_START", "09:00"), "CALENDAR_WORK_START"),
                               parse_time(cfg.get_str("CALENDAR_WORK_END", "19:00"), "CALENDAR_WORK_END"))
        if "email" in self.on:
            self.email_query = cfg.get_str("EMAIL_QUERY", DEFAULT_EMAIL_QUERY)
            self.email_limit = min(cfg.get_int("EMAIL_MAX_MESSAGES", 25, 1), 500)  # Gmail gives no more
        self.feeds = cfg.get_list("RSS_FEEDS")
        self.expenses_sheet = cfg.get_str("EXPENSES_SHEET")
        self.currency = cfg.get_str("EXPENSE_CURRENCY", "€")
        self.reading_sheet = cfg.get_str("READING_SHEET")

    def now(self):
        return datetime.now(self.tz) if self.tz else datetime.now().astimezone()


def build(cfg, tg=None, store=None):
    """Turns the config into (scheduler, bot), with only the features that are fully set up."""
    s = Settings(cfg, tg)
    t = s.t

    def send(text):
        s.telegram.send_long(s.chat_id, text, link_preview_options=NO_PREVIEW)

    sched = scheduler.Scheduler(
        s.tz,
        on_failure=lambda name, error: send(t("job_failed", job=t("job_" + name), error=error)),
        on_recovery=lambda name: send(t("job_recovered", job=t("job_" + name))),
        state=store,
    )
    jobs = {
        "calendar": lambda: digests.calendar_digest(s.google, t, s.calendar_id, s.now(), *s.work_hours),
        "email": lambda: digests.email_digest(s.google, s.ai, t, s.email_query, s.email_limit),
        "news": lambda: digests.news_digest(s.feeds, s.ai, t, s.now()),
    }
    for name, (_, at) in s.times.items():
        sched.add(name, scheduler.daily_at(*at), lambda job=jobs[name]: send(job()))

    undo = Undo(s.sheets, t, store) if s.sheets else None
    expenses = reading = None
    if "expenses" in s.on:
        expenses = Expenses(s.sheets, s.expenses_sheet, t, s.now, s.currency, undo)
    if "reading" in s.on:
        reading = ReadItLater(s.sheets, s.reading_sheet, s.ai, t, s.now, undo=undo)

    for name, label in FEATURES.items():
        if name not in s.on:
            log.info("%s: off (not set: %s)", label, ", ".join(s.missing[name]))
        elif name in s.times:
            log.info("%s: on, every day at %s", label, s.times[name][0])
        else:
            log.info("%s: on", label)
    if not s.on:
        log.warning("No feature is set up: fill in the config file (see the README)")

    daily = [(name, value) for name, (value, _) in s.times.items()]
    return sched, Bot(s.telegram, s.chat_id, t, expenses, reading, daily, store, undo)


def state_folder():
    return os.environ.get("STATE_DIRECTORY", "/var/lib/personal-assistant")


# --check -----------------------------------------------------------------------------------------------

def run_check(path):
    """Returns the exit code."""
    checks, found = check.Check("Personal assistant", path), {}

    def settings():
        cfg = config.load(path)
        found["settings"] = Settings(cfg)
        check.settings(checks, cfg, EXAMPLE)
        return "valid"

    if not checks.run("Settings", settings):
        return checks.finish()
    s = found["settings"]
    checks.run("Telegram", lambda: check.telegram(s.telegram, s.chat_id))
    checks.run("State", lambda: check.folder(state_folder()))
    checks.run("Gemini", lambda: gemini_model(s.ai))
    google_works = checks.run("Google", lambda: google_account(s.google))

    tests = {"email": check_email, "calendar": check_calendar, "news": check_news,
             "expenses": lambda s: check_tab(s, s.expenses_sheet), "reading": lambda s: check_tab(s, s.reading_sheet)}
    for name, label in FEATURES.items():
        if name not in s.on:
            checks.line("off", label.capitalize(), "not set: " + ", ".join(s.missing[name]))
        elif name == "news" or google_works:
            checks.run(label.capitalize(), lambda: tests[name](s))
    if "news" in s.on:
        for url in s.feeds:
            checks.run("Feed " + digests.feed_name(url), lambda: check_feed(url, s.now()))
    return checks.finish()


def gemini_model(ai):
    if ai is None:
        raise check.Off("GEMINI_API_KEY is empty")
    return ai.model_name()


def google_account(api):
    if api is None:
        raise check.Off("GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET and GOOGLE_REFRESH_TOKEN are not all set")
    api.access_token()
    return "the refresh token works"


def check_email(s):
    found = s.google.get(digests.GMAIL, {"q": s.email_query, "maxResults": s.email_limit}).get("messages", [])
    return f"every day at {s.times['email'][0]}; {len(found)} email(s) match EMAIL_QUERY now"


def check_calendar(s):
    midnight = s.now().replace(hour=0, minute=0, second=0, microsecond=0)
    events = digests.fetch_events(s.google, s.calendar_id, midnight, midnight + timedelta(days=1))
    return f"every day at {s.times['calendar'][0]}; {len(events)} event(s) today in {s.calendar_id}"


def check_news(s):
    return f"every day at {s.times['news'][0]}, from {len(s.feeds)} feed(s)"


def check_feed(url, now):
    items = rss.parse(web.fetch(url, digests.MAX_FEED_BYTES)[0])
    return f"{len(items)} item(s), {sum(rss.is_recent(item, now) for item in items)} of the last 24 h"


def check_tab(s, sheet):
    try:
        return f"{len(s.sheets.rows(sheet))} row(s) in the tab {sheet}, header included"
    except google.GoogleError as e:
        if "Unable to parse range" in str(e):
            raise RuntimeError(f"the spreadsheet has no tab called {sheet!r}") from None
        if e.status == 404:
            raise RuntimeError("that Google account can't open a spreadsheet with this SPREADSHEET_ID") from None
        raise


def main(argv=None):
    path, checking = check.arguments("assistant.py", DEFAULT_CONFIG, argv)
    if checking:
        return run_check(path)
    logging.basicConfig(stream=sys.stdout, level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    try:
        sched, bot = build(config.load(path), store=state.State(os.path.join(state_folder(), "state.json")))
    except (config.ConfigError, telegram.TelegramError) as e:
        log.error("%s", e)
        return config.EXIT_CODE

    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    threads = [threading.Thread(target=run, args=(stop,), name=name, daemon=True)
               for name, run in (("scheduler", sched.loop), ("bot", bot.poll))]
    for thread in threads:
        thread.start()
    log.info("Personal assistant %s running", check.VERSION)
    # If a thread dies, exit with an error so systemd restarts the whole service.
    while not stop.wait(30):
        dead = [thread.name for thread in threads if not thread.is_alive()]
        if dead:
            log.error("Threads stopped: %s; exiting so systemd restarts me", ", ".join(dead))
            return 1
    log.info("Personal assistant stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
