"""The --check option of every template: tries the settings and each connection once, and says what is wrong.

Shared module: every template ships an identical copy, so each one stays self-contained.

It sends no message and changes nothing, so it is safe before the first start and while the service runs.
"""

import argparse
import os
import tempfile

from telegram import TelegramError

VERSION = "1.1.0"  # of vertice-automations; the same as the latest one in CHANGELOG.md


class Off(Exception):
    """Raised by a test of something that is not set up: neither right nor wrong."""


class Check:
    """Runs the tests one by one and prints a line for each: ok, off, a warning or what fails."""

    def __init__(self, title, path):
        self.failed = 0
        print(f"{title} {VERSION} · {path}\n", flush=True)

    def run(self, name, test):
        """test() returns what to say when it works. Off means there is nothing to test; any other
        exception is a failure. Returns whether it did not fail."""
        try:
            self.line("ok", name, test())
        except Off as e:
            self.line("off", name, e)
        except Exception as e:
            self.failed += 1
            self.line("FAIL", name, str(e) or type(e).__name__)
            return False
        return True

    def warn(self, name, text):
        self.line("!!", name, text)

    @staticmethod
    def line(mark, name, text):
        # Some of it comes from outside, like the sender of an email: nothing that a terminal would obey.
        text = "".join(c if c.isprintable() else "?" for c in " ".join(str(text).split())[:500])
        print(f"  {mark:<5}{name}: {text}", flush=True)

    def finish(self):
        """The last line. Returns the exit code: 0 if nothing failed."""
        if self.failed:
            print(f"\n{self.failed} thing{'s' if self.failed > 1 else ''} to fix. Nothing was sent.")
            return 1
        print("\nEverything that is set up works. Nothing was sent.")
        return 0


def arguments(program, default, argv=None):
    """The command line of every service: [--check] [settings file]. Returns (the file, whether to check)."""
    parser = argparse.ArgumentParser(prog=program)
    parser.add_argument("config", nargs="?", default=default, help=f"the settings file (default: {default})")
    parser.add_argument("--check", action="store_true",
                        help="try the settings and every connection, without sending anything, and exit")
    parser.add_argument("--version", action="version", version=VERSION)
    args = parser.parse_args(argv)
    return args.config, args.check


def settings(check, cfg, example, also=()):
    """What looks odd in the settings file: repeated keys, values between quotes, names that do not exist."""
    for note in cfg.notes:
        check.warn("Settings", note)
    for key in cfg.unknown(example, also):
        check.warn("Settings", f"{key} is not one of the settings: is it a typo?")


def telegram(tg, chat_id):
    """The token is good and the bot may write to the chat, which only sees "typing…" for a moment."""
    try:
        name = "@" + tg.call("getMe")["username"]
    except TelegramError as e:
        if e.status in (401, 404):
            raise RuntimeError("Telegram does not accept the bot token: copy it again from @BotFather") from None
        raise
    try:
        tg.call("sendChatAction", {"chat_id": chat_id, "action": "typing"})
    except TelegramError as e:
        if e.status in (400, 403):
            raise RuntimeError(f"{name} can't write to the chat {chat_id}: open the bot in Telegram, press Start "
                               f"and check TELEGRAM_CHAT_ID ({e})") from None
        raise
    return f"{name} can write to the chat {chat_id}"


def folder(path):
    """The service can write its state there. Run --check as the service's user, or this proves nothing."""
    if not os.path.isdir(path):
        raise Off(f"systemd creates {path} the first time the service starts")
    with tempfile.TemporaryFile(dir=path):
        pass
    return path
