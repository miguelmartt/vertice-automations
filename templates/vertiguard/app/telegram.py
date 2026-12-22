"""Minimal Telegram Bot API client using only the standard library.

Shared module: every template ships an identical copy, so each one stays self-contained.
"""

import html
import http.client
import json
import logging
import re
import time
import urllib.error
import urllib.request

log = logging.getLogger("telegram")

MAX_TEXT = 4096
MAX_WAIT = 60  # longest "retry after" (HTTP 429) that is waited out; a longer one is an error
RETRY_WAIT = 3  # seconds before the second try when Telegram can't be reached or fails on its side
POLL_WAIT = 5  # the same for long polling, which never gives up: twice as long after each failure, up to MAX_WAIT
TOKEN = re.compile(r"[0-9]+:[A-Za-z0-9_-]+")  # what @BotFather hands out: 123456789:AAE…
RETRY_AFTER = re.compile(r'"retry_after"\s*:\s*([0-9]{1,6})')


class TelegramError(Exception):
    def __init__(self, message, retry_after=None, status=None, temporary=False):
        super().__init__(message)
        self.retry_after = retry_after  # seconds Telegram asked to wait, if it said "Too Many Requests"
        self.status = status  # HTTP status of the answer; None if there was none
        self.temporary = temporary  # Telegram could not be reached, or failed on its side (5xx)


class Telegram:
    def __init__(self, token):
        # Checked up front: anything else (a space, a newline, a slash…) would end up inside the URL.
        if not TOKEN.fullmatch(token or ""):
            raise TelegramError("The bot token does not look like one from @BotFather (123456789:AAE…)")
        self._url = f"https://api.telegram.org/bot{token}/"

    def call(self, method, params=None, timeout=30):
        """Calls a Bot API method, and once more if that can help: after the wait Telegram asks for (HTTP 429),
        or a moment after a network problem or an error on its side. Long polling has its own retries.

        If the answer to a message is what got lost, the message arrives twice. Better than not at all.
        """
        try:
            return self._call(method, params, timeout)
        except TelegramError as e:
            wait = RETRY_WAIT if e.temporary and method != "getUpdates" else e.retry_after
            if wait is None or wait > MAX_WAIT:
                raise
            log.warning("%s; trying again in %d s", e, wait)
        time.sleep(wait)
        return self._call(method, params, timeout)

    def _call(self, method, params, timeout):
        req = urllib.request.Request(
            self._url + method,
            data=json.dumps(params or {}).encode(),
            headers={"Content-Type": "application/json"},
        )
        # Errors never include the URL: the token is inside it.
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.load(r)["result"]
        except urllib.error.HTTPError as e:
            detail = read_error(e)
            wait = RETRY_AFTER.search(detail) if e.code == 429 else None
            raise TelegramError(f"{method}: HTTP {e.code} {detail}", int(wait.group(1)) if wait else None,
                                status=e.code, temporary=e.code >= 500) from None
        except OSError as e:
            raise TelegramError(f"{method}: {getattr(e, 'reason', e)}", temporary=True) from None
        except http.client.HTTPException as e:
            # An answer cut halfway, for example. InvalidURL is one too, with the URL in its message: only the type.
            raise TelegramError(f"{method}: {type(e).__name__}", temporary=True) from None
        except (ValueError, KeyError) as e:
            raise TelegramError(f"{method}: {type(e).__name__}") from None  # not an answer from the Bot API

    def send(self, chat_id, text, markdown=False, html=False, **extra):
        """Sends a message. If Telegram rejects the Markdown or HTML, it is sent again as plain text."""
        params = {"chat_id": chat_id, "text": fit_html(text) if html else text[:MAX_TEXT], **extra}
        mode = "HTML" if html else "Markdown" if markdown else None
        if mode:
            try:
                return self.call("sendMessage", {**params, "parse_mode": mode})
            except TelegramError as e:
                if "can't parse entities" not in str(e):
                    raise
                log.warning("Telegram rejected the %s; sending as plain text", mode)
                if html:
                    params["text"] = plain(text)[:MAX_TEXT]
        return self.call("sendMessage", params)

    def edit(self, chat_id, message_id, text, html=False, **extra):
        """Replaces the text (and buttons) of a message. Editing it to the same content is not an error."""
        params = {"chat_id": chat_id, "message_id": message_id, "text": fit_html(text) if html else text[:MAX_TEXT],
                  **extra}
        if html:
            params["parse_mode"] = "HTML"
        try:
            return self.call("editMessageText", params)
        except TelegramError as e:
            if "message is not modified" in str(e):
                return None
            raise

    def send_long(self, chat_id, text, **extra):
        """Plain text of any length, split into several messages if needed."""
        for piece in split(text):
            self.send(chat_id, piece, **extra)

    def updates(self, offset, timeout=50, allowed=("message", "callback_query")):
        """Long polling. Removes a webhook left by another tool (n8n, for example) if there is one."""
        params = {"offset": offset, "timeout": timeout, "allowed_updates": list(allowed)}
        try:
            return self.call("getUpdates", params, timeout=timeout + 20)
        except TelegramError as e:
            if "webhook is active" not in str(e):
                raise
            log.info("The bot had a webhook set; removing it to use long polling")
            self.call("deleteWebhook")
            return []

    def listen(self, handle, stop, state=None, allowed=("message", "callback_query")):
        """Calls handle(update) for each update, until stop (a threading.Event) is set.

        With a State, its place is written down before handling an update, not after. If the update is what
        stops the service (restarting it from the chat, say), it must not do it again on every start.
        """
        def keep(place):
            if state is not None:
                try:
                    state.set("telegram_offset", place)
                except OSError as e:
                    log.error("Could not save the place in the updates: %s", e)  # a full disk: go on
            return place

        offset, wait = (state.get("telegram_offset", 0) if state is not None else 0), POLL_WAIT
        while not stop.is_set():
            try:
                updates = self.updates(offset, allowed=allowed)
            except TelegramError as e:
                log.warning("%s", e)
                stop.wait(max(wait, min(e.retry_after or 0, MAX_WAIT)))
                wait = min(wait * 2, MAX_WAIT)
                continue
            wait = POLL_WAIT
            if not updates and offset:
                # Nothing is pending, so there is no place to keep. After a week without updates Telegram starts at
                # a random number, and asking from the old place would throw away the ones below it.
                offset = keep(0)
            for update in updates:
                offset = keep(update["update_id"] + 1)
                try:
                    handle(update)
                except Exception:
                    log.exception("Could not handle an update")


def read_error(e):
    """The start of an HTTP error's body, if it can be read at all."""
    try:
        return e.read().decode(errors="replace")[:300]
    except (OSError, http.client.HTTPException):
        return ""
    finally:
        e.close()


def split(text, limit=MAX_TEXT):
    """Pieces of up to limit characters, cut at the end of a line, or of a word if there is no line to cut at."""
    pieces = []
    while len(text) > limit:
        # Not in the first half: a short piece would be followed by one that is too long all the same.
        cut = max(text.rfind("\n", limit // 2, limit + 1), 0) or max(text.rfind(" ", limit // 2, limit + 1), 0)
        pieces.append(text[:cut or limit])
        text = text[cut + 1:] if cut else text[limit:]
    return pieces + [text]


def fit_html(text):
    """Telegram's limit is for the text that is read, without the tags. A longer message loses whole lines
    from the end: cutting it anywhere could break a tag, and Telegram rejects the message then."""
    if len(plain(text)) <= MAX_TEXT:
        return text
    lines, room = [], MAX_TEXT - 1
    for line in text.split("\n"):
        room -= len(plain(line)) + 1
        if room < 0:
            break
        lines.append(line)
    return "\n".join(lines + ["…"]) if lines else text[:MAX_TEXT]


def md(value):
    """Escapes a value for Telegram's Markdown (the underscores of a file name, for example)."""
    text = str(value)
    for c in "_*`[":
        text = text.replace(c, "\\" + c)
    return text


def plain(text):
    """HTML message → plain text, for when Telegram rejects the markup.

    [^<>] stops at the next "<", so a text full of unclosed "<" takes linear time, not quadratic.
    """
    return html.unescape(re.sub(r"<[^<>]*>", "", text))
