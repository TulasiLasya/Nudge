"""Read-only deterministic matching for local deadlines and Calendar busy times."""
from datetime import datetime

def _instant(value):
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value)
        return moment.timestamp() if moment.utcoffset() is not None else None
    except (ValueError, OverflowError, OSError):
        return None

def conflicts(store, calendar, *, limit=5):
    """Highlight overlap only, not inferred urgency or a scheduling instruction."""
    spans = []
    for row in calendar:
        start, end = _instant(row.get("busy_start")), _instant(row.get("busy_end"))
        if start is not None and end is not None and start < end:
            spans.append((start, end, str(row.get("title") or "(untitled)")[:110]))
    if not spans:
        return []
    local = [
        (row["due"], f'Task #{row["id"]}: {row["title"][:120]}')
        for row in store.actions("task") if row["status"] == "open" and row["due"] is not None
    ] + [
        (row["next_due"], f'Reminder #{row["id"]}: {row["title"][:120]}')
        for row in store.reminders() if row["state"] == "active"
    ]
    now = store.clock()
    result = []
    for due, label in sorted(local):
        if due < now:
            continue
        events = list(dict.fromkeys(title for start, end, title in spans if start <= due < end))
        if events:
            more = f" (+{len(events)-2} more)" if len(events) > 2 else ""
            result.append(f'• {label} ({store.display(due)}) overlaps {", ".join(events[:2])}{more}.')
            if len(result) == limit:
                break
    return result
