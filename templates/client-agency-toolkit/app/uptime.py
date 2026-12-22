"""Client uptime monitor: checks each site, alerts on Telegram when its status changes and keeps the history.

No response, HTTP >= 500 or a page without the text it should have is "down", HTTP >= 400 is "warning",
anything else is "up". A site that seems to get worse is checked twice more before saying so.

The history is in the state file: how many checks of each day were good, and the outages. To see it:

  sudo python3 /opt/agency-toolkit/app/uptime.py [--days 30]
"""

import argparse
import concurrent.futures
import html
import http.client
import logging
import os
import re
import socket
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from collections import Counter, namedtuple
from datetime import datetime, timedelta
from decimal import Decimal

import files
import messages
from config import ConfigError
from state import State

log = logging.getLogger("uptime")

UP, WARNING, DOWN = "up", "warning", "down"
WORSE = (UP, WARNING, DOWN)
USER_AGENT = "Mozilla/5.0 (compatible; agency-toolkit uptime monitor)"
MAX_WORKERS = 8
MAX_PAGE = 2_000_000
CONFIRM = (10, 30)  # seconds before checking again a site that seems to have got worse
KEEP_DAYS = 92
DAY = 86400

Site = namedtuple("Site", "label url text")
Result = namedtuple("Result", "state status reason")


def missing_settings(settings):
    return [] if settings.get_list("UPTIME_SITES") else ["UPTIME_SITES"]


def parse_sites(settings):
    """UPTIME_SITES: comma-separated "Label|URL" items, or "Label|URL|text that the page must have"
    ("URL" alone uses the URL as the label)."""
    sites = {}
    for item in settings.get_list("UPTIME_SITES"):
        match = re.fullmatch(r"(?:(.*?)\|)?\s*(https?://[^|\s]+)\s*(?:\|(.*))?", item)
        if not match:
            raise ConfigError(f"UPTIME_SITES: {item!r} should look like 'Client A|https://example.com'")
        label, url, text = ((part or "").strip() for part in match.groups())
        sites.setdefault((url, text), Site(label or url, url, text))
    return list(sites.values())


# One check -----------------------------------------------------------------------------------------------

class _Redirects(urllib.request.HTTPRedirectHandler):
    """Also follows a 308, which Python only does since 3.11."""

    def http_error_308(self, req, fp, code, msg, headers):
        return self.http_error_301(req, fp, 301, msg, headers)


def check(site, timeout):
    """Asks for the page once, following its redirects and with the cookies it gets on the way: some pages set one
    and send the browser to the same address."""
    opener = urllib.request.build_opener(_Redirects, urllib.request.HTTPCookieProcessor())
    try:
        req = urllib.request.Request(ascii_url(site.url), headers={"User-Agent": USER_AGENT})
        with opener.open(req, timeout=timeout) as r:
            if site.text and _plain(site.text) not in _plain(_page(r, timeout)):
                return Result(DOWN, r.status, "text missing")
            return Result(UP, r.status, None)
    except urllib.error.HTTPError as e:
        e.close()
        if e.code in (301, 302, 303, 307, 308):  # Python gives up after going round and round
            return Result(DOWN, None, "redirects that lead nowhere")
        return Result(classify(e.code), e.code, f"HTTP {e.code}")
    except (OSError, http.client.HTTPException, ValueError) as e:
        return Result(DOWN, None, str(getattr(e, "reason", e)) or type(e).__name__)


def classify(status):
    if status is None or status >= 500:
        return DOWN
    if status >= 400:
        return WARNING
    return UP


def ascii_url(url):
    """An address with accents, as a browser sends it: https://example.com/España -> …/Espa%C3%B1a"""
    parts = urllib.parse.urlsplit(url)
    host = parts.netloc if parts.netloc.isascii() else parts.netloc.encode("idna").decode()
    return re.sub(r"[^!-~]", lambda m: urllib.parse.quote(m.group()), parts._replace(netloc=host).geturl())


def _page(response, timeout):
    """The text of a page. The timeout is for the whole of it: one that comes drop by drop is as good as down."""
    body, end = b"", time.monotonic() + timeout
    while len(body) < MAX_PAGE:
        piece = response.read1(65536)
        if not piece:
            break
        if time.monotonic() > end:
            raise TimeoutError("timed out")
        body += piece
    if body[:2] == b"\x1f\x8b":  # some servers compress it without being asked to
        try:
            body = zlib.decompressobj(31).decompress(body, MAX_PAGE)
        except zlib.error as e:
            raise ValueError(f"damaged gzip: {e}") from None
    declared = re.search(rb"<meta[^>]+charset\s*=[\s\"']*(?!utf-16)([\w-]+)", body[:4096], re.IGNORECASE)
    # In UTF-16 that could not be read as it is: a page that says so is in UTF-8, as for the browsers.
    charset = response.headers.get_content_charset() or (declared[1].decode() if declared else "utf-8")
    try:
        return body.decode(charset, errors="replace")
    except LookupError:  # a charset that does not exist
        return body.decode(errors="replace")


def _plain(text):
    return " ".join(html.unescape(text).split()).casefold()


def certificate(url, timeout):
    """(when it was issued, when it expires) of the certificate of a site, as timestamps."""
    parts = urllib.parse.urlsplit(ascii_url(url))
    with socket.create_connection((parts.hostname, parts.port or 443), timeout) as raw:
        with ssl.create_default_context().wrap_socket(raw, server_hostname=parts.hostname) as tls:
            found = tls.getpeercert()
    return ssl.cert_time_to_seconds(found["notBefore"]), ssl.cert_time_to_seconds(found["notAfter"])


# The monitor ---------------------------------------------------------------------------------------------

class Monitor:
    """alert(text) sends a Telegram message and online() says whether this server has a connection at all.

    wait(seconds) returns True if the service is stopping. In the state, under "uptime", there is for each
    URL what is known of the site: its status, the last one that was told, the checks of each day as
    [done, failed], and the outages as [start, end, reason].
    """

    def __init__(self, sites, alert, state, texts, tz=None, timeout=10, certificate_days=14, online=lambda: True,
                 wait=time.sleep, check=check, certificate=certificate, clock=time.time):
        self.sites = sites
        self.keys = _keys(sites)
        self.alert = alert
        self.state = state
        self.texts = texts
        self.tz = tz
        self.timeout = timeout
        self.certificate_days = certificate_days
        self.online = online
        self.wait = wait
        self.check = check
        self.certificate = certificate
        self.clock = clock

    def run(self):
        known = {key: _entry(value) for key, value in (self.state.get("uptime") or {}).items()}
        results = self._check(self.sites)
        for seconds in CONFIRM:
            doubtful = [site for site in self.sites if self._worse(results[site], known.get(self.keys[site]))]
            if not doubtful:
                break
            if self.wait(seconds):
                return  # the service is stopping
            results.update(self._check(doubtful))
        silent = [site for site, result in results.items() if result.status is None]
        if silent and not self.online():
            # The others may be on this very server.
            log.warning("%s: no answer, and none from Telegram either: it is this server that has no connection",
                        ", ".join(site.label for site in silent))
            results = {site: result for site, result in results.items() if site not in silent}
            if not results:
                return

        now = self.clock()
        for site, result in results.items():
            self._update(known.setdefault(self.keys[site], _entry(None)), site, result, now)
        self._forget(known, now)
        self._save(known)
        for site in results:
            entry = known[self.keys[site]]
            if entry["told"] != entry["status"]:
                # Written down only once the alert is out: if Telegram fails, the next run tries again.
                self.alert(self.message(site, entry))
                entry["told"] = entry["status"]
                self._save(known)
        self._certificates(results, known, now)

    def _check(self, sites):
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(MAX_WORKERS, len(sites))) as pool:
            return dict(zip(sites, pool.map(lambda site: self.check(site, self.timeout), sites)))

    @staticmethod
    def _worse(result, entry):
        return WORSE.index(result.state) > WORSE.index(entry["status"] if entry else UP)

    def _update(self, entry, site, result, now):
        entry["label"] = site.label
        if result.state != entry["status"]:
            log.info("%s: %s -> %s%s", site.url, entry["status"], result.state,
                     f" ({result.reason})" if result.reason else "")
            if entry["status"] == DOWN and entry["since"]:
                entry["outages"].append([entry["since"], now, entry["reason"]])
            entry.update(status=result.state, since=now, reason=result.reason)
        entry["code"] = result.status
        counts = entry["days"].setdefault(self._day(now), [0, 0])
        counts[0] += 1
        counts[1] += result.state == DOWN

    def _day(self, when):
        return datetime.fromtimestamp(when, self.tz).date().isoformat()

    def _forget(self, known, now):
        """What is too old. A site that is no longer watched goes with the last of its days."""
        oldest, watched = self._day(now - KEEP_DAYS * DAY), set(self.keys.values())
        for key, entry in list(known.items()):
            entry["days"] = {day: counts for day, counts in entry["days"].items() if day >= oldest}
            entry["outages"] = [outage for outage in entry["outages"] if self._day(outage[1]) >= oldest]
            entry["watched"] = key in watched
            if not entry["watched"]:
                entry.update(status=UP, told=UP)
                if not entry["days"]:
                    del known[key]

    def _save(self, known):
        try:
            self.state.set("uptime", known)
        except OSError as e:
            log.error("Could not save the history: %s", e)  # a full disk must not stop the alerts

    def message(self, site, entry):
        key, after = "site_recovered", ""
        if entry["status"] == WARNING:
            key = "site_warning"
        elif entry["status"] == DOWN:
            code = entry["code"]
            key = "site_unreachable" if code is None else "site_down" if code >= 500 else "site_no_text"
        elif entry["told"] == DOWN and entry["outages"]:
            start, end, _ = entry["outages"][-1]
            after = self.texts["after"].format(duration=messages.duration(end - start, self.texts))
        return self.texts[key].format(label=site.label, url=site.url, text=site.text, status=entry["code"],
                                      reason=entry["reason"], after=after)

    def _certificates(self, sites, known, now):
        """Twice a day. A certificate about to expire is one that is not being renewed: it is said once with
        certificate_days left (or a third of its life, for the short ones), and again near the end."""
        for site in sites:
            entry = known[self.keys[site]]
            if (not self.certificate_days or entry["status"] == DOWN or not site.url.startswith("https:")
                    or now - entry.get("certificate_seen", 0) < DAY / 2):
                continue
            try:
                issued, expires = self.certificate(site.url, self.timeout)
            except (OSError, ValueError) as e:
                log.info("%s: could not read its certificate: %s", site.url, e)
                continue
            limit = min(self.certificate_days * DAY, (expires - issued) / 3)
            left = expires - now
            stage = 0 if left >= limit else 1 if left >= limit / 4 else 2
            before = entry.get("certificate") or [0, 0]  # [when it expires, the stage that was told]
            if stage > (before[1] if before[0] == expires else 0):
                self.alert(self.texts["certificate"].format(
                    label=site.label, url=site.url, duration=messages.duration(left, self.texts),
                    date=datetime.fromtimestamp(expires, self.tz).strftime(self.texts["date_format"])))
            entry.update(certificate=[expires, stage], certificate_seen=now)
            self._save(known)


def _keys(sites):
    """What each site is called in the state: its address, so its history goes on if you give it a text to look
    for. Only an address that is there more than once, with several texts, has the text in its name."""
    times = Counter(site.url for site in sites)
    return {site: f"{site.url}|{site.text}" if site.text and times[site.url] > 1 else site.url for site in sites}


def _entry(value):
    """What the state has for a site. Before 1.1.0 it was only the status."""
    if isinstance(value, str):
        value = {"status": value, "told": value}
    return {"status": UP, "told": UP, "since": None, "reason": None, "code": None, "days": {}, "outages": [],
            **(value or {})}


# The history ---------------------------------------------------------------------------------------------

class History:
    """Availability of the sites from what the monitor keeps in the state."""

    def __init__(self, state, texts, tz=None, clock=time.time):
        self.state = state
        self.texts = texts
        self.tz = tz
        self.clock = clock

    def sites(self):
        """What is known of each site, in the order they were added. Also of the ones no longer watched, while
        their days last."""
        return [entry for entry in map(_entry, (self.state.get("uptime") or {}).values()) if entry.get("label")]

    def availability(self, entry, start, end):
        """(percentage of good checks, [outages]) from one day to another, both included. The percentage is
        None if there were no checks."""
        done = failed = 0
        for day, counts in entry["days"].items():
            if start.isoformat() <= day <= end.isoformat():
                done += counts[0]
                failed += counts[1]
        first, after = (self._midnight(day) for day in (start, end + timedelta(days=1)))
        outages = list(entry["outages"])
        if entry["status"] == DOWN and entry["since"]:
            outages.append([entry["since"], self.clock(), entry["reason"]])
        outages = [[max(a, first), min(b, after), why] for a, b, why in outages if a < after and b > first]
        return Decimal(100 * (done - failed)) / done if done else None, outages

    def _midnight(self, day):
        return datetime(day.year, day.month, day.day, tzinfo=self.tz).timestamp()

    def describe(self, entry, start, end, quiet=""):
        """("99.98%", "1 outage, 12 min"). quiet is what to say when there were no outages."""
        value, outages = self.availability(entry, start, end)
        if value is None:
            return self.texts["no_checks"], ""
        total = messages.duration(sum(b - a for a, b, _ in outages), self.texts)
        key = "outage" if len(outages) == 1 else "outages"
        return (messages.percent(value, self.texts),
                self.texts[key].format(count=len(outages), duration=total) if outages else quiet)

    def summary(self, today):
        """The last 7 days, up to yesterday, of every site, with its last 30."""
        end = today - timedelta(days=1)
        start = today - timedelta(days=7)
        shown = [day.strftime(self.texts["date_format"]) for day in (start, end)]
        lines = [self.texts["summary_title"].format(start=shown[0], end=shown[1]), ""]
        for entry in self.sites():
            if not entry.get("watched"):
                continue
            week, outages = self.describe(entry, start, end)
            month, _ = self.describe(entry, today - timedelta(days=30), end)
            mark = "⛔" if entry["status"] == DOWN else "⚠️" if outages else "✅"
            parts = [f"{mark} {entry['label']}: {week}", outages, self.texts["summary_month"].format(percent=month)]
            lines.append(" · ".join(part for part in parts if part))
        return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Availability of the sites, and their outages.")
    parser.add_argument("--days", type=int, default=30, help=f"how many days, up to {KEEP_DAYS} (default 30)")
    parser.add_argument("--config", default=files.DEFAULT_CONFIG, help=f"config file (default {files.DEFAULT_CONFIG})")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    try:
        settings = files.load(args.config)
        texts, tz = messages.load(settings.get_str("LANGUAGE", "en")), settings.get_zone()
    except ConfigError as e:
        log.error("%s", e)
        return 1
    path = os.path.join(files.state_dir(), "state.json")
    if not os.access(path, os.R_OK):
        log.error("Can't read %s: run this with sudo, once the service has been running", path)
        return 1
    files.step_down(files.state_dir(), settings)
    history = History(State(path), texts, tz)
    today = datetime.now(tz).date()
    start = today - timedelta(days=max(1, min(args.days, KEEP_DAYS)) - 1)
    print(f"{texts['availability']}: {start} – {today}\n")
    found = []
    for entry in history.sites():
        value, outages = history.describe(entry, start, today, texts["no_outages"])
        print(f"  {value:>8}  {entry['label']}" + (f" ({outages})" if outages else ""))
        found += [(a, b, entry["label"], why) for a, b, why in history.availability(entry, start, today)[1]]
    if found:
        print()
    for a, b, label, why in sorted(found):
        when = datetime.fromtimestamp(a, tz).strftime("%Y-%m-%d %H:%M")
        print(f"  {when}  {label}: {messages.duration(b - a, texts)} ({why})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
