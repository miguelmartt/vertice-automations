import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

import digests  # noqa: E402
import rss  # noqa: E402
import web  # noqa: E402
from messages import Messages  # noqa: E402

NOW = datetime(2026, 10, 30, 8, 0, tzinfo=timezone.utc)

RSS2 = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/">
  <channel>
    <title>Example news</title>
    <link>https://example.com/</link>
    <item>
      <title>  First
        story </title>
      <link>https://example.com/1</link>
      <pubDate>Fri, 30 Oct 2026 06:00:00 +0000</pubDate>
      <description>&lt;p&gt;Some &lt;b&gt;bold&lt;/b&gt; text &amp;amp; more&lt;/p&gt;</description>
    </item>
    <item>
      <title>Old story</title>
      <guid>https://example.com/2</guid>
      <pubDate>Mon, 26 Oct 2026 06:00:00 GMT</pubDate>
      <content:encoded><![CDATA[<div>Full text</div>]]></content:encoded>
    </item>
  </channel>
</rss>"""

ATOM = b"""<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <title>Example blog</title>
  <link rel="self" href="https://example.org/atom"/>
  <entry>
    <title type="html">Tom &amp;amp; Jerry</title>
    <link rel="self" href="https://example.org/api/1"/>
    <link rel="alternate" href="https://example.org/posts/1"/>
    <id>tag:example.org,2026:1</id>
    <updated>2026-10-30T07:00:00Z</updated>
    <summary>A short summary</summary>
  </entry>
  <entry>
    <title>No link</title>
    <id>tag:example.org,2026:2</id>
    <published>2026-10-29T09:00:00+02:00</published>
    <content type="xhtml"><div xmlns="http://www.w3.org/1999/xhtml"><p>Rich</p> <p>content</p></div></content>
  </entry>
</feed>"""

RSS1 = b"""<?xml version="1.0"?>
<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" xmlns="http://purl.org/rss/1.0/"
         xmlns:dc="http://purl.org/dc/elements/1.1/">
  <channel rdf:about="https://example.net/"><title>Example</title><link>https://example.net/</link></channel>
  <item rdf:about="https://example.net/a">
    <title>RDF item</title>
    <link>https://example.net/a</link>
    <dc:date>2026-10-30T05:00:00+00:00</dc:date>
  </item>
</rdf:RDF>"""


class FakeAI:
    def __init__(self):
        self.prompts = []

    def ask(self, prompt):
        self.prompts.append(prompt)
        return "the digest"


class ParseTest(unittest.TestCase):
    def test_rss2(self):
        first, old = rss.parse(RSS2)
        self.assertEqual(first.title, "First story")
        self.assertEqual(first.link, "https://example.com/1")
        self.assertEqual(first.date, datetime(2026, 10, 30, 6, 0, tzinfo=timezone.utc))
        self.assertEqual(rss.plain(first.summary), "Some bold text & more")
        self.assertEqual(old.link, "https://example.com/2")  # from the guid
        self.assertEqual(rss.plain(old.summary), "Full text")

    def test_atom(self):
        first, second = rss.parse(ATOM)
        self.assertEqual(first.link, "https://example.org/posts/1")  # rel="alternate", not "self"
        self.assertEqual(first.date, datetime(2026, 10, 30, 7, 0, tzinfo=timezone.utc))
        self.assertEqual(first.summary, "A short summary")
        self.assertEqual(second.link, "tag:example.org,2026:2")
        self.assertEqual(second.date, datetime(2026, 10, 29, 7, 0, tzinfo=timezone.utc))
        self.assertEqual(second.summary, "Rich content")

    def test_rss1(self):
        (item,) = rss.parse(RSS1)
        self.assertEqual((item.title, item.link), ("RDF item", "https://example.net/a"))
        self.assertEqual(item.date, datetime(2026, 10, 30, 5, 0, tzinfo=timezone.utc))

    def test_html_entities(self):
        """XML does not know them, but there are feeds with them, with and without declaring them."""
        feed = b"<rss><item><title>Caf&eacute;&nbsp;5&euro; &amp; more &unknown;</title></item></rss>"
        with self.assertRaises(rss.FeedError):
            rss.parse(feed)
        feed = feed.replace(b" &unknown;", b"")
        declared = b'<!DOCTYPE rss [<!ENTITY nbsp "&#160;"><!ENTITY eacute "&#233;">]>' + feed
        for data in (feed, declared, b'<!DOCTYPE rss PUBLIC "x" "http://example.com/rss.dtd">' + feed):
            self.assertEqual(rss.parse(data)[0].title, "Café 5€ & more")

    def test_entities_that_multiply(self):
        """A few lines that would take gigabytes of memory."""
        bomb = b'<!DOCTYPE rss [<!ENTITY a "' + b"x" * 1000 + b'">' + b"".join(
            b'<!ENTITY a%d "%s">' % (i, b"&a%s;" % (str(i - 1).encode() if i else b"") * 10) for i in range(9)
        ) + b"]><rss><channel><item><title>&a8;</title></item></channel></rss>"
        with self.assertRaises(rss.FeedError):
            rss.parse(bomb)

    def test_no_way_round_for_entities(self):
        feed = '<!DOCTYPE rss [<!ENTITY a "ha"><!ENTITY b "&a;&a;">]><rss><item><title>&b;</title></item></rss>'
        for before in ("", "<!-- <!DOCTYPE rss> -->", "<?xml version='1.0'?><?x <!DOCTYPE rss> ?>", "<!DOCTYPE rss>",
                       "<!DOCTYPE rss> <!-- x -->", " \n"):
            for codec in ("utf-8", "utf-8-sig", "utf-16", "utf-16-le", "utf-16-be"):
                with self.subTest(before=before, codec=codec), self.assertRaises(rss.FeedError):
                    rss.parse((before + feed).encode(codec))

    def test_a_page_inside_an_item(self):
        """Its DOCTYPE is not the one of the feed."""
        page = "<!DOCTYPE html><!ENTITY a><p>Hello</p>"
        (item,) = rss.parse(f"<rss><item><description><![CDATA[{page}]]></description></item></rss>".encode())
        self.assertEqual(item.summary, page)

    def test_not_a_feed(self):
        with self.assertRaises(rss.FeedError):
            rss.parse(b"<html><body>Not found</body>")

    def test_dates(self):
        self.assertIsNone(rss.parse_date("yesterday"))
        self.assertIsNone(rss.parse_date(""))
        self.assertIsNone(rss.parse_date("Fri, 30 Oct 2026 06:00:00 +99999999999999"))
        self.assertEqual(rss.parse_date("2026-10-30"), datetime(2026, 10, 30, tzinfo=timezone.utc))

    def test_encodings(self):
        """The XML parser knows a few, and it does not call them by every name that people do."""
        feed = "<?xml version='1.0' encoding=\"{}\"?><rss><item><title>{}</title></item></rss>"
        for name, codec, title in (("utf-8", "utf-8", "Año"), ("utf8", "utf-8", "Año"), ("UTF_8", "utf-8", "Año"),
                                   ("iso-8859-15", "iso-8859-15", "5 €"), ("gb2312", "gb2312", "新闻"),
                                   ("Shift_JIS", "shift_jis", "ニュース"), ("no-such-one", "utf-8", "Año"),
                                   ("utf-8", "utf-8-sig", "Año"), ("utf-16", "utf-16", "Año"),
                                   ("utf-16", "utf-16-le", "Año"), ("utf-16", "utf-16-be", "Año"),
                                   ("utf-16", "utf-8", "Año")):  # the last one says that it is, and it is not
            for blank in ("", "\n"):  # some have a blank line before all the rest
                self.assertEqual(rss.parse((blank + feed.format(name, title)).encode(codec))[0].title, title, name)
        with self.assertRaises(rss.FeedError):
            rss.parse(feed.format("utf8", "<b>").encode())


class CompileTest(unittest.TestCase):
    def test_keeps_the_last_24_hours(self):
        text = rss.compile_items([rss.parse(RSS2), rss.parse(ATOM)], NOW)
        self.assertEqual(text, "1. First story\n   Some bold text & more\n   https://example.com/1\n\n"
                               "2. Tom & Jerry\n   A short summary\n   https://example.org/posts/1")

    def test_everything_when_nothing_is_recent(self):
        text = rss.compile_items([rss.parse(RSS2)], NOW + timedelta(days=30))
        self.assertIn("1. First story", text)
        self.assertIn("2. Old story", text)

    def test_at_most_40_items_and_short_snippets(self):
        items = [rss.Item("", f"https://example.com/{i}", NOW, "x" * 500) for i in range(50)]
        lines = rss.compile_items([items], NOW).split("\n\n")
        self.assertEqual(len(lines), 40)
        self.assertEqual(lines[0], "1. (no title)\n   " + "x" * 160 + "\n   https://example.com/0")

    def test_the_feeds_take_turns_newest_first(self):
        busy = [rss.Item(f"busy {i}", f"https://busy.example/{i}", NOW - timedelta(minutes=60 - i), "")
                for i in range(60)]
        quiet = [rss.Item("quiet", "https://quiet.example/", NOW - timedelta(hours=20), ""),
                 rss.Item("in both", "https://busy.example/59", NOW, "")]
        titles = [item.split("\n")[0] for item in rss.compile_items([busy, quiet], NOW).split("\n\n")]
        self.assertEqual(titles[:4], ["1. in both", "2. busy 58", "3. quiet", "4. busy 57"])
        self.assertEqual(len(titles), 40)

    def test_no_items(self):
        self.assertEqual(rss.compile_items([[], []], NOW), "")


class NewsDigestTest(unittest.TestCase):
    def fetch(self, feeds):
        def fetch(url, max_bytes):
            body = feeds[url]
            if isinstance(body, Exception):
                raise body
            return body, "application/rss+xml", None
        return fetch

    def test_digest(self):
        ai = FakeAI()
        feeds = {"https://example.com/feed": RSS2, "https://example.org/atom": ATOM}
        text = digests.news_digest(list(feeds), ai, Messages("es"), NOW, self.fetch(feeds))
        self.assertEqual(text, "📰 Resumen de noticias\n\nthe digest")
        self.assertIn("Write it in Spanish (Spain).", ai.prompts[0])
        self.assertIn("1. First story", ai.prompts[0])

    def test_a_broken_feed_is_skipped(self):
        feeds = {"https://example.com/feed": RSS2, "https://example.org/down?key=SECRET": web.FetchError("HTTP 503"),
                 "https://example.net/html": b"<html>"}
        with self.assertLogs("digests", "WARNING") as logs:
            text = digests.news_digest(list(feeds), FakeAI(), Messages(), NOW, self.fetch(feeds))
        self.assertEqual(text, "📰 News digest\n\nthe digest\n\n"
                               "⚠️ Could not be read: example.org/down, example.net/html")
        self.assertEqual(len(logs.records), 2)
        self.assertNotIn("SECRET", str(logs.output))

    def test_whatever_is_wrong_with_a_feed_the_others_go_out(self):
        feeds = {"https://example.com/feed": RSS2, "https://example.org/odd": OverflowError("too large")}
        with self.assertLogs("digests", "WARNING"):
            text = digests.news_digest(list(feeds), FakeAI(), Messages(), NOW, self.fetch(feeds))
        self.assertTrue(text.endswith("the digest\n\n⚠️ Could not be read: example.org/odd"), text)

    def test_fails_when_no_feed_can_be_read(self):
        feeds = {"https://example.org/down": web.FetchError("HTTP 503")}
        with self.assertLogs("digests", "WARNING"), self.assertRaises(RuntimeError):
            digests.news_digest(list(feeds), FakeAI(), Messages(), NOW, self.fetch(feeds))

    def test_nothing_new(self):
        ai = FakeAI()
        empty = b"<rss><channel><title>Empty</title></channel></rss>"
        text = digests.news_digest(["https://example.com/feed"], ai, Messages(), NOW,
                                   self.fetch({"https://example.com/feed": empty}))
        self.assertEqual(text, "📰 Nothing new in your feeds today.")
        self.assertEqual(ai.prompts, [])


if __name__ == "__main__":
    unittest.main()
