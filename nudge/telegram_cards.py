"""Bounded plain-text cards and strict, local-only Telegram button actions."""
import re
from datetime import datetime

from . import shortlist
from .profile import IDENT, Profile

RECORD_ID = r"[1-9][0-9]{0,14}"
CALLBACK = re.compile(r"v1:(?:p:[tr]:[1-5]|[tr]:[ve]:" + RECORD_ID +
                      r"|o:[vsd]:[0-9a-f]{24}|m:r:[0-9a-f]{16}|m:v:[1-5])\Z")
PAGE_SIZE = 5
MAX_ROWS = 25
MESSAGE_LIMIT = 1800
ACTIONS = {"t":"task","r":"reminder"}


def valid_callback(value):
    # This version uses at most 31 ASCII bytes (Telegram allows 1–64).
    return isinstance(value, str) and len(value) <= 64 and CALLBACK.fullmatch(value) is not None


def button(text, data):
    return {"text": text, "callback_data": data}


def payload(bot, text, keyboard=()):
    return {"chat_id":bot.owner_id, "text":text,
            **({"reply_markup":{"inline_keyboard":list(keyboard)}} if keyboard else {})}


def reply(bot, text, keyboard=()):
    return [("sendMessage", payload(bot,text,keyboard), None)]


def _time(store, epoch):
    return datetime.fromtimestamp(epoch,store.tz).strftime("%a, %d %b %Y at %H:%M %Z")


def _local_lines(store, kind, row):
    title = f'• {row["title"]}'
    if kind=="task":
        status = {"open":"Open","done":"Done","archived":"Archived"}.get(row["status"],"Unknown")
        due = row["due"]
        due_label = "Due: "+_time(store,due) if due is not None else "No due date"
        if due is not None and due < store.clock() and row["status"]=="open":
            due_label += " (overdue)"
        return [title,f'#{row["id"]} · {status}',due_label]
    status = {"active":"Active","fired":"Triggered","cancelled":"Cancelled"}.get(row["state"],"Unknown")
    when = "Next due: " if row["state"]=="active" else "Last scheduled: "
    return [title,f'#{row["id"]} · {status} · {row["repeat"]}',when+_time(store,row["next_due"])]


def _reminder_rows(store):
    # Keep live reminders ahead of history even if a terminal row’s original
    # due time sorts earlier. Within history, surface later scheduled times.
    with store.db() as db:
        return db.execute("""SELECT id,title,next_due,repeat,state FROM reminders WHERE owner=?
                          ORDER BY state='active' DESC,
                          CASE WHEN state='active' THEN next_due END,
                          CASE WHEN state<>'active' THEN next_due END DESC,
                          id LIMIT ?""",(store.owner,MAX_ROWS)).fetchall()


def _group(kind,row):
    if kind=="task":
        return "To do" if row["status"]=="open" else "Done or archived"
    return "Active reminders" if row["state"]=="active" else "Past or cancelled"


def local_list(bot, kind, raw_page=""):
    cmd = f"/{kind}s"
    if raw_page and not re.fullmatch(r"[1-5]",raw_page):
        return reply(bot,f"Use {cmd} or {cmd} PAGE (1 to 5).")
    page = int(raw_page or "1")
    store = bot.store
    rows = store.actions("task",limit=MAX_ROWS) if kind=="task" else _reminder_rows(store)
    icon = "📋" if kind=="task" else "🔔"
    if not rows:
        help_text = "/task TITLE" if kind=="task" else "/in MINUTES TITLE"
        return reply(bot,f"{icon} No {kind}s saved yet.\nAdd one with {help_text}.")
    pages = (len(rows)+PAGE_SIZE-1)//PAGE_SIZE
    if page > pages:
        return reply(bot,f"That page is no longer available. Use {cmd} to open the current list.")
    tag = kind[0]
    records = rows[(page-1)*PAGE_SIZE:page*PAGE_SIZE]
    lines = [f"{icon} {kind.title()}s · page {page}/{pages}"]
    if kind=="reminder" and all(r["state"]!="active" for r in rows):
        lines += ["","No active reminders."]
    if kind=="task" and all(r["status"]!="open" for r in rows):
        lines += ["","No open tasks."]
    buttons = []
    previous = None
    for row in records:
        section = _group(kind,row)
        if previous != section:
            lines += ["",section]
            previous = section
        lines += [""]+_local_lines(store,kind,row)
        buttons.append([button(f'View #{row["id"]}',f'v1:{tag}:v:{row["id"]}')])
    nav = []
    if page > 1:
        nav.append(button("Previous",f"v1:p:{tag}:{page-1}"))
    if page < pages:
        nav.append(button("Next",f"v1:p:{tag}:{page+1}"))
    if nav:
        buttons.append(nav)
    return reply(bot,"\n".join(lines),buttons)


def _get_local(store, kind, ident):
    # Details remain reachable even after a list page reorders.
    with store.db() as db:
        if kind=="task":
            return db.execute("SELECT id,title,due,status FROM actions "
                              "WHERE owner=? AND kind='task' AND id=?", (store.owner,ident)).fetchone()
        return db.execute("SELECT id,title,next_due,repeat,state,last_notified FROM reminders "
                          "WHERE owner=? AND id=?", (store.owner,ident)).fetchone()


def local_detail(bot, kind, action, ident):
    row = _get_local(bot.store,kind,ident)
    back = [button(f"View {kind}s",f"v1:p:{kind[0]}:1")]
    if not row:
        return reply(bot,f"{kind.title()} #{ident} is no longer available.",[back])
    if action=="e":
        if kind=="task":
            text=(f"Edit task #{ident}\nSend /edit task {ident} NEW TITLE\n"
                  f"To set a due date: /edit task {ident} NEW TITLE | YYYY-MM-DDTHH:MM\n"
                  "Use your configured timezone, or add an offset. Use | clear to remove the date. "
                  "Nothing has changed yet.")
        else:
            cancellation = (f"To replace the existing reminder, send /cancel {ident} confirm first.\n"
                            if row["state"]=="active" else "")
            text=(f"Change reminder #{ident}\n"+cancellation+
                  "Create the replacement with /in MINUTES TITLE, or "
                  "/remind YYYY-MM-DDTHH:MM once|daily|weekly TITLE. Nothing has changed yet.")
        return reply(bot,text,[back])
    icon = "📋" if kind=="task" else "🔔"
    lines = [f"{icon} {kind.title()} details",""]+_local_lines(bot.store,kind,row)
    if kind=="reminder" and row["last_notified"] is not None:
        lines.append("Last triggered: "+_time(bot.store,row["last_notified"]))
    edit = button("Edit help",f"v1:{kind[0]}:e:{ident}")
    return reply(bot,"\n".join(lines),[[edit,*back]])


def saved(bot, kind, ident, title, due=None, *, repeat="once"):
    """Confirm an already-persisted record; this function performs no write."""
    if kind not in {"task","reminder"} or not re.fullmatch(RECORD_ID,str(ident)):
        raise ValueError("Cannot show a confirmation without a valid saved record.")
    lines = [f"✅ {kind.title()} #{ident} saved","",title]
    if kind=="reminder":
        if due is not None:
            lines.append("Scheduled: "+_time(bot.store,due))
        else:
            lines.append("Open the reminder for its scheduled time.")
        lines.append(f"Repeat: {repeat}")
    elif due is not None:
        lines.append("Due: "+_time(bot.store,due))
    else:
        lines.append("No due date set.")
    return reply(bot,"\n".join(lines),[[button(f"View {kind}",f"v1:{kind[0]}:v:{ident}"),
                                       button(f"{kind.title()}s",f"v1:p:{kind[0]}:1")]])


def reminder_notice(bot, row):
    text=(f'🔔 Reminder #{row["id"]}: {row["title"]}\n\n'
          f'Scheduled: {_time(bot.store,row["next_due"])}\nRepeat: {row["repeat"]}')
    return payload(bot,text,[[button("View reminder",f'v1:r:v:{row["id"]}')]])


def _opp_buttons(ident, suffix=""):
    if not IDENT.fullmatch(ident):
        return []
    return [button("View"+suffix,f"v1:o:v:{ident}"),button("Save"+suffix,f"v1:o:s:{ident}"),
            button("Dismiss"+suffix,f"v1:o:d:{ident}")]


def opportunities(bot, cards, errors):
    if not cards:
        message=("One or more configured sources could not be checked. Upcoming opportunities could not be verified."
                 if errors else "No matching upcoming opportunities.")
        return reply(bot,message)
    heading = "Opportunities · verify details with the organizer"
    if errors:
        heading += "\nOne or more configured sources could not be checked."
    limit = MESSAGE_LIMIT-len(heading)-2
    batch, keys, output = "", [], []
    for i, (ident,text) in enumerate(cards,1):
        entry = f"{i}. {text}"
        if len(entry) > limit:
            tail = f"\nDetails shortened. ID: {ident}"
            entry = entry[:limit-len(tail)]+tail
        if batch and len(batch)+len(entry)+2 > limit:
            output += reply(bot,heading+"\n\n"+batch,keys)
            batch, keys = "", []
        batch = batch+"\n\n"+entry if batch else entry
        if buttons := _opp_buttons(ident,f" {i}"):
            keys.append(buttons)
    output += reply(bot,heading+"\n\n"+batch,keys)
    return output


def opportunity_action(bot, action, ident):
    profile = Profile(bot.state)
    if action in {"s","d"}:
        status = "saved" if action=="s" else "dismissed"
        profile.set_feedback(ident,status,require_recent=True)
        text = ("Opportunity saved locally. Use /opportunity_shortlist to review it."
                if status=="saved" else
                "Opportunity dismissed locally. Undo with /opportunity_feedback clear "+ident+".")
        return reply(bot,text)
    row = shortlist.recent_card(bot.state,ident)
    if row is None:
        return reply(bot,"This card is no longer available. Refresh /opportunities.")
    lines = ["Opportunity · cached preview",row["title"]]
    if row["deadline"] is not None:
        label = "Listed deadline: "+bot.store.display(row["deadline"])
        if row["deadline"] <= bot.store.clock():
            label += " (passed)"
        lines.append(label)
    elif row["day"]:
        lines.append(f'Listed date: {row["day"]} (no cutoff time published)')
    else:
        lines.append("No exact deadline recorded.")
    if row["url"]:
        lines.append("Source: "+row["url"])
    lines += [f"ID: {ident}","Verify the original listing. Nothing was opened or submitted."]
    return reply(bot,"\n".join(lines),[_opp_buttons(ident)[1:]])


def dispatch(bot, value):
    if not valid_callback(value):
        return reply(bot,"This button is not supported. Use /help.")
    _,kind,action,ident = value.split(":")
    if kind=="p":
        return local_list(bot,ACTIONS[action],ident)
    if kind=="o":
        return opportunity_action(bot,action,ident)
    if kind=="m":
        if bot.mail is None:
            return reply(bot,"Email monitoring is off.")
        if action=="r":
            return reply(bot,bot.mail.remind(ident))
        data=bot.mail.view(ident)
        return [("sendMessage",data,None)] if data else reply(bot,"No cached email summaries on this page.")
    return local_detail(bot,ACTIONS[kind],action,ident)


def briefing_keyboard(bot):
    row=[button("Tasks","v1:p:t:1"),button("Reminders","v1:p:r:1")]
    if bot.mail is not None:
        row.append(button("Email","v1:m:v:1"))
    return {"inline_keyboard":[row]}


def conversational(text):
    """Remove obvious model styling from prose, leaving literal code untouched."""
    lines=[]
    fence=None
    for line in text.split("\n"):
        marker=re.match(r"^ {0,3}(`{3,}|~{3,})",line)
        if marker:
            token=marker[1]
            if fence is None:
                fence=token
            elif token.startswith(fence) and not line[marker.end():].strip():
                fence=None
        elif fence is None and not line.startswith(("    ","\t")):
            line=re.sub(r"^ {0,3}#{1,6}\s+(?=\S)","",line)
            line=re.sub(r"^ {0,3}[-*]\s+(?=\S)","• ",line)
            segments=re.split(r"(`+[^`]*`+)",line)
            for i in range(0,len(segments),2):
                if "`" not in segments[i]:
                    plain=re.sub(r"(?<![\w*])\*\*(?=\S)([^*]+?)(?<=\S)\*\*(?![\w*])",r"\1",segments[i])
                    segments[i]=re.sub(r"(?<![\w_])__(?=\S)([^_]+?)(?<=\S)__(?![\w_])",r"\1",plain)
            line="".join(segments)
        lines.append(line)
    return "\n".join(lines)
