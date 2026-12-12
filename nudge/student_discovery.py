"""Preview-only discovery adapters for MLH season cards and NSP scheme notices."""
import re
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
from html.parser import HTMLParser
from urllib.parse import urlsplit

from .discovery import STAMP, key
from .research_calls import IST

MLH = "https://www.mlh.com/seasons/2027/events"
NSP = "https://scholarships.gov.in/All-Scholarships"
NSP_SPEC = re.compile(r"/public/schemeGuidelines/[a-zA-Z0-9_./()-]{3,200}\.pdf\Z")
SCHEMA = "https://schema.org/"
EVENT_FIELDS = frozenset({"startdate","enddate","eventstatus","eventattendancemode","isaccessibleforfree",
                          "addresslocality","addressregion","addresscountry"})
EVENT_LABELS = {
    "OfflineEventAttendanceMode": "In person", "OnlineEventAttendanceMode": "Online",
    "MixedEventAttendanceMode": "Hybrid",
}
VOID = frozenset("area base br col embed hr img input link meta param source track wbr".split())
HIDDEN = frozenset({"script","style","template","noscript"})
UNSAFE = re.compile(r"[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")
YEAR = re.compile(r"Academic Year (20[0-9]{2})[-–]([0-9]{2}|20[0-9]{2})\Z", re.I)
DATE = r"([0-9]{2})-([0-9]{2})-(20[0-9]{2})"
STUDENT_CLOSE = re.compile(r"Student Application Open till\s*:\s*" + DATE + r"\Z", re.I)
STUDENT_CLOSED = re.compile(r"Student Application Closed on\s*:\s*" + DATE + r"\Z", re.I)
NSP_SCHEMES = (
    (re.compile(r"pm usp central sector scheme of scholarship for college and university students csss"
                r"(?: merit based scheme)?\Z"), "PM-USP CSSS Scholarship",
     "india undergraduate college university central sector scholarship merit"),
    (re.compile(r"aicte pragati scholarship scheme for girl students technical degree"
                r"(?: merit based scheme)?\Z"), "AICTE Pragati Scholarship for Technical Degrees",
     "india undergraduate technical degree engineering scholarship pragati"),
    (re.compile(r"aicte saksham scholarship scheme for specially abled student(?:s)? technical degree"
                r"(?: welfare based scheme)?\Z"), "AICTE Saksham Scholarship for Technical Degrees",
     "india undergraduate technical degree engineering scholarship saksham"),
    (re.compile(r"aicte swanath scholarship scheme technical degree"
                r"(?: welfare based scheme)?\Z"), "AICTE Swanath Scholarship for Technical Degrees",
     "india undergraduate technical degree engineering scholarship swanath"),
)


def safe_piece(value, limit):
    value = " ".join(value.split())
    return value if value and len(value) <= limit and not UNSAFE.search(value) else ""


class ReadHTML(HTMLParser):
    """Strip hidden executable/template markup and tokenize only the fixed public pages."""
    def __init__(self, raw):
        super().__init__(convert_charrefs=True)
        self.hidden = None
        self.feed(raw.decode("utf-8-sig"))
        self.close()

    def handle_starttag(self, tag, attrs):
        if tag in HIDDEN and self.hidden is None:
            self.hidden = tag
            return
        if self.hidden is None:
            self.start(tag, dict(attrs))

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if tag == self.hidden:
            self.hidden = None
        elif self.hidden is None and tag not in VOID:
            self.end(tag)

    def handle_data(self, data):
        if self.hidden is None:
            self.data(data)


class MLHCards(ReadHTML):
    """Read only schema.org Event cards inside the known public results container."""
    def __init__(self, raw):
        self.section = 0
        self.found = False
        self.cards = []
        self.card = None
        self.heading = False
        self.parts = []
        super().__init__(raw)

    def start(self, tag, attrs):
        if tag == "div":
            if self.section:
                self.section += 1
            elif attrs.get("data-testid") == "event-listing-results":
                self.section = 1
                self.found = True
        if not self.section:
            return
        if tag == "a" and (attrs.get("itemtype") == SCHEMA+"Event" and "itemscope" in attrs):
            self.card, self.heading, self.parts = {}, False, []
        elif self.card is not None and tag == "meta":
            prop = (attrs.get("itemprop") or "").casefold()
            if prop in EVENT_FIELDS:
                value = attrs.get("content") or ""
                if prop in self.card and value != self.card[prop]:
                    self.card["conflict"] = True
                self.card[prop] = value
        elif self.card is not None and tag == "h4":
            self.heading = True
            self.parts = []

    def end(self, tag):
        if not self.section:
            return
        if tag == "h4" and self.card is not None and self.heading:
            if "title" in self.card:
                self.card["conflict"] = True
            self.card["title"] = safe_piece("".join(self.parts), 145)
            self.heading = False
        elif tag == "a" and self.card is not None:
            self.cards.append(self.card)
            self.card, self.heading = None, False
        elif tag == "div":
            self.section -= 1
            if not self.section:
                self.card, self.heading = None, False

    def data(self, text):
        if self.heading:
            self.parts.append(text)


def parse_mlh(raw, normalize_url, now):
    page = MLHCards(raw)
    if not page.found:
        raise ValueError("MLH event calendar layout changed.")
    results = {}
    seen_contract = not page.cards
    for card in page.cards[:100]:
        title = card.get("title")
        starts, ends = (card.get(name,"") for name in ("startdate","enddate"))
        attendance = card.get("eventattendancemode","")
        mode = EVENT_LABELS.get(attendance.removeprefix(SCHEMA)) if attendance.startswith(SCHEMA) else None
        if (card.get("conflict") or not title or mode is None or
                not re.fullmatch(STAMP, starts) or not re.fullmatch(STAMP, ends)):
            continue
        try:
            start = datetime.fromisoformat(starts).astimezone(timezone.utc)
            end = datetime.fromisoformat(ends).astimezone(timezone.utc)
        except (ValueError, OverflowError):
            continue
        seen_contract = True
        if not now < start <= now+timedelta(days=180) or not start < end <= start+timedelta(days=31):
            continue
        if card.get("eventstatus") not in (None, SCHEMA+"EventScheduled"):
            continue
        india = card.get("addresscountry") == "IN"
        if mode == "In person" and not india:
            continue
        if india and mode in {"In person","Hybrid"}:
            parts = [safe_piece(card.get(part,""),55) for part in ("addresslocality","addressregion")]
            place = ", ".join(p for p in (*parts, "India") if p)
            mode += " · " + place
        starts = start.isoformat(timespec="seconds")
        ident = sha256(f"{MLH}\n{' '.join(key(title))}\n{starts}".encode()).hexdigest()[:24]
        results.setdefault(ident,{
            "id":ident, "title":title, "category":"hackathon", "deadline":None, "starts":starts,
            "url":MLH, "evidence_url":MLH, "source":MLH, "publisher":"Major League Hacking",
            "start_label":"Listed start", "mode":mode,
            "search":f"{title} {mode} hackathon student mlh",
            # A calendar entry doesn't verify eligibility, paid add-ons, or travel costs.
            "participation_cost":"MLH lists free access; confirm details with the organizer."
            if card.get("isaccessibleforfree") == "true" else None,
        })
    if not seen_contract:
        raise ValueError("MLH event card fields changed.")
    return list(results.values())


class NSPSchemes(ReadHTML):
    """Bind only student close fields and specification links to their own scheme row."""
    def __init__(self, raw):
        self.depth = 0
        self.rows = []
        self.active = []
        self.years = []
        self.tag = None
        self.parts = []
        self.href = None
        super().__init__(raw)

    def start(self, tag, attrs):
        cls = set((attrs.get("class") or "").split())
        if tag == "div":
            self.depth += 1
            if {"row","border-bottom","mb-4"}.issubset(cls):
                self.active.append((self.depth, {"names":[], "close":[], "spec":[]}))
        if self.tag is not None:
            return
        if ((self.active and tag in {"h6","span","a"}) or
                (tag == "strong" and "announcementText" in cls)):
            self.tag = tag
            self.parts = []
            self.href = attrs.get("href")

    def end(self, tag):
        if tag == self.tag:
            text = " ".join("".join(self.parts).split())
            if tag == "strong" and YEAR.fullmatch(text):
                self.years.append(text)
            if self.active:
                row = self.active[-1][1]
                if tag == "h6":
                    row["names"].append(text)
                elif tag == "span" and text.casefold().startswith("student application "):
                    row["close"].append(text)
                elif tag == "a" and text.casefold() == "specifications" and self.href:
                    row["spec"].append(self.href)
            self.tag = None
        if tag == "div" and self.depth:
            if self.active and self.active[-1][0] == self.depth:
                self.rows.append(self.active.pop()[1])
            self.depth -= 1

    def data(self, text):
        if self.tag:
            self.parts.append(text)


def _nsp_spec(urls, normalize_url):
    links = set()
    for url in urls:
        try:
            link, host = normalize_url(url)
        except ValueError:
            continue
        if host == "scholarships.gov.in" and NSP_SPEC.fullmatch(urlsplit(link).path):
            links.add(link)
    return next(iter(links)) if len(links) == 1 else None


def parse_nsp(raw, normalize_url, now):
    page = NSPSchemes(raw)
    years = set(page.years)
    if len(years) != 1:
        raise ValueError("NSP academic year heading was missing or ambiguous.")
    year_start, year_end = map(int, YEAR.fullmatch(years.pop()).groups())
    if year_end not in {(year_start+1)%100, year_start+1}:
        raise ValueError("NSP academic year has an invalid range.")
    today = now.astimezone(IST).date()
    hits = {}
    seen_contract = False
    for scheme in page.rows[:250]:
        if len(scheme["names"]) != 1:
            continue
        name = " ".join(key(scheme["names"][0]))
        for pattern, title, tags in NSP_SCHEMES:
            if not pattern.fullmatch(name):
                continue
            matches = {STUDENT_CLOSE.fullmatch(stamp).groups()
                       for stamp in scheme["close"] if STUDENT_CLOSE.fullmatch(stamp)}
            closed = any(STUDENT_CLOSED.fullmatch(stamp) for stamp in scheme["close"])
            if closed or matches:
                seen_contract = True
            if title in hits:
                hits[title] = None
                break
            if closed or len(matches) != 1:
                hits[title] = None
                break
            day, month, year = map(int,next(iter(matches)))
            try:
                deadline = date(year,month,day)
            except ValueError:
                hits[title] = None
                break
            hits[title] = deadline,tags,_nsp_spec(scheme["spec"],normalize_url)
            break
    if not seen_contract:
        raise ValueError("No recognized NSP student application date fields.")
    results = []
    for title, value in hits.items():
        if value is None:
            continue
        close,tags,spec = value
        if close.year not in {year_start,year_start+1} or not today <= close <= today+timedelta(days=366):
            continue
        close = close.isoformat()
        ident = sha256(f"{NSP}\n{title}\n{close}".encode()).hexdigest()[:24]
        results.append({
            "id":ident, "title":title, "category":"scholarship", "deadline":None, "deadline_date":close,
            "url":NSP, "source":NSP, "evidence_url":NSP, "publisher":"National Scholarship Portal",
            "search":f"{title} {tags}", "eligibility_url":spec,
        })
    return results
