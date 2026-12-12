"""Local-only deterministic mail triage. Mail text is untrusted data."""
import re
from datetime import datetime
from email.utils import parseaddr
from hashlib import sha256
from html import unescape
from math import isfinite
from urllib.parse import parse_qsl, urlsplit
from unicodedata import normalize

from .discovery import explicit_deadline, has_phrase, key
from .store import CONTROL, is_sensitive

DAY = 86400
AUTH = re.compile(
    r"\b(?:otp|one[- ]time (?:password|passcode|pin|code)|"
    r"(?:verification|security|authentication|login|sign[- ]in|recovery|backup) (?:code|pin|link|token)|"
    r"(?:reset|change|forgot(?:ten)?|verify)(?:\s+your)?\s+(?:password|passcode|pin)|"
    r"(?:password|passcode)\s+(?:reset|change|expir(?:e[ds]?|y|ation))|"
    r"(?:login|sign[- ]in)\s+(?:attempt|detected|alert|request|verification)|"
    r"security alert|(?:verify|confirm)\s+(?:your\s+)?(?:identity|email address|account)|"
    r"(?:two[- ]factor (?:authentication|verification)|2fa|mfa|passphrase|"
    r"client secret|api[ -]?key|private[ -]?key|access token|refresh token|"
    r"passwords?|passcodes?|bot token|bearer [a-z0-9._-]{8,}))\b"
    r"|\b(?:token|secret)\s*[:=]\s*[a-z0-9._-]{5,}\b"
    r"|\b[0-9]{5,20}:[A-Za-z0-9_-]{15,120}\b"
    r"|\b(?:your|enter(?: this)?|use(?: this)?) (?:code|pin)\s*(?:is\s+|:\s*)?"
    r"(?=[a-z0-9-]{0,11}[0-9])[a-z0-9-]{4,12}\b"
    r"|\b(?:gh[pousr]_[\w-]{15,}|github_pat_[\w-]{15,}|AIza[\w-]{15,}|sk-[\w-]{15,})",
    re.IGNORECASE,
)
AUTH_SENDER = re.compile(r"(?:^|[._+-])(?:security|verification|account-security|auth|otp)(?:$|[._+-])")
PROMO = re.compile(r"\b(?:newsletter|promo(?:tional|tion)? code|flash sale|limited[- ]time offer|"
                   r"sale ends|exclusive offer|special offer|discount|marketing update|"
                   r"save \d{1,3}%|\d{1,3}% off|unsubscribe from (?:this|these) (?:offer|promotion))\b", re.I)
CATEGORIES = {
    "academic": re.compile(r"\b(?:faculty|professor|instructor|coursework|course announcement|"
                           r"assignment|homework|exam(?:ination)?|quiz|grading|lecture|syllabus|"
                           r"attendance|lab submission|tutorial|department|semester|university)\b", re.I),
    "career": re.compile(r"\b(?:internships?|job (?:opening|application|interview|offer)|"
                         r"interviews?|placements?|recruit(?:ment|er)|career|scholarships?|fellowships?|"
                         r"hiring|application (?:status|deadline|decision))\b", re.I),
    "open-source": re.compile(r"\b(?:open[- ]source|pull requests?|code review|maintainers?|"
                              r"github|gitlab|gsoc|contribution review|review requested)\b", re.I),
    "club": re.compile(r"\b(?:club|amfoss|hackathons?|workshop|volunteer|student (?:society|chapter)|"
                       r"committee|organizing team)\b", re.I),
}
# Fixed subtopics refine previews without changing the broad focus/filter categories.
TOPICS = (
    ("research","career",re.compile(r"\b(?:research (?:internships?|fellowships?|assistantships?|placements?|"
        r"positions?|projects? (?:call|opening)|opportunit(?:y|ies)|programme|program)|student research|"
        r"summer fellowships?|undergraduate research|phd studentships?|lab openings?)\b",re.I)),
    ("internship","career",re.compile(r"\b(?:internships?|campus placements?|placement drives?|"
        r"graduate trainees?|job interviews?|recruitment drives?)\b",re.I)),
    ("coursework","academic",re.compile(r"\b(?:assignments?|coursework|homework|quizzes|quiz|"
        r"exams?|examinations?|viva(?: voce)?|midterms?|end[- ]sems?|lab (?:submissions?|practicals?|evaluations?)|"
        r"grading|syllabus|make[- ]up (?:exams?|classes?))\b",re.I)),
    ("faculty","academic",re.compile(r"\b(?:faculty|professors?|instructors?|office hours|"
        r"teaching assistants?|academic advis(?:er|or)|lecture (?:notice|update|rescheduled)|"
        r"department (?:notice|announcement))\b",re.I)),
    ("campus","academic",re.compile(r"\b(?:hostels?|residence hall|campus (?:shuttle|notice|event|closure)|"
        r"room allotment|student affairs|canteen|mess (?:timing|schedule|committee)|"
        r"semester registration|course registration|fee payment deadline|library (?:hours|closure))\b",re.I)),
)
ACTIONS = {
    "apply": re.compile(r"\b(?:applications? (?:closes?|deadline|due)|"
                        r"apply (?:by|before)|complete your application)\b", re.I),
    "register": re.compile(r"\b(?:registrations? (?:closes?|deadline|required)|"
                           r"(?:please|must) register|register (?:by|before|now))\b",re.I),
    "respond": re.compile(r"\b(?:please (?:reply|respond|confirm|rsvp)|reply by|respond by|"
                          r"confirmation required|response required|rsvp by|interview invitation)\b", re.I),
    "submit": re.compile(r"\b(?:please (?:submit|upload|complete|fill)|must (?:submit|upload|complete)|"
                         r"submission (?:deadline|closes?|due)|submit (?:your|the)|"
                         r"assignment (?:due|submission|deadline))\b", re.I),
    "review": re.compile(r"\b(?:please review|review requested|review required|changes requested)\b", re.I),
    "check schedule": re.compile(r"\b(?:rescheduled|schedule (?:change|changed)|"
                                 r"venue (?:change|changed)|new (?:time|venue))\b", re.I),
    "check source": re.compile(r"\b(?:action required|required action|you must)\b", re.I),
}
# Explicit relative language can strengthen a provider-marked message only
# while its actual received timestamp is recent. It is never made into a date.
ACADEMIC_CUTOFF = re.compile(r"\b(?:assignment|homework|coursework|lab)\s+(deadline(?=\s*[:\-])|due)\b", re.I)
RESPONSE_CUTOFF = re.compile(r"\b(?:reply|respond|rsvp)\s+by\b", re.I)
REGISTER_CUTOFF = re.compile(r"\bregister\s+by\b",re.I)
RELATIVE = re.compile(
    r"\b(?:by (?:end of (?:the )?day |eod )?(?:today|tomorrow)|"
    r"(?:due|closes?|responses? required) (?:today|tomorrow)|within (?:24|48) hours)\b", re.I
)
UNCERTAIN = re.compile(r"\b(?:tentative(?:ly)?|estimated|expected|proposed|old|previous|extended|"
                       r"possibly|may be|deadline passed|no action required)\b", re.I)
RELAYED = re.compile(r"^(?:fw|fwd)\s*:|(?:^|\n)(?:[- ]{2,}(?:forwarded message|original message)|>\s)",
                     re.I)
URL_TEXT = re.compile(r"(?:https?://|www\.)\S+|\b(?:click|open|visit) (?:this |the )?link\b", re.I)
DANGEROUS_CODE = re.compile(r"\b(?:PIN|CVV|CVC|PIN code|tracking number)\b|(?<![\w-])[0-9]{6,8}(?![\w-])", re.I)
GMAIL_LINK = re.compile(r"(?:inbox|all)/[A-Za-z0-9_-]{1,200}\Z")
OUTLOOK_PATH = re.compile(r"/mail/(?:0/)?(?:inbox|id)/(?:id/)?[A-Za-z0-9_%=+_-]{1,800}/?\Z")
OPAQUE = re.compile(r"[A-Za-z0-9_=+/:-]{1,1000}\Z")


ZERO_WIDTH = re.compile(r"[\u00ad\u200b-\u200f\ufeff]")


def _text(value, maximum):
    if not isinstance(value, str):
        return ""
    # Keep original paragraph boundaries for explicit-deadline parser.
    safe = ZERO_WIDTH.sub("", normalize("NFKC", unescape(value[:maximum])))[:maximum]
    return "\n".join(" ".join(CONTROL.sub(" ", line).split()) for line in safe.splitlines())


def _epoch(value):
    try:
        if isinstance(value, str):
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if isinstance(value, datetime):
            value = value.timestamp() if value.utcoffset() is not None else None
        if type(value) in {float, int} and 0 < value < 1e12 and isfinite(value):
            return value
    except (ValueError, OverflowError, OSError):
        pass
    return None


def _sender(value):
    if not isinstance(value, str) or len(value) > 400:
        return "", ""
    _, addr = parseaddr(value)
    addr = addr.casefold()
    return tuple(addr.rsplit("@", 1)) if re.fullmatch(r"[a-z0-9.!#$%&'*+/=?^_`{|}~-]+@[a-z0-9.-]+", addr) else ("", "")


def _safe_url(source, raw):
    # Only provider-owned message paths; never use links from subject/snippet.
    if not isinstance(raw, str) or len(raw) > 1400 or re.search(r"[\s\\\x00-\x1f\x7f]", raw):
        return ""
    try:
        u = urlsplit(raw)
        if u.scheme != "https" or u.netloc != u.hostname:
            return ""
        if source == "gmail":
            if (u.hostname == "mail.google.com" and re.fullmatch(r"/mail/u/[0-9]{1,3}/", u.path)
                    and not u.query and GMAIL_LINK.fullmatch(u.fragment)):
                return raw
            return ""
        if u.hostname not in {"outlook.office.com", "outlook.office365.com", "outlook.live.com"} or u.fragment:
            return ""
        if not u.query and OUTLOOK_PATH.fullmatch(u.path):
            # Escapes are limited to the mailbox identifier's Base64 alphabet.
            if re.search(r"%(?!2[BbFf]|3[Dd])", u.path):
                return ""
            return raw
        if u.path.casefold() != "/owa/":
            return ""
        args = parse_qsl(u.query, strict_parsing=True, max_num_fields=3, keep_blank_values=True)
        options = {name.casefold(): value for name, value in args}
        if (len(args) == len(options) and options.keys() <= {"itemid", "exvsurl", "viewmodel"}
                and OPAQUE.fullmatch(options.get("itemid", ""))
                and options.get("exvsurl", "1") == "1"
                and options.get("viewmodel", "ReadMessageItem") == "ReadMessageItem"):
            return raw
    except ValueError:
        pass
    return ""


def _personal_match(profile, subject):
    if not isinstance(profile, dict):
        return False
    words = key(subject)
    for field in ("interests", "skills", "goals", "preferences"):
        terms = profile.get(field)
        if isinstance(terms, (list, tuple)) and any(
            (needle := key(term[:50])) and has_phrase(needle, words)
            for term in terms[:8] if isinstance(term, str)
        ):
            return True
    return False


def sensitive(row):
    """Detect credentials/auth prompts without treating an email address as secret."""
    if not isinstance(row, dict):
        return True
    subject = _text(row.get("title"), 500)
    detail = _text(row.get("detail"), 1500)
    local, _ = _sender(row.get("sender") or row.get("sender_email"))
    return bool(AUTH.search(subject + "\n" + detail) or AUTH_SENDER.search(local) or
                DANGEROUS_CODE.search(subject))


def classify(source, row, now, profile=None):
    """Return only safe triage metadata or None. No network or model access."""
    current = _epoch(now)
    if source not in ("gmail", "outlook") or not isinstance(row, dict) or current is None or sensitive(row):
        return None
    raw_id = row.get("id")
    if not isinstance(raw_id, str) or not 0 < len(raw_id) <= 600:
        return None
    ident = (raw_id if re.fullmatch(r"[A-Za-z0-9_:+=/.-]+", raw_id) else
             source + ":" + sha256(raw_id.encode("utf-8", errors="replace")).hexdigest()[:32])
    subject = _text(row.get("title"), 500)
    detail = _text(row.get("detail"), 1500)
    copy = subject + "\n" + detail
    local, host = _sender(row.get("sender") or row.get("sender_email"))

    private_subject = bool(is_sensitive(subject) or URL_TEXT.search(subject))
    safe_title = "Subject withheld for privacy" if private_subject else " ".join(subject.split())[:150] or "(no subject)"
    marked = row.get("priority") is True or (
        isinstance(row.get("priority"), str) and row["priority"].lower() in {"high", "important"})
    promoted = (row.get("promotion") is True or row.get("is_promotion") is True or
                row.get("is_bulk") is True or bool(PROMO.search(subject)))
    category = "promotion" if promoted else "personal"
    topic = None
    if not promoted:
        # An explicit header topic wins over broad incidental words such as
        # "University" in a research invitation. Detail-only categories keep
        # the legacy fallback and do not become a specific displayed topic.
        for hint, group, pattern in TOPICS:
            if pattern.search(subject):
                topic, category = hint, group
                break
        if topic is None:
            weights = {name: (3 if pattern.search(subject) else 0) + (1 if pattern.search(detail) else 0)
                       for name, pattern in CATEGORIES.items()}
            best = max(weights, key=weights.get)
            if weights[best]:
                category = best

    action = next((name for name, pattern in ACTIONS.items()
                   if name!="check source" and pattern.search(subject)),None)
    if action is None:
        action = next((name for name, pattern in ACTIONS.items() if pattern.search(copy)), "read")
    copied = bool(RELAYED.search(copy))
    if promoted or copied or UNCERTAIN.search(copy):
        # Do not promote marketing or forwarded/tentative context as urgent.
        action = "read"
    due = None
    extracted = None
    if not promoted and not copied and not UNCERTAIN.search(copy):
        normalized=ACADEMIC_CUTOFF.sub(lambda m: "submission "+m[1],copy)
        normalized=RESPONSE_CUTOFF.sub("submission due by",normalized)
        normalized=REGISTER_CUTOFF.sub("registration due by",normalized)
        extracted = explicit_deadline(normalized)
        due = _epoch(extracted)
        if due is not None and not 0 < due - current <= 366 * DAY:
            due = None
    received = _epoch(row.get("received")) or _epoch(row.get("received_epoch"))
    recent = received is not None and -300 <= current - received <= DAY
    relative = extracted is None and marked and recent and bool(RELATIVE.search(copy))
    exact = due is not None and due - current <= 2 * DAY
    actionable = action not in {"read", "check source"}
    specific = category in CATEGORIES
    reason = None
    if promoted:
        priority, score = "low", 0
    elif not private_subject and actionable and ((exact and (specific or marked)) or (relative and specific)):
        priority = "urgent"
        score = (98 if due-current <= 12*3600 else 96) if exact else 90
        reason = "near_cutoff" if exact else "marked_relative"
    elif not private_subject and (actionable or due is not None or (marked and specific)):
        priority = "high"
        reason = "stated_cutoff" if due is not None else "explicit_action" if actionable else "provider_marker"
        score = {"stated_cutoff":72,"explicit_action":68,"provider_marker":60}[reason]
    else:
        priority, score = "normal", 35

    if not promoted and _personal_match(profile, subject):
        score += 5
        if not private_subject and reason is None:
            reason = "profile_match"
    # Hash instead of exporting raw sender details; this is a grouping key,
    # not verification of the address or proof of who sent the message.
    sender_key = sha256(f"{local}@{host}".encode()).hexdigest()[:24] if host else ""
    return {
        "id": ident, "title": safe_title, "category": category, "priority": priority,
        "score": score, "action": action, "deadline": due, "url": _safe_url(source, row.get("url")),
        "sender_key": sender_key, "topic": topic if not private_subject else None, "reason": reason,
    }
