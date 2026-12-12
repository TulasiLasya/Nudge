"""Private Telegram mail layouts. Rendering accepts only classified card fields."""
import re
from datetime import datetime
from math import isfinite

from .mail_triage import URL_TEXT, _safe_url, _text, sensitive
from .store import is_sensitive

SOURCES = {"gmail":"Gmail", "outlook":"Outlook"}
CATEGORIES = {"academic":"Academic", "career":"Career or research", "open-source":"Open source",
              "club":"Club or community", "personal":"Personal", "promotion":"Promotion"}
PRIORITY = {"urgent":("🔴","Time-sensitive"), "high":("🟠","High priority"),
            "normal":("○","Other email"), "low":("○","Low priority")}
ACTIONS = {
    "submit": "Check what needs submitting.",
    "respond": "Review the reply or confirmation requested.",
    "review": "Check the review request.",
    "apply": "Review the application instructions.",
    "register": "Check whether registration is needed.",
    "check schedule": "Check the updated time or venue.",
    "check source": "Check what the sender is asking you to do.",
    "read": "No clear action detected.",
}
TOPICS = {"coursework":"Coursework or exams", "faculty":"Faculty or teaching", "campus":"Campus or hostel",
          "research":"Research or fellowship", "internship":"Internship or placement"}
REASONS = {
    "near_cutoff":"an action and a near-term exact cutoff",
    "marked_relative":"an importance mark and relative timing",
    "stated_cutoff":"a stated cutoff",
    "explicit_action":"an apparent action request",
    "provider_marker":"marked important in your inbox",
    "profile_match":"a match with your saved interests",
}
KEY = re.compile(r"[0-9a-f]{16}\Z")
LINKISH = re.compile(r"(?:\b[a-z][a-z0-9+.-]{1,24}://|\b[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,24}\b)",re.I)
MAX_TITLE = 90
MAX_ROWS = 5
MAX_PAGES = 5


def _headline(value):
    text = " ".join(_text(value,500).split())
    if not text:
        return "(No subject)"
    if sensitive({"title":text}) or is_sensitive(text) or URL_TEXT.search(text) or LINKISH.search(text):
        return "Subject withheld for privacy"
    units = text.encode("utf-16-le",errors="replace")
    if len(units) <= MAX_TITLE*2:
        return units.decode("utf-16-le")
    return units[:(MAX_TITLE-1)*2].decode("utf-16-le",errors="ignore").rstrip()+"…"


def _cutoff(store, value):
    if type(value) not in {int,float} or not 0 < value < 1e12 or not isfinite(value):
        return ""
    try:
        moment = datetime.fromtimestamp(value,store.tz)
    except (OverflowError,OSError,ValueError):
        return ""
    label = moment.strftime("%d %b %Y, %H:%M %Z")
    if value <= store.clock():
        label += " (passed)"
    return "Listed cutoff: "+label


def summary_line(store, ident, source, card, *, quote, index=1):
    """Mail subjects can appear only on a directly requested card."""
    icon, priority = PRIORITY.get(card.get("priority"),PRIORITY["normal"])
    due=card.get("deadline")
    if type(due) in {int,float} and isfinite(due) and 0 < due <= store.clock():
        icon,priority="○","Cutoff passed"
    category = CATEGORIES.get(card.get("category"),"Uncategorized")
    lines = [f'{index}. {icon} {priority} · {category} email · {SOURCES.get(source,"Inbox")}']
    if quote:
        lines.append(_headline(card.get("title")))
    lines.append("Next: "+ACTIONS.get(card.get("action"),"Check the original message."))
    cutoff = _cutoff(store,card.get("deadline"))
    if cutoff:
        lines.append(cutoff)
    if quote:
        topic = TOPICS.get(card.get("topic"))
        reason = REASONS.get(card.get("reason"))
        if priority=="Cutoff passed" and card.get("reason") in {"near_cutoff","stated_cutoff"}:
            reason = None
        if topic or reason:
            lines.append(" · ".join(filter(None,(topic,"Why: "+reason if reason else None))))
        if isinstance(ident,str) and KEY.fullmatch(ident):
            lines.append(f"Ref: [{ident}]")
    return "\n".join(lines)


def _buttons(rows, quote, page, pages):
    keyboard = []
    for index,(ident,source,card) in enumerate(rows,1):
        if not isinstance(ident,str) or not KEY.fullmatch(ident):
            continue
        controls = []
        if quote and source in SOURCES and (url := _safe_url(source,card.get("url"))):
            controls.append({"text":f"Open {SOURCES[source]} {index}","url":url})
        controls.append({"text":f"Remind in 30m · {index}","callback_data":f"v1:m:r:{ident}"})
        keyboard.append(controls)
    if not quote:
        # No provider link, even in invisible keyboard metadata, on background pushes.
        show = {"text":"Email summaries","callback_data":"v1:m:v:1"}
        if keyboard:
            keyboard[0].insert(0,show)
        else:
            keyboard.append([show])
    if quote and type(page) is int and type(pages) is int and 1 <= page <= pages <= MAX_PAGES:
        nav = []
        if page>1:
            nav.append({"text":"Previous page","callback_data":f"v1:m:v:{page-1}"})
        if page<pages:
            nav.append({"text":"Next page","callback_data":f"v1:m:v:{page+1}"})
        if nav:
            keyboard.append(nav)
    return {"inline_keyboard":keyboard} if keyboard else None


def send_payload(owner_id, store, heading, rows, *, quote, page=None, pages=None):
    """One bounded, plain-text message, preserving the caller's ranked order."""
    bound = list(rows[:MAX_ROWS])
    title = " ".join(_text(heading,80).split()) or "Email summaries"
    if quote and type(page) is int and type(pages) is int and 1 <= page <= pages <= MAX_PAGES:
        title += f" · page {page}/{pages}"
    note = ("In priority order. Suggestions are based on headers; verify before acting."
            if quote else "Subjects are hidden here. Open Email summaries for details.")
    content = [summary_line(store,*row,quote=quote,index=i) for i,row in enumerate(bound,1)]
    body = title+"\n"+note
    if content:
        body += "\n\n"+"\n\n".join(content)
    payload = {"chat_id":owner_id,"text":body}
    if markup := _buttons(bound,quote,page,pages):
        payload["reply_markup"] = markup
    return payload
