"""An explicit, deterministic cross-app review. No LLM or remote mutations."""
import re
import unicodedata
from datetime import date, datetime
from urllib.parse import urlsplit

from .connectors import ConnectorError, clean, link

SOURCES = ("gmail", "outlook", "github", "calendar", "drive")
LABELS = {"gmail": "Gmail", "outlook": "Outlook", "github": "GitHub",
          "calendar": "Calendar", "drive": "Drive"}
MAX_SOURCES = 2
MAX_ROWS = 15
MAX_TASKS = 25
MAX_CARDS = 4
MAX_OPEN = 5
MAX_COMPARISONS = 3
HELP = "Use /review for local deadlines, or /review gmail outlook for up to two explicit sources."
STOP = frozenset("""a about all an and application apply are as assignment at by calendar can check
    closed closes closing confirm deadline deadlines due event exam for from important in is it
    link local new next of on open or original project reminder review see student submission
    submit task the this time to upcoming update was will with your date work""".split())
MONTHS = ("january february march april may june july august september october november december").split()
MONTH_BY_NAME = {spelling: index for index, month in enumerate(MONTHS, 1)
                 for spelling in {month[:3], month}}
MONTH_BY_NAME["sept"] = 9
MONTH = r"(?:" + "|".join(sorted(MONTH_BY_NAME, key=len, reverse=True)) + r")"
ISO = r"\d{4}-\d{2}-\d{2}"
NAMED = rf"(?:{MONTH}\.?\s+\d{{1,2}}(?:st|nd|rd|th)?,?\s+\d{{4}}|\d{{1,2}}(?:st|nd|rd|th)?\s+{MONTH}\.?,?\s+\d{{4}})"
PREFIX = (r"\b(?:deadlines?(?:\s+(?:is|are|on|for))?|due(?:\s+(?:by|on|date(?:\s+is)?))?|"
          r"(?:apply|submit|applications? close|closes|register)\s+by)\s*[:–—-]?\s*")
DEADLINE = re.compile(PREFIX + rf"(?P<date>{ISO}|{NAMED})(?![\w/-])", re.I)
ABSOLUTE = re.compile(rf"(?<![\w/-])(?:{ISO}|{NAMED})(?![\w/-])", re.I)
CHANGE = re.compile(r"\b(?:not|no longer|cancel(?:led|ed|lation)|reschedul\w*|postpon\w*|"
                    r"extended|previous(?:ly)?|old deadline|instead|original(?:ly)?|"
                    r"tentative(?:ly)?|proposed|might|may change|subject to change)\b", re.I)
DATE_WORDS = frozenset(MONTH_BY_NAME)
TEXT_LINK = re.compile(r"(?i)(?:https?://|www\.)\S+")
NUMERIC_OR_RELATIVE = re.compile(
    r"\b(?:today|tomorrow|tonight|(?:this|next)\s+\w+day|\d{1,2}/\d{1,2}(?:/\d{2,4})?)\b", re.I)

def source_args(arg):
    parts = arg.casefold().split()
    if len(parts) > MAX_SOURCES or any(name not in SOURCES for name in parts) or len(set(parts)) != len(parts):
        raise ValueError(HELP)
    return parts

def plain(text, limit):
    return TEXT_LINK.sub("[link omitted]", clean(text, limit))

def provider_link(source, value):
    """Return links to records, not arbitrary links embedded in the email."""
    safe = link(value)
    if not safe:
        return ""
    try:
        url = urlsplit(safe)
        host, path = url.hostname, url.path
        if url.port is not None:
            return ""
        good = (
            (source == "gmail" and host == "mail.google.com" and path.startswith("/mail/")
             and bool(re.fullmatch(r"inbox/[A-Za-z0-9_-]+", url.fragment))) or
            (source == "outlook" and host in {"outlook.office.com","outlook.office365.com","outlook.live.com"}
             and path.startswith(("/mail/","/owa/")) and "redirect" not in url.query.casefold()) or
            (source == "github" and host == "github.com"
             and bool(re.fullmatch(r"/[\w.-]+/[\w.-]+/(?:pull|issues)/\d+", path, re.ASCII))) or
            (source == "calendar" and host == "calendar.google.com"
             and bool(re.fullmatch(r"/calendar/(?:u/\d+/)?event", path))) or
            (source == "drive" and host in {"drive.google.com","docs.google.com"}
             and bool(re.match(r"/(?:file|document|spreadsheets|presentation)/d/[A-Za-z0-9_-]+", path)))
        )
        return safe if good else ""
    except ValueError:
        return ""

def read_date(raw):
    if re.fullmatch(ISO, raw):
        try:
            return date.fromisoformat(raw)
        except ValueError:
            return None
    parts = re.findall(r"[a-z]+|\d+", raw.casefold())
    words = [p for p in parts if p in MONTH_BY_NAME]
    nums = [p for p in parts if p.isdigit()]
    if len(words) != 1 or len(nums) != 2 or len(nums[-1]) != 4:
        return None
    try:
        return date(int(nums[-1]), MONTH_BY_NAME[words[0]], int(nums[0]))
    except ValueError:
        return None

def deadline_hint(title, detail):
    fields = (plain(title, 180), plain(detail, 450))
    if any(CHANGE.search(f) for f in fields):
        return None, False
    # A competing relative/slashed date prevents guessing which one is current.
    ambiguous = any(NUMERIC_OR_RELATIVE.search(f) for f in fields)
    matches = [read_date(m["date"]) for f in fields for m in DEADLINE.finditer(f)]
    candidates = set(matches)
    all_dates = {read_date(m[0]) for f in fields for m in ABSOLUTE.finditer(f)}
    if not ambiguous and len(candidates) == 1 and candidates == all_dates and None not in candidates:
        return candidates.pop(), True
    return None, True

def terms(text):
    text = unicodedata.normalize("NFKC", text.casefold())
    words = re.findall(r"[^\W_]{3,30}", text)
    return {x for x in words if not x.isdigit() and x not in STOP and x not in DATE_WORDS}

def task_match(tasks, title, detail):
    # Match only title or a narrow preview; never dump body text in the review.
    signal = terms(plain(title, 180) + " " + plain(detail, 450))
    ranked = []
    for task in tasks:
        title_terms = terms(plain(task.get("title"), 180))
        overlap = title_terms & signal
        identifier = any(re.fullmatch(r"[a-z]{2,}\d{2,}[a-z]?", x) for x in overlap)
        if len(overlap) >= 2 or identifier:
            ranked.append((len(overlap), task["id"], task))
    ranked.sort(key=lambda row: (-row[0], row[1]))
    if not ranked or (len(ranked) > 1 and ranked[0][0] == ranked[1][0]):
        return None
    return ranked[0][2]

def report(store, connectors, selected=(), *, memory=False):
    """Read the selected source slices and the current owner's open tasks; no writes."""
    tasks = [r for r in store.actions("task", limit=MAX_TASKS) if r["status"] == "open"]
    now = store.clock()
    parts = ["Open deadlines · " + datetime.fromtimestamp(now, store.tz).strftime("%d %b %Y")]
    dated = sorted((r for r in tasks if r["due"] is not None), key=lambda r: r["due"])
    for r in dated[:MAX_OPEN]:
        overdue = "Overdue · " if r["due"] < now else ""
        parts.append(f'{overdue}#{r["id"]} {plain(r["title"], 120)} · {store.display(r["due"])}')
    if not dated:
        parts.append("No dated open tasks in this local preview.")
    if not selected:
        parts.append("Local only. To check apps, try /review gmail outlook.")
        return "\n".join(parts)
    if connectors is None:
        parts.append("App connectors are unavailable. See CONNECTORS.md for setup.")
        return "\n".join(parts)
    missing, cards, seen = [], [], set()
    comparisons = {}
    day=datetime.fromtimestamp(now,store.tz).date()
    memory_keys=set()
    if memory:
        # No fuzzy memory inference: require a unique, exact normalized title
        # from an explicitly saved memory, and never include its contents.
        by_key={}
        for record in store.memories(limit=50):
            if record.get("source") not in {"manual","explicit"}:
                continue
            matching=frozenset(terms(plain(record["text"],180)))
            if len(matching)>=3:
                by_key[matching]=by_key.get(matching,0)+1
        memory_keys={key for key,count in by_key.items() if count==1}
    for source in selected:
        try:
            rows = connectors.fetch(source)
        except ConnectorError:
            missing.append(LABELS[source])
            continue
        for row in rows[:MAX_ROWS]:
            if (not isinstance(row, dict) or not isinstance(row.get("id"), str)
                    or not row["id"] or (source,row["id"]) in seen):
                continue
            seen.add((source,row["id"]))
            if source in {"gmail","outlook"}:
                from .mail_triage import sensitive
                if sensitive(row):
                    continue
            title, detail = row.get("title"), row.get("detail")
            hint, can_hint = (deadline_hint(title, detail) if source in {"gmail","outlook","drive"}
                              else (None, True))
            related = task_match(tasks, title, detail)
            memory_match=frozenset(terms(plain(title,180))) in memory_keys
            if not hint and not related and not memory_match and not row.get("highlight"):
                continue
            # Inbound timestamps are not due dates. Never infer a calendar deadline from
            # event start or a mailbox deadline from a message receipt timestamp.
            flags = []
            if hint:
                if hint < day:
                    flags.append("Past date mentioned near deadline wording: "+hint.isoformat()+" (verify)")
                else:
                    flags.append("Date stated near deadline wording: " + hint.isoformat() + " (verify)")
            elif source in {"gmail","outlook","drive"}:
                flags.append("No clear deadline in this preview" if can_hint else
                             "Date may be changed or uncertain; open the original")
            if related:
                flags.append(f'Possible match: local task #{related["id"]} {plain(related["title"], 100)}')
                if hint and hint>=day:
                    checkpoint=comparisons.setdefault(related["id"], {"task":related, "sources":{}})
                    checkpoint["sources"].setdefault(source,set()).add(hint)
            if memory_match:
                flags.append("Title matches a local saved memory. Use /memories to review it privately.")
            if row.get("highlight") and not hint:
                flags.append("Flagged by the source preview")
            url = provider_link(source, row.get("url"))
            flags.append(url if url else f'Open the original in {LABELS[source]}')
            card = f'\n{LABELS[source]} · {plain(title, 135) or "(untitled)"}\n' + "\n".join(flags)
            key = (0 if hint and hint>=day else 1 if hint is None else 2, hint or date.max, related is None)
            cards.append((key, card))
    compared=[]
    for ident,row in comparisons.items():
        hints=row["sources"]
        dates=set().union(*hints.values())
        task_due=row["task"]["due"]
        task_day=datetime.fromtimestamp(task_due,store.tz).date() if task_due is not None else None
        if len(hints)>1 and len(dates)>1:
            labels=", ".join(f'{LABELS[n]} '+"/".join(d.isoformat() for d in sorted(ds)[:2])
                             for n,ds in hints.items())
            compared.append(f'• Task #{ident}: previews mention different dates ({labels}). '
                            'They may refer to different steps; compare the originals.')
        elif len(dates)==1 and task_day and task_day not in dates:
            stated=next(iter(dates)).isoformat()
            compared.append(f'• Task #{ident}: the local due date is {task_day.isoformat()}, '
                            f'but a related preview mentions {stated}. Verify before changing it.')
        if len(compared)==MAX_COMPARISONS:
            break
    if compared:
        parts.extend(["", "Date differences to verify:"]+compared)
    cards.sort(key=lambda pair: pair[0])
    parts.extend(card for _, card in cards[:MAX_CARDS])
    if not cards:
        parts.append("No clear date hints, task matches or provider highlights in available previews.")
    if missing:
        parts.append("Could not check: " + ", ".join(missing) + ". Try /source NAME for setup.")
    parts.append("Verify dates in the originals. To set your own reminder after checking, use /remind. Nothing was changed.")
    return "\n".join(parts)
