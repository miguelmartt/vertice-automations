"""UptimeRobot webhook: forwards its alerts (down, up, about to expire) to Telegram.

Listens on 127.0.0.1 only; put nginx (or any reverse proxy) in front for HTTPS. A request only counts
if it carries WEBHOOK_TOKEN, as the "token" field of its JSON body or query string, or in an
X-Webhook-Token header. Any other path, any GET and a missing or wrong token all get the same 404,
and nothing is sent. At most MAX_PER_MINUTE alerts a minute reach Telegram; the ones over it are
counted and summed up in a single message, so a flood can't push the bot into Telegram's own limits.

UptimeRobot delivers each alert only once, so an alert is taken as soon as it arrives and sent from a
queue, where it waits if Telegram can't be reached.
"""

import hmac
import json
import logging
import queue
import re
import threading
import time
import urllib.parse
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import fmt
from fmt import esc
from messages import t

log = logging.getLogger("uptimerobot")
MAX_BODY = 65536
MAX_FIELDS = 100
MAX_VALUE = 500  # characters of each field that reach the message
MAX_PER_MINUTE = 20
MAX_WAITING = 200
MIN_TOKEN = 16
TIMEOUT = 10  # seconds a client gets to send its request; a stalled one is dropped
WAITS = (30, 2 * 60, 10 * 60, 30 * 60, 60 * 60)  # seconds before trying again an alert Telegram did not take
LENGTH = re.compile(r"[0-9]{1,10}")
TIMESTAMP = re.compile(r"[0-9]{9,11}")


def server(telegram, chat_id, port, path, token, clock, per_minute=MAX_PER_MINUTE):
    """clock: callable → the current local time. Raises OSError if the port is taken."""
    if len(token) < MIN_TOKEN:
        raise ValueError(f"the webhook token must have at least {MIN_TOKEN} characters")
    path = "/" + path.strip("/")
    expected = token.encode()

    class Webhook(BaseHTTPRequestHandler):
        timeout = TIMEOUT

        def do_POST(self):
            length = self.headers.get("Content-Length", "").strip()
            known = LENGTH.fullmatch(length)  # not if it is missing, negative or not a number (a chunked body)
            # Read even if it is of no use: closing with it unread can cut the connection before the answer.
            body = self.rfile.read(int(length)) if known and int(length) <= MAX_BODY else None
            url = urllib.parse.urlsplit(self.path)
            if url.path.rstrip("/") != path:
                return self.reply(404)
            if body is None:
                return self.reply(413 if known else 400)
            data = fields(url.query, body)
            given = self.headers.get("X-Webhook-Token") or data.pop("token", "")
            if not hmac.compare_digest(str(given).encode("utf-8", "surrogatepass"), expected):
                return self.reply(404)
            if flood.allow():  # the others are counted for the summary
                outbox.add(alert(data, clock()))
            self.reply(200)

        def do_GET(self):
            self.reply(404)

        def reply(self, code):
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"ok": code == 200}).encode())

        def log_message(self, *args):
            pass  # no per-request log: bots crawling the domain would fill it with 404s

    httpd = ThreadingHTTPServer(("127.0.0.1", port), Webhook)
    outbox = httpd.outbox = Outbox(lambda text: telegram.send(chat_id, text, html=True))
    flood = httpd.flood = Flood(per_minute, lambda n: outbox.add(t("external_flood", n=n, limit=per_minute)))
    return httpd


def fields(query, raw):
    """The alert as a dict: UptimeRobot can send it as JSON, as a form or in the query string."""
    data = form(query)
    try:
        body = json.loads(raw or b"{}")
    except (ValueError, RecursionError):  # not JSON (a form, then), or nested deep enough to exhaust the stack
        body = form(raw.decode(errors="replace"))
    if isinstance(body, dict):
        data.update(body)
    return data


def form(text):
    try:
        return dict(urllib.parse.parse_qsl(text, max_num_fields=MAX_FIELDS))
    except ValueError:
        return {}


class Outbox:
    """Sends the messages in order, from its own thread. While Telegram does not take one, the rest wait
    behind it: an "up" must never arrive before its "down"."""

    def __init__(self, send, waits=WAITS):
        self.send, self.waits = send, waits
        self.waiting = queue.Queue(MAX_WAITING)
        threading.Thread(target=self.run, name="outbox", daemon=True).start()

    def add(self, text):
        try:
            self.waiting.put_nowait(text)
        except queue.Full:
            log.error("Too many alerts waiting for Telegram: this one is lost")

    def run(self):
        while True:
            text = self.waiting.get()
            self.deliver(text)
            self.waiting.task_done()

    def deliver(self, text):
        for wait in (*self.waits, None):
            try:
                self.send(text)
                log.info("UptimeRobot alert forwarded")
                return
            except Exception as e:
                # 400: Telegram does not want this one, now or later, and the ones behind it are waiting.
                if wait is None or getattr(e, "status", None) == 400:
                    log.error("Could not forward an UptimeRobot alert: %s", e)
                    return
                log.warning("Could not forward an UptimeRobot alert, trying again in %d s: %s", wait, e)
            time.sleep(wait)


class Flood:
    """Lets `limit` alerts a minute through. The rest are dropped and counted, and when that minute
    is over, report(count) is called once."""

    def __init__(self, limit, report, window=60.0, clock=time.monotonic):
        self.limit, self.report, self.window, self.clock = limit, report, window, clock
        self.lock = threading.Lock()
        self.start, self.count, self.dropped = None, 0, 0

    def allow(self):
        with self.lock:
            now = self.clock()
            if self.start is None or now - self.start >= self.window:
                self.start, self.count = now, 0
            self.count += 1
            if self.count <= self.limit:
                return True
            self.dropped += 1
            first, wait = self.dropped == 1, self.start + self.window - now
        if first:
            timer = threading.Timer(max(wait, 0), self.flush)
            timer.daemon = True
            timer.start()
        return False

    def flush(self):
        with self.lock:
            dropped, self.dropped = self.dropped, 0
        if not dropped:
            return
        log.warning("Dropped %d UptimeRobot alerts over the limit of %d a minute", dropped, self.limit)
        self.report(dropped)


def value(b, *names):
    """The first of these fields that says something. A variable that does not apply to an alert can
    arrive as it was written, *alertDuration*, and that says nothing."""
    for name in names:
        text = "" if b.get(name) is None else str(b[name]).strip()
        if text and not text[0] == text[-1] == "*":
            return text[:MAX_VALUE]
    return ""


def moment(text, now):
    """A Unix timestamp as «today at 09:31». Anything else, as it came."""
    if TIMESTAMP.fullmatch(text):
        return fmt.day(datetime.fromtimestamp(int(text), now.tzinfo), now)
    return text


def alert(b, now):
    """The message for an alert. alertType: 1 down, 2 up, 3 a certificate or a domain about to expire."""
    kind = value(b, "alertType", "alertTypeFriendlyName").lower()
    extra = []
    if kind == "1" or "down" in kind:
        title = t("external_down")
    elif kind in ("2", "up"):
        title = t("external_up")
        lasted = value(b, "alertDuration")
        if LENGTH.fullmatch(lasted):
            extra.append(t("external_lasted", d=fmt.duration(int(lasted))))
    elif kind == "3" or "expir" in kind or "ssl" in kind or "domain" in kind:
        title = t("external_expiry")
        days, date = value(b, "sslExpiryDaysLeft"), value(b, "sslExpiryDate")
        domain = value(b, "domainExpireDate")
        if days:
            extra.append(t("external_ssl", days=esc(days)))
        elif date:
            extra.append(t("external_ssl_date", date=esc(moment(date, now))))
        if domain:
            extra.append(t("external_domain", date=esc(moment(domain, now))))
    else:
        title = t("external_notice", kind=esc(value(b, "alertTypeFriendlyName", "alertType") or "?"))
    lines = [
        t("external_monitor", value=esc(value(b, "monitor", "monitorFriendlyName") or "?")),
        t("external_url", value=esc(value(b, "url", "monitorURL") or "?")),
        t("external_details", value=esc(value(b, "details", "alertDetails") or "—")),
    ]
    when = value(b, "datetime", "alertDateTime")
    return "\n".join([title] + [f"• {line}" for line in lines + extra]
                     + (["", f"<i>🕒 {esc(moment(when, now))}</i>"] if when else []))
