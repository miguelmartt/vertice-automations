"""Sends email over SMTP (STARTTLS, SSL or a plain local relay). Used by the weekly reports and the invoices."""

import hashlib
import logging
import re
import smtplib
import ssl
from email.headerregistry import Address
from email.message import EmailMessage
from email.utils import formatdate, make_msgid

from config import ConfigError

log = logging.getLogger("mailer")

PORTS = {"starttls": 587, "ssl": 465, "none": 25}
TIMEOUT = 30
PATIENCE = 120  # before saying that it took an email, a server may look for viruses in it and deliver it
WORD = r"[^\s<>()\[\]\\\"@,;:]+"
BARE = rf"{WORD}@{WORD}"
ADDRESS = re.compile(rf'''[\s,;]*(?:({BARE})(?:\s*\(([^()]*)\))?            # ana@example.com, or ana@example.com (Ana)
                         |("[^"]*"|{BARE}|[^<>@]*?)\s*<\s*({BARE})\s*>   # Ana <ana@example.com>
                         |([\w.-]+))                                     # root
                         \s*(?=[,;]|$)''', re.VERBOSE)
NO_AT = re.compile(r"(?:^|,)\s*([\w-]+(?:\.[\w-]+)+)\s*,")  # luis.example.com, which is no name for Ana


class MailError(Exception):
    """maybe: the connection was lost while the email was on its way, so it may have been sent or not."""

    def __init__(self, message, maybe=False):
        super().__init__(message)
        self.maybe = maybe


class _InDoubt:
    """Tells an email that the server refused from one whose answer was lost."""

    def data(self, msg):
        self.sock.settimeout(PATIENCE)
        try:
            return super().data(msg)
        except smtplib.SMTPResponseException:
            raise
        except OSError as e:  # disconnections too: they are OSErrors
            raise MailError(f"the server stopped answering while the email was being sent ({_why(e)})", True) from None
        finally:
            if self.sock:
                self.sock.settimeout(TIMEOUT)


class _Smtp(_InDoubt, smtplib.SMTP):
    pass


class _SmtpSsl(_InDoubt, smtplib.SMTP_SSL):
    pass


def missing_settings(settings):
    return [key for key in ("SMTP_HOST", "SMTP_FROM") if not settings.get_str(key)]


def security(settings):
    """(starttls, ssl or none; the port)."""
    name = settings.get_str("SMTP_SECURITY", "starttls").lower()
    if name not in PORTS:
        raise ConfigError(f"SMTP_SECURITY must be starttls, ssl or none, not {name!r}")
    return name, settings.get_int("SMTP_PORT", PORTS[name], 1, 65535)


def addresses(text, local=False, single=False):
    """[Address] of a text with one or more, separated by commas: ana@example.com, or Ana <ana@example.com>. The
    name may have commas too, as in Your Company, S.L. <you@example.com>. ValueError if something else is there.
    local: a name on its own, like root, is a mailbox of the server of the emails. single: whatever is before the
    address is its name, even if it looks like another one without its @."""
    text = text.strip()
    if len(text) > 1 and text[0] == text[-1] and text[0] in "\"'" and text[0] not in text[1:-1]:
        text = text[1:-1]  # all of it between quotes
    found, at = [], 0
    while text[at:].strip(" ,;"):
        match = ADDRESS.match(text, at)
        if not match:
            raise ValueError(f"{text[at:].strip(' ,;')!r} is not an email address")
        bare, comment, name, inside, mailbox = match.groups()
        name = (name or comment or "").strip()
        if len(name) > 1 and name[0] == name[-1] == '"':
            name = name[1:-1]
        elif NO_AT.search(name) and not single:
            raise ValueError(f"{NO_AT.search(name)[1]!r} is not an email address")
        if mailbox and not local:
            raise ValueError(f"{mailbox!r} is not an email address")
        user, _, domain = (bare or inside or mailbox).partition("@")
        found.append(Address(name, user, domain if domain.isascii() else domain.encode("idna").decode()))
        at = match.end()
    return found


def recipients(settings, key, single=False):
    """The addresses of a setting."""
    try:
        return addresses(settings.get_str(key), local=security(settings)[0] == "none", single=single)
    except ValueError as e:
        raise ConfigError(f"{key}: {e}") from None


def sender(settings):
    settings.need("SMTP_FROM")
    found = recipients(settings, "SMTP_FROM", single=True)
    if len(found) != 1:
        raise ConfigError("SMTP_FROM must have a single address, like Your Company <billing@example.com>")
    return found[0]


def build(sender, to, subject, text, html=None, attachments=(), reference=None):
    """attachments: (filename, bytes, "type/subtype") tuples.

    reference is a name for the email. The same email sent again has the same Message-ID, so a mailbox that
    already has it (Gmail, for one) does not show it twice.
    """
    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = to
    msg["Subject"] = " ".join(subject.split())
    msg["Date"] = formatdate(localtime=True)
    domain = sender.domain or "localhost"
    digest = hashlib.sha256((reference or "").encode()).hexdigest()[:40]  # it can have anything in it
    msg["Message-ID"] = f"<{digest}@{domain}>" if reference else make_msgid(domain=domain)
    msg.set_content(text)
    if html:
        msg.add_alternative(html, subtype="html")
    for filename, data, mime_type in attachments:
        maintype, _, subtype = mime_type.partition("/")
        msg.add_attachment(data, maintype=maintype, subtype=subtype, filename=filename)
    return msg


def connect(settings):
    """A connection to the SMTP server, encrypted and logged in as the settings say."""
    host = settings.need("SMTP_HOST")
    name, port = security(settings)
    context = ssl.create_default_context()
    try:
        if name == "ssl":
            smtp = _SmtpSsl(host, port, timeout=TIMEOUT, context=context)
        else:
            smtp = _Smtp(host, port, timeout=TIMEOUT)
    except OSError as e:
        raise MailError(f"{host}:{port}: {_why(e)}") from None
    try:
        if name == "starttls":
            smtp.starttls(context=context)
        user = settings.get_str("SMTP_USER")
        if user:
            smtp.login(user, settings.get_str("SMTP_PASSWORD"))
    except OSError as e:  # smtplib's errors are OSErrors
        smtp.close()
        raise MailError(f"{host}:{port}: {_why(e)}") from None
    return smtp


def send(settings, to, subject, text, html=None, attachments=(), copy_to=(), reference=None):
    """Sends it to every address of `to`. Once it is sent, also to those of `copy_to`, without the others knowing.

    Returns the addresses that the server refused, {address: why}. If it took the email for none of `to`, or
    anything else fails, raises MailError.
    """
    origin = sender(settings)
    msg = build(origin, to, subject, text, html, attachments, reference)
    smtp = connect(settings)
    try:
        refused = _deliver(smtp, origin, to, msg)
        if all(address.addr_spec in refused for address in to):
            raise MailError("; ".join(f"{address}: {why}" for address, why in refused.items()))
        log.info("Email %r sent to %s", subject, listed(address for address in to if address.addr_spec not in refused))
        if copy_to:
            try:
                refused.update(_deliver(smtp, origin, copy_to, msg))
            except MailError as e:
                refused.update((address.addr_spec, str(e)) for address in copy_to)
    finally:
        # The server already has the email, or already said no: what happens from here on changes nothing.
        try:
            smtp.quit()
        except OSError:
            smtp.close()
    return refused


def _deliver(smtp, sender, to, msg):
    """Returns the addresses that the server refused, which may be all of them."""
    names = [address.addr_spec for address in to]
    try:
        refused = smtp.send_message(msg, sender.addr_spec, names)
    except smtplib.SMTPRecipientsRefused as e:
        # Nobody gets it. With a 421 the server hangs up at one of them, and it is not asked about the rest.
        last = list(e.recipients.values())[-1]
        refused = {name: e.recipients.get(name, last) for name in names}
    except OSError as e:
        raise MailError(_why(e)) from None
    return {address: _answer(*why) for address, why in refused.items()}


def listed(addresses):
    """Without their names: ana@example.com, luis@example.com"""
    return ", ".join(address.addr_spec for address in addresses)


def reasons(refused):
    """What send returns, in one line: ana@example.com (550 No such user); luis@example.com (...)"""
    return "; ".join(f"{address} ({why})" for address, why in refused.items())


def check(settings):
    """The server takes the login and the sender. Nothing is sent."""
    host, address = settings.need("SMTP_HOST"), sender(settings).addr_spec
    smtp = connect(settings)
    try:
        smtp.ehlo_or_helo_if_needed()
        code, answer = smtp.mail(address)
        if code != 250:
            raise MailError(f"{host} does not take {address} as the sender: {_answer(code, answer)}")
        smtp.rset()
        smtp.quit()
    except OSError as e:
        raise MailError(f"{host}: {_why(e)}") from None
    finally:
        smtp.close()
    login = "the login" if settings.get_str("SMTP_USER") else "a connection without login"
    return f"{host} takes {login}, and {address} as the sender"


def _why(error):
    if isinstance(error, smtplib.SMTPResponseException):
        return _answer(error.smtp_code, error.smtp_error)
    return str(error) or type(error).__name__


def _answer(code, text):
    """What a server said, in one line."""
    text = text.decode(errors="replace") if isinstance(text, bytes) else str(text)
    return " ".join(f"{code} {text}".split())[:300]
