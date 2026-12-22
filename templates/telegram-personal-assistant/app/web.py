"""Plain HTTP GET with a size cap, for RSS feeds and read-it-later pages."""

import http.client
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib

USER_AGENT = "Mozilla/5.0 (compatible; personal-assistant)"
RETRY_WAIT = 3  # seconds before the second try, if the server can't be reached or fails
MAX_SECONDS = 60  # for the whole of a page: some never end, like a radio station


class FetchError(Exception):
    pass


class _Redirects(urllib.request.HTTPRedirectHandler):
    """Also follows a 308, which Python only does since 3.11."""

    def http_error_308(self, req, fp, code, msg, headers):
        return self.http_error_301(req, fp, 301, msg, headers)


opener = urllib.request.build_opener(_Redirects)


def fetch(url, max_bytes, timeout=20):
    """Returns (body, content type, charset or None). Reads at most max_bytes, so a huge page cannot fill
    the memory. Raises FetchError for anything that is not an http(s) URL or that cannot be downloaded."""
    try:
        req = urllib.request.Request(ascii_url(url), headers={"User-Agent": USER_AGENT})
    except ValueError:  # it has no scheme, a port that is not a number, brackets left open…
        req = None
    if req is None or req.type not in ("http", "https"):
        raise FetchError("not a valid http(s) URL")  # without it: it may carry a key, and this goes to the log
    try:
        return _fetch(req, max_bytes, timeout)
    except urllib.error.HTTPError as e:
        e.close()
        if e.code < 500:
            raise FetchError(f"HTTP {e.code}") from None
    except (OSError, ValueError, http.client.HTTPException):
        pass
    time.sleep(RETRY_WAIT)
    try:
        return _fetch(req, max_bytes, timeout)
    except urllib.error.HTTPError as e:
        e.close()
        raise FetchError(f"HTTP {e.code}") from None
    except (OSError, ValueError, http.client.HTTPException) as e:
        raise FetchError(str(getattr(e, "reason", e)) or type(e).__name__) from None


def _fetch(req, max_bytes, timeout):
    with opener.open(req, timeout=timeout) as r:
        body = _read(r, max_bytes)
        if body[:2] == b"\x1f\x8b":  # some servers compress it without being asked to
            try:
                body = zlib.decompressobj(31).decompress(body, max_bytes)
            except zlib.error as e:
                raise ValueError(f"damaged gzip: {e}") from None
        return body, r.headers.get_content_type(), r.headers.get_content_charset()


def _read(r, max_bytes):
    """What there is after max_bytes or MAX_SECONDS, whatever comes first. The timeout of the connection is not
    enough: it starts again with every byte that comes."""
    length = getattr(r, "length", None)  # None if the server does not say it
    limit = max_bytes if length is None else min(length, max_bytes)
    body, end = bytearray(), time.monotonic() + MAX_SECONDS
    while len(body) < limit and time.monotonic() < end:
        piece = r.read1(limit - len(body))
        if not piece:
            break
        body += piece
    return bytes(body)


def decode(body, charset):
    """Bytes to text. Without a charset, or with one that Python doesn't know, as UTF-8."""
    try:
        return body.decode(charset or "utf-8", errors="replace")
    except (LookupError, ValueError):
        return body.decode("utf-8", errors="replace")


def ascii_url(url):
    """A link with accents, as a browser sends it: https://es.wikipedia.org/wiki/España -> …/Espa%C3%B1a"""
    parts = urllib.parse.urlsplit(url)
    host = parts.netloc if parts.netloc.isascii() else parts.netloc.encode("idna").decode()
    return re.sub(r"[^!-~]", lambda m: urllib.parse.quote(m.group()), parts._replace(netloc=host).geturl())
