"""Narrow parsers for two public organizer pages; this module performs no I/O."""
import re
from datetime import datetime, timedelta, timezone
from hashlib import sha256

from .discovery import FeedHTML, MONTH

GSOC_TIMELINE = "https://developers.google.com/open-source/gsoc/timeline"
ATCODER_CONTESTS = "https://atcoder.jp/contests/"
GSOC_ELIGIBILITY = "https://developers.google.com/open-source/gsoc/faq#eligibility"
YEAR_HEADING = re.compile(r"(20[0-9]{2}) Timeline\Z")
GSOC_UTC = re.compile(r"([A-Za-z]+) ([0-9]{1,2})\s+[-–]\s+([0-9]{2}):([0-9]{2}) UTC\Z")
GSOC_OPEN = "gsoc contributor application period begins"
GSOC_CLOSE = "gsoc contributor application deadline"
CONTEST_PATH = re.compile(r"/contests/([a-z0-9][a-z0-9-]{1,59})\Z")
CONTEST_START = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}[+-][0-9]{4}\Z")
UNSAFE_TITLE = re.compile(r"[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")


class SectionHTML(FeedHTML):
    """Parse text only within a fixed source-specific div; never interpret links."""
    def __init__(self, attr, marker):
        super().__init__()
        self.attr, self.marker = attr, marker
        self.depth = 0
        self.found = False

    def handle_starttag(self, tag, attrs):
        if tag == "div":
            if self.depth:
                self.depth += 1
            elif self.marker in (dict(attrs).get(self.attr) or "").split():
                self.depth = 1
                self.found = True
        if self.depth:
            self.hidden_start(tag)
            if not self.hidden:
                self.visible_start(tag, attrs)

    def handle_endtag(self, tag):
        if self.depth:
            if not self.hidden:
                self.visible_end(tag)
            if self.hidden and self.hidden[-1] == tag:
                self.hidden.pop()
            if tag == "div":
                self.depth -= 1

    def hidden_start(self, tag):
        if tag in self.HIDDEN:
            self.hidden.append(tag)

    def handle_data(self, text):
        if self.depth and not self.hidden:
            self.visible_text(text)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def parse(self, raw):
        self.feed(raw.decode("utf-8-sig"))
        self.close()
        if not self.found:
            raise ValueError("Official source page structure changed.")


class GSoCTimeline(SectionHTML):
    def __init__(self):
        super().__init__("class", "devsite-article-body")
        self.blocks = []
        self.tag = None
        self.parts = []

    def visible_start(self, tag, attrs):
        if tag in {"h2","h3","li"} and self.tag is None:
            self.tag = tag
            self.parts = []

    def visible_end(self, tag):
        if self.tag == tag:
            self.blocks.append((tag, " ".join("".join(self.parts).split())))
            self.tag = None

    def visible_text(self, text):
        if self.tag:
            self.parts.append(text)


def _gsoc_date(heading, year):
    match = GSOC_UTC.fullmatch(heading)
    if not match:
        raise ValueError("The contributor timestamp has no explicit UTC time.")
    month, day, hour, minute = match.groups()
    return datetime(year, MONTH.index(month.casefold()) + 1, int(day), int(hour), int(minute),
                    tzinfo=timezone.utc)


def parse_gsoc(raw, normalize_url, now):
    timeline = GSoCTimeline()
    timeline.parse(raw)
    sections = []
    year = None
    heading = ""
    for tag, text in timeline.blocks:
        if tag == "h2":
            match = YEAR_HEADING.fullmatch(text)
            year = int(match[1]) if match else None
            heading = ""
            if year:
                sections.append((year, {}))
        elif tag == "h3":
            heading = text
        elif year and tag == "li" and text.casefold().rstrip(".") in (GSOC_OPEN, GSOC_CLOSE):
            label = text.casefold().rstrip(".")
            entries = sections[-1][1]
            if label in entries:
                raise ValueError("Multiple application timestamps on the GSoC timeline.")
            entries[label] = _gsoc_date(heading, year)
    if len(sections) != 1 or set(sections[0][1]) != {GSOC_OPEN, GSOC_CLOSE}:
        raise ValueError("No unambiguous GSoC contributor application window.")
    year, dates = sections[0]
    opens, due = dates[GSOC_OPEN], dates[GSOC_CLOSE]
    if not timedelta(0) < due - opens <= timedelta(days=90):
        raise ValueError("Invalid GSoC contributor application window.")
    if not now < due <= now + timedelta(days=366):
        return []
    title = f"Google Summer of Code {year} contributor applications"
    listing = _official(title, "open-source", opens, due, GSOC_TIMELINE, GSOC_TIMELINE,
                        "Google for Developers", "Applications open",
                        "gsoc open source student mentorship remote online")
    listing.update(mode="Online", eligibility_url=GSOC_ELIGIBILITY,
                   eligibility="Review the official contributor rules for age, work eligibility, and prior participation.")
    return [listing]


class AtCoderUpcoming(SectionHTML):
    def __init__(self):
        super().__init__("id", "contest-table-upcoming")
        self.rows = []
        self.row = None
        self.cell = -1
        self.tag = None
        self.href = ""
        self.parts = []

    def visible_start(self, tag, attrs):
        if tag == "tr":
            self.row, self.cell = {}, -1
        elif self.row is not None and tag == "td":
            self.cell += 1
        elif self.row is not None and (self.cell, tag) in {(0, "time"), (1, "a")}:
            self.tag = tag
            self.href = dict(attrs).get("href") or ""
            self.parts = []

    def visible_end(self, tag):
        if self.tag == tag and self.row is not None:
            value = " ".join("".join(self.parts).split())
            item = value if tag == "time" else (self.href, value)
            if tag in self.row:
                self.row["invalid"] = True
            self.row[tag] = item
            self.tag = None
        if tag == "tr" and self.row is not None:
            if "time" in self.row or "a" in self.row:
                self.rows.append(self.row)
            self.row, self.tag = None, None

    def visible_text(self, text):
        if self.tag:
            self.parts.append(text)


def parse_atcoder(raw, normalize_url, now):
    upcoming = AtCoderUpcoming()
    upcoming.parse(raw)
    results = {}
    for row in upcoming.rows[:40]:
        if row.get("invalid") or not {"time","a"}.issubset(row):
            continue
        path, title = row["a"]
        stamp = row["time"]
        if (not CONTEST_PATH.fullmatch(path) or not 3 <= len(title) <= 145 or UNSAFE_TITLE.search(title)
                or not CONTEST_START.fullmatch(stamp)):
            continue
        try:
            start = datetime.fromisoformat(stamp).astimezone(timezone.utc)
            url, _ = normalize_url("https://atcoder.jp"+path)
        except (ValueError, OverflowError):
            continue
        if not now < start <= now + timedelta(days=60):
            continue
        results.setdefault(url, _official(title, "contest", start, None, url,
                                         ATCODER_CONTESTS, "AtCoder", "Starts",
                                         "competitive programming dsa algorithm online atcoder"))
    if upcoming.rows and not results:
        # A stale cache near a contest start is valid. Only broken markup/fields
        # cause a source error, not an already elapsed or out-of-window row.
        if not any("time" in row and "a" in row and CONTEST_START.fullmatch(row["time"])
                   and CONTEST_PATH.fullmatch(row["a"][0]) for row in upcoming.rows[:40]):
            raise ValueError("The AtCoder upcoming table has no recognizable rows.")
    return list(results.values())


def _official(title, category, opens, due, url, source, publisher, start_label, tags):
    starts = opens.isoformat(timespec="seconds")
    deadline = due.isoformat(timespec="seconds") if due else None
    ident = sha256(f"{url}\n{deadline or starts}".encode()).hexdigest()[:24]
    return {"id": ident, "title": title, "category": category, "starts": starts,
            "deadline": deadline, "url": url, "source": source, "evidence_url": url,
            "search": f"{title} {category} {tags}", "official_listing": True,
            "publisher": publisher, "start_label": start_label}
