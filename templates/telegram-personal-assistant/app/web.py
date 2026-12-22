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
    except ValueError as e:  # a port that is not a number, brackets left open…
        raise FetchError(f"{e}: {url}") from None
    if req.type not in ("http", "https"):
        raise FetchError(f"not an http(s) URL: {url}")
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
        body = r.read(max_bytes)
        if body[:2] == b"\x1f\x8b":  # some servers compress it without being asked to
            try:
                body = zlib.decompressobj(31).decompress(body, max_bytes)
            except zlib.error as e:
                raise ValueError(f"damaged gzip: {e}") from None
        return body, r.headers.get_content_type(), r.headers.get_content_charset()


def ascii_url(url):
    """A link with accents, as a browser sends it: https://es.wikipedia.org/wiki/España -> …/Espa%C3%B1a"""
    parts = urllib.parse.urlsplit(url)
    host = parts.netloc if parts.netloc.isascii() else parts.netloc.encode("idna").decode()
    return re.sub(r"[^!-~]", lambda m: urllib.parse.quote(m.group()), parts._replace(netloc=host).geturl())
