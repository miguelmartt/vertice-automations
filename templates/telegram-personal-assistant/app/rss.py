"""RSS (0.9x, 1.0, 2.0) and Atom parsing with xml.etree, and the headline list sent to Gemini."""

import codecs
import email.utils
import html
import html.entities
import itertools
import re
import xml.etree.ElementTree as ET
from collections import namedtuple
from datetime import datetime, timedelta, timezone

import web

Item = namedtuple("Item", "title link date summary")

RECENT = timedelta(hours=24)
MAX_ITEMS = 40
TAG = re.compile(r"<[^<>]+>")
ENCODING = re.compile(rb"""\s*<\?xml\s[^>]*?encoding\s*=\s*["']\s*([\w.:-]+)""")
PROLOG = re.compile(r"\s*(?:(?:<\?.*?\?>|<!--.*?-->)\s*)*", re.DOTALL)  # what there may be before the DOCTYPE
DOCTYPE = re.compile(r"<!DOCTYPE[^>\[]*(?:\[.*?\]\s*)?>", re.DOTALL)
ENTITY = re.compile(r"&([A-Za-z][A-Za-z0-9]{1,30});")

DATE_TAGS = ("pubDate", "published", "date", "issued", "updated", "modified")  # by preference
SUMMARY_TAGS = ("description", "summary", "content", "encoded")  # encoded = <content:encoded>


class FeedError(Exception):
    pass


def _name(element):
    """The tag without its namespace: {http://www.w3.org/2005/Atom}entry -> entry."""
    return element.tag.rsplit("}", 1)[-1] if isinstance(element.tag, str) else ""


def _text(element):
    return " ".join("".join(element.itertext()).split())


def parse_date(value):
    """RFC 822 (RSS) or ISO 8601 (Atom) date, always with a time zone (UTC if it had none). None if unreadable."""
    value = value.strip()
    if not value:
        return None
    try:
        when = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError, OverflowError):
        try:
            when = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def _item(element):
    found = {}
    link = ""
    for child in element:
        name = _name(child)
        if name == "link":
            href = child.get("href")
            if href is None:  # RSS: <link>https://...</link>
                link = link or _text(child)
            elif child.get("rel", "alternate") == "alternate":  # Atom: <link rel="alternate" href="..."/>
                link = link or href
        elif name not in found:
            found[name] = child

    title = _text(found["title"]) if "title" in found else ""
    if not link:
        link = next((_text(found[n]) for n in ("guid", "id") if n in found), "")
    date = next((parse_date(_text(found[n])) for n in DATE_TAGS if n in found), None)
    summary = next((_text(found[n]) for n in SUMMARY_TAGS if n in found and _text(found[n])), "")
    return Item(title, link, date, summary)


def _character(match):
    """&nbsp; -> &#160;. The five that XML knows, and the ones nobody knows, stay as they are."""
    name = match.group(1)
    text = "" if name in ("amp", "lt", "gt", "quot", "apos") else html.entities.html5.get(name + ";", "")
    return "".join(f"&#{ord(c)};" for c in text) or match.group(0)


def _decoded(data):
    """The feed as text: Python knows more encodings than the XML parser, and by more names."""
    match = ENCODING.match(data)
    name = match.group(1).decode().lower() if match else "utf-8"
    if data[:2] in (codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE):
        name = "utf-16"
    elif b"\0" in data[:2]:  # the same, without its mark
        name = "utf-16-be" if data[:1] == b"\0" else "utf-16-le"
    elif name.startswith("utf-16"):
        name = "utf-8"  # it is not, if what it says could be read
    # With a \0, the parser would guess the encoding again.
    return web.decode(data, name).replace("\0", "").lstrip("\ufeff \t\r\n")


def parse(data):
    """Every item (RSS) or entry (Atom) in a feed, in order.

    XML does not know the entities of HTML (&nbsp;, &eacute;…), but many feeds use them all the same. And a
    feed's own ones are not read: a few lines of them can take up all the memory.
    """
    text = _decoded(data)
    start = PROLOG.match(text).end()
    match = DOCTYPE.match(text, start)
    if match:
        text = text[:start] + text[match.end():]
    if text.startswith("<!DOCTYPE", PROLOG.match(text, start).end()):  # another one, or one that has no end
        raise FeedError("not a valid feed: its DOCTYPE is wrong")
    try:
        root = ET.fromstring(ENTITY.sub(_character, text))
    except ET.ParseError as e:
        raise FeedError(f"not a valid feed: {e}") from None
    return [_item(el) for el in root.iter() if _name(el) in ("item", "entry")]


def plain(text):
    """HTML snippet -> one line of plain text."""
    return " ".join(html.unescape(TAG.sub(" ", text)).split())


def is_recent(item, now):
    return bool(item.date) and now - item.date <= RECENT


def compile_items(feeds, now):
    """The numbered headline list for the prompt, from a list of items for each feed: the last 24 hours (or
    everything, if nothing is that recent), at most 40. The feeds take turns, newest first, so a busy one
    does not leave the others out. Empty string if there are no items at all."""
    recent = [[item for item in items if is_recent(item, now)] for items in feeds]
    turns = [sorted(items, key=lambda item: item.date.timestamp() if item.date else 0, reverse=True)
             for items in (recent if any(recent) else feeds)]
    items = [item for turn in itertools.zip_longest(*turns) for item in turn if item]
    items = list({item.link or item.title: item for item in items}.values())  # once, if it is in two feeds
    lines = []
    for i, item in enumerate(items[:MAX_ITEMS], 1):
        title = " ".join(html.unescape(item.title).split()) or "(no title)"
        lines.append(f"{i}. {title}\n   {plain(item.summary)[:160]}\n   {item.link}")
    return "\n\n".join(lines)
