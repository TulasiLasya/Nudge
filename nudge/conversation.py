"""Small Telegram-only task/reminder proposals. No natural-language write tools."""
from math import ceil
import re
from secrets import token_hex

from .store import clean, is_sensitive

PENDING = "conversation-pending-v1"
LAST = "conversation-last-action-v1"
RESULTS = "conversation-result-v1"
TTL = 30*60
RECENT_TTL = 2*60*60
ID = r"[a-f0-9]{16}"
CALLBACK = re.compile(r"v1:c:([sdp]):("+ID+r")\Z")
TASK = re.compile(r"^(?:(?:i (?:have|need) to)|(?:add (?:a )?task to)|(?:create (?:a )?task(?: to| for)?))\s+(.+)$",re.I)
SPAN = r"([0-9]{1,4})\s*(minutes?|mins?|hours?|hrs?)"
LATER = re.compile(r"^(?:please )?remind me in "+SPAN+r"(?:\s+(?:(?:to|about)\s+)?(.*))?$",re.I)
AFTER = re.compile(r"^(?:please )?remind me (?:to|about) (.+?)\s+in "+SPAN+r"$",re.I)
CORRECT_COUNT = re.compile(r"^(?:actually[, ]+)?(?:make it|change it to|instead)\s+([0-9]{1,3})$",re.I)
CORRECT_TIME = re.compile(r"^(?:actually[, ]+)?(?:(?:make it|change it to) )?(?:in )?"+SPAN+r"$",re.I)
EDIT_TITLE = re.compile(r"^(?:actually[, ]+)?(?:change|update) the (?:(task|reminder) )?title to (.+)$",re.I)
EDIT_TIME = re.compile(r"^(?:actually[, ]+)?(?:change|update) the reminder time to (?:in )?"+SPAN+r"$",re.I)
SHOW_TASKS = re.compile(r"^(?:(?:please|can you) )?(?:show(?: me)?|list) (?:my |the )?(?:open |pending |remaining )?(?:tasks|to-?do list)$",re.I)
SHOW_REMINDERS = re.compile(r"^(?:(?:please|can you) )?(?:show(?: me)?|list) (?:my |the )?(?:active |upcoming )?reminders$",re.I)
ASK_TASKS = re.compile(r"^(?:what (?:do i still (?:have|need) to do|(?:open |pending )?tasks do i (?:still )?have)|what(?:'s| is) on my to-?do list|do i have any (?:open |pending )?tasks)$",re.I)
ASK_REMINDERS = re.compile(r"^(?:what (?:(?:active |upcoming )?reminders do i have|reminders are (?:active|coming up))|do i have any (?:active |upcoming )?reminders)$",re.I)
NEXT_REMINDER = re.compile(r"^(?:what(?:'s| is)|when(?:'s| is)) my next reminder$",re.I)
NEXT_TASK = re.compile(r"^what(?:'s| is) my next task$",re.I)
PRACTICE = re.compile(r"\b(?:practice|aptitude|questions|exercises|problems|revise|study)\b",re.I)
CANCEL = {"never mind","nevermind","cancel that","dismiss it","don't save it"}
APPROVE = {"yes","save it","set it","do that","confirm"}
PRONOUNS = {"that","it","this","same thing","the last task"}


def valid_callback(value):
    return isinstance(value,str) and CALLBACK.fullmatch(value) is not None


def _reply(bot,text,keyboard=None):
    data={"chat_id":bot.owner_id,"text":text}
    if keyboard:
        data["reply_markup"]={"inline_keyboard":keyboard}
    return [("sendMessage",data,None)]


def _short_title(raw):
    title=clean(raw.strip(" .!"),150)
    if len(title)<3 or is_sensitive(title) or title.startswith(("/",">")):
        raise ValueError("Please give this a short, non-sensitive title. Nothing was saved.")
    return title[0].upper()+title[1:]


def _pending(bot,db=None):
    item=bot.state.get(PENDING,None,db)
    return item if item and bot.store.clock()<item["expires"] else None


def _current_title(bot):
    pending=_pending(bot)
    if pending:
        return pending["title"]
    last=bot.state.get(LAST,None)
    if last and bot.store.clock()<last["expires"]:
        return last["title"]
    return None


def _duration(amount, unit):
    minutes=int(amount)*(60 if unit.casefold().startswith(("hour","hr")) else 1)
    if not 1<=minutes<=7*24*60:
        raise ValueError("Use a relative time between 1 minute and 7 days. Nothing was set.")
    return minutes


def _propose(bot,kind,title,minutes=None,*,due=None):
    now=bot.store.clock()
    if minutes is not None:
        due=60*ceil((now+minutes*60)/60)
    token=token_hex(8)
    can_practice=kind=="task" and bool(PRACTICE.search(title)) and bot.agent.provider is not None
    obj={"id":token,"kind":kind,"title":title,"due":due,"expires":now+TTL,
         "text_confirm":True,"practice":can_practice}
    bot.state.put(PENDING,obj)
    if kind=="task":
        heading=f"📝 Save this as a task?\n\n{title}"
        primary="Save task"
    else:
        heading=f"⏰ Set this reminder?\n\n{title}\nWhen: {bot.store.display(due)}"
        primary="Set reminder"
    controls=[{"text":primary,"callback_data":f"v1:c:s:{token}"}]
    if can_practice:
        controls.append({"text":"Help me practice","callback_data":f"v1:c:p:{token}"})
    controls.append({"text":"Dismiss","callback_data":f"v1:c:d:{token}"})
    return _reply(bot,heading+"\n\nNothing saved yet.",[controls])


def choose(bot,value):
    match=CALLBACK.fullmatch(value) if isinstance(value,str) else None
    if not match:
        return _reply(bot,"That action is unavailable.")
    action,token=match.groups()
    with bot.store.db() as db:
        db.execute("BEGIN IMMEDIATE")
        previous=bot.state.get(RESULTS,{},db)
        if token in previous:
            return _reply(bot,previous[token])
        item=_pending(bot,db)
        if item is None or item["id"]!=token:
            return _reply(bot,"That choice is no longer current. Tell me what you’d like to do.")
        if action=="p" and not item["practice"]:
            return _reply(bot,"There’s no practice option for this item.")
        if action=="d":
            repeat="Dismissed. Nothing was saved."
        elif action=="p":
            repeat="I already handled the practice choice. No task was saved."
        elif item["kind"]=="task":
            ident=bot.store.add_action("task",item["title"],db=db)
            saved=bot.store.task_snapshot(ident,db=db)
            if not saved or saved["status"]!="open" or saved["title"].casefold()!=item["title"].casefold() or saved["due"] is not None:
                raise ValueError("I couldn’t verify the saved task. Nothing was committed.")
            item={**item,"title":saved["title"]}
            repeat=f"Task #{ident} is already saved."
        elif item["due"]<=bot.store.clock():
            action="d"
            repeat="That time has passed. Tell me a new time; no reminder was set."
        else:
            ident=bot.store.add_reminder(item["title"],item["due"],db=db)
            saved=db.execute("SELECT title,next_due,state FROM reminders WHERE owner=? AND id=?",
                             (bot.store.owner,ident)).fetchone()
            if not saved or saved["state"]!="active" or saved["title"].casefold()!=item["title"].casefold() or saved["next_due"]!=item["due"]:
                raise ValueError("I couldn’t verify the saved reminder. Nothing was committed.")
            item={**item,"title":saved["title"]}
            repeat=f"Reminder #{ident} is already set."
        if action in {"s","p"}:
            bot.state.put(LAST,{"title":item["title"],"expires":bot.store.clock()+RECENT_TTL},db)
        previous[token]=repeat
        bot.state.put(RESULTS,dict(list(previous.items())[-20:]),db)
        bot.state.put(PENDING,None,db)
    if action=="s":
        from .telegram_cards import saved
        return saved(bot,item["kind"],ident,item["title"],item["due"])
    if action=="p":
        if bot.agent.provider is None:
            return _reply(bot,"Gemini is off, so I can’t generate new practice here. No task was saved.")
        text=bot.agent.handle(bot.store.owner,"Help me practice this topic. Keep the first reply short and interactive: "+item["title"])
        return _reply(bot,"No task was saved.\n\n"+text[:1600])
    return _reply(bot,repeat)


def _pause_text_confirmation(bot,pending):
    if pending and pending.get("text_confirm"):
        # A later unrelated turn does not mean yes to the preceding proposal.
        # Its original, labeled buttons remain valid until expiry or replacement.
        bot.state.put(PENDING,{**pending,"text_confirm":False})


def pause(bot):
    _pause_text_confirmation(bot,_pending(bot))


def _read_kind(text):
    query=text.rstrip("?").strip().replace("’","'")
    if SHOW_TASKS.fullmatch(query) or ASK_TASKS.fullmatch(query):
        return "task",False
    if SHOW_REMINDERS.fullmatch(query) or ASK_REMINDERS.fullmatch(query):
        return "reminder",False
    if NEXT_TASK.fullmatch(query):
        return "task",True
    if NEXT_REMINDER.fullmatch(query):
        return "reminder",True
    return None


def _read_cards(bot,kind,first):
    # Uses the existing cards and callback grammar. No app, model, or saved-record write.
    from .telegram_cards import _local_lines, button, reply
    limit=1 if first else 5
    if kind=="task":
        rows=[r for r in bot.store.actions("task",limit+1) if r["status"]=="open"]
        title="📋 Next open task" if first else "📋 Open tasks"
        empty="No open tasks."
    else:
        rows=[r for r in bot.store.reminders(limit+1) if r["state"]=="active"]
        title="🔔 Next active reminder" if first else "🔔 Active reminders"
        empty="No active reminders."
    if not rows:
        title=empty
    lines=[title]
    keys=[]
    for row in rows[:limit]:
        lines += [""]+_local_lines(bot.store,kind,row)
        ident=row["id"]
        keys.append([button(f"View #{ident}",f"v1:{kind[0]}:v:{ident}")])
    if not first and len(rows)>limit:
        lines += ["",f"Tap All {kind}s for more."]
    keys.append([button(f"All {kind}s",f"v1:p:{kind[0]}:1")])
    return reply(bot,"\n".join(lines),keys)


def handle(bot,value):
    """Return Telegram replies for a recognized local phrase, else None."""
    if not isinstance(value,str) or not value or value.startswith("/"):
        return None
    pending=_pending(bot)
    if len(value)>230 or "\n" in value or value.startswith((">",'"',"'")) or is_sensitive(value):
        _pause_text_confirmation(bot,pending)
        return None
    text=" ".join(value.strip().split()).rstrip(".!").strip()
    lower=text.casefold()
    if read:=_read_kind(text):
        _pause_text_confirmation(bot,pending)
        return _read_cards(bot,*read)
    if pending and lower in CANCEL:
        return choose(bot,"v1:c:d:"+pending["id"])
    if pending and lower in APPROVE and pending.get("text_confirm"):
        return choose(bot,"v1:c:s:"+pending["id"])
    if lower in APPROVE and pending:
        return _reply(bot,"Did you mean the earlier proposal? Use its labeled button to confirm it.")
    if "?" not in text and (m:=EDIT_TITLE.fullmatch(text)):
        _pause_text_confirmation(bot,pending)
        requested=m[1].casefold() if m[1] else None
        if (not pending or (requested and requested!=pending["kind"])
                or (requested is None and not pending.get("text_confirm"))):
            return _reply(bot,"I don't have a matching current proposal to rename. Nothing changed.")
        if pending["kind"]=="reminder" and pending["due"]<=bot.store.clock():
            return _reply(bot,"The proposed reminder time has passed. Tell me a new time first. Nothing was set.")
        return _propose(bot,pending["kind"],_short_title(m[2]),due=pending["due"])
    if "?" not in text and (m:=EDIT_TIME.fullmatch(text)):
        _pause_text_confirmation(bot,pending)
        if not pending or pending["kind"]!="reminder":
            return _reply(bot,"There isn't a pending reminder to change. Nothing was set.")
        return _propose(bot,"reminder",pending["title"],_duration(m[1],m[2]))
    if pending and pending["kind"]=="task" and (m:=CORRECT_COUNT.fullmatch(text)):
        _pause_text_confirmation(bot,pending)
        if not pending.get("text_confirm"):
            return _reply(bot,"Tell me the new task title with ‘change the task title to …’. Nothing was saved.")
        matches=list(re.finditer(r"\b[0-9]{1,3}\b",pending["title"]))
        if len(matches)==1 and int(m[1])>0:
            hit=matches[0]
            changed=pending["title"][:hit.start()]+str(int(m[1]))+pending["title"][hit.end():]
            return _propose(bot,"task",_short_title(changed))
        return _reply(bot,"Which number should I change? Send the updated task title. Nothing was saved.")
    if pending and pending["kind"]=="reminder" and (m:=CORRECT_TIME.fullmatch(text)):
        _pause_text_confirmation(bot,pending)
        if not pending.get("text_confirm"):
            return _reply(bot,"Use ‘change the reminder time to 20 minutes’ for the pending proposal. Nothing was set.")
        return _propose(bot,"reminder",pending["title"],_duration(m[1],m[2]))
    if "?" in text:
        _pause_text_confirmation(bot,pending)
        return None  # A question is not a mutation request.
    if m:=LATER.fullmatch(text):
        raw,minutes=m[3],_duration(m[1],m[2])
    elif m:=AFTER.fullmatch(text):
        raw,minutes=m[1],_duration(m[2],m[3])
    else:
        raw,minutes=None,None
    if minutes is not None:
        raw=(raw or "").strip()
        if not raw:
            _pause_text_confirmation(bot,pending)
            return _reply(bot,"What should I remind you about? Nothing was set.")
        if raw.casefold() in PRONOUNS:
            raw=_current_title(bot)
            if not raw:
                return _reply(bot,"What should I remind you about? I don’t have a recent item to link.")
        return _propose(bot,"reminder",_short_title(raw),minutes)
    if re.match(r"^(?:please )?remind me\b",text,re.I):
        _pause_text_confirmation(bot,pending)
        return _reply(bot,"When should I remind you? Try ‘remind me in 30 minutes to revise arrangements’. Nothing was set.")
    if m:=TASK.fullmatch(text):
        return _propose(bot,"task",_short_title(m[1]))
    _pause_text_confirmation(bot,pending)
    return None
