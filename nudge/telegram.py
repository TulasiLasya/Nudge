"""Nudge's private single-owner Telegram runtime (long polling by default)."""
import argparse
import hashlib
import json
import logging
import os
import re
import secrets
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime

import fcntl

from .__main__ import boolean, config
from .agent import Agent
from .gemini import Gemini, ProviderError
from .store import Store
from .telegram_api import BotAPI, BotError
from .telegram_state import State

LOG = logging.getLogger("nudge.telegram")
UPDATES = ["message", "callback_query"]
MENU = {"inline_keyboard": [
    [{"text":"Tasks","callback_data":"tasks"}, {"text":"Reminders","callback_data":"reminders"}],
    [{"text":"Memories","callback_data":"memories"}, {"text":"Briefing","callback_data":"briefing"}]
]}
COMMANDS = [
    ("start","Open the private menu"), ("tasks","List tasks"), ("reminders","List reminders"),
    ("memories","View saved memories"), ("memory_status","See what is local or shared"),
    ("briefing","Show a local briefing"), ("help","Show commands"), ("status","Check delivery status"),
]
RECALL = re.compile(r"^(?:do you remember anything|what (?:do you remember|did i tell you)|"
                    r"what do you know about me)\b", re.I)

def positive_id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[1-9]\d{0,15}", value):
        raise ValueError("Set TELEGRAM_OWNER_ID to your numeric Telegram user ID.")
    return int(value)

def hhmm(value):
    if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", value):
        raise ValueError("Use HH:MM in your configured timezone.")
    hours, minute = map(int,value.split(":"))
    return hours * 60 + minute

def now_minute(store):
    dt = datetime.fromtimestamp(store.clock(), store.tz)
    return dt, dt.hour*60+dt.minute

def in_quiet(minute, window):
    if not window:
        return False
    a,b = window
    return a <= minute < b if a < b else minute >= a or minute < b

class Telegram:
    def __init__(self, store, agent, api, owner_id, namespace="telegram"):
        self.store, self.agent, self.api, self.owner_id = store,agent,api,owner_id
        self.state = State(store, f"{namespace}:{owner_id}")
        self.sleep = time.sleep

    def authorized(self, update):
        """Require the configured person in a private one-to-one chat, including callbacks."""
        callback = update.get("callback_query")
        if isinstance(callback, dict):
            msg, sender = callback.get("message"), callback.get("from")
        else:
            msg = update.get("message")
            sender = msg.get("from") if isinstance(msg,dict) else None
        if not isinstance(msg,dict) or not isinstance(sender,dict) or sender.get("is_bot") is not False:
            return None
        chat = msg.get("chat")
        if (not isinstance(chat,dict) or chat.get("type") != "private"
                or type(chat.get("id")) is not int or type(sender.get("id")) is not int
                or chat["id"] != self.owner_id or sender["id"] != self.owner_id):
            return None
        if isinstance(callback,dict):
            data, ident = callback.get("data"), callback.get("id")
            if data not in ("tasks","reminders","memories","briefing") or not isinstance(ident,str):
                return None
            return {"text":"/"+data,"callback":ident}
        body = {key:msg[key] for key in ("text","caption","voice","photo","document") if key in msg}
        return body or None

    def texts(self, message, menu=False):
        msg = message or "No response."
        return [("sendMessage", {"chat_id":self.owner_id,"text":msg[i:i+1800],
                 **({"reply_markup":MENU} if menu and i == 0 else {})}, None)
                for i in range(0,len(msg),1800)]

    def notifications(self):
        moment, minute = now_minute(self.store)
        return moment, minute, in_quiet(minute,self.state.get("quiet"))

    def briefing(self):
        dt,_,_ = self.notifications()
        tasks = [x for x in self.store.actions("task") if x["status"] == "open"][:6]
        goals = [x for x in self.store.actions("goal") if x["status"] == "open"][:3]
        rems = [x for x in self.store.reminders() if x["state"] == "active"][:5]
        lines = [dt.strftime("Briefing · %a %d %b")]
        lines += ["\nOpen tasks:"] + [f'#{x["id"]} {x["title"]}'
                 + (f' ({self.store.display(x["due"])})' if x["due"] else "") for x in tasks] if tasks else ["No open tasks."]
        if goals:
            lines += ["\nGoals:"] + [x["title"] for x in goals]
        if rems:
            lines += ["\nNext reminders:"] + [f'{self.store.display(x["next_due"])} · {x["title"]}' for x in rems]
        return "\n".join(lines)

    def message(self, body):
        value = body.get("text","")
        if not isinstance(value,str):
            return self.texts("Unsupported update.")
        value = value.strip()
        if not value:
            return self.texts("This version handles text. Use /help.")
        verb, _, arg = value.partition(" ")
        arg = arg.strip()
        if verb in {"/start","/menu"}:
            return self.texts("Nudge is connected to this private chat. Try /task Read DAA or /help.", True)
        if verb == "/help":
            return self.texts("Telegram: /briefing, /briefing_time HH:MM|off, /quiet HH:MM HH:MM|off,\n"
                              "/memory_status and /status. All local Nudge commands also work.\n\n"
                              + self.agent.command("/help"))
        if verb == "/memory_status" or RECALL.match(value):
            count = len(self.store.memories(limit=500))
            shared = "on" if self.agent.share_context else "off"
            return self.texts(f"Nudge has {count} saved memories (up to 500 shown). "
                              f"Sharing saved context with Gemini is {shared}. "
                              "Use /memories to see what is saved, /edit-memory to change it, "
                              "or /forget ID confirm to remove it.")
        if verb == "/briefing":
            return self.texts(self.briefing())
        if verb == "/briefing_time":
            if not arg:
                val = self.state.get("briefing")
                return self.texts("Daily briefing: " + (f"{val//60:02d}:{val%60:02d}" if val is not None else "off"))
            self.state.put("briefing",None if arg=="off" else hhmm(arg))
            return self.texts("Daily briefing off." if arg=="off" else "Briefing set to "+arg+".")
        if verb == "/quiet":
            if not arg:
                value = self.state.get("quiet")
                label = "off" if not value else " to ".join(f"{v//60:02d}:{v%60:02d}" for v in value)
                return self.texts("Quiet hours: "+label)
            vals = None if arg == "off" else [hhmm(v) for v in arg.split()]
            if vals is not None and (len(vals)!=2 or vals[0]==vals[1]):
                raise ValueError("Use /quiet HH:MM HH:MM, with distinct times, or /quiet off.")
            self.state.put("quiet",vals)
            return self.texts("Quiet hours off." if vals is None else "Quiet hours set. Proactive messages wait; direct replies still work.")
        if verb == "/status":
            issues = self.state.issues()
            return self.texts("Delivery queue: " + ", ".join(f"{k} {issues.get(k,0)}"
                              for k in ("queued","failed","uncertain","interrupted")) +
                              ". Uncertain sends aren't repeated automatically. If an earlier command was interrupted, check the saved task or reminder before retrying.")
        # Keep the Phase 1 logical owner and existing data, not a fresh Telegram-only identity.
        reply = self.agent.handle(self.store.owner,value).replace(
            "; terminal only)", "; Telegram while the bot is running)")
        return self.texts(reply)

    def process(self):
        done=0
        for _ in range(6):
            item = self.state.next_update()
            if item is None:
                break
            ident,body = item
            self.state.put("activated",True)
            try:
                replies=self.message(body)
            except (ValueError,ProviderError,BotError) as err:
                replies=self.texts(str(err))
            except (OSError,sqlite3.Error):
                LOG.warning("Local update processing failed")
                replies=self.texts("Could not process that update. Check saved records before retrying.")
            if "callback" in body:
                replies.insert(0,("answerCallbackQuery",{"callback_query_id":body["callback"]},None))
            self.state.finish_update(ident,replies)
            done+=1
        return done

    def schedule(self):
        if not self.state.get("activated",False):
            return
        moment,minute,quiet = self.notifications()
        def enqueue(db,row):
            key=f'reminder:{row["id"]}:{row["next_due"]:.6f}'
            text=f'Reminder #{row["id"]}: {row["title"]}\nDue {self.store.display(row["next_due"])}'
            self.state.enqueue(key,"sendMessage",{"chat_id":self.owner_id,"text":text},db)
        self.store.claim_due(enqueue)
        briefing = self.state.get("briefing")
        if not quiet and briefing is not None and minute >= briefing:
            # Only the current date is queued; no flood of old briefings on restart.
            key="briefing:"+moment.date().isoformat()
            self.state.enqueue(key,"sendMessage",{"chat_id":self.owner_id,"text":self.briefing()})

    def deliver(self):
        quiet=self.notifications()[2]
        for _ in range(12):
            row=self.state.next_delivery(quiet)
            if row is None:
                break
            try:
                self.api.request(row["method"],json.loads(row["payload"]),upload=row["blob"])
            except BotError as error:
                if error.status==429 and row["attempt"] < 6:
                    self.state.settle(row,"queued",retry_in=error.retry_after or 30)
                    return
                outcome="uncertain" if error.status==0 or error.status>=500 else "failed"
                self.state.settle(row,outcome)
                LOG.warning("%s Telegram delivery (status %s)",outcome,error.status)
                if error.status in (401,404):
                    raise
            else:
                self.state.settle(row,"sent")

    def cycle(self, polling=True):
        self.process()
        self.schedule()
        self.deliver()
        if polling:
            updates=self.api.request("getUpdates",{"offset":self.state.offset(),"timeout":8,
                                                    "limit":30,"allowed_updates":UPDATES},timeout=13)
            if isinstance(updates,list):
                self.state.receive(updates,self.authorized,polling=True)

    def run(self):
        self.state.recover()
        self.state.prune()
        self.api.request("setMyCommands",{"commands":[{"command":n,"description":d} for n,d in COMMANDS]})
        LOG.info("Telegram poller ready. Send /start from your authorized private chat.")
        backoff=1
        while True:
            try:
                self.cycle()
                backoff=1
            except BotError as err:
                if err.status in (401,403,404,409):
                    raise
                wait=err.retry_after if err.status==429 else backoff
                LOG.warning("Polling retry in %s seconds (status %s)",wait,err.status)
                self.sleep(wait)
                backoff=min(backoff*2,60)

@contextmanager
def single_worker(db_path):
    # One scheduler/Telegram worker per database. A legacy terminal scheduler does not honor this lock.
    path=str(db_path)+".telegram.lock"
    fd=os.open(path,os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
    try:
        try:
            fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("Another Telegram worker is using this database.") from None
        yield
    finally:
        os.close(fd)

def build(conf, db=None):
    owner=positive_id(conf["TELEGRAM_OWNER_ID"])
    token=conf["TELEGRAM_BOT_TOKEN"]
    api=BotAPI(token)
    store=Store(db or conf["NUDGE_DB"],timezone=conf["NUDGE_TIMEZONE"])
    mode=conf["NUDGE_MODE"]
    if mode not in {"gemini","offline"}:
        raise ValueError("NUDGE_MODE must be offline or gemini.")
    provider=Gemini(conf["GEMINI_API_KEY"],conf["GEMINI_MODEL"]) if mode=="gemini" else None
    agent=Agent(store,provider,auto_memory=boolean(conf,"NUDGE_AUTO_MEMORY"),
                share_context=boolean(conf,"NUDGE_SHARE_CONTEXT"))
    return Telegram(store,agent,api,owner,hashlib.sha256(token.encode()).hexdigest()[:20])

def identify(api):
    code="Nudge-"+secrets.token_hex(6)
    print(f"Stop other pollers. Send exactly {code} in a private chat with your bot.",flush=True)
    end=time.monotonic()+120
    offset=0
    while time.monotonic()<end:
        updates=api.request("getUpdates",{"offset":offset,"timeout":8,"allowed_updates":["message"]},timeout=13)
        for update in updates or ():
            msg=update.get("message",{})
            sender=msg.get("from",{})
            chat=msg.get("chat",{})
            if (msg.get("text")==code and chat.get("type")=="private" and sender.get("is_bot") is False
                    and type(sender.get("id")) is int and sender.get("id")==chat.get("id")):
                print(f'TELEGRAM_OWNER_ID={sender["id"]}')
                return
            offset=max(offset,update["update_id"]+1)
    raise ValueError("No matching message received. Run --identify again to retry.")

def main(argv=None):
    parser=argparse.ArgumentParser(description="Run the private Telegram interface")
    parser.add_argument("--db")
    parser.add_argument("--identify",action="store_true",help="find your ID using a one-time message to your own bot")
    args=parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO,format="%(levelname)s %(message)s")
    os.umask(0o077)
    try:
        conf=config()
        if args.identify:
            identify(BotAPI(conf["TELEGRAM_BOT_TOKEN"]))
            return 0
        bot=build(conf,args.db)
        with single_worker(bot.store.path):
            bot.run()
    except KeyboardInterrupt:
        return 0
    except BotError as exc:
        LOG.error("%s. %s", exc,
                  "Stop the other poller or remove the webhook before polling." if exc.status==409
                  else "Check the bot token and network; no credentials were printed.")
        return 1
    except ValueError as exc:
        LOG.error("%s",exc)
        return 1
    except (OSError,sqlite3.Error):
        LOG.error("Could not open the local database or establish the worker lock.")
        return 1

if __name__=="__main__":
    raise SystemExit(main())
