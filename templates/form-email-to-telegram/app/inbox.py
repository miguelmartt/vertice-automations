"""Reads the form emails from the mailbox and turns each one into a Telegram message.

Every email is handled on its own, so a broken one never holds up the rest:
- one that does not come from the website (FORM_FROM and its DKIM signature) is not forwarded;
- one that is too big or can't be read gets a short notice with its subject instead;
- those get the $FormFailed keyword, so they are not fetched again and stay unread for you.
The forwarded ones are marked as read. If Telegram can't be reached, the email stays as it was for the
next check. At most MAX_PER_CHECK emails are handled per check. Any other email is left alone.
"""

import base64
import collections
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
MAX_PART = 1024 * 1024  # bytes of the body that are decoded: its HTML may bring the logo inside, before the data
MAX_TEXT = 65536  # characters of the body that are looked at, without the tags
MAX_FALLBACK_BODY = 1500
MAX_SUBJECT = 100
MAX_NAMES = 5  # attachments whose name is shown
HEADERS = f"(RFC822.SIZE BODY.PEEK[HEADER.FIELDS (FROM SUBJECT AUTHENTICATION-RESULTS)]<0.{MAX_HEADER}>)"

# Linear-time patterns only: an email is untrusted text.
TAG = re.compile(r"<[^<>]*>")
BLOCK_START = re.compile(r"<(style|script|head)\b", re.I)
BLOCK_END = {name: re.compile(r"</" + name + r"\s*>", re.I) for name in ("style", "script", "head")}
SIZE = re.compile(rb"RFC822\.SIZE ([0-9]{1,15})")
# The pieces of an Authentication-Results header, one alternative for each: a space, the ";" before the next
# result, a comment, the reason in the words of the server, a key with its value, and a word on its own.
PIECE = re.compile(r'''
    [ \t\r\n]+
  | (?P<next> ; )
  | \( (?: [^()"\\] | "[^()"\\]*" | \( [^()"\\]* \) )* \)
  | reason [ \t\r\n]*=[ \t\r\n]* "(?: [^"\\] | \\. )*" (?= [ \t\r\n;] | \Z )
  | (?P<key> [^ \t\r\n;()"=]+ ) [ \t\r\n]*=[ \t\r\n]*
    (?P<value> (?: "[^ \t\r\n;()"\\]*" )? [^ \t\r\n;()"]* ) (?= [ \t\r\n;(] | \Z )
  | (?P<word> [^ \t\r\n;()"=]+ ) (?= [ \t\r\n;(] | \Z )
''', re.X | re.S)


class ForwardError(Exception):
    """Telegram did not take a message. The email is left as it was, for the next check."""


class Inbox:
    def __init__(self, host, port, user, password, folder="INBOX", subject="", fields=(),
                 message_start="", message_end="", site="", sender="", dkim_domain="", checked_by=""):
        self.host, self.port, self.user, self.password, self.folder = host, port, user, password, folder
        self.subject = subject
        self.fields = [label for label in (name.strip().rstrip(":").strip() for name in fields) if label]
        self.message_start = message_start
        self.message_end = message_end
        self.site = site
        self.sender = sender.lower()  # empty = any sender
        self.dkim_domain = dkim_domain.lower()  # empty = no DKIM check
        self.checked_by = checked_by.lower()  # the server whose word counts for that; empty = any
        self.keywords = True  # whether the server keeps keywords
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
            piece = plain_words(what)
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
            # A server that says that it does not keep keywords may take one all the same, and forget it.
            kept = imap.response("PERMANENTFLAGS")[1][-1]
            self.keywords = kept is None or b"\\*" in kept or FAILED.encode() in kept
            uids = self.search(imap, "UNSEEN", *(("UNKEYWORD", FAILED) if self.keywords else ()))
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
            if len(head) >= MAX_HEADER:
                raise ValueError("they are too long")  # and what it has here is only the first half of one of them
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
        if not any(store(imap, uid, flag) for flag in flags if flag != FAILED or self.keywords):
            log.warning("The server does not let me mark an email: it will be sent again if the service restarts")
        self.done[uid] = ()

    def not_from_site(self, headers):
        """Why the email does not pass for one from the website ("" if it does)."""
        if self.sender and senders(headers) != [self.sender]:
            return "sender"
        if self.dkim_domain and self.dkim_domain not in signers(headers, self.checked_by):
            return "DKIM"
        return ""

    def summary(self, msg):
        """The configured fields and the message. If they are not there, the subject and the body as they are."""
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
        """({label: value} of the fields that are there, the message, the whole text) of an email. If its plain
        text has none of the fields, its HTML may: some websites only leave a hint in the first one.
        Without any of the fields there is no message either: only the whole text says who wrote it."""
        texts = []
        for kind in ("plain", "html"):
            texts.append(body_text(msg, kind))
            found, message = self.take(texts[-1])
            if found or (message and not self.fields):
                return found, message, texts[-1]
        return {}, "", next((text for text in texts if text.strip()), "")

    def take(self, text):
        lines = []
        for line in text.splitlines():
            line = line.replace("\xa0", " ").strip()
            if lines and (line == ":" or line.startswith(": ")):
                lines[-1] += line  # <b>Name</b>: Ana
            elif line:
                lines.append(line)
        message, others = split_message(lines, self.message_start, self.message_end)
        labels = [*self.fields, self.message_start.rstrip(": "), self.message_end.rstrip(": ")]
        # Outside of the message first: "Email: ..." may be something that the visitor has written in it.
        found = {**values(lines, labels), **values(others, labels)}
        return {label: found[label] for label in self.fields if found.get(label)}, message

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


def plain_words(text):
    """The longest run of whole words that a search can carry as they are: ASCII, without quotes or backslashes.
    Whole, because some servers (Gmail) look for words, and nothing has the word "n" of "Petición"."""
    runs = [[]]
    for word in text.split():
        if word.isascii() and word.isprintable() and '"' not in word and "\\" not in word:
            runs[-1].append(word)
        else:
            runs.append([])
    return max((" ".join(run) for run in runs), key=len)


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


def signers(headers, server=""):
    """The domains whose DKIM signature passed, according to the first Authentication-Results header.

    Only the first one counts: the mailbox server adds its own on top, and any further down came with the
    email, so the sender could have written them. But some servers add none to an email without a signature,
    and then the first one is the sender's too. If the name of the server is given (or ".example.net", for any
    whose name ends like that), only its word counts.
    """
    name, *results = auth_results(headers)
    if server and name != server and not (server[0] == "." and name.endswith(server)):
        return []
    found = {}
    for result in results:
        said = dict(result)
        # With a word on its own, what comes before may be only the first half of a domain. And of what is said twice,
        # one may be the sender's.
        if result[:1] != [("dkim", "pass")] or None in said.values() or len(said) < len(result):
            continue
        signed = said.get("header.d", "")
        _, at, user = said.get("header.i", f"@{signed}").rpartition("@")
        # The user of a signature is of its domain, or of one below it. A server that checks them takes nothing else.
        if at and user and ("." + user).endswith("." + (signed or user)):
            found.update({signed or user: None, user: None})
    return list(found)


def auth_results(headers):
    """[the name of the server ("" if it does not say it), then each result as a list of its keys and values:
    [("dkim", "pass"), ("header.d", "example.com")]. A word on its own is a key, and None].

    The sender chooses some of what a server writes here (the address it came from, the domain and the name of
    the signature), and with a quote or a bracket in them could make the rest read as something else. So with
    anything out of place, or that can be read in two ways, the whole header counts for nothing.
    """
    # As it came: get_all() decodes the "=?utf-8?q?...?=" that the sender may have put in an address.
    header = next((str(value) for name, value in headers.raw_items() if name.lower() == "authentication-results"), "")
    header, parts, pos = header.lower(), [[]], 0
    while pos < len(header):
        piece = PIECE.match(header, pos)
        if not piece:
            return [""]
        pos = piece.end()
        if piece["next"]:
            parts.append([])
        elif piece["word"]:
            parts[-1].append((piece["word"], None))
        elif piece["key"]:
            if "." in piece["key"] and header.startswith("(", pos):  # header.d=example.com(.attacker.example
                return [""]
            parts[-1].append((piece["key"], piece["value"].replace('"', "")))
    if parts[0] and parts[0][0][1] is None:
        return [parts[0][0][0].partition("/")[0], *parts[1:]]  # "mx.example.net/4Q1": with the number of the email
    return ["", *parts]


def attachments(msg):
    """The names of the files that come with the email. Not the pictures inside its text, like a logo."""
    try:
        return [short(part.get_filename() or "?") for part in msg.iter_attachments() if part.is_attachment()]
    except Exception:  # the parser again: a strange email is no reason not to forward its text
        return []


def body_text(msg, kind):
    """The text of an email from its "plain" or its "html" part. "" if it does not have one."""
    part = msg.get_body(preferencelist=(kind,))
    if part is None:
        return ""
    text = decoded(part)
    return (html_to_text(text) if kind == "html" else text)[:MAX_TEXT]


def decoded(part):
    """The text of a part. A charset Python doesn't know (or an empty one) falls back to UTF-8."""
    payload = (part.get_payload(decode=True) or b"")[:MAX_PART]
    try:
        return payload.decode(part.get_content_charset() or "utf-8", errors="replace")
    except (LookupError, ValueError):
        return payload.decode("utf-8", errors="replace")


def html_to_text(content):
    """HTML → text in one forward pass: drops the style, script and head blocks, then the tags."""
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
    """Matches "Label", "Label *", "Label:" and "Label: value", with the value as its group."""
    return re.compile(re.escape(label) + r"[\s*]*(?::\s*(.*))?", re.I)


def values(lines, labels):
    """{label: its value} of the labels that are there: what comes after "Label:", or the next line if there is
    nothing else on that one. "" if it is empty: what comes next is another of the labels."""
    labels = sorted(filter(None, labels), key=len, reverse=True)
    patterns = [(label, labelled(label)) for label in labels]
    # The label of each line and what there is after its colon, if it is one of them.
    marks = [next(((label, m.group(1)) for label, m in ((label, p.fullmatch(line)) for label, p in patterns) if m), None)
             for line in lines]
    times, found = collections.Counter(mark[0] for mark in marks if mark), {}
    for i, mark in enumerate(marks):
        if not mark or found.get(mark[0]):
            continue
        label, value = mark
        if not value and i + 1 < len(lines):
            other = marks[i + 1]
            # "Preferred contact" and, below, "Email": the value, and not the next label, if that label is also
            # on another line and another one comes after this.
            if not other or (other[1] is None and times[other[0]] > 1 and other[0] != label
                             and (i + 2 == len(lines) or marks[i + 2])):
                value = lines[i + 1]
        found[label] = value or ""
    for label in labels:
        if label not in found:  # or "Label value", but not a longer word that starts the same
            loose = re.compile(re.escape(label) + r"(?!\w)[\s*:]*(.*)", re.I)
            m = next(filter(None, map(loose.match, lines)), None)
            if m:
                found[label] = m.group(1)
    return found


def split_message(lines, start, end):
    """(the message, the lines that are not part of it). The message goes from the line that starts with `start`,
    with what there is after its colon ("Message: hello"), to the last one that starts with `end`: the visitor may
    write one like that too, and a line too many is better than half a message."""
    if start:
        same_line = re.compile(re.escape(start.rstrip(": ")) + r"(?:\s*:|[^:]*:\s)\s*(.+)", re.I)
        for i, line in enumerate(lines):
            if line.lower().startswith(start.lower()):
                m = same_line.match(line)
                rest = ([m.group(1)] if m else []) + lines[i + 1:]
                ends = [j for j, other in enumerate(rest) if end and other.lower().startswith(end.lower())]
                stop = ends[-1] if ends else len(rest)
                # Its label stays: with an empty field before it, what comes after the message is not its value.
                return "\n".join(rest[:stop]), [*lines[:i], start.rstrip(": "), *rest[stop:]]
    return "", lines


def short(text):
    """A subject for a notice: one line, without control characters, at most MAX_SUBJECT characters. "?" if
    there is none, or it can't be read (None)."""
    text = " ".join("".join(c if c.isprintable() else " " for c in (text or "")[:MAX_SUBJECT * 2]).split())
    return (text[:MAX_SUBJECT] + "…" if len(text) > MAX_SUBJECT else text) or "?"


def describe(error):
    """An error for the log: its type and a short repr, so text from an email can't add lines to it."""
    return f"{type(error).__name__}: {str(error)!r:.200}"
