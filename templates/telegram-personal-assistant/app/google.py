"""Google APIs (Gmail, Calendar, Sheets) over plain HTTPS, using only the standard library.

Authentication is the OAuth2 refresh-token flow: google_auth.py gets a refresh token once, and
Google() trades it for a short-lived access token whenever the cached one is about to expire.
"""

import http.client
import json
import logging
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

log = logging.getLogger("google")

TOKEN_URL = "https://oauth2.googleapis.com/token"
SHEETS_API = "https://sheets.googleapis.com/v4/spreadsheets/"
TEMPORARY = (408, 429, 500, 502, 503, 504)  # worth another try
WAITS = (2, 8)  # seconds before the second and the third try

# The scopes google_auth.py asks for, read-only where the assistant only reads.
SCOPES = {
    "gmail": "https://www.googleapis.com/auth/gmail.readonly",
    "calendar": "https://www.googleapis.com/auth/calendar.readonly",
    "sheets": "https://www.googleapis.com/auth/spreadsheets",
}


class GoogleError(Exception):
    def __init__(self, message, status=None, temporary=False, maybe=False):
        super().__init__(message)
        self.status = status
        self.temporary = temporary
        # The answer was lost, or Google failed halfway: it may have done it all the same, and to repeat it is not safe.
        self.maybe = maybe


def request_json(req, timeout=30):
    """Sends a request and returns its JSON answer. Errors say the HTTP status and Google's reason."""
    parts = urllib.parse.urlsplit(req.full_url)
    where = parts.netloc + parts.path  # never the query string or the headers
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read()
    except urllib.error.HTTPError as e:
        raise GoogleError(f"{where}: HTTP {e.code} {_reason(e)}".rstrip(), e.code, temporary=e.code in TEMPORARY,
                          maybe=e.code >= 500) from None
    except urllib.error.URLError as e:  # it did not get as far as sending the whole request
        raise GoogleError(f"{where}: {e.reason}", temporary=True) from None
    except (OSError, http.client.HTTPException) as e:
        raise GoogleError(f"{where}: {str(e) or type(e).__name__}", temporary=True, maybe=True) from None
    try:
        return json.loads(body) if body.strip() else {}
    except ValueError:
        raise GoogleError(f"{where}: the answer is not JSON", temporary=True, maybe=True) from None


def _reason(error):
    try:
        raw = error.read().decode(errors="replace")
    except (OSError, http.client.HTTPException):
        raw = ""
    finally:
        error.close()
    try:
        data = json.loads(raw)
    except ValueError:
        return raw[:300]
    detail = data.get("error") if isinstance(data, dict) else None
    if isinstance(detail, dict):  # the APIs: {"error": {"code": 403, "message": "..."}}
        return str(detail.get("message", ""))[:300]
    if detail:  # the token endpoint: {"error": "invalid_grant", "error_description": "..."}
        return f"{detail}: {data.get('error_description', '')}".rstrip(": ")[:300]
    return raw[:300]


def token_request(fields):
    """POST to Google's token endpoint (refreshing a token, or exchanging an authorization code)."""
    req = urllib.request.Request(
        TOKEN_URL,
        data=urllib.parse.urlencode(fields).encode(),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    return request_json(req)


class Google:
    def __init__(self, client_id, client_secret, refresh_token, clock=time.monotonic):
        self._fields = {
            "client_id": client_id,
            "client_secret": client_secret,
            "refresh_token": refresh_token,
            "grant_type": "refresh_token",
        }
        self._clock = clock
        self._token = None
        self._expires = 0
        self._lock = threading.Lock()  # the scheduler and the bot run in different threads

    def access_token(self):
        """The cached access token, or a new one if it expires within a minute."""
        with self._lock:
            if self._token is None or self._clock() >= self._expires:
                try:
                    data = token_request(self._fields)
                except GoogleError as e:
                    if "invalid_grant" in str(e):
                        raise GoogleError(f"{e} Get a new refresh token with google_auth.py (see the README)",
                                          e.status) from None
                    e.maybe = False  # asking for a token changes nothing
                    raise
                if "access_token" not in data:
                    raise GoogleError("The token endpoint gave no access token")
                self._token = data["access_token"]
                self._expires = self._clock() + int(data.get("expires_in", 3600)) - 60
            return self._token

    def get(self, url, params=None):
        return self.request("GET", url, params, again=True)

    def post(self, url, body, params=None, again=False):
        return self.request("POST", url, params, body, again)

    def request(self, method, url, params=None, body=None, again=False):
        """JSON call with the access token. params may hold lists (repeated query parameters).

        A temporary problem is tried again twice. again says whether that is safe when Google may have done
        it already (it is for reading; adding a row could add it twice).
        """
        for wait in (*WAITS, None):
            try:
                return self._request(method, url, params, body)
            except GoogleError as e:
                e.maybe = e.maybe and not again
                if wait is None or e.maybe or not e.temporary:
                    raise
                log.warning("%s; trying again in %d s", e, wait)
            time.sleep(wait)

    def _request(self, method, url, params, body):
        if params:
            url += "?" + urllib.parse.urlencode(params, doseq=True)
        data = json.dumps(body).encode() if body is not None else None
        for attempt in (1, 2):
            req = urllib.request.Request(url, data=data, method=method, headers={
                "Authorization": "Bearer " + self.access_token(),
                "Content-Type": "application/json",
            })
            try:
                return request_json(req)
            except GoogleError as e:
                if e.status != 401 or attempt == 2:
                    raise
                with self._lock:  # revoked or expired early: get a new token and try once more
                    self._token = None


class Sheets:
    """The few Sheets calls the assistant needs, on one spreadsheet. A range is a tab, or some cells of it."""

    def __init__(self, google, spreadsheet_id):
        self.google = google
        self.spreadsheet_id = spreadsheet_id

    def _url(self, where, suffix=""):
        return (SHEETS_API + urllib.parse.quote(self.spreadsheet_id, safe="") + "/values/"
                + urllib.parse.quote(where, safe="") + suffix)

    def append(self, sheet, row):
        """Adds a row under the last one and returns its range. RAW: values are stored as they are, never run
        as formulas."""
        data = self.google.post(self._url(whole(sheet), ":append"), {"values": [row]},
                                {"valueInputOption": "RAW", "insertDataOption": "INSERT_ROWS"})
        return (data.get("updates") or {}).get("updatedRange")

    def rows(self, sheet):
        """Every row of the tab (header included)."""
        return self.read(whole(sheet))

    def read(self, where):
        """The rows of a range: numbers as numbers, and dates as the number of days since 1899-12-30."""
        data = self.google.get(self._url(where), {
            "valueRenderOption": "UNFORMATTED_VALUE",
            "dateTimeRenderOption": "SERIAL_NUMBER",
        })
        return data.get("values", [])

    def clear(self, where):
        """Empties the cells of a range."""
        self.google.post(self._url(where, ":clear"), {}, again=True)


def whole(sheet):
    """The range of a whole tab, even with spaces in its name."""
    return "'" + sheet.replace("'", "''") + "'"
