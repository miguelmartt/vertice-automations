"""Sends email over SMTP (STARTTLS, SSL or a plain local relay). Used by the weekly reports and the invoices."""

import logging
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formatdate, make_msgid, parseaddr

from config import ConfigError

log = logging.getLogger("mailer")

PORTS = {"starttls": 587, "ssl": 465, "none": 25}
TIMEOUT = 30


class MailError(Exception):
    """maybe: the connection was lost while the email was on its way, so it may have been sent or not."""

    def __init__(self, message, maybe=False):
        super().__init__(message)
        self.maybe = maybe


class _InDoubt:
    """Tells an email that the server refused from one whose answer was lost."""

    def data(self, msg):
        try:
            return super().data(msg)
        except smtplib.SMTPResponseException:
            raise
        except OSError as e:  # disconnections too: they are OSErrors
            raise MailError(f"the server stopped answering while the email was being sent ({_why(e)})", True) from None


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


def build(sender, to, subject, text, html=None, attachments=(), reference=None):
    """attachments: (filename, bytes, "type/subtype") tuples.

    reference is a name for the email. The same email sent again has the same Message-ID, so a mailbox that
    already has it (Gmail, for one) does not show it twice.
    """
    domain = parseaddr(sender)[1].rpartition("@")[2] or "localhost"
    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = ", ".join(to)
    msg["Subject"] = " ".join(subject.split())
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = f"<{reference}@{domain}>" if reference else make_msgid(domain=domain)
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
    """Sends it to every address of `to`, and to those of `copy_to` without the others knowing.

    Returns the addresses that the server refused, {address: why}, if it took the email for some other. If it
    took it for none, or anything else fails, raises MailError.
    """
    msg = build(settings.need("SMTP_FROM"), to, subject, text, html, attachments, reference)
    smtp = connect(settings)
    try:
        refused = smtp.send_message(msg, to_addrs=[*to, *copy_to])
    except smtplib.SMTPRecipientsRefused as e:
        raise MailError("; ".join(f"{address}: {_answer(*why)}" for address, why in e.recipients.items())) from None
    except OSError as e:
        raise MailError(_why(e)) from None
    finally:
        # The server already has the email, or already said no: what happens from here on changes nothing.
        try:
            smtp.quit()
        except OSError:
            smtp.close()
    log.info("Email %r sent to %s", subject, ", ".join(address for address in to if address not in refused))
    return {address: _answer(*why) for address, why in refused.items()}


def check(settings):
    """The server takes the login and the sender. Nothing is sent."""
    host, sender = settings.need("SMTP_HOST"), parseaddr(settings.need("SMTP_FROM"))[1]
    smtp = connect(settings)
    try:
        smtp.ehlo_or_helo_if_needed()
        code, answer = smtp.mail(sender)
        if code != 250:
            raise MailError(f"{host} does not take {sender} as the sender: {_answer(code, answer)}")
        smtp.rset()
        smtp.quit()
    except OSError as e:
        raise MailError(f"{host}: {_why(e)}") from None
    finally:
        smtp.close()
    login = "the login" if settings.get_str("SMTP_USER") else "a connection without login"
    return f"{host} takes {login}, and {sender} as the sender"


def _why(error):
    if isinstance(error, smtplib.SMTPResponseException):
        return _answer(error.smtp_code, error.smtp_error)
    return str(error) or type(error).__name__


def _answer(code, text):
    """What a server said, in one line."""
    text = text.decode(errors="replace") if isinstance(text, bytes) else str(text)
    return " ".join(f"{code} {text}".split())[:300]
