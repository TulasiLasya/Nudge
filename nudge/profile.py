"""Explicit, local-only opportunity preferences and feedback."""
import re
from datetime import datetime

from .discovery import has_phrase
from .store import clean, is_sensitive
from . import shortlist

FIELDS = ("interests", "skills", "goals", "preferences", "availability")
WEIGHTS = {"interests": 3, "skills": 2, "goals": 4, "preferences": 3}
AVAILABILITY = ("any", "weekdays", "weekends")
MAX_TERMS = 8
MAX_FEEDBACK = 100
IDENT = re.compile(r"[0-9a-f]{24}\Z")
PROFILE_KEY = "opportunity-profile-v1"
FEEDBACK_KEY = "opportunity-feedback-v1"
TOKEN = re.compile(r"[^\W_]+(?:[+#]+|\.[^\W_]+)*")


def key(text):
    # Keep technical names such as C++, C# and Node.js distinct.
    return tuple(TOKEN.findall(text.casefold()))


def _edit_terms(text):
    values = list(dict.fromkeys(clean(part, 50).casefold() for part in text.split(",")))
    if len(values) > MAX_TERMS or any(not 1 <= len(key(term)) <= 6 for term in values):
        raise ValueError("Use up to eight comma-separated phrases with one to six words each.")
    if any(is_sensitive(term) for term in values):
        raise ValueError("Keep private or sensitive details out of the opportunity profile.")
    return values


class Profile:
    """Small, owner-scoped settings stored alongside existing Telegram configuration."""

    def __init__(self, state):
        self.state = state

    def values(self):
        return self.state.get(PROFILE_KEY, {})

    def feedback(self):
        return self.state.get(FEEDBACK_KEY, {})

    def feedback_status(self, ident):
        return self.feedback().get(ident)

    def edit(self, field, raw):
        if field not in FIELDS or not raw.strip():
            raise ValueError("Use /profile FIELD VALUE or /profile FIELD clear.")
        if raw == "clear":
            value = None
        elif field == "availability":
            value = raw.casefold()
            if value not in AVAILABILITY:
                raise ValueError("Availability must be any, weekdays or weekends.")
        else:
            value = _edit_terms(raw)
        with self.state.s.db() as db:
            db.execute("BEGIN IMMEDIATE")
            values = self.state.get(PROFILE_KEY, {}, db)
            if value is None:
                values.pop(field, None)
            else:
                values[field] = value
            self.state.put(PROFILE_KEY, values, db)

    def set_feedback(self, ident, status, *, require_recent=False):
        if not IDENT.fullmatch(ident):
            raise ValueError("Use the 24-character ID shown on an opportunity card.")
        with self.state.s.db() as db:
            db.execute("BEGIN IMMEDIATE")
            if require_recent and shortlist.recent_card(self.state, ident, db) is None:
                raise ValueError("This card is no longer available. Refresh /opportunities.")
            feedback = self.state.get(FEEDBACK_KEY, {}, db)
            feedback.pop(ident, None)
            if status is not None:
                feedback[ident] = status
            if len(feedback) > MAX_FEEDBACK:
                feedback.pop(next(iter(feedback)))
            self.state.put(FEEDBACK_KEY, feedback, db)
            shortlist.apply_feedback(self.state, ident, feedback, db)

    def view(self):
        values = self.values()
        lines = []
        for field in FIELDS:
            value = values.get(field)
            shown = ", ".join(value) if isinstance(value, list) else value
            lines.append(f"{field.title()}: {shown or 'not set'}")
        return ("Opportunity profile (local only)\n" + "\n".join(lines)
                + "\nEdit with /profile FIELD VALUE. Clear a field with /profile FIELD clear.")

    def list_feedback(self):
        feedback = self.feedback()
        if not feedback:
            return "No saved or dismissed opportunities."
        lines = [f"{status.title()} · {ident}" for ident, status in reversed(feedback.items())]
        return "Opportunity feedback (newest first)\n" + "\n".join(lines)


def dispatch(state, verb, arg):
    """Return None for unrelated commands; caller already enforces owner access."""
    if verb not in {"/profile", "/opportunity_save", "/opportunity_dismiss", "/opportunity_feedback",
                   "/opportunity_shortlist", "/opportunity_track"}:
        return None
    profile = Profile(state)
    if verb == "/opportunity_shortlist":
        if arg and not re.fullmatch(r"[0-9]{1,2}", arg):
            raise ValueError("Use /opportunity_shortlist or /opportunity_shortlist PAGE.")
        return shortlist.show(state, profile.feedback(), int(arg or "1"))
    if verb == "/opportunity_track":
        if not IDENT.fullmatch(arg):
            raise ValueError("Use the 24-character ID shown in /opportunity_shortlist.")
        return shortlist.track(state, arg, FEEDBACK_KEY)
    if verb == "/profile":
        if not arg:
            return profile.view()
        if arg == "reset confirm":
            state.put(PROFILE_KEY, {})
            return "Opportunity profile cleared. Feedback is unchanged."
        field, _, value = arg.partition(" ")
        profile.edit(field, value.strip())
        return f"Opportunity profile updated: {field}."
    if verb == "/opportunity_feedback":
        if not arg:
            return profile.list_feedback()
        if arg == "reset confirm":
            with state.s.db() as db:
                db.execute("BEGIN IMMEDIATE")
                state.put(FEEDBACK_KEY, {}, db)
                state.put(shortlist.SAVED, {}, db)
            return "Opportunity feedback cleared. Profile and delivery history are unchanged."
        if arg.startswith("clear "):
            profile.set_feedback(arg[6:].strip(), None)
            return "Opportunity feedback cleared for that ID."
        raise ValueError("Use /opportunity_feedback, /opportunity_feedback clear ID or /opportunity_feedback reset confirm.")
    status = "saved" if verb == "/opportunity_save" else "dismissed"
    profile.set_feedback(arg, status)
    return ("Opportunity saved. It will rank first while still listed." if status == "saved" else
            "Opportunity dismissed. It will be hidden from future matches for this ID.")


def _reasons(row, values, local_timezone):
    haystack = key(row.get("search") or f'{row["title"]} {row["category"]}')
    reasons, score = [], 0
    for field, weight in WEIGHTS.items():
        terms = [term for term in values.get(field, ()) if has_phrase(key(term), haystack)]
        if terms:
            # Count the strongest match per field, not repeats or a longer profile.
            score += weight
            reasons.append(f"{field}: {terms[0]}")
    availability = values.get("availability")
    if availability in {"weekdays", "weekends"} and row.get("starts"):
        starts = datetime.fromisoformat(row["starts"])
        if starts.tzinfo is not None:
            weekend = starts.astimezone(local_timezone).weekday() >= 5
            fits = weekend == (availability == "weekends")
            score += 2 if fits else -2
            reasons.append(f"{'fits' if fits else 'outside'} your {availability} availability")
    return score, reasons


def ranked(rows, profile, local_timezone):
    values, feedback = profile.values(), profile.feedback()
    results = []
    for index, row in enumerate(rows):
        status = feedback.get(row["id"])
        if status == "dismissed":
            continue
        score, reasons = _reasons(row, values, local_timezone)
        if status == "saved":
            reasons.insert(0, "you saved this")
        results.append((status != "saved", -score, index, row, reasons))
    results.sort(key=lambda result: result[:3])
    return [(row, reasons) for _, _, _, row, reasons in results]
