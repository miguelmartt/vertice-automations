"""Reads the form emails from the mailbox and turns each one into a Telegram message.

Every email is handled on its own, so a broken one never holds up the rest:
- one that does not come from the website (FORM_FROM and its DKIM signature) is not forwarded;
- one that is too big or can't be read gets a short notice with its subject instead;
- those get the $FormFailed keyword, so they are not fetched again and stay unread for you.
The forwarded ones are marked as read. If Telegram can't be reached, the email stays as it was for the
next check. At most MAX_PER_CHECK emails are handled per check. Any other email is left alone.
"""

import base64
import email
import email.utils
import html
import imaplib
import logging
import re
import ssl
import unicodedata
from email import policy

from messages import t
from telegram import MAX_TEXT as MAX_MESSAGE

log = logging.getLogger("inbox")
SEEN = "\\Seen"
FAILED = "$FormFailed"  # IMAP keyword on the emails that were not forwarded
MAX_PER_CHECK = 10
MAX_SIZE = 5 * 1024 * 1024  # bigger emails are not downloaded
MAX_HEADER = 65536  # bytes of the From, Subject and Authentication-Results headers that are read
MAX_TEXT = 65536  # characters of the body that are looked at
MAX_FALLBACK_BODY = 1500
MAX_SUBJECT = 100
MAX_NAMES = 5  # attachments whose name is shown
HEADERS = f"(RFC822.SIZE BODY.PEEK[HEADER.FIELDS (FROM SUBJECT AUTHENTICATION-RESULTS)]<0.{MAX_HEADER}>)"

# Linear-time patterns only: an email is untrusted text.
TAG = re.compile(r"<[^<>]*>")
BLOCK_START = re.compile(r"<(style|script|head)\b", re.I)
BLOCK_END = {name: re.compile(r"</" + name + r"\s*>", re.I) for name in ("style", "script", "head")}
COMMENT = re.compile(r"\([^()]*\)")
DKIM_PASS = re.compile(r"\s*dkim\s*=\s*pass\b")
SIGNER = re.compile(r"\bheader\.(?:d\s*=\s*|i\s*=\s*[^\s;@]*@)\"?([a-z0-9.-]+)")
SIZE = re.compile(rb"RFC822\.SIZE ([0-9]{1,15})")


class ForwardError(Exception):
    """Telegram did not take a message. The email is left as it was, for the next check."""


class Inbox:
    def __init__(self, host, port, user, password, folder="INBOX", subject="", fields=(),
                 message_start="", message_end="", site="", sender="", dkim_domain=""):
        self.host, self.port, self.user, self.password, self.folder = host, port, user, password, folder
        self.subject = subject
        self.fields = [label for label in (name.strip().rstrip(":").strip() for name in fields) if label]
        self.message_start = message_start
        self.message_end = message_end
        self.site = site
        self.sender = sender.lower()  # empty = any sender
        self.dkim_domain = dkim_domain.lower()  # empty = no DKIM check
        # The emails that are done with but still come up in the search, by UID: the server would not mark
        # them, or they only looked like form emails. With them, the flags to try again: the connection
        # went down before marking them. Without this, they would be sent on every check.
        self.done, self.validity = {}, None
        self.rejected = 0  # not from the website, and the chat has not been told yet

    def connect(self, readonly=False):
        """The connection, logged in and with the folder open. Close it with logout()."""
        # A verified certificate: imaplib's default context does not check it, and this login carries a password.
        imap = imaplib.IMAP4_SSL(self.host, self.port, ssl_context=ssl.create_default_context(), timeout=30)
        try:
            try:
                if (self.user + self.password).isascii():
                    imap.login(self.user, self.password)
                else:  # LOGIN can only carry ASCII
                    imap.authenticate("PLAIN", lambda _: f"\0{self.user}\0{self.password}".encode())
            except imaplib.IMAP4.abort:
                raise
            except imaplib.IMAP4.error as e:
                raise imaplib.IMAP4.error(f"the server does not accept the login: {answer(e.args)}") from None
            typ, data = imap.select(folder_name(self.folder), readonly)
            if typ != "OK":
                raise imaplib.IMAP4.error(f"the folder {self.folder!r} can't be opened: {answer(data)}")
        except BaseException:
            logout(imap)
            raise
        return imap

    def search(self, imap, *criteria):
        """The UIDs of the emails that match and may have the subject of the form, oldest first."""
        # Only the longest piece of it without accents, which would need a charset that not every server
        # takes: handle() looks for the whole of it. If there is none, by the sender.
        for where, what in (("SUBJECT", self.subject), ("FROM", self.sender)):
            piece = max((p.strip() for p in re.findall(r"[ !#-\[\]-~]+", what)), key=len, default="")
            if len(piece) > 2:
                criteria += (where, f'"{piece}"')
                break
        typ, data = imap.uid("SEARCH", *criteria)
        if typ != "OK":
            raise imaplib.IMAP4.error(f"SEARCH: {answer(data)}")
        return (data[0] or b"").split()

    def check(self, send):
        """Sends every new form email to send(text). Returns how many it forwarded.

        A mailbox that can't be read raises its IMAP or network error; ForwardError means it was read
        but Telegram did not take a message.
        """
        imap = self.connect()
        forwarded = handled = 0
        try:
            validity = imap.response("UIDVALIDITY")[1]
            if validity != self.validity:  # the server has numbered the emails again
                self.done, self.validity = {}, validity
            uids = self.search(imap, "UNSEEN", "UNKEYWORD", FAILED)
            self.done = {uid: self.done[uid] for uid in uids if uid in self.done}
            for uid, flags in list(self.done.items()):
                if flags:
                    self.mark(imap, uid, *flags)
            for uid in uids:
                if uid in self.done:
                    continue
                if handled == MAX_PER_CHECK:
                    break
                try:
                    outcome = self.handle(imap, uid, send)
                except imaplib.IMAP4.abort:  # the connection is gone: the mailbox is down
                    raise
                except imaplib.IMAP4.error as e:  # the server would not hand over this email only
                    log.warning("Could not fetch an email: %s", describe(e))
                    outcome = self.notice(imap, uid, send, t("failed", subject="?"))
                self.done.setdefault(uid, ())
                forwarded += outcome == "forwarded"
                handled += outcome != "skipped"
        finally:
            logout(imap)
        if self.rejected:
            try:
                send(t("not_from_site", n=self.rejected))
                self.rejected = 0
            except Exception as e:
                log.warning("Could not say yet that %d emails were not forwarded: %s", self.rejected, describe(e))
        return forwarded

    def handle(self, imap, uid, send):
        """One email: "forwarded", "noticed" (too big or unreadable), "rejected" (not from the website) or "skipped"."""
        head, size = fetch(imap, uid, HEADERS)
        if not head:
            return "skipped"  # somebody has just deleted it
        try:
            headers = email.message_from_bytes(head, policy=policy.default)
            subject = str(headers.get("subject", ""))
            reason = self.not_from_site(headers)
        except Exception as e:  # the parser can raise RecursionError, IndexError, AttributeError…
            log.warning("Could not read the headers of an email: %s", describe(e))
            subject, reason = None, "unreadable headers" if (self.sender or self.dkim_domain) else ""
        # The server only looked for a piece of the subject, and some match it loosely. An email that is
        # not from the form stays exactly as it was.
        if subject is not None and not self.is_subject(subject):
            return "skipped"
        if reason:
            log.info("Not forwarded: an email with the form subject failed the %s check", reason)
            self.rejected += 1
            self.mark(imap, uid, FAILED, SEEN)
            return "rejected"
        if size is None or size > MAX_SIZE:  # every IMAP server gives the size; without it, don't risk it
            log.info("Not forwarded: a form email of %s bytes", size)
            mb = f"{size / 1048576:.1f}" if size is not None else "?"
            return self.notice(imap, uid, send, t("too_big", size=mb, subject=short(subject)))

        raw, _ = fetch(imap, uid, "(BODY.PEEK[])")
        try:
            text = self.summary(email.message_from_bytes(raw, policy=policy.default))
        except Exception as e:  # RecursionError, IndexError, AttributeError, LookupError… from the parser
            log.warning("Could not read a form email: %s", describe(e))
            return self.notice(imap, uid, send, t("failed", subject=short(subject)))
        try:
            send(text)
        except Exception as e:
            if getattr(e, "status", None) != 400:
                raise ForwardError(describe(e)) from None
            # Telegram works, but there is something in this message it does not take.
            log.warning("Telegram did not take a form email: %s", describe(e))
            return self.notice(imap, uid, send, t("failed", subject=short(subject)))
        log.info("Form email forwarded")
        self.mark(imap, uid, SEEN)
        return "forwarded"

    def is_subject(self, subject):
        return same(self.subject) in same(subject)

    def notice(self, imap, uid, send, text):
        """Sends a short notice instead of the email and flags it, so it is not fetched again."""
        try:
            send(text)
        except Exception as e:
            raise ForwardError(describe(e)) from None
        # The keyword leaves it unread. A server that does not take keywords gets it marked as read instead.
        self.mark(imap, uid, FAILED, SEEN)
        return "noticed"

    def mark(self, imap, uid, *flags):
        """Gives an email that is done with the first of these flags that the server takes, so the search
        leaves it out. If the connection goes down here, the next check marks it, and does not send it again."""
        self.done[uid] = flags
        if not any(store(imap, uid, flag) for flag in flags):
            log.warning("The server does not let me mark an email: it will be sent again if the service restarts")
        self.done[uid] = ()

    def not_from_site(self, headers):
        """Why the email does not pass for one from the website ("" if it does)."""
        if self.sender and senders(headers) != [self.sender]:
            return "sender"
        if self.dkim_domain and not dkim_pass(headers, self.dkim_domain):
            return "DKIM"
        return ""

    def summary(self, msg):
        """The configured fields and the message. If none is found, the subject and the body as they are."""
        found, message, text = self.read(msg)
        title = t("title_site", site=self.site) if self.site else t("title")
        if found or message:
            out = [title, ""] + [f"{label}: {value}" for label, value in found.items()]
            if message:
                out += ["", t("message"), message]
        else:
            body = text.strip()
            out = [title, "", t("subject", subject=str(msg.get("subject", "")).strip()), "", body[:MAX_FALLBACK_BODY]]
            if len(body) > MAX_FALLBACK_BODY:
                out += ["", t("cut")]
        names = attachments(msg)
        end = "\n\n" + t("attachments", n=len(names), names=", ".join(names[:MAX_NAMES])) if names else ""
        out = "\n".join(out)
        if len(out + end) > MAX_MESSAGE:
            end = "…\n\n" + t("cut") + end
            out = out[:MAX_MESSAGE - len(end)]
        return out + end

    def read(self, msg):
        """({label: value} of the fields that are there, the message, the whole text) of an email."""
        text = body_text(msg)
        lines = [line.replace("\xa0", " ").strip() for line in text.splitlines()]
        lines = [line for line in lines if line]
        labels = [*self.fields, self.message_start.rstrip(": "), self.message_end.rstrip(": ")]
        found = {label: field(lines, label, labels) for label in self.fields}
        message = between(lines, self.message_start, self.message_end) if self.message_start else ""
        return {label: value for label, value in found.items() if value}, message, text

    def look(self):
        """For --check, with the folder open read-only: how many emails are waiting, and the headers and the
        whole of the last one from the form, read or not. None and None if there is none; the second is
        also None if it is too big."""
        imap = self.connect(readonly=True)
        try:
            waiting = len(self.search(imap, "UNSEEN", "UNKEYWORD", FAILED))
            for uid in reversed(self.search(imap, "ALL")[-MAX_PER_CHECK:]):
                head, size = fetch(imap, uid, HEADERS)
                headers = email.message_from_bytes(head, policy=policy.default)
                if self.is_subject(str(headers.get("subject", ""))):
                    raw = fetch(imap, uid, "(BODY.PEEK[])")[0] if size is not None and size <= MAX_SIZE else b""
                    return waiting, headers, email.message_from_bytes(raw, policy=policy.default) if raw else None
            return waiting, None, None
        finally:
            logout(imap)


def folder_name(name):
    """A folder as the command wants it: between quotes and, if it has accents, in IMAP's own UTF-7
    (RFC 3501, 5.1.3). One that is already written like that stays as it is."""
    def encode(match):
        return "&" + base64.b64encode(match.group().encode("utf-16-be")).decode().rstrip("=").replace("/", ",") + "-"

    if not name.isascii():
        name = re.sub(r"[^ -~]+", encode, name.replace("&", "&-"))
    if len(name) > 1 and name[0] == name[-1] == '"':
        return name
    return '"' + name.replace("\\", "\\\\").replace('"', '\\"') + '"'


def same(text):
    """Text to compare: without case, and with every accent and space written the same way."""
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def answer(data):
    """What the server said, as text."""
    texts = [item.decode(errors="replace") if isinstance(item, bytes) else str(item) for item in data or [] if item]
    return " ".join(texts) or "no reason given"


def logout(imap):
    try:
        imap.logout()
    except Exception:
        pass


def store(imap, uid, flag):
    """Adds a flag to an email. False if the server refused it; a lost connection still raises."""
    try:
        return imap.uid("STORE", uid, "+FLAGS", flag)[0] == "OK"
    except imaplib.IMAP4.abort:
        raise
    except imaplib.IMAP4.error:
        return False


def fetch(imap, uid, what):
    """(content, RFC822.SIZE) of one email, whatever order the server put them in. b"" if it is gone."""
    typ, data = imap.uid("FETCH", uid, what)
    if typ != "OK":
        raise imaplib.IMAP4.error(f"FETCH answered {typ}")
    content, rest = b"", b""
    for item in data or []:
        if isinstance(item, tuple):
            rest += item[0]
            content = content or item[1]
        elif isinstance(item, bytes):
            rest += item
    size = SIZE.search(rest)
    return content, int(size.group(1)) if size else None


def senders(headers):
    """The addresses in the From headers. More than one, of either, is already a bad sign."""
    return [address.lower() for _, address in
            email.utils.getaddresses([str(h) for h in headers.get_all("from") or []])]


def signers(headers):
    """The domains whose DKIM signature passed, according to the first Authentication-Results header.

    Only the first one counts: the mailbox server adds its own on top, and any further down came
    with the email, so the sender could have written them.
    """
    results = headers.get_all("authentication-results") or []
    if not results:
        return []
    text = COMMENT.sub("", str(results[0])[:4096].lower())
    return [m.group(1) for result in text.split(";")[1:]  # the part before the first ";" is the server's name
            if DKIM_PASS.match(result) for m in SIGNER.finditer(result)]


def dkim_pass(headers, domain):
    return domain in signers(headers)


def attachments(msg):
    """The names of the files that come with the email. Not the pictures inside its text, like a logo."""
    try:
        return [short(part.get_filename() or "?") for part in msg.iter_attachments() if part.is_attachment()]
    except Exception:  # the parser again: a strange email is no reason not to forward its text
        return []


def body_text(msg):
    part = msg.get_body(preferencelist=("plain",))
    if part is not None:
        return decoded(part)[:MAX_TEXT]
    part = msg.get_body(preferencelist=("html",))
    return html_to_text(decoded(part)) if part is not None else ""


def decoded(part):
    """The text of a part. A charset Python doesn't know (or an empty one) falls back to UTF-8."""
    payload = (part.get_payload(decode=True) or b"")[:MAX_TEXT * 4]
    try:
        return payload.decode(part.get_content_charset() or "utf-8", errors="replace")
    except (LookupError, ValueError):
        return payload.decode("utf-8", errors="replace")


def html_to_text(content):
    """HTML → text in one forward pass: drops the style, script and head blocks, then the tags."""
    content = content[:MAX_TEXT]
    kept, pos = [], 0
    while True:
        start = BLOCK_START.search(content, pos)
        if not start:
            kept.append(content[pos:])
            break
        kept.append(content[pos:start.start()] + " ")
        end = BLOCK_END[start.group(1).lower()].search(content, start.end())
        if not end:
            break  # a block that is never closed runs to the end
        pos = end.end()
    return html.unescape(TAG.sub("\n", "".join(kept)))


def labelled(label):
    """Matches "Label", "Label:" and "Label: value", with the value as its group."""
    return re.compile(re.escape(label) + r"\s*(?::\s*(.*))?", re.I)


def field(lines, label, labels):
    """The value after "Label:", or on the next line if there is nothing else on that one. "" if it is empty:
    what comes next is another of the labels."""
    for i, line in enumerate(lines):
        m = labelled(label).fullmatch(line)
        if m and m.group(1):
            return m.group(1)
        if m:
            value = lines[i + 1] if i + 1 < len(lines) else ""
            return "" if any(other and labelled(other).fullmatch(value) for other in labels) else value
    # Or "Label value", "Label*: value"…, but not a longer word that starts the same.
    loose = re.compile(re.escape(label) + r"(?!\w)[\s*:]*(.*)", re.I)
    return next((m.group(1) for m in map(loose.match, lines) if m), "")


def between(lines, start, end):
    """The lines after the one that starts with `start`, up to the one that starts with `end`. If there is
    text after the colon of the first one ("Message: hello"), it is part of it."""
    same_line = re.compile(re.escape(start.rstrip(": ")) + r"(?:\s*:|[^:]*:\s)\s*(.+)", re.I)
    for i, line in enumerate(lines):
        if line.lower().startswith(start.lower()):
            m = same_line.match(line)
            rest = ([m.group(1)] if m else []) + lines[i + 1:]
            stop = next((j for j, other in enumerate(rest) if end and other.lower().startswith(end.lower())), len(rest))
            return "\n".join(rest[:stop])
    return ""


def short(text):
    """A subject for a notice: one line, without control characters, at most MAX_SUBJECT characters."""
    text = " ".join("".join(c if c.isprintable() else " " for c in text[:MAX_SUBJECT * 2]).split())
    return (text[:MAX_SUBJECT] + "…" if len(text) > MAX_SUBJECT else text) or "?"


def describe(error):
    """An error for the log: its type and a short repr, so text from an email can't add lines to it."""
    return f"{type(error).__name__}: {str(error)!r:.200}"
