"""Weekly analytics report: visitors, pageviews, top pages and top sources -> HTML email.

The numbers come from the Plausible Stats API (Cloud or self-hosted) or, with
ANALYTICS_PROVIDER=umami, from the Umami API. The service sends it on schedule; to try it by hand:

  python3 report.py [--client acme] [--dry-run] [--config /etc/agency-toolkit/agency-toolkit.env]
  python3 report.py --until 2027-01-03 --to ana@example.com    sends one from before again, only to that address

--client acme is the report of reports/acme.env, next to the config file; without it, the one of the config
file itself. --dry-run prints the HTML to stdout instead of emailing it.
"""

import argparse
import html
import http.client
import json
import logging
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, time, timedelta

import config
import files
import mailer
import messages
import uptime
from state import State

log = logging.getLogger("report")

PROVIDERS = {"plausible": "Plausible", "umami": "Umami"}
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
TOP = 5
TIMEOUT = 30
USER_AGENT = "agency-toolkit weekly report"
# Whose report it is. A file in the reports folder has to say it: it never comes from the main config file.
WHOSE = ("REPORT_TO", "REPORT_SITE_NAME", "REPORT_UPTIME", "PLAUSIBLE_SITE_ID", "UMAMI_WEBSITE_ID")


class ReportError(Exception):
    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


# --- Settings -------------------------------------------------------------------------------------

def clients(settings):
    """[(name, settings)] of the reports of other clients: a file for each one in the "reports" folder next to the
    config file, with whose report it is and whatever is different from the main settings."""
    folder = files.beside(settings, "reports")
    try:
        names = sorted(name for name in os.listdir(folder) if name.endswith(".env"))
    except FileNotFoundError:
        return []
    shared = {key: value for key, value in settings.items() if key not in WHOSE}
    found = []
    for name in names:
        own = config.load(os.path.join(folder, name))
        merged = config.Config({**shared, **own})
        merged.folder, merged.notes, merged.own = settings.folder, own.notes, own
        found.append((name[:-len(".env")], merged))
    return found


def provider(settings):
    name = settings.get_str("ANALYTICS_PROVIDER", "plausible").lower()
    if name not in PROVIDERS:
        raise config.ConfigError(f"ANALYTICS_PROVIDER must be plausible or umami, not {name!r}")
    return name


def missing_settings(settings):
    if settings.get_str("ANALYTICS_PROVIDER", "plausible").lower() == "umami":
        missing = [key for key in ("UMAMI_API_URL", "UMAMI_WEBSITE_ID") if not settings.get_str(key)]
        login = settings.get_str("UMAMI_USERNAME") and settings.get_str("UMAMI_PASSWORD")
        if not settings.get_str("UMAMI_API_KEY") and not login:
            missing.append("UMAMI_API_KEY")
    else:
        missing = [key for key in ("PLAUSIBLE_SITE_ID", "PLAUSIBLE_API_KEY") if not settings.get_str(key)]
    if not settings.get_list("REPORT_TO"):
        missing.append("REPORT_TO")
    return missing


def schedule(settings):
    """(weekday, hour, minute) from REPORT_DAY (monday...) and REPORT_TIME (HH:MM)."""
    return (weekday(settings.get_str("REPORT_DAY", "monday"), "REPORT_DAY"),
            *clock(settings.get_str("REPORT_TIME", "09:00"), "REPORT_TIME"))


def weekday(value, key):
    """0 for monday (or Monday, or mon)."""
    day = value.lower()[:3]
    if day not in DAYS:
        raise config.ConfigError(f"{key} must be a weekday name like monday, not {value!r}")
    return DAYS.index(day)


def clock(value, key):
    """(9, 0) for 09:00."""
    try:
        hour, minute = (int(part) for part in value.split(":"))
        time(hour, minute)
    except ValueError:
        raise config.ConfigError(f"{key} must look like 09:00, not {value!r}") from None
    return hour, minute


def site_name(settings):
    key = "UMAMI_WEBSITE_ID" if provider(settings) == "umami" else "PLAUSIBLE_SITE_ID"
    return settings.get_str("REPORT_SITE_NAME") or settings.get_str(key)


def period(today, days):
    """The last `days` full days, ending yesterday: on a Monday with days=7, last Monday to Sunday."""
    if days < 1:
        raise config.ConfigError("REPORT_DAYS must be 1 or more")
    end = today - timedelta(days=1)
    return end - timedelta(days=days - 1), end


# --- Fetching the numbers -------------------------------------------------------------------------

def request_json(url, headers, data=None):
    body = json.dumps(data).encode() if data is not None else None
    headers = {"Accept": "application/json", "User-Agent": USER_AGENT, **headers}
    if body is not None:
        headers["Content-Type"] = "application/json"
    where = url.split("?")[0]
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data=body, headers=headers), timeout=TIMEOUT) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        detail = e.read().decode(errors="replace")[:300]
        e.close()
        raise ReportError(f"{where}: HTTP {e.code} {detail}", e.code) from None
    except (OSError, http.client.HTTPException) as e:
        raise ReportError(f"{where}: {getattr(e, 'reason', e)}") from None
    except ValueError:
        raise ReportError(f"{where} did not answer with JSON") from None


def value(item):
    """A metric as a number, whether the API sends 12, "12" or {"value": 12}."""
    if isinstance(item, dict):
        item = item.get("value")
    try:
        return float(item or 0)
    except (TypeError, ValueError):
        return 0.0


def before(start, end):
    """The same number of days, right before."""
    return start - (end - start) - timedelta(days=1), start - timedelta(days=1)


def fetch_plausible(settings, start, end):
    """Stats API v1, as the n8n version: two aggregate calls (these days and the ones before) and two breakdowns."""
    base = settings.get_str("PLAUSIBLE_URL", "https://plausible.io").rstrip("/") + "/api/v1/stats/"
    headers = {"Authorization": "Bearer " + settings.need("PLAUSIBLE_API_KEY")}
    query = {"site_id": settings.need("PLAUSIBLE_SITE_ID"), "period": "custom", "date": f"{start},{end}"}

    def get(endpoint, **params):
        return request_json(base + endpoint + "?" + urllib.parse.urlencode({**query, **params}), headers)

    totals = get("aggregate", metrics="visitors,pageviews,bounce_rate,visit_duration").get("results") or {}
    previous = get("aggregate", metrics="visitors,pageviews", date="{},{}".format(*before(start, end)))
    previous = previous.get("results") or {}
    pages = get("breakdown", property="event:page", metrics="visitors", limit=TOP).get("results") or []
    sources = get("breakdown", property="visit:source", metrics="visitors", limit=TOP).get("results") or []
    return {
        "visitors": value(totals.get("visitors")),
        "pageviews": value(totals.get("pageviews")),
        "bounce_rate": value(totals.get("bounce_rate")),
        "visit_duration": value(totals.get("visit_duration")),
        "previous": {key: value(previous.get(key)) for key in ("visitors", "pageviews")},
        "pages": [(row.get("page"), value(row.get("visitors"))) for row in pages],
        "sources": [(row.get("source"), value(row.get("visitors"))) for row in sources],
    }


def umami_headers(settings, api):
    key = settings.get_str("UMAMI_API_KEY")
    if key:
        # Current Umami takes the key as a Bearer token; older Umami Cloud accounts read x-umami-api-key.
        return {"Authorization": "Bearer " + key, "x-umami-api-key": key}
    login = {"username": settings.need("UMAMI_USERNAME"), "password": settings.need("UMAMI_PASSWORD")}
    token = request_json(api + "/auth/login", {}, login).get("token")
    if not token:
        raise ReportError("Umami login did not return a token (two-factor accounts need an API key)")
    return {"Authorization": "Bearer " + token}


def fetch_umami(settings, start, end, tz):
    api = settings.need("UMAMI_API_URL").rstrip("/")
    website = api + "/websites/" + urllib.parse.quote(settings.need("UMAMI_WEBSITE_ID"))
    headers = umami_headers(settings, api)

    def between(start, end):
        first = datetime.combine(start, time.min, tzinfo=tz)
        after = datetime.combine(end + timedelta(days=1), time.min, tzinfo=tz)
        return {"startAt": int(first.timestamp() * 1000), "endAt": int(after.timestamp() * 1000) - 1}

    query = between(start, end)

    def metric(*types):
        # Pages are "path" since Umami 3 and "url" before; an unknown type is answered with HTTP 400.
        for kind in types:
            params = urllib.parse.urlencode({**query, "type": kind, "limit": TOP})
            try:
                return request_json(website + "/metrics?" + params, headers)
            except ReportError as e:
                if e.status != 400 or kind == types[-1]:
                    raise

    stats = request_json(website + "/stats?" + urllib.parse.urlencode(query), headers)
    previous = request_json(website + "/stats?" + urllib.parse.urlencode(between(*before(start, end))), headers)
    visits = value(stats.get("visits"))
    bounces = min(value(stats.get("bounces")), visits)
    return {
        "visitors": value(stats.get("visitors")),
        "pageviews": value(stats.get("pageviews")),
        "bounce_rate": round(bounces * 100 / visits) if visits else 0,
        "visit_duration": value(stats.get("totaltime")) / visits if visits else 0,
        "previous": {key: value(previous.get(key)) for key in ("visitors", "pageviews")},
        "pages": [(row.get("x"), value(row.get("y"))) for row in metric("path", "url")],
        "sources": [(row.get("x"), value(row.get("y"))) for row in metric("referrer")],
    }


def fetch(settings, start, end, tz=None):
    if provider(settings) == "umami":
        return fetch_umami(settings, start, end, tz)
    return fetch_plausible(settings, start, end)


# --- The email ------------------------------------------------------------------------------------

def duration(seconds):
    seconds = int(round(seconds))
    return f"{seconds // 60}m {seconds % 60}s"


def change(now, before):
    """▲ 12%, ▼ 5% or = 0%. Nothing if there was nothing before."""
    if not before:
        return ""
    percent = round(100 * (now - before) / before)
    return f"{'▲' if percent > 0 else '▼' if percent < 0 else '='} {abs(percent)}%"


def render(stats, site, start, end, texts, provider_name, availability=(), template=None):
    """(subject, HTML, plain text) of the report. availability: [(site, "99.98% (1 outage, 12 min)")]."""
    def count(n):
        return messages.number(n, texts)

    def day(d):
        return d.strftime(texts["date_format"])

    cards = [
        (texts["visitors"], count(stats["visitors"])),
        (texts["pageviews"], count(stats["pageviews"])),
        (texts["bounce_rate"], count(stats["bounce_rate"]) + "%"),
        (texts["visit_duration"], duration(stats["visit_duration"])),
    ]
    changes = [change(stats[key], stats["previous"][key]) for key in ("visitors", "pageviews")]
    compared = texts["compared"].format(days=(end - start).days + 1) if any(changes) else ""
    title = texts["report_title"].format(site=site)
    period_text = texts["report_period"].format(start=day(start), end=day(end))
    footer = texts["report_footer"].format(provider=provider_name)

    def rows(pairs):
        cells = "".join(
            f'<tr><td>{html.escape(str(name or texts["direct"]))}</td><td class="r">{count(n)}</td></tr>'
            for name, n in pairs
        )
        return cells or f'<tr><td colspan="2">{html.escape(texts["no_data"])}</td></tr>'

    values = {
        "lang": texts["lang"], "title": title, "period": period_text, "footer": footer,
        "visitors_label": texts["visitors"], "visitors": cards[0][1],
        "pageviews_label": texts["pageviews"], "pageviews": cards[1][1],
        "bounce_label": texts["bounce_rate"], "bounce_rate": cards[2][1],
        "duration_label": texts["visit_duration"], "visit_duration": cards[3][1],
        "top_pages": texts["top_pages"], "page_label": texts["page"],
        "top_sources": texts["top_sources"], "source_label": texts["source"],
        "visitors_change": changes[0], "pageviews_change": changes[1], "compared": compared,
    }
    values = {key: html.escape(v) for key, v in values.items()}
    values.update(pages=rows(stats["pages"]), sources=rows(stats["sources"]), availability="")
    if availability:
        cells = "".join(f'<tr><td>{html.escape(name)}</td><td class="r">{html.escape(text)}</td></tr>'
                        for name, text in availability)
        values["availability"] = f'<h3>{html.escape(texts["availability"])}</h3><table><tbody>{cells}</tbody></table>'
    template = template or files.template(None, "report_template.html")
    if availability and "$availability" not in template:
        log.warning("Your report_template.html has no $availability: the report goes without REPORT_UPTIME")
    page = files.fill("report_template.html", template, values)

    def lines(pairs):
        return [f"- {name or texts['direct']}: {count(n)}" for name, n in pairs] or [f"- {texts['no_data']}"]

    plain = [title, period_text, ""]
    plain += [f"{label}: {v}" + (f" ({diff})" if diff else "") for (label, v), diff in zip(cards, [*changes, "", ""])]
    plain += [compared] if compared else []
    if availability:
        plain += ["", texts["availability"]] + [f"- {name}: {text}" for name, text in availability]
    plain += ["", texts["top_pages"]] + lines(stats["pages"])
    plain += ["", texts["top_sources"]] + lines(stats["sources"]) + ["", footer]
    return texts["report_subject"].format(site=site), page, "\n".join(plain) + "\n"


def availability(settings, texts, start, end, state):
    """How the sites of REPORT_UPTIME (their labels in UPTIME_SITES) did those days."""
    wanted = [label.lower() for label in settings.get_list("REPORT_UPTIME")]
    if not wanted or state is None:
        return []
    history = uptime.History(state, texts, settings.get_zone())
    found = []
    for entry in history.sites():
        if entry["label"].lower() in wanted and entry.get("watched", True):
            percent, outages = history.describe(entry, start, end, texts["no_outages"])
            found.append((entry["label"], f"{percent} ({outages})" if outages else percent))
    return found


def language(settings):
    return messages.load(settings.get_str("LANGUAGE", "en"))


def build(settings, now, state=None):
    """Fetches the numbers for the period that ends the day before `now` and renders the email."""
    texts = language(settings)
    start, end = period(now.date(), settings.get_int("REPORT_DAYS", 7))
    stats = fetch(settings, start, end, now.tzinfo)
    return render(stats, site_name(settings), start, end, texts, PROVIDERS[provider(settings)],
                  availability(settings, texts, start, end, state), files.template(settings, "report_template.html"))


def send(settings, now, state=None):
    """Sends it now, to everybody."""
    refused = deliver(settings, now, state, mailer.recipients(settings, "REPORT_TO"))
    if refused:
        raise ReportError("sent, but not to " + mailer.reasons(refused))


def deliver(settings, now, state, to, reference=None):
    subject, page, plain = build(settings, now, state)
    return mailer.send(settings, to, subject, plain, page, reference=reference)


def send_scheduled(settings, name, when, state, tell):
    """The report of a week, `when` being the time it had to go out, even if it is late. It can be tried again
    as many times as needed: an address that already has it, or that may have it, does not get it twice.
    tell(to, until) says that nobody knows whether the report up to that day arrived."""
    until = period(when.date(), settings.get_int("REPORT_DAYS", 7))[1].isoformat()
    sent = (state.get("reports") or {}).get(name) or {}
    done = sent["to"] if sent.get("until") == until else []
    doubts = dict(sent.get("doubts", {}))  # {the last day of a report: who may not have it}, until it is told

    def save():
        try:
            state.set("reports", {**(state.get("reports") or {}), name: {"until": until, "to": done, "doubts": doubts}})
        except OSError as e:
            log.error("Could not save who has the report: %s", e)  # it is remembered until a restart

    pending, refused = [a for a in mailer.recipients(settings, "REPORT_TO") if a.addr_spec not in done], {}
    if pending:
        try:
            refused = deliver(settings, when, state, pending, f"report {name} {until}")
        except mailer.MailError as e:
            if not e.maybe:
                raise
            log.warning("The report may not have arrived: %s", e)
            doubts[until] = ", ".join(filter(None, (doubts.get(until), mailer.listed(pending))))
        done = [*done, *(address.addr_spec for address in pending if address.addr_spec not in refused)]
        save()
    for day, to in list(doubts.items()):
        tell(to, day)
        del doubts[day]
        save()
    if refused:
        raise ReportError("sent, but not to " + mailer.reasons(refused))


def main(argv=None):
    parser = argparse.ArgumentParser(description="Send the weekly analytics report now.")
    parser.add_argument("--client", metavar="NAME", help="the report of reports/NAME.env, next to the config file")
    parser.add_argument("--config", default=files.DEFAULT_CONFIG, help=f"config file (default {files.DEFAULT_CONFIG})")
    parser.add_argument("--dry-run", action="store_true", help="print the HTML instead of emailing it")
    parser.add_argument("--to", metavar="ADDRESS", help="send it to this address, instead of REPORT_TO")
    parser.add_argument("--until", type=date.fromisoformat, metavar="YYYY-MM-DD",
                        help="the last day of the report, instead of yesterday")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    try:
        settings = files.load(args.config)
        if args.client:
            others = dict(clients(settings))
            if args.client not in others:
                raise config.ConfigError(f"There is no {files.beside(settings, 'reports', args.client + '.env')}")
            settings = others[args.client]
        if args.to:
            settings["REPORT_TO"] = args.to
        missing = missing_settings(settings)
        if args.dry_run:  # Nothing is emailed: no recipients or SMTP needed.
            missing = [key for key in missing if key != "REPORT_TO"]
        else:
            missing += mailer.missing_settings(settings)
        if missing:
            raise config.ConfigError(f"The report is off: set {', '.join(missing)} in the config file")
        now, state = datetime.now(settings.get_zone()), None
        if args.until:
            now = datetime.combine(args.until + timedelta(days=1), time(), tzinfo=now.tzinfo)
        path = os.path.join(files.state_dir(), "state.json")
        if os.access(path, os.R_OK):
            state = State(path)
        if args.dry_run:
            print(build(settings, now, state)[1])
        else:
            send(settings, now, state)
    except (OSError, config.ConfigError, mailer.MailError, ReportError) as e:
        log.error("%s", e)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
