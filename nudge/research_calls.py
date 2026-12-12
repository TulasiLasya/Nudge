"""Narrow, fail-closed parsers for official Indian undergraduate research pages."""
import re
from datetime import date, timedelta
from hashlib import sha256
from html.parser import HTMLParser
from zoneinfo import ZoneInfo

from .discovery import explicit_deadline

ICTS = "https://icts.res.in/opportunities/snbhatt2027"
ICTS_FORM = "https://applications.icts.res.in/vsp/node/add/application/216708"
CMI = "https://www.cmi.ac.in/admissions/internships.php"
CMI_FORM = "https://www.cmi.ac.in/~csinternships/appform/form.html"
MONTHS = "january february march april may june july august september october november december".split()
IST = ZoneInfo("Asia/Kolkata")

class Visible(HTMLParser):
    BLOCKS = {"p","div","li","h1","h2","h3","h4","br","article","section","tr"}
    HIDDEN = {"script","style","noscript","template"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.hidden=None
        self.parts=[]

    def handle_starttag(self, tag, attrs):
        if tag in self.HIDDEN and self.hidden is None:
            self.hidden=tag
        if self.hidden is None and tag in self.BLOCKS:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag == self.hidden:
            self.hidden=None
        if self.hidden is None and tag in self.BLOCKS:
            self.parts.append("\n")

    def handle_data(self, data):
        if self.hidden is None:
            self.parts.append(data)

def page_lines(raw):
    view=Visible()
    view.feed(raw.decode("utf-8-sig"))
    view.close()
    return "\n".join(" ".join(line.split()) for line in "".join(view.parts).splitlines())

def row(*, url, title, category, publisher, search, deadline=None, deadline_date=None, **facts):
    fixed=deadline or deadline_date
    return {"id":sha256(f"{url}\n{fixed}".encode()).hexdigest()[:24],
            "url":url,"evidence_url":url,"title":title,"category":category,"deadline":deadline,
            "deadline_date":deadline_date,"publisher":publisher,"search":search,
            **facts}

def parse_icts(raw, normalize, now):
    text=page_lines(raw)
    if not re.search(r"Bhatt Memorial Excellence Fellowship Program 2027\b",text,re.I):
        raise ValueError("Unknown ICTS edition.")
    # Bind only the application field, never the separate referee deadline.
    lines=[line.strip() for line in text.splitlines()
           if line.strip().casefold().startswith("application deadline:")]
    if not lines:
        raise ValueError("ICTS application deadline label missing.")
    due=explicit_deadline("\n".join(lines),indian_feed=True)
    if due is None:
        raise ValueError("ICTS application deadline is ambiguous.")
    if not now<due<=now+timedelta(days=366):
        return []
    lower=" ".join(text.lower().split())
    mode="Bengaluru, India" if "bengaluru" in lower and "icts-tifr" in lower else None
    eligibility=None
    if ("exceptional undergraduates" in lower and "second year by may 2027" in lower
            and "third or fourth year" in lower):
        eligibility="Third- and fourth-year undergraduates; exceptional applicants finishing year two by May 2027 may also apply. Check the official conditions."
    return [row(url=ICTS,title="ICTS S. N. Bhatt Memorial Excellence Fellowship 2027",
                category="student research",publisher="ICTS-TIFR",
                search="computer science mathematics undergraduate engineering summer student research fellowship Bengaluru",
                deadline=due.isoformat(timespec="seconds"),mode=mode,eligibility=eligibility,
                eligibility_url=ICTS, application_url=ICTS_FORM if ICTS_FORM.encode() in raw else None)]

def parse_cmi(raw, normalize, now):
    text=page_lines(raw)
    lower=" ".join(text.lower().split())
    dates=set(re.findall(
        r"deadline to apply for computer science internships for summer (20\d{2}) is "
        r"(\d{1,2}) ("+"|".join(MONTHS)+r"),? (20\d{2})\b", lower))
    if len(dates)!=1:
        raise ValueError("CMI Computer Science deadline not recognized.")
    edition, day, month, year=next(iter(dates))
    close=date(int(year),MONTHS.index(month)+1,int(day))
    local=now.astimezone(IST).date()
    if not local<=close<=local+timedelta(days=366):
        return []
    eligibility=None
    if "background in programming" in lower and "before the end of their second year" in lower:
        eligibility="Programming background; CMI typically considers students after their second year."
    return [row(url=CMI,title=f"CMI Computer Science Summer Internship {edition}",
                category="internship",publisher="Chennai Mathematical Institute",
                search="computer science programming algorithms undergraduate internship summer student research Chennai India",
                deadline_date=close.isoformat(),application_url=CMI_FORM if b"/~csinternships/appform/form.html" in raw else None,
                eligibility=eligibility,eligibility_url=CMI)]
