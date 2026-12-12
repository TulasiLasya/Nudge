"""Owner-bound local task editing. Neither Gemini nor a message can commit a draft."""
import re
from secrets import token_hex

from .conversation import PENDING as OTHER_PROPOSAL
from .store import as_id, clean, is_sensitive, when

DRAFT="task-edit-draft-v1"
REPLAY="task-edit-results-v1"
TTL=30*60
CALLBACK=re.compile(r"v1:e:([sc]):([a-f0-9]{16})\Z")
DECLINE={"cancel edit","never mind","nevermind","cancel that"}


def valid_callback(value):
    return isinstance(value,str) and CALLBACK.fullmatch(value) is not None


def _reply(bot,text,buttons=()):
    data={"chat_id":bot.owner_id,"text":text}
    if buttons:
        data["reply_markup"]={"inline_keyboard":[list(buttons)]}
    return [("sendMessage",data,None)]


def _button(label,choice,token):
    return {"text":label,"callback_data":f"v1:e:{choice}:{token}"}


def _draft(bot,db=None):
    value=bot.state.get(DRAFT,None,db)
    return value if value and bot.store.clock()<value["expires"] else None


def start(bot,ident,raw=""):
    ident=as_id(ident)
    with bot.store.db() as db:
        db.execute("BEGIN IMMEDIATE")
        original=bot.store.task_snapshot(ident,db=db)
        if original is None:
            return _reply(bot,f"Task #{ident} was not found. Nothing changed.")
        draft={"token":token_hex(8),"task":ident,"original":original,
               "changes":None,"expires":bot.store.clock()+TTL}
        bot.state.put(OTHER_PROPOSAL,None,db)
        bot.state.put(DRAFT,draft,db)
    if raw:
        return stage(bot,draft,raw)
    cap=_button("Cancel edit","c",draft["token"])
    return _reply(bot,f'✏️ Editing task #{ident}\n\nCurrent: {original["title"]}\n'
                       "Send the new title. Nothing has changed yet.",[cap])


def stage(bot,draft,value):
    text,sep,due=map(str.strip,value.partition("|"))
    old=draft["original"]
    if not text or len(text)>240 or is_sensitive(text) or re.fullmatch(r"[0-9 .-]+",text):
        return _reply(bot,f'What should the new title for task #{draft["task"]} be? '
                           "Send a short, non-sensitive title, not just a number. Nothing changed.",
                      [_button("Cancel edit","c",draft["token"])])
    if text.casefold() in {"yes","no","confirm","save it","set it","do that","update it","cancel"}:
        return _reply(bot,"Send the new task title, or tap Cancel edit. Nothing changed.",
                      [_button("Cancel edit","c",draft["token"])])
    target=old["due"]
    if sep:
        if not due:
            raise ValueError("Use a date and time after |, or | clear to remove the due date.")
        target=None if due.casefold()=="clear" else when(due,bot.store.tz)
    changes={"title":clean(text),"due":target}
    proposed={**draft,"token":token_hex(8),"changes":changes,"expires":bot.store.clock()+TTL}
    with bot.store.db() as db:
        db.execute("BEGIN IMMEDIATE")
        current=_draft(bot,db)
        if not current or current["token"]!=draft["token"]:
            return _reply(bot,"That task edit is no longer active. Start it again to make changes.")
        bot.state.put(DRAFT,proposed,db)
    due_line="No due date" if target is None else bot.store.display(target)
    return _reply(bot,f'✏️ Review edit to task #{draft["task"]}\n\n'
                      f'Was: {old["title"]}\nNew: {changes["title"]}\nDue: {due_line}\n\n'
                      "Nothing has changed yet.",
                  [_button("Confirm update","s",proposed["token"]),_button("Cancel edit","c",proposed["token"])])


def text_reply(bot,value):
    if not value or value.startswith("/"):
        return None
    draft=_draft(bot)
    if draft is None:
        return None
    lowered=value.casefold().strip(" .!")
    if lowered in DECLINE:
        return choose(bot,"v1:e:c:"+draft["token"])
    if draft["changes"] and lowered in {"yes","no","confirm","save it","update it","do that","cancel"}:
        return _reply(bot,"Tap Confirm update to change that task, or Cancel edit to keep it unchanged.",
                      [_button("Confirm update","s",draft["token"]),_button("Cancel edit","c",draft["token"])])
    return stage(bot,draft,value)


def choose(bot,action):
    hit=CALLBACK.fullmatch(action) if isinstance(action,str) else None
    if not hit:
        return _reply(bot,"That task edit button is unavailable.")
    choice,token=hit.groups()
    saved=None
    with bot.store.db() as db:
        db.execute("BEGIN IMMEDIATE")
        history=bot.state.get(REPLAY,{},db)
        if token in history:
            return _reply(bot,history[token])
        draft=_draft(bot,db)
        if draft is None or draft["token"]!=token:
            return _reply(bot,"That edit is no longer current. Nothing changed.")
        if choice=="c":
            status=f'Cancelled edit for task #{draft["task"]}. Nothing changed.'
        else:
            if not draft["changes"]:
                return _reply(bot,"Send the new title first. Nothing changed.")
            saved=bot.store.update_task_verified(draft["task"],draft["original"],draft["changes"],db=db)
            status=(f'Task #{draft["task"]} changed since this edit began or was removed. '
                    "I didn’t save this edit. Open the task list and try again." if saved is None else
                    f'That edit to task #{draft["task"]} was already confirmed. No duplicate change.')
        bot.state.put(DRAFT,None,db)
        history[token]=status
        bot.state.put(REPLAY,dict(list(history.items())[-20:]),db)
    if saved is None:
        return _reply(bot,status)
    due="No due date" if saved["due"] is None else bot.store.display(saved["due"])
    ident=draft["task"]
    data={"chat_id":bot.owner_id,
          "text":f'✅ Task #{ident} updated\n\n{saved["title"]}\nDue: {due}',
          "reply_markup":{"inline_keyboard":[[{"text":"View task","callback_data":f"v1:t:v:{ident}"},
                                               {"text":"Tasks","callback_data":"v1:p:t:1"}]]}}
    return [("sendMessage",data,None)]
