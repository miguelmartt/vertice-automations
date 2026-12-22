import email.message
import gzip
import http.server
import io
import os
import sys
import threading
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

import reading  # noqa: E402
import web  # noqa: E402
from gemini import GeminiError  # noqa: E402
from messages import Messages  # noqa: E402
from undo import Undo  # noqa: E402

web.RETRY_WAIT = 0  # the tests don't wait

NOW = datetime(2026, 10, 30, 21, 5, 9, 123, tzinfo=timezone(timedelta(hours=1)))

PAGE = """<!doctype html>
<html><head>
  <meta charset="utf-8">
  <title>
     An   article &amp; more </title>
  <style>body { color: red }</style>
  <script>var secret = "<p>not text</p>";</script>
</head>
<body>
  <nav>Menu</nav>
  <article><h1>Heading</h1><p>First&nbsp;paragraph with <a href="/x">a link</a>.</p>
  <svg><title>icon</title><text>chart</text></svg>
  <noscript>Enable JavaScript</noscript>
  <p>Caf&eacute; &#8364;5</p></article>
</body></html>"""


class FakeSheets:
    def __init__(self):
        self.appended = []

    def append(self, sheet, row):
        self.appended.append((sheet, row))
        return "'Reading list'!A2:D2"


class FakeAI:
    def __init__(self):
        self.prompts = []

    def ask(self, prompt):
        self.prompts.append(prompt)
        return "Summary.\n- one\n- two\n- three\ntags: a, b, c"


class PageTextTest(unittest.TestCase):
    def test_title_and_visible_text(self):
        title, text = reading.page_text(PAGE)
        self.assertEqual(title, "An article & more")
        self.assertEqual(text, "Menu Heading First paragraph with a link . Café €5")

    def test_the_article_without_the_menus(self):
        page = "<nav>{}</nav><main><article>{}</article></main><footer>{}</footer>"
        _, text = reading.page_text(page.format("menu " * 100, "word " * 200, "legal " * 50))
        self.assertEqual(text, " ".join(["word"] * 200))
        _, text = reading.page_text(page.format("menu", "short", "legal"))  # too little: better the whole page
        self.assertEqual(text, "menu short legal")

    def test_text_is_capped(self):
        _, text = reading.page_text("<p>" + "word " * 5000 + "</p>")
        self.assertEqual(len(text), reading.MAX_TEXT)

    def test_no_title(self):
        self.assertEqual(reading.page_text("<p>Hi</p>"), ("", "Hi"))

    def test_decode(self):
        latin = '<meta http-equiv="Content-Type" content="text/html; charset=iso-8859-1"><p>Caf\xe9</p>'
        self.assertIn("Café", reading.decode(latin.encode("latin-1"), None))
        self.assertEqual(reading.decode("Café".encode("utf-8"), None), "Café")
        self.assertEqual(reading.decode("Café".encode("cp1252"), "windows-1252"), "Café")
        for charset in ("no-such-charset", "undefined", "idna", "hex"):  # the last three are not for text
            self.assertEqual(reading.decode(b"abc", charset), "abc")

    def test_only_web_pages_are_read(self):
        def fetch(url, max_bytes):
            return b"%PDF-1.7 ...", "application/pdf", None
        self.assertEqual(reading.read_page("https://example.com/file.pdf", fetch), ("", ""))


class ReadItLaterTest(unittest.TestCase):
    def setUp(self):
        self.sheets, self.ai = FakeSheets(), FakeAI()

    def save(self, fetch, language="en"):
        later = reading.ReadItLater(self.sheets, "Reading list", self.ai, Messages(language), lambda: NOW, fetch)
        return later.save("https://example.com/post")

    def test_summarizes_saves_and_replies(self):
        def fetch(url, max_bytes):
            self.assertEqual(max_bytes, reading.MAX_PAGE_BYTES)
            return PAGE.encode(), "text/html", "utf-8"

        reply = self.save(fetch, "es")
        self.assertEqual(reply, "📑 Guardado: An article & more\n\n" + FakeAI().ask(""))
        self.assertEqual(self.sheets.appended, [("Reading list", [
            "2026-10-30T21:05:09+01:00", "An article & more", "https://example.com/post", FakeAI().ask("")])])
        prompt = self.ai.prompts[0]
        self.assertIn("Write it in Spanish (Spain).", prompt)
        self.assertIn("Title: An article & more\nURL: https://example.com/post", prompt)
        self.assertIn("Café €5", prompt)

    def test_a_page_that_cannot_be_read_is_saved_anyway(self):
        def fetch(url, max_bytes):
            raise web.FetchError("HTTP 403")

        with self.assertLogs("reading", "WARNING"):
            reply = self.save(fetch)
        self.assertEqual(self.ai.prompts, [])
        self.assertEqual(self.sheets.appended[0][1][1:], ["https://example.com/post", "https://example.com/post", ""])
        self.assertTrue(reply.startswith("📑 Saved: https://example.com/post\n\nI couldn't read this page"))

    def test_gemini_does_not_answer(self):
        def ask(prompt):
            raise GeminiError("HTTP 503: The model is overloaded")

        self.ai.ask = ask
        with self.assertLogs("reading", "WARNING"):
            reply = self.save(lambda url, max_bytes: (PAGE.encode(), "text/html", "utf-8"))
        self.assertEqual(self.sheets.appended[0][1][1:], ["An article & more", "https://example.com/post", ""])
        self.assertEqual(reply, "📑 Saved: An article & more\n\nI saved the link without a summary: "
                                "HTTP 503: The model is overloaded")

    def test_whatever_is_wrong_with_a_page_the_link_is_saved(self):
        for problem in (RecursionError("maximum recursion depth exceeded"), AssertionError("unknown status keyword")):
            with mock.patch.object(reading, "page_text", side_effect=problem), self.assertLogs("reading", "WARNING"):
                reply = self.save(lambda url, max_bytes: (b"<![foo]]>", "text/html", None))
            self.assertIn("but I saved the link anyway", reply)
        self.assertEqual(len(self.sheets.appended), 2)

    def test_it_can_be_undone(self):
        undo = Undo(self.sheets, Messages())
        read = reading.ReadItLater(self.sheets, "Reading list", self.ai, Messages(), lambda: NOW,
                                   lambda url, max_bytes: (PAGE.encode(), "text/html", None), undo)
        read.save("https://example.com/")
        self.assertEqual(undo.rows, [{"range": "'Reading list'!A2:D2", "row": self.sheets.appended[0][1],
                                      "name": "An article & more"}])

    def test_a_page_without_text(self):
        reply = self.save(lambda url, max_bytes: (b"<html><title>App</title><script>app()</script></html>",
                                                  "text/html", None))
        self.assertEqual(self.ai.prompts, [])
        self.assertTrue(reply.startswith("📑 Saved: App\n\nI couldn't read this page"))


class FakeResponse(io.BytesIO):
    def __init__(self, body, content_type):
        super().__init__(body)
        self.headers = email.message.Message()
        self.headers["Content-Type"] = content_type
        self.asked = None

    def read(self, size=-1):
        self.asked = size
        return super().read(size)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


class FetchTest(unittest.TestCase):
    def test_reads_at_most_the_cap(self):
        response = FakeResponse(b"x" * 100, "text/html; charset=ISO-8859-1")
        with mock.patch.object(web.opener, "open", return_value=response) as opened:
            body, content_type, charset = web.fetch("https://example.com/", 10)
        self.assertEqual((body, content_type, charset), (b"x" * 10, "text/html", "iso-8859-1"))
        self.assertEqual(opened.call_args[0][0].get_header("User-agent"), web.USER_AGENT)

    def test_only_http_urls(self):
        for url in ("file:///etc/passwd", "ftp://example.com/x", "example.com", "http://[::1/",
                    "http://example.com:x/"):
            with self.assertRaises(web.FetchError) as ctx:
                web.fetch(url + "?key=SECRET", 10)
            self.assertNotIn("SECRET", str(ctx.exception))  # it goes to the log

    def test_errors_become_fetch_errors(self):
        with mock.patch.object(web.opener, "open", side_effect=TimeoutError("timed out")) as opened:
            with self.assertRaisesRegex(web.FetchError, "timed out"):
                web.fetch("https://example.com/", 10)
        self.assertEqual(opened.call_count, 2)

    def test_a_hiccup_is_tried_once_more(self):
        def failed(code):
            return urllib.error.HTTPError("https://example.com/", code, "error", {}, io.BytesIO())

        for problem in (TimeoutError("timed out"), failed(503)):
            answers = [problem, FakeResponse(b"x", "text/html")]
            with mock.patch.object(web.opener, "open", side_effect=answers):
                self.assertEqual(web.fetch("https://example.com/", 10)[0], b"x")
        with mock.patch.object(web.opener, "open", side_effect=[failed(404)]):
            with self.assertRaisesRegex(web.FetchError, "HTTP 404"):
                web.fetch("https://example.com/", 10)

    def test_a_page_that_never_ends(self):
        """For real, in this computer: a byte now and then, so that the connection never times out."""
        stop = threading.Event()

        class Site(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "text/plain")
                self.end_headers()
                while not stop.wait(0.02):
                    self.wfile.write(b"x")

            def log_message(self, *args):
                pass

        with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Site) as server:
            threading.Thread(target=server.serve_forever, daemon=True).start()
            with mock.patch.object(web, "MAX_SECONDS", 0.3):
                body = web.fetch(f"http://127.0.0.1:{server.server_port}/", 100_000)[0]
            stop.set()
            server.shutdown()
        self.assertRegex(body, b"^x+$")

    def test_a_server_that_does_not_close_the_connection(self):
        """It says how much it sends, and that is all that is waited for."""
        class Site(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Length", "3")
                self.end_headers()
                self.wfile.write(b"abc")
                self.wfile.flush()
                done.wait(5)

            def log_message(self, *args):
                pass

        done = threading.Event()
        with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Site) as server:
            threading.Thread(target=server.serve_forever, daemon=True).start()
            body = web.fetch(f"http://127.0.0.1:{server.server_port}/", 100, timeout=1)[0]
            done.set()
            server.shutdown()
        self.assertEqual(body, b"abc")

    def test_redirects(self):
        """For real, in this computer: Python only follows a 308 on its own since 3.11."""
        class Site(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                code = int(self.path.strip("/") or 200)
                self.send_response(code)
                if code != 200:
                    self.send_header("Location", "/")
                self.end_headers()
                self.wfile.write(b"the page")

            def log_message(self, *args):
                pass

        with http.server.HTTPServer(("127.0.0.1", 0), Site) as server:
            threading.Thread(target=server.serve_forever, daemon=True).start()
            for code in (301, 302, 307, 308):
                self.assertEqual(web.fetch(f"http://127.0.0.1:{server.server_port}/{code}", 100)[0], b"the page")
            server.shutdown()

    def test_compressed_without_being_asked_to(self):
        response = FakeResponse(gzip.compress(b"x" * 100_000), "text/xml")
        with mock.patch.object(web.opener, "open", return_value=response):
            self.assertEqual(web.fetch("https://example.com/", 5000)[0], b"x" * 5000)

    def test_links_with_accents(self):
        for url, expected in (("https://es.wikipedia.org/wiki/España?q=año nuevo#ñ",
                               "https://es.wikipedia.org/wiki/Espa%C3%B1a?q=a%C3%B1o%20nuevo#%C3%B1"),
                              ("https://cañas.example:8080/a%20b", "https://xn--caas-hqa.example:8080/a%20b"),
                              ("https://example.com/a?b=1&c=(d)", "https://example.com/a?b=1&c=(d)")):
            self.assertEqual(web.ascii_url(url), expected)


if __name__ == "__main__":
    unittest.main()
