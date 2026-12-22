"""Alerts when something changes, and the daily report.

Services (every 5 min), disk/RAM (every hour), certificates and backups (daily) only alert when the
state changes, both ways, and what was last reported is kept on disk so a restart does not repeat
alerts. It also tells when the server itself has restarted. The daily report goes out every day at
REPORT_HOUR with everything in one message.
"""

import http.client
import logging
import os
import pathlib
import time
import urllib.error
import urllib.request
from contextlib import suppress
from datetime import datetime

import fmt
import panels
from fmt import esc
from messages import t
from probes import ProbeError
from scheduler import daily_at, every

log = logging.getLogger("alerts")

BOOT_ID = "/proc/sys/kernel/random/boot_id"  # a new one every time the server starts
UPTIME = "/proc/uptime"
MARGIN = 3  # points below its limit that a disk or the RAM has to go to be fine again: 80, 79, 80… is one alert


class Alerts:
    def __init__(self, telegram, chat_id, state, snapshot, context, buttons=True, alive=None, heartbeat=""):
        self.tg = telegram
        self.chat_id = chat_id
        self.state = state
        self.snapshot = snapshot
        self.context = context  # callable → panels.Context with the current time and the limits
        self.buttons = buttons
        self.alive = alive  # a file touched every minute: after a restart, it says how long the server was off
        self.heartbeat = heartbeat

    def jobs(self, report_hour=9, backup_hour=6):
        """(name, when, job) for the scheduler. The name doubles as the job_<name> message key."""
        jobs = [
            ("boot", every(60), self.boot),
            ("services", every(5 * 60), self.services),
            ("resources", every(60 * 60), self.resources),
            ("backups", daily_at(backup_hour), self.backups),
            ("ssl", daily_at(9 if report_hour is None else report_hour), self.ssl),
        ]
        if report_hour is not None:
            jobs.append(("report", daily_at(report_hour), self.report))
        if self.heartbeat:
            jobs.append(("heartbeat", every(5 * 60), self.beat))
        return jobs

    def read(self, name):
        """A fresh probe result; None if the feature is not set up. A failed probe raises."""
        data = self.snapshot.read([name], fresh=True)[name]
        if "error" in data:
            raise ProbeError(data["error"])
        return None if data.get("configured") is False else data

    def send(self, lines, command):
        ctx = self.context()
        footer = t("alert_footer", time=fmt.clock(ctx.now), command=t("cmd_" + command))
        self.tg.send(self.chat_id, "\n".join(lines + ["", f"<i>{footer}</i>"]), html=True)

    def known(self, key):
        """{id: since when, or None} of what was failing in the last alert. Until 1.0.0 it was a list of ids."""
        found = self.state.get(key) or {}
        return found if isinstance(found, dict) else dict.fromkeys(found)

    def remember(self, key, value):
        """With the disk full it can't be written, but the alert has gone out: that is not a check that failed.
        The value still counts until a restart."""
        try:
            self.state.set(key, value)
        except OSError as e:
            log.error("Could not save the state of the alerts: %s", e)

    def report_changes(self, key, watched, bad, recovered_line, titles, command, unseen=()):
        """bad: {id: line} of what is failing, out of the ids that were looked at (watched). Sends what
        started failing or recovered since the last alert. recovered_line(id, since) writes the second kind.
        unseen: the ids that could not be looked at this time. They stay as they were."""
        before = self.known(key)
        new = [k for k in bad if k not in before]
        # What is no longer in the settings is not back, it is just not watched any more.
        back = [k for k in before if k not in bad and k in watched and k not in unseen]
        if new or back:
            server = esc(self.context().server)
            lines = []
            if new:
                lines += [t(titles[0], server=server)] + [f"• {bad[k]}" for k in new]
            if back:
                lines += ([""] if lines else []) + [t(titles[1], server=server)]
                lines += [f"• {recovered_line(k, before[k])}" for k in back]
            self.send(lines, command)
        now = int(time.time())
        after = {k: before[k] if k in before else now for k in [*bad, *(k for k in before if k in unseen)]}
        if set(after) != set(before):
            self.remember(key, after)

    def services(self):
        checks = self.read("services")["checks"]
        down = {}
        for name, state in checks.items():
            wrong = panels.problem(name, state)
            if wrong:
                kind = "site" if "://" in name else "container" if name.startswith(panels.CONTAINER) else "unit"
                down[name] = t(f"alert_{kind}_down", name=esc(panels.label(name)), reason=wrong)

        def recovered(name, since):
            if since is None:
                return t("alert_item_up", name=esc(panels.label(name)))
            return t("alert_item_up_after", name=esc(panels.label(name)), d=fmt.duration(time.time() - since))

        titles = ("alert_down_title", "alert_up_title")
        self.report_changes("services_down", checks, down, recovered, titles, "services")

    def resources(self):
        system, limit = self.read("system"), self.context().resource_pct
        values = {"ram": (t("lbl_ram"), panels.ram_pct(system))}
        for disk in system.get("disks") or []:
            values["disk:" + disk["mount"]] = (f"{t('lbl_disk')} {disk['mount']}", disk["pct"])
            values["inodes:" + disk["mount"]] = (f"{t('lbl_inodes')} {disk['mount']}", disk.get("inodes_pct", 0))
        before = self.known("resources_high")
        high = {k: t("alert_res_item", label=esc(label), pct=round(pct), limit=limit)
                for k, (label, pct) in values.items() if pct >= (limit - MARGIN if k in before else limit)}

        def recovered(k, since):
            label, pct = values[k]
            return t("alert_res_ok_item", label=esc(label), pct=round(pct))

        # A disk that is full and is not mounted now (the one for the backups, say) will be back, just as full.
        self.report_changes("resources_high", values, high, recovered, ("alert_res_title", "alert_res_ok_title"),
                            "resources", unseen=[k for k in before if k not in values])

    def ssl(self):
        data, ctx = self.read("ssl"), self.context()
        certs = {c["name"]: c for c in data["certs"]}
        bad = {n: panels.ssl_issue(c, "alert_ssl_item") for n, c in certs.items() if panels.ssl_state(c, ctx) == "bad"}
        # More than a reminder: it does not work, or it has been renewed and nobody is using the new one.
        broken = any(certs[n]["days"] < 0 or certs[n].get("not_reloaded") for n in bad)
        self.report_changes("ssl_expiring", certs, bad,
                            lambda n, since: t("alert_ssl_item", name=esc(n), days=certs[n]["days"]),
                            ("alert_ssl_bad_title" if broken else "alert_ssl_title", "alert_ssl_ok_title"), "ssl",
                            unseen=data.get("unanswered") or [])

    def backups(self):
        b = self.read("backups")
        if b is None:
            return
        ctx = self.context()
        summary = panels.backups_summary(b, ctx)
        trouble = summary["trouble"]
        if trouble == "missing" and ctx.now.hour < ctx.backup_hour:
            return  # a late try, after midnight: it is not yet time for the one of the new day
        # backup_missing (yes or no) is what 1.0.0 saved.
        if trouble == self.state.get("backup_trouble", "missing" if self.state.get("backup_missing") else None):
            return
        title = t(f"alert_bk_{trouble or 'ok'}_title", server=esc(ctx.server))
        if trouble == "missing":
            last = summary["newest"]
            lines = [title, t("alert_bk_missing", when=fmt.day(last[0], ctx.now)) if last else t("bk_none")]
        elif trouble == "small":
            lines = [title, t("alert_bk_small", **panels.sizes(summary))]
        elif trouble:
            lines = [title]
        else:
            when, newest = summary["newest"]
            lines = [title, t("alert_bk_ok", time=fmt.clock(when), size=fmt.size(newest["Size"]))]
        self.send(lines, "backups")
        self.remember("backup_trouble", trouble)

    def boot(self):
        """Tells that the server has restarted: a crash, an update or the provider can do it, and it goes unnoticed."""
        boot_id = first_line(BOOT_ID)
        if not boot_id:
            return
        before = self.state.get("boot_id")
        if before and before != boot_id:
            ctx = self.context()
            started = ctx.now.timestamp() - float(first_line(UPTIME).split()[0])
            lines = [t("alert_boot_title", server=esc(ctx.server)),
                     t("alert_boot", when=fmt.day(datetime.fromtimestamp(started, ctx.tz), ctx.now))]
            with suppress(OSError, TypeError):  # TypeError: there is no such file (alive is None)
                off = started - os.stat(self.alive).st_mtime
                if off > 0:
                    lines.append(t("alert_boot_off", d=fmt.duration(max(off, 60))))
            self.send(lines, "report")
        if before != boot_id:
            self.remember("boot_id", boot_id)
        if self.alive:
            with suppress(OSError):
                pathlib.Path(self.alive).touch()

    def beat(self):
        """Requests HEARTBEAT_URL. When the requests stop, whoever expects them tells you what VertiGuard
        can't: that the server is off. A problem is only logged; the address is a secret, so never whole."""
        request = urllib.request.Request(self.heartbeat, headers={"User-Agent": "VertiGuard"})
        try:
            with urllib.request.urlopen(request, timeout=10):
                pass
        except urllib.error.HTTPError as e:
            log.warning("HEARTBEAT_URL answers HTTP %d", e.code)
            e.close()
        except OSError as e:
            log.warning("HEARTBEAT_URL does not answer: %s", getattr(e, "reason", e))
        except (http.client.HTTPException, ValueError) as e:  # ValueError: a name or a character that can't be sent
            log.warning("HEARTBEAT_URL can't be requested: %s", type(e).__name__)

    def report(self):
        text = panels.full(self.snapshot.read(), self.context())
        extra = {}
        if self.buttons:
            extra["reply_markup"] = {"inline_keyboard": [[{"text": t("btn_refresh"), "callback_data": "r:report"},
                                                          {"text": t("btn_menu"), "callback_data": "m"}]]}
        self.tg.send(self.chat_id, text, html=True, **extra)


def first_line(path):
    """"" if there is no such file: this is not Linux."""
    try:
        with open(path, encoding="ascii") as f:
            return f.readline().strip()
    except OSError:
        return ""
