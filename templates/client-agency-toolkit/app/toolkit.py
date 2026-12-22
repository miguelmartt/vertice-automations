"""Agency toolkit: watches client sites (Telegram alerts and a weekly summary), emails each client a weekly
analytics report and sends the recurring invoices.

systemd starts it as the agency-toolkit user:
    python3 toolkit.py /etc/agency-toolkit/agency-toolkit.env
With --check it tries the settings and every connection, sends nothing, and exits.

Each feature stays off until its settings are filled in. There are also three commands to use by hand:
invoice.py, report.py and uptime.py.
"""

import logging
import os
import re
import signal
import sys
import threading
import time
from datetime import date, datetime, timedelta

import billing
import check
import config
import files
import gotenberg
import mailer
import messages
import recurring
import report
import scheduler
import telegram
import uptime
from issued import Issued
from state import State

log = logging.getLogger("toolkit")

EXAMPLE = os.path.join(files.APP, "..", "agency-toolkit.env.example")
CLIENT_EXAMPLE = os.path.join(files.APP, "..", "report.env.example")


def telegram_missing(settings):
    return [key for key in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID") if not settings.get_str(key)]


def features(settings):
    """What each feature still needs, {feature: [missing settings]}. An empty list means it is on."""
    return {
        "uptime": uptime.missing_settings(settings) + telegram_missing(settings),
        "report": report.missing_settings(settings) + mailer.missing_settings(settings),
        "invoices": billing.missing_settings(settings) + mailer.missing_settings(settings),
    }


class Setup:
    """The settings, read once. Raises ConfigError (or TelegramError, for the token) if something is wrong."""

    def __init__(self, cfg, tg=None):
        self.cfg = cfg
        self.texts = messages.load(cfg.get_str("LANGUAGE", "en"))
        self.tz = cfg.get_zone()  # None when TIMEZONE is empty: the server's local time
        self.missing = features(cfg)

        self.telegram, self.chat_id = None, cfg.get_str("TELEGRAM_CHAT_ID")
        if self.chat_id and not re.fullmatch(r"-?\d+|@\w+", self.chat_id):
            raise config.ConfigError(f"TELEGRAM_CHAT_ID must be a number, not {self.chat_id!r}")
        if not telegram_missing(cfg):
            self.telegram = tg or telegram.Telegram(cfg.get_str("TELEGRAM_BOT_TOKEN"))

        self.sites = [] if self.missing["uptime"] else uptime.parse_sites(cfg)
        self.minutes = cfg.get_int("UPTIME_INTERVAL_MINUTES", 5, 1, 1440)
        self.timeout = cfg.get_int("UPTIME_TIMEOUT_SECONDS", 10, 1, 120)
        self.certificate_days = cfg.get_int("UPTIME_CERT_DAYS", 14, 0, 365)
        day = cfg.get_str("UPTIME_SUMMARY_DAY")
        self.summary_day = report.weekday(day, "UPTIME_SUMMARY_DAY") if day and self.sites else None
        self.report_time = report.clock(cfg.get_str("REPORT_TIME", "09:00"), "REPORT_TIME")
        self.invoice_time = report.clock(cfg.get_str("INVOICE_TIME", "09:00"), "INVOICE_TIME")
        if not mailer.missing_settings(cfg):
            mailer.security(cfg)
            mailer.sender(cfg)
            mailer.recipients(cfg, "INVOICE_COPY_TO")

        # [(name, settings, when)]. The one of the main settings has no name.
        self.reports = [] if self.missing["report"] else [("", cfg, self._report(cfg))]
        for name, settings in report.clients(cfg):
            try:
                missing = report.missing_settings(settings) + mailer.missing_settings(settings)
                if missing:
                    raise config.ConfigError(f"set {', '.join(missing)}")
                self.reports.append((name, settings, self._report(settings)))
            except config.ConfigError as e:
                raise config.ConfigError(f"reports/{name}.env: {e}") from None

    def _report(self, settings):
        """When a report goes out, once it is sure that nothing in its settings is wrong."""
        weekday, hour, minute = report.schedule(settings)
        report.period(date.today(), settings.get_int("REPORT_DAYS", 7))
        report.language(settings)
        mailer.security(settings)
        mailer.sender(settings)
        mailer.recipients(settings, "REPORT_TO")
        watched = [site.label.lower() for site in self.sites]
        for label in settings.get_list("REPORT_UPTIME"):
            if label.lower() not in watched:
                raise config.ConfigError(f"REPORT_UPTIME: no site called {label!r} is being watched (UPTIME_SITES)")
        return scheduler.daily_at(hour, minute, weekday)

    def now(self):
        return datetime.now(self.tz)

    def job(self, name):
        """What a job is called in the messages."""
        kind, _, client = name.partition(":")
        return self.texts["job_report_of"].format(name=client) if client else self.texts["job_" + kind]

    def online(self):
        """Whether this server has a connection: Telegram answers, even if it is to complain."""
        try:
            self.telegram.call("getMe")
        except telegram.TelegramError as e:
            return e.status is not None
        return True


def shown(when):
    """Mon at 09:00"""
    return f"{report.DAYS[when.weekday].capitalize()} at {when.hour:02d}:{when.minute:02d}"


def build(cfg, store, tg=None, wait=time.sleep):
    """The scheduler with the jobs that are on. Raises ConfigError if a setting is wrong."""
    s = Setup(cfg, tg)
    texts = s.texts

    def say(text):
        s.telegram.send_long(s.chat_id, text, link_preview_options={"is_disabled": True})

    on_failure = on_recovery = None
    if s.telegram:
        def on_failure(name, error):
            say(texts["job_failed"].format(job=s.job(name), error=str(error)[:500]))

        def on_recovery(name):
            say(texts["job_recovered"].format(job=s.job(name)))

    jobs = scheduler.Scheduler(s.tz, on_failure, on_recovery, store)
    tell = say if s.telegram else lambda text: log.warning("%s", text)

    if s.missing["uptime"]:
        log.info("Uptime monitor: off (set %s)", ", ".join(s.missing["uptime"]))
    else:
        monitor = uptime.Monitor(s.sites, say, store, texts, tz=s.tz, timeout=s.timeout,
                                 certificate_days=s.certificate_days, online=s.online, wait=wait)
        jobs.add("uptime", scheduler.every(s.minutes * 60), monitor.run)
        log.info("Uptime monitor: on (%d site(s), every %d min)", len(s.sites), s.minutes)
        if s.summary_day is not None:
            history = uptime.History(store, texts, s.tz)
            when = scheduler.daily_at(*s.report_time, s.summary_day)
            jobs.add("summary", when, lambda: say(history.summary(when.last(s.now()).date())))
            log.info("Availability summary: on (%s)", shown(when))

    if s.missing["report"]:
        log.info("Weekly report: off (set %s)", ", ".join(s.missing["report"]))
    for name, settings, when in s.reports:
        job = "report" + (name and ":" + name)

        def maybe(to, until, job=job, name=name):
            command = files.command("report.py", *(["--client", name] if name else []), "--until", until, "--to", to)
            tell(texts["report_maybe"].format(job=s.job(job), to=to, command=command))

        # The report is about the days before its time, even if it could only be sent later.
        jobs.add(job, when, lambda name=name, settings=settings, when=when, maybe=maybe:
                 report.send_scheduled(settings, name, when.last(s.now()), store, maybe))
        log.info("Weekly report%s: on (%s, %s, to %s)", name and f" of {name}", report.provider(settings), shown(when),
                 mailer.listed(mailer.recipients(settings, "REPORT_TO")))

    waiting = recurring.in_folder(cfg)
    if s.missing["invoices"]:
        log.info("Invoices (invoice.py): off (set %s)", ", ".join(s.missing["invoices"]))
        if waiting:
            log.warning("%d recurring invoice(s) will not go out until invoices are on", len(waiting))
    else:
        invoices = recurring.Recurring(cfg, store, Issued(files.state_dir()), tell, s.now)
        jobs.add("recurring", scheduler.daily_at(*s.invoice_time), invoices.run)
        log.info("Invoices (invoice.py): ready, and %d recurring one(s), every day at %02d:%02d", len(waiting),
                 *s.invoice_time)

    if not s.telegram:
        log.info("Telegram: off, job failures are only logged (set %s)", ", ".join(telegram_missing(cfg)))
    if not jobs.jobs:
        log.warning("No scheduled feature is on: fill in the config file and restart the service")
    return jobs


# --check -----------------------------------------------------------------------------------------------

def run_check(path):
    """Returns the exit code."""
    checks, found = check.Check("Agency toolkit", path), {}

    def settings():
        cfg = files.load(path)
        found["setup"] = Setup(cfg)
        check.settings(checks, cfg, EXAMPLE)
        return "valid"

    if not checks.run("Settings", settings):
        return checks.finish()
    s = found["setup"]
    checks.run("Telegram", lambda: check_telegram(s))
    checks.run("State", lambda: check.folder(files.state_dir()))

    if s.missing["uptime"]:
        checks.line("off", "Uptime monitor", "not set: " + ", ".join(s.missing["uptime"]))
    for site in s.sites:
        checks.run(f"Site {site.label}", lambda: check_site(s, site))

    checks.run("SMTP", lambda: check_smtp(s.cfg))
    if s.missing["report"]:
        checks.line("off", "Weekly report", "not set: " + ", ".join(s.missing["report"]))
    for name, settings, when in s.reports:
        of = name and f" of {name}"
        if name:
            check.settings(checks, settings.own, CLIENT_EXAMPLE)
            if any(key.startswith("SMTP_") for key in settings.own):
                checks.run("SMTP" + of, lambda: mailer.check(settings))
        checks.run("Weekly report" + of, lambda: check_report(s, settings, when))

    checks.run("Gotenberg", lambda: check_gotenberg(s.cfg))
    issued = Issued(files.state_dir())
    for name, path in recurring.in_folder(s.cfg):
        checks.run(f"Recurring invoice {name}", lambda: check_recurring(s, issued, path))
    return checks.finish()


def check_telegram(s):
    if not s.telegram:
        raise check.Off("not set: " + ", ".join(telegram_missing(s.cfg)))
    return check.telegram(s.telegram, s.chat_id)


def check_site(s, site):
    start = time.monotonic()
    result = uptime.check(site, s.timeout)
    seconds = time.monotonic() - start
    if result.state != uptime.UP:
        raise RuntimeError(f"{site.url}: {result.reason}")
    text = f"HTTP {result.status} in {seconds:.1f} s"
    if site.url.startswith("https:"):
        _, expires = uptime.certificate(site.url, s.timeout)
        text += f", certificate until {datetime.fromtimestamp(expires, s.tz).date()}"
    return text


def check_smtp(cfg):
    missing = mailer.missing_settings(cfg)
    if missing:
        raise check.Off("not set: " + ", ".join(missing))
    return mailer.check(cfg)


def check_report(s, settings, when):
    now = s.now()
    start, end = report.period(now.date(), settings.get_int("REPORT_DAYS", 7))
    visitors = report.fetch(settings, start, end, now.tzinfo)["visitors"]
    source = report.PROVIDERS[report.provider(settings)]
    return (f"{shown(when)}, to {mailer.listed(mailer.recipients(settings, 'REPORT_TO'))}; "
            f"{source} says {visitors:.0f} visitor(s) from {start} to {end}")


def check_gotenberg(cfg):
    if billing.missing_settings(cfg):
        raise check.Off("GOTENBERG_URL is empty")
    return gotenberg.check(cfg.get_str("GOTENBERG_URL"))


def check_recurring(s, issued, path):
    data = recurring.load(path)
    day = recurring.next_date(data, s.now().date() - timedelta(days=1))
    if day is None:
        raise check.Off("it has no more dates")
    texts = billing.language(s.cfg, data)
    ready = billing.prepare(data, texts, issued, day)
    billing.render(ready, texts, files.template(s.cfg, "invoice_template.html"))
    to = mailer.listed(billing.recipients(billing.text(ready, "client_email", required=True)))
    if s.missing["invoices"]:
        raise RuntimeError("it will not go out: set " + ", ".join(s.missing["invoices"]))
    return f"{day}, {billing.total(ready, texts)} to {to}"


def main(argv=None):
    path, checking = check.arguments("toolkit.py", files.DEFAULT_CONFIG, argv)
    if checking:
        return run_check(path)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    stop = threading.Event()
    try:
        jobs = build(files.load(path), State(os.path.join(files.state_dir(), "state.json")), wait=stop.wait)
    except (config.ConfigError, telegram.TelegramError) as e:
        log.error("%s", e)
        return config.EXIT_CODE

    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    log.info("Agency toolkit %s running", check.VERSION)
    jobs.loop(stop)
    log.info("Stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
