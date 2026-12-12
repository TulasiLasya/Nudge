"""Bounded local deadlines and an opt-in opportunity notification policy."""
from datetime import datetime

DAY = 86400
SEEN = "opportunity-digest-seen"
DRAFT = "opportunity-digest"
MODE = "opportunity-alert-mode"


def known_deadlines(store, *, horizon=2*DAY, limit=5):
    now=store.clock()
    due=[
        (r["due"], f'Task #{r["id"]}: {r["title"][:115]}')
        for r in store.actions("task",limit=100)
        if r["status"]=="open" and r["due"] is not None and now<=r["due"]<=now+horizon
    ] + [
        (r["next_due"], f'Reminder #{r["id"]}: {r["title"][:115]}')
        for r in store.reminders(limit=100)
        if r["state"]=="active" and now<=r["next_due"]<=now+horizon
    ]
    return [f"• {store.display(at)} · {text}" for at,text in sorted(due)[:limit]]


def timestamp(value):
    try:
        dt=datetime.fromisoformat(value)
        if dt.utcoffset() is not None:
            return dt.timestamp()
    except (TypeError, ValueError, OverflowError, OSError):
        pass
    return None


def scan_smart(bot, candidates):
    """Replace digest candidates; commit at most one new urgent alert a local day."""
    now=bot.store.clock()
    moment,_,quiet=bot.notifications()
    day=moment.date().isoformat()
    if quiet:
        return
    with bot.store.db() as db:
        db.execute("BEGIN IMMEDIATE")
        if bot.state.get(MODE,"classic",db)!="smart":
            return
        seen=bot.state.get(SEEN,{},db)
        already_urgent=bot.state.get("opportunity-urgent-day","",db)==day
        deadline_cards=[]
        for row,text in candidates:
            due=timestamp(row.get("deadline"))
            if due is not None and now<due:
                deadline_cards.append((row,text,due))
        # Preserve relevance order when selecting the digest. Urgency uses soonest first.
        if not already_urgent:
            for row,text,due in sorted(deadline_cards,key=lambda x:x[2]):
                ident=row["id"]
                if due>now+2*DAY:
                    break
                if ident in seen:
                    continue
                if bot.state.enqueue("opportunity:"+ident,"sendMessage",
                        {"chat_id":bot.owner_id,"text":"Deadline within 48 hours\n"+text[:1600],
                         "_nudge_expires_epoch":due},db):
                    bot.state.put("opportunity-urgent-day",day,db)
                    break
        digest=[]
        for row,_text,due in deadline_cards:
            if due<=now+2*DAY or row["id"] in seen:
                continue
            if db.execute("SELECT 1 FROM tg_outbox WHERE ns=? AND key=?",
                        (bot.state.ns,"opportunity:"+row["id"])).fetchone():
                continue
            digest.append({"id":row["id"],"title":row["title"][:140],"due":due,
                           "url":(row.get("evidence_url") or "")[:400]})
            if len(digest)>=8:
                break
        # Only this bounded, replaceable snapshot is retained, not fetched documents.
        bot.state.put(DRAFT,{"checked":now,"items":digest},db)


def digest_rows(bot):
    if not bot.watch_opportunities or bot.state.get(MODE,"classic")!="smart":
        return []
    # Import only when the opt-in mode is used.
    from .profile import Profile
    profile=Profile(bot.state)
    now=bot.store.clock()
    snap=bot.state.get(DRAFT,{})
    if not 0<=now-snap.get("checked",-10*DAY)<=2*DAY:
        return []
    seen=bot.state.get(SEEN,{})
    return [r for r in snap.get("items",()) if r["due"]>now and r["id"] not in seen
            and profile.feedback_status(r["id"])!="dismissed"][:2]


def note_digest(bot, rows, db):
    if rows:
        now=bot.store.clock()
        seen={ident:due for ident,due in bot.state.get(SEEN,{},db).items() if due>now}
        seen.update({row["id"]:row["due"] for row in rows})
        bot.state.put(SEEN,dict(sorted(seen.items(),key=lambda x:x[1])[-800:]),db)
