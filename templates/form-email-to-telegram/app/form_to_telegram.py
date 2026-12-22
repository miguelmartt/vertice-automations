"""Contact form (email) → Telegram.

Every CHECK_EVERY_SECONDS it looks for unread emails whose subject contains SUBJECT_KEYWORD, sends a
summary of each one that comes from the website (FORM_FROM, with its DKIM signature) to Telegram and
marks it as read. If the mailbox cannot be read for FAILURES_BEFORE_ALERT checks in a row, it says so
on Telegram (once), and again when it works. If Telegram is what fails, the email waits for the next check.

systemd starts it as the form-to-telegram user:
    python3 form_to_telegram.py /etc/form-to-telegram/form-to-telegram.env
With --check it tries the settings, the mailbox and the bot, sends nothing, and exits.
"""

import logging
import os
import signal
import sys
import threading

import check
import config
import messages
from inbox import ForwardError, Inbox, auth_results, describe, senders, signers
from messages import t
from telegram import Telegram, TelegramError

log = logging.getLogger("form-to-telegram")
DEFAULT_CONFIG = "/etc/form-to-telegram/form-to-telegram.env"
EXAMPLE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "form-to-telegram.env.example")
SLOW = 300  # seconds between checks once the mailbox has failed enough to say so


class Watcher:
    def __init__(self, inbox, telegram, chat_id, every=60, failures_before_alert=5):
        self.inbox = inbox
        self.tg = telegram
        self.chat_id = chat_id
        self.every = every
        self.failures_before_alert = failures_before_alert
        self.failures = 0
        self.told = False  # whether the chat knows that the mailbox can't be read

    def check_once(self):
        try:
            self.inbox.check(self.send)
        except ForwardError as e:
            # The mailbox was read: only Telegram failed, so this is not a "mailbox down".
            log.warning("Could not forward a form email to Telegram; trying again on the next check: %s", e)
        except Exception as e:
            self.failures += 1
            log.warning("Could not read the mailbox (%d in a row): %s", self.failures, describe(e))
            if self.failures >= self.failures_before_alert and not self.told:
                self.told = self.notify(t("mailbox_down", user=self.inbox.user, error=describe(e)))
            return
        if self.told:
            self.told = not self.notify(t("mailbox_back", user=self.inbox.user))
        self.failures = 0

    def send(self, text):
        # No link previews: Telegram would fetch any link someone typed into the form.
        self.tg.send(self.chat_id, text, link_preview_options={"is_disabled": True})

    def notify(self, text):
        """Whether it went out. If not (the whole network is down, say), the next check tries again."""
        try:
            self.send(text)
            return True
        except Exception as e:
            log.warning("Could not send the mailbox status to Telegram either: %s", describe(e))
            return False

    def wait(self):
        """Seconds until the next check. Many mail servers block whoever keeps trying a wrong password, so
        it slows down once it is clear that this is not a hiccup."""
        return max(self.every, SLOW) if self.failures >= self.failures_before_alert else self.every

    def loop(self, stop):
        while not stop.is_set():
            self.check_once()
            stop.wait(self.wait())


def form_senders(cfg):
    """(FORM_FROM, DKIM_DOMAIN) as the inbox wants them: "" switches a check off."""
    sender = cfg.get_str("FORM_FROM")
    if not sender:
        raise config.ConfigError("FORM_FROM is not set: the address your website sends the form emails from "
                                 "(or any, to forward them from any sender)")
    if sender.lower() == "any":
        sender = ""
    elif "@" not in sender:
        raise config.ConfigError(f"FORM_FROM must be an email address or any, not {sender!r}")
    dkim = cfg.get_str("DKIM_DOMAIN")
    if dkim.lower() == "off":
        dkim = ""
    elif not dkim:
        dkim = sender.rpartition("@")[2]
    return sender, dkim


def build(cfg):
    """Raises ConfigError (or TelegramError, for the token) if something is wrong in the config file."""
    messages.set_language(cfg.get_str("LANGUAGE", "en"))
    sender, dkim = form_senders(cfg)
    inbox = Inbox(
        cfg.need("IMAP_HOST"), cfg.get_int("IMAP_PORT", 993, 1, 65535), cfg.need("IMAP_USER"),
        cfg.need("IMAP_PASSWORD"), folder=cfg.get_str("IMAP_FOLDER", "INBOX"), subject=cfg.get_str("SUBJECT_KEYWORD"),
        fields=cfg.get_list("FIELDS"), message_start=cfg.get_str("MESSAGE_START"),
        message_end=cfg.get_str("MESSAGE_END"), site=cfg.get_str("SITE_NAME"), sender=sender, dkim_domain=dkim,
        checked_by=cfg.get_str("DKIM_CHECKED_BY"),
    )
    return Watcher(inbox, Telegram(cfg.need("BOT_TOKEN")), cfg.need_int("TELEGRAM_CHAT_ID"),
                   every=cfg.get_int("CHECK_EVERY_SECONDS", 60, 1),
                   failures_before_alert=cfg.get_int("FAILURES_BEFORE_ALERT", 5, 1))


def run_check(path):
    """--check. Returns the exit code."""
    checks, found = check.Check("Contact form → Telegram", path), {}

    def settings():
        cfg = config.load(path)
        found["watcher"] = build(cfg)
        check.settings(checks, cfg, EXAMPLE)
        return "valid"

    if not checks.run("Settings", settings):
        return checks.finish()
    watcher = found["watcher"]
    box = watcher.inbox
    checks.run("Telegram", lambda: check.telegram(watcher.tg, watcher.chat_id))

    def mailbox():
        try:
            waiting, found["headers"], found["email"] = box.look()
        except OSError as e:
            raise RuntimeError(f"{box.host}, port {box.port}: {e}") from None
        return f"{box.user} can read {box.folder}; {waiting} form email(s) waiting to be forwarded"

    if not checks.run("Mailbox", mailbox):
        if box.port == 143:
            checks.warn("Mailbox", "IMAP_PORT has to be the one for SSL/TLS, normally 993")
        return checks.finish()
    headers = found["headers"]
    checks.run("Last form email", lambda: last_email(box, headers, found["email"]))
    if headers is not None and box.sender and not box.dkim_domain:
        domain = box.sender.rpartition("@")[2]
        if domain in signers(headers):
            checks.warn("Last form email", f"DKIM_DOMAIN is off, but {domain} signed it: leave DKIM_DOMAIN empty, "
                                           "and emails that only pretend to come from your website will be kept out")
    return checks.finish()


def last_email(box, headers, msg):
    """Whether the last email with the subject of the form would be forwarded, and what would be taken from it.
    It names the fields, never what the visitor wrote."""
    if headers is None:
        raise check.Off("there is none with that subject yet: send yourself a test through the form and check again")
    reason = box.not_from_site(headers)
    if reason == "sender":
        raise RuntimeError(f"it comes from {', '.join(senders(headers)) or 'nobody'}, not from FORM_FROM "
                           f"({box.sender}), so it would not be forwarded")
    signed, checked_by = ", ".join(signers(headers)), auth_results(headers)[0]
    if reason and box.dkim_domain in signers(headers):
        raise RuntimeError(f"it would not be forwarded: the one who says that its signature is valid is "
                           f"{checked_by or 'a server without a name'}, not DKIM_CHECKED_BY ({box.checked_by})")
    if reason:
        raise RuntimeError("it would not be forwarded: " + (
            f"the signature is of {signed}, not of {box.dkim_domain}. If that is who sends your website's emails, put it "
            "in DKIM_DOMAIN" if signed else
            "your mail server does not say that it has a valid DKIM signature (see Checking the sender in the README)"))
    if msg is None:
        return "it comes from your website, but it is too big: you would only get a notice"
    found, message, _ = box.read(msg)
    signature = f", signed by {box.dkim_domain} according to {checked_by or 'your server'}" if box.dkim_domain else ""
    if box.fields and not found:
        return (f"it would be forwarded{signature}, but as it is, the subject and the text: none of the FIELDS "
                f"({', '.join(box.fields)}) has anything there")
    parts = [f"fields found: {', '.join(found)}"] if box.fields else []
    missing = [label for label in box.fields if label not in found]
    if missing:
        parts.append(f"empty or not there: {', '.join(missing)}")
    if box.message_start:
        parts.append("the message too" if message else f"no message: no text after {box.message_start!r}")
    return f"it would be forwarded{signature}" + "".join("; " + part for part in parts)


def main(argv=None):
    path, checking = check.arguments("form_to_telegram.py", DEFAULT_CONFIG, argv)
    if checking:
        return run_check(path)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s", stream=sys.stdout)
    try:
        watcher = build(config.load(path))
    except (config.ConfigError, TelegramError) as e:
        log.error("%s", e)
        return config.EXIT_CODE
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    log.info("Form to Telegram %s: watching %s for form emails (sender: %s, DKIM: %s)", check.VERSION,
             watcher.inbox.user, watcher.inbox.sender or "any", watcher.inbox.dkim_domain or "off")
    watcher.loop(stop)
    log.info("Stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
