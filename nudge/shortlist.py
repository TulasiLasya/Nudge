"""Bounded discovery metadata and explicitly requested local follow-through."""
from datetime import date
from math import isfinite

from .briefing import timestamp
from .opportunities import endpoint
from .store import clean

RECENT = "opportunity-recent-cards-v1"
SAVED = "opportunity-shortlist-v1"
TRACKED = "opportunity-tracked-v1"
MAX_TRACKED = 100
MAX_RECENT = 40
MAX_AGE = 7 * 86400
PAGE_SIZE = 5


def _label(value, limit):
    try:
        return clean(value[:limit], limit)
    except (TypeError, ValueError):
        return ""


def _snapshot(row, now):
    title = _label(row.get("title"), 155)
    if not title:
        return None
    try:
        url, _ = endpoint(row.get("evidence_url"))
    except ValueError:
        url = ""
    raw_date = row.get("deadline_date")
    try:
        day = date.fromisoformat(raw_date).isoformat()
    except (TypeError, ValueError):
        day = ""
    return {"title": title, "url": url, "deadline": timestamp(row.get("deadline")),
            "day": day, "seen": now}


def remember(state, rows, is_id, feedback_key):
    """Keep only bounded display metadata, never feed bodies or profile text."""
    now = state.s.clock()
    incoming = {}
    for row in rows:
        ident = row["id"]
        if is_id(ident) and (data := _snapshot(row, now)) is not None:
            incoming[ident] = data
    if not incoming:
        return

    with state.s.db() as db:
        db.execute("BEGIN IMMEDIATE")
        previous = state.get(RECENT, {}, db)
        recent = {ident: data for ident, data in previous.items()
                  if 0 <= now - data["seen"] <= MAX_AGE}
        for ident, data in incoming.items():
            old = recent.get(ident)
            if (old and now - old["seen"] < 3600 and
                    all(old.get(k) == v for k, v in data.items() if k != "seen")):
                continue
            recent.pop(ident, None)
            recent[ident] = data
        recent = dict(list(recent.items())[-MAX_RECENT:])
        if recent != previous:
            state.put(RECENT, recent, db)
        shortlist = state.get(SAVED, {}, db)
        changes = False
        feedback = state.get(feedback_key, {}, db)
        for ident in incoming:
            if feedback.get(ident) != "saved":
                continue
            old = shortlist.get(ident, {})
            fresh = recent.get(ident)
            if fresh and fresh["seen"] >= old.get("seen", 0):
                if fresh != old:
                    shortlist[ident] = fresh
                    changes = True
        if changes:
            state.put(SAVED, shortlist, db)


def recent_card(state, ident, db=None):
    row = state.get(RECENT, {}, db).get(ident)
    return row if row and 0 <= state.s.clock() - row["seen"] <= MAX_AGE else None


def apply_feedback(state, ident, current, db):
    """Sync cached card metadata in the same write as existing explicit feedback."""
    shortlist = state.get(SAVED, {}, db)
    before = shortlist.copy()
    shortlist = {i: row for i, row in shortlist.items() if current.get(i) == "saved"}
    if current.get(ident) == "saved":
        card = state.get(RECENT, {}, db).get(ident)
        if card:
            shortlist[ident] = card
    if shortlist != before:
        state.put(SAVED, shortlist, db)


def show(state, feedback, page):
    shortlist = state.get(SAVED, {})
    tracked = state.get(TRACKED, {})
    ids = [i for i, status in reversed(feedback.items()) if status == "saved"]
    if not ids:
        return "Opportunity shortlist is empty. Use /opportunities then /opportunity_save ID."
    pages = (len(ids) + PAGE_SIZE - 1) // PAGE_SIZE
    if not 1 <= page <= pages:
        raise ValueError(f"Choose a shortlist page from 1 to {pages}.")
    lines = [f"Saved opportunities · page {page}/{pages} (cached; verify before applying)"]
    for ident in ids[(page - 1) * PAGE_SIZE:page * PAGE_SIZE]:
        row = shortlist.get(ident)
        if row is None:
            lines.append(f"\n{ident}\nCard details unavailable. Refresh /opportunities to see it if still listed.")
            continue
        due = row["deadline"]
        if due is not None:
            label = "Listed deadline: " + state.s.display(due)
            if due <= state.s.clock():
                label += " (passed)"
        elif row["day"]:
            label = f'Listed date: {row["day"]} (no cutoff time published)'
        else:
            label = "No exact deadline recorded."
        title = f'\n{row["title"]}\n{label}\nID: {ident}'
        if row["url"]:
            title += "\nSource: " + row["url"]
        if ident in tracked:
            title += f"\nLinked local task #{tracked[ident]}."
        lines.append(title)
    lines.append("\nUse /opportunity_track ID to create a local task for a future exact deadline.")
    return "\n".join(lines)


def track(state, ident, feedback_key):
    with state.s.db() as db:
        db.execute("BEGIN IMMEDIATE")
        if state.get(feedback_key, {}, db).get(ident) != "saved":
            raise ValueError("Save that card first with /opportunity_save ID.")
        tracked = state.get(TRACKED, {}, db)
        if ident in tracked:
            return (f"Already tracked as local task #{tracked[ident]}. "
                    "No duplicate created. Check /tasks for its current status.")
        row = state.get(SAVED, {}, db).get(ident)
        if not row:
            raise ValueError("No saved card details. Refresh /opportunities and save the card again.")
        now, due = state.s.clock(), row["deadline"]
        if not row["url"] or not 0 <= now - row["seen"] <= MAX_AGE:
            raise ValueError("No recent source snapshot. Check the original listing, then refresh /opportunities.")
        if type(due) not in {int, float} or not isfinite(due) or now >= due:
            raise ValueError("No future exact cutoff to track. Verify the listing and use /task if needed.")
        # Keep enough of the version ID to make the source obvious and avoid
        # merging similar titles from different listings into one local task.
        task = state.s.add_action("task", f'Check opportunity: {row["title"]} [{ident}]', due, db=db)
        tracked[ident] = task
        state.put(TRACKED, dict(list(tracked.items())[-MAX_TRACKED:]), db)
    return (f"Local task #{task} saved for {state.s.display(due)} (listed cutoff). "
            "Verify the source. No reminder, calendar entry or application was created.")
