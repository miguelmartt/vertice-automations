"""The invoices already sent: a copy of each one, so that none goes out twice and the numbers follow on.

They are in the "invoices" folder of the state (/var/lib/agency-toolkit/invoices), two files for each one: its
data in JSON and its PDF. The service and the command both use them, one at a time.
"""

import contextlib
import json
import os
import re
import urllib.parse

try:
    import fcntl
except ImportError:  # Windows, where only the tests run
    fcntl = None

SENDING, SENT = "sending", "sent"
NEXT = re.compile(r"\{n(?::0?(\d+))?\}")  # {n}, or {n:03} for 001


class InvoiceError(Exception):
    pass


class Issued:
    def __init__(self, state_dir):
        self.folder = os.path.join(state_dir, "invoices")

    @contextlib.contextmanager
    def locked(self):
        """Only one process at a time, or two invoices could get the same number."""
        with contextlib.suppress(FileExistsError):
            os.mkdir(self.folder, 0o750)
        if fcntl is None:
            yield
            return
        fd = os.open(self.folder, os.O_RDONLY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

    def all(self):
        """Every invoice, the oldest first."""
        try:
            names = [name for name in os.listdir(self.folder) if name.endswith(".json")]
        except FileNotFoundError:  # not a single one yet
            return []
        found = [self._read(os.path.join(self.folder, name)) for name in names]
        return sorted(found, key=lambda record: (record["date"], record["number"]))

    def get(self, number):
        path = self._path(number, ".json")
        return self._read(path) if os.path.exists(path) else None

    def find(self, recurring):
        """The one for a date of a recurring invoice: "client-a 2027-01-01"."""
        return next((record for record in self.all() if record.get("recurring") == recurring), None)

    def next_number(self, pattern, first=""):
        """2027-{n:03} -> 2027-004, if the last one was 2027-003. If there is none yet it is the first one, or 1."""
        start, width, end = NEXT.split(pattern, maxsplit=1)
        series = re.compile(re.escape(start) + r"(\d+)" + re.escape(end))
        used = [int(match.group(1)) for match in (series.fullmatch(record["number"]) for record in self.all()) if match]
        begins = series.fullmatch(first)
        if begins:
            used.append(int(begins.group(1)) - 1)
        return f"{start}{max(used, default=0) + 1:0{int(width or 1)}d}{end}"

    def pdf(self, number):
        with open(self._path(number, ".pdf"), "rb") as f:
            return f.read()

    def keep(self, record, pdf=None):
        if pdf is not None:
            self._write(self._path(record["number"], ".pdf"), pdf)
        text = json.dumps(record, ensure_ascii=False, indent=2, default=str)
        self._write(self._path(record["number"], ".json"), text.encode())

    def forget(self, number):
        for ending in (".json", ".pdf"):
            with contextlib.suppress(FileNotFoundError):
                os.remove(self._path(number, ending))

    def _path(self, number, ending):
        return os.path.join(self.folder, urllib.parse.quote(number, safe=" ") + ending)  # A/1 -> A%2F1

    @staticmethod
    def _read(path):
        try:
            with open(path, encoding="utf-8") as f:
                record = json.load(f)
            record["number"], record["date"]
            return record
        except (ValueError, KeyError, TypeError):
            # Going on without it could repeat its number, or send it again.
            raise InvoiceError(f"{path} is damaged: fix it, or move it somewhere else") from None

    @staticmethod
    def _write(path, content):
        with open(path + ".tmp", "wb") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.replace(path + ".tmp", path)
        if fcntl is not None:  # its new name has to be on the disk too, in case the power goes off with the email out
            folder = os.open(os.path.dirname(path), os.O_RDONLY)
            try:
                os.fsync(folder)
            finally:
                os.close(folder)


class NotKept:
    """In place of Issued where the toolkit is not installed: nothing is kept, so nothing can be checked."""

    def locked(self):
        return contextlib.nullcontext()

    def all(self):
        return []

    def get(self, number):
        return None

    def find(self, recurring):
        return None

    def next_number(self, pattern, first=""):
        raise InvoiceError("{n} needs the folder of the invoices already sent, which install.sh creates")

    def keep(self, record, pdf=None):
        pass

    def forget(self, number):
        pass
