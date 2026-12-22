"""VertiGuard: watches a VPS and reports on Telegram, through one bot.

One process, up to three threads:
  alerts       scheduled checks that alert on changes, and the daily report
  bot          commands, the button panel and questions to Gemini (unless COMMANDS=off)
  uptimerobot  the UptimeRobot webhook (only if WEBHOOK_PORT and WEBHOOK_TOKEN are set)

systemd starts it as the vertiguard user: python3 vertiguard.py /etc/vertiguard/vertiguard.env
With --check it tries the settings, the probes and every connection, sends nothing, and exits.
"""

import http.client
import logging
import os
import re
import signal
import socket
import sys
import threading
from datetime import datetime

import check
import config
import messages
import panels
import probes
import uptimerobot
from alerts import Alerts
from bot import Bot
from fmt import esc
from gemini import Gemini
from messages import t
from scheduler import Scheduler
from snapshot import PROBES, Snapshot
from state import State
from telegram import Telegram, TelegramError, plain

log = logging.getLogger("vertiguard")
HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_CONFIG = "/etc/vertiguard/vertiguard.env"
EXAMPLE = os.path.join(HERE, "..", "vertiguard.env.example")
OTHER_KEYS = ("ALERTS_BOT_TOKEN", "DEVOPS_BOT_TOKEN", "PROBES_DIR", "STATE_DIR")  # the old names, and the tests' own


class Settings:
    """The config file, read once. Raises ConfigError (or TelegramError, for the token) if something is wrong."""

    def __init__(self, cfg):
        messages.set_language(cfg.get_str("LANGUAGE", "en"))
        self.tz = cfg.get_zone(default="UTC")
        self.chat_id = cfg.need_int("TELEGRAM_CHAT_ID")
        token = cfg.get_str("BOT_TOKEN") or cfg.get_str("ALERTS_BOT_TOKEN")  # ALERTS_BOT_TOKEN: the first release's name
        if not token:
            raise config.ConfigError("BOT_TOKEN is not set in the config file")
        self.telegram = Telegram(token)
        self.probes = probes.Probes(cfg.get_str("PROBES_DIR", probes.DIRECTORY))
        self.snapshot = Snapshot(self.probes)
        self.state_dir = cfg.get_str("STATE_DIR", "/var/lib/vertiguard")

        self.server = cfg.get_str("SERVER_NAME") or socket.gethostname().split(".")[0]
        self.resource_pct = cfg.get_int("RESOURCE_ALERT_PCT", 80, 1)
        self.ssl_days = cfg.get_int("SSL_ALERT_DAYS", 15, 0)
        self.backup_hour = cfg.get_int("BACKUP_CHECK_HOUR", 6, 0, 23)
        off = cfg.get_str("REPORT_HOUR").lower() == "off"
        self.report_hour = None if off else cfg.get_int("REPORT_HOUR", 9, 0, 23)
        self.commands = cfg.get_str("COMMANDS", "on").lower() != "off"
        self.heartbeat = cfg.get_str("HEARTBEAT_URL")
        if self.heartbeat and not re.fullmatch(r"https?://[^\s/]+\S*", self.heartbeat):
            raise config.ConfigError("HEARTBEAT_URL must be a whole address: https://…")

        key = cfg.get_str("GEMINI_API_KEY")
        self.gemini = Gemini(key, cfg.get_str("GEMINI_MODEL", "gemini-flash-latest")) if key else None
        self.webhook_port = cfg.get_int("WEBHOOK_PORT", None, 0, 65535)
        self.webhook_path = cfg.get_str("WEBHOOK_PATH", "/webhook/uptimerobot")
        self.webhook_token = cfg.get_str("WEBHOOK_TOKEN")

    def now(self):
        return datetime.now(self.tz)

    def context(self):
        return panels.Context(self.server, self.now(), self.resource_pct, self.ssl_days, self.backup_hour)


def build(cfg):
    """Turns the config into the threads to run. Separate from main() so it can be tested."""
    s = Settings(cfg)
    tg, chat_id = s.telegram, s.chat_id
    state = State(os.path.join(s.state_dir, "state.json"))
    alerts = Alerts(tg, chat_id, state, s.snapshot, s.context, buttons=s.commands,
                    alive=os.path.join(s.state_dir, "alive"), heartbeat=s.heartbeat)
    scheduler = Scheduler(
        s.tz,
        on_failure=lambda job, e: tg.send(chat_id, t("job_failed", job=t("job_" + job), error=esc(str(e)[:300])), html=True),
        on_recovery=lambda job: tg.send(chat_id, t("job_recovered", job=t("job_" + job)), html=True),
        state=state,
    )
    for name, when, job in alerts.jobs(s.report_hour, s.backup_hour):
        scheduler.add(name, when, job)

    parts = {"alerts": (scheduler.loop, True)}
    if s.commands:
        parts["bot"] = (Bot(tg, chat_id, s.snapshot, s.probes, s.context, s.gemini, s.report_hour, state).loop, True)
    webhook = None
    if s.webhook_port is not None:
        if len(s.webhook_token) < uptimerobot.MIN_TOKEN:
            # Without a secret, anyone who finds the URL could send messages to your chat.
            log.error("The UptimeRobot webhook stays off: WEBHOOK_TOKEN is empty or shorter than %d characters "
                      "(make one with: openssl rand -hex 32)", uptimerobot.MIN_TOKEN)
        else:
            try:
                webhook = uptimerobot.server(tg, chat_id, s.webhook_port, s.webhook_path, s.webhook_token, s.now)
                parts["uptimerobot"] = (webhook.serve_forever, False)
            except OSError as e:  # another program has the port: no reason to stop watching the server
                log.error("The UptimeRobot webhook stays off: port %d: %s", s.webhook_port, e.strerror or e)
    return parts, webhook


def run_check(path):
    """--check. Returns the exit code."""
    checks, found = check.Check("VertiGuard", path), {}

    def settings():
        cfg = config.load(path)
        found["settings"] = Settings(cfg)
        check.settings(checks, cfg, EXAMPLE, OTHER_KEYS)
        messages.set_language("en")  # the language of the rest of what it prints
        return "valid"

    if not checks.run("Settings", settings):
        return checks.finish()
    s = found["settings"]
    checks.run("Telegram", lambda: check.telegram(s.telegram, s.chat_id))
    checks.run("State", lambda: check.folder(s.state_dir))

    print("       running the probes (the updates can take a minute)…", flush=True)
    data = s.snapshot.read(fresh=True)
    for name in PROBES:
        checks.run(f"Probe {PROBES[name]}", lambda: probe_summary(name, data[name]))
    checks.run("Probe restart_service.sh", lambda: restartable(s.probes))
    bad, warn = panels.assess({k: v for k, v in data.items() if "error" not in v}, s.context())
    for line in bad + warn:
        checks.warn("Server", plain(line))

    checks.run("Gemini", lambda: gemini_model(s.gemini))
    checks.run("UptimeRobot webhook", lambda: webhook_port(s))
    checks.run("Heartbeat", lambda: heartbeat(s.heartbeat))
    return checks.finish()


def probe_summary(name, d):
    if "error" in d:
        raise RuntimeError(d["error"])
    if d.get("configured") is False:
        raise check.Off({"backups": "BACKUP_REMOTE is empty", "fail2ban": "fail2ban is not installed",
                         "docker": "Docker is not installed, or is switched off",
                         "updates": "there is no dnf or apt here"}.get(name, "not set up"))
    return {
        "services": lambda: f"{len(d['checks'])} services, containers and websites watched",
        "system": lambda: f"RAM at {round(panels.ram_pct(d))}%, {len(d['disks'])} disk(s) watched",
        "ssl": lambda: f"{len(d['certs'])} certificate(s)",
        "fail2ban": lambda: f"{d['cur_banned']} banned now ({d['jail']})",
        "ssh": lambda: f"{d['accepted']} logins and {d['failed']} failed attempts in 24 h",
        "backups": lambda: f"{len(d['files'])} backup(s) on the remote",
        "docker": lambda: f"{len(d['containers'])} container(s)",
        "updates": lambda: f"{d['updates']} pending, {d['security']} of them security fixes",
    }[name]()


def restartable(run):
    units = run.run("restart_service.sh", "--list")["restartable"]
    if not units:
        raise check.Off("RESTARTABLE is empty")
    return "the bot may restart " + ", ".join(units)


def gemini_model(gemini):
    if gemini is None:
        raise check.Off("GEMINI_API_KEY is empty")
    return gemini.model_name()


def webhook_port(s):
    """The port is free, or it is VertiGuard itself that is already listening there."""
    if s.webhook_port is None:
        raise check.Off("WEBHOOK_PORT is empty")
    if len(s.webhook_token) < uptimerobot.MIN_TOKEN:
        raise RuntimeError(f"it stays off until WEBHOOK_TOKEN has {uptimerobot.MIN_TOKEN} characters or more "
                           "(openssl rand -hex 32)")
    address = f"127.0.0.1:{s.webhook_port}"
    connection = http.client.HTTPConnection("127.0.0.1", s.webhook_port, timeout=5)
    try:
        connection.request("GET", "/")
        answer = connection.getresponse()
        if (answer.status, answer.read(100)) == (404, b'{"ok": false}'):
            return f"already listening on {address}"
    except ConnectionRefusedError:
        return f"{address} is free"
    except (OSError, http.client.HTTPException):
        pass
    finally:
        connection.close()
    raise RuntimeError(f"another program is using {address}: choose another WEBHOOK_PORT")


def heartbeat(url):
    if not url:
        raise check.Off("HEARTBEAT_URL is empty")
    return "set; it is not requested now, only while the service runs"


def main(argv=None):
    path, checking = check.arguments("vertiguard.py", DEFAULT_CONFIG, argv)
    if checking:
        return run_check(path)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s [%(threadName)s] %(message)s", stream=sys.stdout)
    try:
        parts, webhook = build(config.load(path))
    except (config.ConfigError, TelegramError) as e:
        log.error("%s", e)
        return config.EXIT_CODE
    stop = threading.Event()
    threads = [threading.Thread(target=run, args=(stop,) if takes_stop else (), name=name, daemon=True)
               for name, (run, takes_stop) in parts.items()]
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    for thread in threads:
        thread.start()
    log.info("VertiGuard %s running: %s", check.VERSION, ", ".join(parts))
    # If a thread dies, exit with an error so systemd restarts the whole service.
    while not stop.wait(30):
        dead = [th.name for th in threads if not th.is_alive()]
        if dead:
            log.error("Threads stopped: %s; exiting so systemd restarts me", ", ".join(dead))
            return 1
    if webhook:
        webhook.shutdown()
    log.info("VertiGuard stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
