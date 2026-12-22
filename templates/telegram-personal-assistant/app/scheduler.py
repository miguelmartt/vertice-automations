"""In-process scheduler: runs jobs every N seconds or daily at a given time, and reports failures.

Shared module: every template ships an identical copy, so each one stays self-contained.
"""

import logging
import time
from datetime import datetime, timedelta

log = logging.getLogger("scheduler")

HOUR = 3600
RETRIES = (5 * 60, 15 * 60, HOUR, 3 * HOUR)  # a daily job that fails is tried again after each of these waits


def every(seconds):
    """Every N seconds, aligned to the clock (every 5 min: :00, :05, :10...)."""
    def next_run(now):
        return datetime.fromtimestamp((int(now.timestamp()) // seconds + 1) * seconds, now.tzinfo)
    return next_run


class daily_at:
    """Every day at that local time, or only on that weekday (0 = Monday)."""

    def __init__(self, hour, minute=0, weekday=None):
        self.hour, self.minute, self.weekday = hour, minute, weekday
        self.period = (1 if weekday is None else 7) * 24 * HOUR
        # How late a run that was missed (the server was off, say) is still worth doing.
        self.grace = 12 * HOUR if weekday is None else 72 * HOUR

    def __call__(self, now):
        """The next time after now."""
        return next(when for when in self._times(now, 0, 1) if when.timestamp() > now.timestamp())

    def last(self, now):
        """The latest time up to now."""
        return next(when for when in self._times(now, 1, -1) if when.timestamp() <= now.timestamp())

    def _times(self, now, first, step):
        # Compared as timestamps: on the night the clocks go back, two different moments show the same time.
        day = now.date() + timedelta(days=first)
        while True:
            if self.weekday in (None, day.weekday()):
                yield datetime(day.year, day.month, day.day, self.hour, self.minute, tzinfo=now.tzinfo)
            day += timedelta(days=step)


class Scheduler:
    """on_failure(name, error) is called when a job starts failing, on_recovery(name) when it works again.

    Each is called once per change, not on every run, so a broken job does not flood the chat. If the
    message can't be sent, the next run tries again; a failure nobody was told about ends in silence.
    A job that does several things may say which ones failed, in the .parts of its error: a new one is told.

    A daily job that fails is tried again a few times (RETRIES) before leaving it for its next day. With a
    State, nothing is lost in a restart either: a daily job whose time went by while the service was
    stopped runs as soon as it is back, and the jobs that were failing are remembered.
    """

    def __init__(self, tz, on_failure=None, on_recovery=None, state=None):
        self.tz = tz
        self.jobs = []
        self.on_failure = on_failure
        self.on_recovery = on_recovery
        self.state = state
        saved = (state.get("scheduler") if state else None) or {}
        self.failing = dict(saved.get("failing", {}))  # {job: the parts of it that the user was told about}
        self.daily = dict(saved.get("daily", {}))  # {job: {"done", "slot", "tries", "tried"}}, see _turn

    def add(self, name, when, job):
        self.jobs.append((name, when, job))

    def run(self, name, job):
        """Runs a job now. Returns whether it worked."""
        try:
            job()
        except Exception as e:
            log.exception("Job %r failed", name)
            parts, told = list(getattr(e, "parts", ["all"])), self.failing.get(name, [])
            if not set(parts) <= set(told) and not self._notify(self.on_failure, name, e):
                parts = []
            if parts != told or name not in self.failing:
                self.failing[name] = parts
                self._save()
            return False
        if name in self.failing and (not self.failing[name] or self._notify(self.on_recovery, name)):
            del self.failing[name]
            self._save()
        return True

    def loop(self, stop):
        due = {name: self._first(name, when) for name, when, _ in self.jobs}
        self.failing = {name: told for name, told in self.failing.items() if name in due}  # not the ones now off
        last = time.time()
        while not stop.is_set():
            if time.time() < last:  # somebody set the clock back, and nothing can wait for the time that it was
                due = {name: min(due[name], self._following(name, when)) for name, when, _ in self.jobs}
            last = time.time()
            for name, when, job in self.jobs:
                if time.time() >= due[name] and not stop.is_set():
                    due[name] = self._turn(name, when, job)
            stop.wait(10)

    def _now(self):
        return datetime.fromtimestamp(time.time(), self.tz)

    def _first(self, name, when):
        """Timestamp of a job's first run after the service starts."""
        now = self._now()
        if isinstance(when, daily_at):
            slot, seen = when.last(now).timestamp(), self.daily.get(name)
            if seen is None:
                # The first time ever: nothing to catch up on.
                self.daily[name] = {"done": slot}
                self._save()
            # Only if a whole turn went by: with another day or hour in the settings, the last one still counts.
            elif slot - seen["done"] > when.period * 3 / 4 and now.timestamp() - slot <= when.grace:
                # Not over and over if it is the job itself that brings the service down.
                gave_up = seen.get("slot") == slot and seen.get("tries", 0) > len(RETRIES)
                if not gave_up or now.timestamp() - seen.get("tried", 0) > HOUR:
                    log.info("Job %r did not run at its last time: running it now", name)
                    return now.timestamp()
        return when(now).timestamp()

    def _following(self, name, when):
        """Timestamp of a job's next run once the clock has gone back."""
        first = when(self._now())
        if isinstance(when, daily_at):
            # A day that is done with is not done again. More than one: it was the clock that was days ahead.
            second, done = when(first), self.daily.get(name, {}).get("done", 0)
            if first.timestamp() <= done < second.timestamp():
                return second.timestamp()
        return first.timestamp()

    def _turn(self, name, when, job):
        """Runs a job whose time has come. Returns the timestamp of its next run."""
        if not isinstance(when, daily_at):
            self.run(name, job)
            return when(self._now()).timestamp()
        # "slot" is the time it had to run at and "done" the last one that is over with. The try is
        # written down before running, so it counts even if the service does not survive it.
        slot = when.last(self._now()).timestamp()
        seen = self.daily.get(name) or {}
        tries = (seen.get("tries", 0) if seen.get("slot") == slot else 0) + 1
        self.daily[name] = {"done": seen.get("done", 0), "slot": slot, "tries": tries, "tried": time.time()}
        self._save()
        worked = self.run(name, job)
        now = self._now()
        if worked:
            self.daily[name] = {"done": slot}
            self._save()
        elif tries <= len(RETRIES):
            again = min(now.timestamp() + RETRIES[tries - 1], when(now).timestamp())
            log.info("Job %r: trying again at %s", name, datetime.fromtimestamp(again, self.tz).strftime("%H:%M"))
            return again
        else:
            log.error("Job %r failed %d times: leaving it for its next time", name, tries)
        return when(now).timestamp()

    def _save(self):
        if self.state:
            try:
                # Copies: another thread may be writing the same file while these change.
                self.state.set("scheduler", {"failing": dict(self.failing), "daily": dict(self.daily)})
            except OSError as e:
                log.error("Could not save the state of the jobs: %s", e)  # a full disk must not stop them

    @staticmethod
    def _notify(callback, *args):
        """Whether the message went out (or there is nobody to send it to)."""
        if callback is None:
            return True
        try:
            callback(*args)
            return True
        except Exception:
            log.exception("Could not report the job status")
            return False
