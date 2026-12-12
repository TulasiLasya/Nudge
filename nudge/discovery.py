"""Deterministic, read-only discovery and explicit deadline extraction."""
import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from hashlib import sha256
from html.parser import HTMLParser
from xml.etree import ElementTree as ET

FOSS_EVENTS = "https://fossunited.org/events/timeline/rss.xml"
FOSS_TIMELINE = "https://fossunited.org/events/timeline"
ATOM = "{http://www.w3.org/2005/Atom}"
STAMP = r"[0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]{2}:[0-9]{2}(?::[0-9]{2})?(?:Z|[+-][0-9]{2}:[0-9]{2})"
MONTH = (
    "january february march april may june july august september october november december"
).split()
HUMAN = (r"(?P<day>[0-9]{1,2}) (?P<month>" + "|".join(MONTH) + r") (?P<year>[0-9]{4})"
         r"(?:,| at)? (?P<hour>[0-9]{1,2}):(?P<minute>[0-9]{2})"
         r"(?: (?P<ampm>AM|PM))? (?P<zone>IST|UTC|[+-][0-9]{2}:[0-9]{2})")
PREFIX = (r"(?:application(?:s)?|registrations?|submission(?:s)?)\s+"
          r"(?:deadline\s*[:\-]|(?:close[sd]?|due)\s*(?:on\s+|at\s+|by\s+|:\s*)?)")
EXPLICIT = re.compile(r"\b" + PREFIX + r"\s*(?:(?P<iso>" + STAMP + r")|" +
                      HUMAN + r")(?=$|[\s.,;)}\]])", re.IGNORECASE)
CONDITIONAL = re.compile(r"\b(?:tentative(?:ly)?|estimated|expected|proposed|old|previous|extended)\b|\bT[BD][AD]\b", re.I)


def key(text):
    return tuple(re.findall(r"[^\W_]+", text.casefold()))


def phrases(values):
    values = tuple(dict.fromkeys(key(value) for value in values))
    if len(values) > 12 or any(not words or len(words) > 6 or sum(map(len, words)) > 60 for words in values):
        raise ValueError("Use up to 12 comma-separated opportunity terms (up to six words each).")
    return values


def has_phrase(needle, haystack):
    n = len(needle)
    return any(haystack[i:i+n] == needle for i in range(len(haystack) - n + 1))


def utc(match, *, indian_feed):
    if match["iso"]:
        return datetime.fromisoformat(match["iso"].upper()).astimezone(timezone.utc)
    zone = match["zone"].upper()
    if zone == "IST":
        if not indian_feed:
            raise ValueError("Ambiguous timezone.")
        zone = "+05:30"
    if zone == "UTC":
        zone = "+00:00"
    hour = int(match["hour"])
    if match["ampm"]:
        if not 1 <= hour <= 12:
            raise ValueError("Invalid 12-hour clock time.")
        hour = hour % 12 + (12 if match["ampm"].upper() == "PM" else 0)
    month = MONTH.index(match["month"].lower()) + 1
    return datetime.fromisoformat(f'{match["year"]}-{month:02}-{int(match["day"]):02}T'
                                  f'{hour:02}:{match["minute"]}{zone}').astimezone(timezone.utc)


def explicit_deadline(text, *, indian_feed=False):
    """Only accept one unambiguous, labelled application/registration timestamp."""
    seen = set()
    for line in text[:12000].splitlines():
        line = " ".join(line.split())
        for match in EXPLICIT.finditer(line):
            tail = line[match.end():]
            # Ranges, offsets detached from their timestamp, and guesses are not deadlines.
            if (CONDITIONAL.search(line) or re.match(r"^\s*(?:to\b|or\b|[-–—/+])", tail, re.I)):
                return None
            try:
                seen.add(utc(match, indian_feed=indian_feed))
            except (ValueError, OverflowError):
                return None
    return next(iter(seen)) if len(seen) == 1 else None


class FeedHTML(HTMLParser):
    BREAKS = frozenset(("br", "p", "div", "li", "ul", "ol", "tr", "td", "h1", "h2", "h3", "h4"))
    HIDDEN = frozenset(("script", "style", "template"))

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.hidden = []

    def handle_starttag(self, tag, attrs):
        if tag in self.HIDDEN:
            self.hidden.append(tag)
        if not self.hidden and tag in self.BREAKS:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if self.hidden and self.hidden[-1] == tag:
            self.hidden.pop()
        if not self.hidden and tag in self.BREAKS:
            self.parts.append("\n")

    def handle_data(self, text):
        if not self.hidden:
            self.parts.append(text.replace("\u00a0", " "))

    def plain(self, markup):
        self.feed(markup[:12000])
        self.close()
        return "".join(self.parts)


def parse_foss_atom(raw, normalize_url, now):
    # UTF-8 only; disallow entity declarations before handing input to the XML parser.
    xml = raw.decode("utf-8-sig")
    if re.search(r"<!\s*(?:DOCTYPE|ENTITY)", xml, re.I):
        raise ValueError("Unsupported Atom declarations.")
    try:
        root = ET.fromstring(xml)
    except ET.ParseError:
        raise ValueError("Invalid Atom XML.") from None
    if root.tag != ATOM + "feed" or root.findtext(ATOM + "id") != FOSS_EVENTS:
        raise ValueError("Unexpected Atom feed.")
    items = {}
    for entry in root.findall(ATOM + "entry")[:100]:
        title_field = entry.findtext(ATOM + "title", "")
        title, _, venue = title_field.partition(" | ")
        title = " ".join(title.split())
        link = next((node.get("href") for node in entry.findall(ATOM + "link")
                     if node.get("rel", "alternate") == "alternate"), None)
        category = entry.find(ATOM + "category")
        if (category is None or not 3 <= len(title) <= 145 or
                re.search(r"[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]", title)):

            continue
        category = "hackathon" if category.get("term", "").strip().lower() == "hackathon" else "open-source"
        try:
            full_url, host = normalize_url(link)
            stamp = entry.findtext(ATOM + "published", "")
            if not re.fullmatch(STAMP, stamp, re.I):
                continue
            start = datetime.fromisoformat(stamp.upper()).astimezone(timezone.utc)
        except (ValueError, OverflowError):
            continue
        if not now < start <= now + timedelta(days=366):
            continue
        content = FeedHTML().plain(entry.findtext(ATOM + "content", ""))
        deadline = explicit_deadline(content, indian_feed=True)
        # A label can be explicit but unrelated (e.g. a deadline for a future edition).
        if deadline is not None and not now < deadline <= start:
            deadline = None
        location = next((line.split(":", 1)[1].strip() for line in content.splitlines()
                         if line.strip().casefold().startswith("location:")), venue)
        subject = " ".join((title, location[:120], category)).casefold()
        due = deadline.isoformat(timespec="seconds") if deadline else None
        basis = due or start.isoformat(timespec="seconds")
        ident = sha256(f"{full_url}\n{basis}".encode()).hexdigest()[:24]
        same_host = host == "fossunited.org"
        # Outside listings are discoverable, but their hosts are not fetched or surfaced.
        event_key = key(title), start.astimezone(ZoneInfo("Asia/Kolkata")).date()
        existing = items.get(event_key)
        if existing and (bool(existing["deadline"]), existing["url"] != FOSS_TIMELINE) >= (bool(due), same_host):
            continue
        items[event_key] = {
            "id": ident, "title": title, "category": category, "deadline": due,
            "starts": start.isoformat(timespec="seconds"), "source": FOSS_EVENTS,
            "url": full_url if same_host else FOSS_TIMELINE,
            "evidence_url": full_url if same_host else FOSS_TIMELINE,
            "search": subject, "official_listing": True,
        }
    return list(items.values())
