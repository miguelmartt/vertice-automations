"""Minimal Google Gemini client (REST generateContent) using only the standard library.

Shared module: every template ships an identical copy, so each one stays self-contained.
"""

import http.client
import json
import logging
import re
import time
import urllib.error
import urllib.request

log = logging.getLogger("gemini")

API = "https://generativelanguage.googleapis.com/v1beta/models/"
# Worth another try: too many requests, or Google's side failing ("the model is overloaded" is a 503).
TEMPORARY = (408, 429, 500, 502, 503, 504)
WAITS = (2, 8)  # seconds before the second and the third try
MAX_WAIT = 30  # longest wait Google can ask for (HTTP 429); a longer one is an error
RETRY_DELAY = re.compile(r'"retryDelay"\s*:\s*"([0-9]{1,6})(?:\.[0-9]*)?s"')


class GeminiError(Exception):
    def __init__(self, message, temporary=False, retry_after=None):
        super().__init__(message)
        self.temporary = temporary
        self.retry_after = retry_after  # seconds Google asked to wait, if it did


class Gemini:
    def __init__(self, api_key, model="gemini-flash-latest"):
        self.api_key = api_key
        self.model = model

    def generate(self, contents, system=None, tools=None, timeout=120):
        """Raw call. contents is the list of turns ({"role": ..., "parts": [...]}). Returns the API response.

        A temporary problem is tried again twice before giving up.
        """
        body = {"contents": contents}
        if system:
            body["systemInstruction"] = {"parts": [{"text": system}]}
        if tools:
            body["tools"] = tools
        for wait in WAITS:
            try:
                return self._call(":generateContent", body, timeout)
            except GeminiError as e:
                wait = max(wait, e.retry_after or 0)
                if not e.temporary or wait > MAX_WAIT:
                    raise
                log.warning("%s; trying again in %d s", e, wait)
            time.sleep(wait)
        return self._call(":generateContent", body, timeout)

    def ask(self, prompt, system=None):
        """One question, one plain-text answer."""
        response = self.generate([{"role": "user", "parts": [{"text": prompt}]}], system=system)
        text = answer_text(response)
        if not text:  # it ran out of room while thinking, for example
            reason = response["candidates"][0].get("finishReason", "no reason given")
            raise GeminiError(f"Gemini gave an empty answer ({reason})")
        return text

    def model_name(self):
        """The model's full name, for --check: Google knows the key and the model. It does not use the quota."""
        found = self._call("", None, 30)
        return found.get("displayName") or self.model

    def _call(self, method, body, timeout):
        req = urllib.request.Request(
            API + self.model + method,
            data=None if body is None else json.dumps(body).encode(),
            headers={"Content-Type": "application/json", "x-goog-api-key": self.api_key},
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                found = json.load(r)
        except urllib.error.HTTPError as e:
            raise http_error(e) from None
        except OSError as e:
            raise GeminiError(str(getattr(e, "reason", e)), temporary=True) from None
        except (http.client.HTTPException, ValueError) as e:  # an answer cut halfway, or that is not JSON
            raise GeminiError(f"unreadable answer ({type(e).__name__})", temporary=True) from None
        if not isinstance(found, dict):
            raise GeminiError("unexpected answer")
        return found


def http_error(e):
    """Google's own explanation ("API key not valid…") instead of the whole JSON it comes in."""
    try:
        body = e.read().decode(errors="replace")
    except (OSError, http.client.HTTPException):
        body = ""
    finally:
        e.close()
    try:
        detail = json.loads(body)["error"]["message"]
    except (ValueError, KeyError, TypeError):
        detail = body
    delay = RETRY_DELAY.search(body)
    return GeminiError(f"HTTP {e.code}: {str(detail).strip()[:300]}", temporary=e.code in TEMPORARY,
                       retry_after=int(delay.group(1)) + 1 if delay else None)


def model_turn(response):
    """The model's turn from a response. Raises GeminiError if it was blocked or came back empty."""
    try:
        return response["candidates"][0]["content"]
    except (KeyError, IndexError):
        reason = (response.get("promptFeedback") or {}).get("blockReason") or "empty response"
        raise GeminiError(f"Gemini gave no answer ({reason})") from None


def answer_text(response):
    parts = model_turn(response).get("parts", [])
    return "".join(p.get("text", "") for p in parts if not p.get("thought")).strip()
