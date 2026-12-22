"""RSS (0.9x, 1.0, 2.0) and Atom parsing with xml.etree, and the headline list sent to Gemini."""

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
DOCTYPE = re.compile(rb"<!DOCTYPE[^>\[]*(?:\[.*?\]\s*)?>", re.DOTALL)
ENTITY = re.compile(rb"&([A-Za-z][A-Za-z0-9]{1,30});")
ENCODING = re.compile(rb"""\s*<\?xml\s[^>]*?encoding\s*=\s*["']\s*([\w.:-]+)""")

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
    name = match.group(1).decode()
    text = "" if name in ("amp", "lt", "gt", "quot", "apos") else html.entities.html5.get(name + ";", "")
    return "".join(f"&#{ord(c)};" for c in text).encode() or match.group(0)


def parse(data):
    """Every item (RSS) or entry (Atom) in a feed, in order.

    XML does not know the entities of HTML (&nbsp;, &eacute;…), but many feeds use them all the same. And a
    feed's own ones are not read: a few lines of them can take up all the memory.
    """
    start = data.find(b"<!DOCTYPE")
    match = DOCTYPE.match(data, start) if start >= 0 else None
    if match:
        data = data[:start] + data[match.end():]
    data = ENTITY.sub(_character, data)
    match = ENCODING.match(data)
    if match and match.group(1).lower() not in (b"utf-8", b"utf-16"):
        # Python knows more encodings than the XML parser, and by more names.
        data = web.decode(data, match.group(1).decode())
    try:
        root = ET.fromstring(data)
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
