"""Nudge's private single-owner Telegram runtime (long polling by default)."""
import argparse
from contextlib import nullcontext
import hashlib
import json
import logging
import os
import re
import secrets
import signal
import sqlite3
import time
from datetime import datetime
from threading import Event, Thread
from urllib.parse import urlsplit
from zoneinfo import ZoneInfoNotFoundError


from .__main__ import boolean, config
from .briefing import MODE, digest_rows, known_deadlines, note_digest
from .agent import Agent, ChatLimits
from .gemini import Gemini, ProviderError
from .health import Heartbeat
from .locking import DuplicateWorker, single_bot, single_worker
from .usage import Usage
from .store import Store
from .task_edit import valid_callback as valid_task_edit_callback, start as start_task_edit, choose as choose_task_edit, text_reply as task_edit_reply
from .telegram_api import BotAPI, BotError
from . import conversation, mail_history, telegram_cards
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
    ("briefing","Show a local briefing"), ("agenda","Show tasks and upcoming calendar items"),
    ("mailsearch","Search historical Gmail messages"), ("gmail_status","Verify read-only Gmail access"),
    ("email","Summarize recently monitored email"), ("email_settings","Adjust local email notifications"),
    ("email_status","Check monitored inboxes"),
    ("source","Preview a connected application"), ("review","Review open deadlines and selected apps"),
    ("opportunities","List upcoming dates from trusted feeds"),
    ("opportunity_topics","View or set topics for discovery"), ("help","Show commands"),
    ("status","Check delivery status"), ("usage","Check Gemini budget"),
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
        self.agent.allow_model_mutations=False
        self.state = State(store, f"{namespace}:{owner_id}")
        self.stop = Event()
        self.health = Heartbeat(None, store.clock)
        self.usage = None
        self.media = self.connectors = self.alerts = None
        self.watch_opportunities = False
        self.mail = None
        self.mail_history = mail_history.History(self)
        self.agent.service_context=lambda: (
            "The app's Gmail read-only connector recently responded successfully."
            if self.mail_history.has_verified_access() else
            "The app supports read-only Gmail, but current authorization has not been verified.")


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
            if not isinstance(ident,str) or not 1 <= len(ident) <= 128:
                return None
            if data in ("tasks","reminders","memories","briefing"):
                return {"text":"/"+data,"callback":ident}
            if mail_history.valid_callback(data):
                return {"mail_history_page":data,"callback":ident}
            if conversation.valid_callback(data):
                return {"conversation_choice":data,"callback":ident}
            if valid_task_edit_callback(data):
                return {"task_edit_choice":data,"callback":ident}
            if telegram_cards.valid_callback(data):
                return {"card_action":data,"callback":ident}
            return None
        body = {key:msg[key] for key in ("text","caption","voice","photo","document") if key in msg}
        if body and any(k in msg for k in ("forward_origin","forward_date","is_automatic_forward")):
            body["forwarded"]=True
        return body or None

    def texts(self, message, menu=False):
        msg = message or "No response."
        return [("sendMessage", {"chat_id":self.owner_id,"text":msg[i:i+1800],
                 **({"reply_markup":MENU} if menu and i == 0 else {})}, None)
                for i in range(0,len(msg),1800)]

    def notifications(self):
        moment, minute = now_minute(self.store)
        return moment, minute, in_quiet(minute,self.state.get("quiet"))

    def briefing(self, digest=None):
        dt,_,_ = self.notifications()
        tasks = [x for x in self.store.actions("task") if x["status"] == "open"][:6]
        goals = [x for x in self.store.actions("goal") if x["status"] == "open"][:3]
        rems = [x for x in self.store.reminders() if x["state"] == "active"][:5]
        lines = [dt.strftime("Briefing · %a %d %b")]
        def task_line(row):
            due=row["due"]
            label=""
            if due is not None:
                local=datetime.fromtimestamp(due,self.store.tz)
                label="OVERDUE · " if due<self.store.clock() else ("TODAY · " if local.date()==dt.date() else "")
            return f'{label}#{row["id"]} {row["title"]}' + (f' ({self.store.display(due)})' if due else "")
        lines += ["\nOpen tasks:"] + [task_line(x) for x in tasks] if tasks else ["No open tasks."]
        if goals:
            lines += ["\nGoals:"] + [x["title"] for x in goals]
        if rems:
            lines += ["\nNext reminders:"] + [f'{self.store.display(x["next_due"])} · {x["title"]}' for x in rems]
        deadlines=known_deadlines(self.store)
        if deadlines:
            lines += ["\nDue in the next 48 hours:"]+deadlines
        if digest is None:
            digest=digest_rows(self)
        if digest:
            lines += ["\nOpportunity recommendations (confirm with organizer):"]
            for row in digest:
                lines.append(f'• {row["title"]} · {self.store.display(row["due"])} [ID {row["id"]}]')
                if row["url"]:
                    lines.append(row["url"])
        return "\n".join(lines)

    def briefing_replies(self, digest=None):
        replies=self.texts(self.briefing(digest))
        replies[0][1]["reply_markup"]=telegram_cards.briefing_keyboard(self)
        return replies

    def message(self, body):
        if "mail_history_page" in body:
            conversation.pause(self)
            return self.mail_history.page(body["mail_history_page"])
        if "conversation_choice" in body:
            self.mail_history.pause()
            return conversation.choose(self,body["conversation_choice"])
        if "task_edit_choice" in body:
            return choose_task_edit(self,body["task_edit_choice"])
        if body.get("forwarded"):
            self.mail_history.pause()
            conversation.pause(self)
            return self.texts("I won’t act on forwarded text. Tell me what you want to do with it.")
        if "card_action" in body:
            self.mail_history.pause()
            conversation.pause(self)
            return telegram_cards.dispatch(self,body["card_action"])
        if any(k in body for k in ("voice","photo","document")):
            self.mail_history.pause()
            conversation.pause(self)
            if self.media is None:
                return self.texts("Attachment analysis is off. Send text or enable NUDGE_TELEGRAM_MEDIA.")
            return self.texts(self.media.interpret(body))
        value = body.get("text","")
        if not isinstance(value,str):
            return self.texts("Unsupported update.")
        value = value.strip()
        if not value:
            return self.texts("This version handles text. Use /help.")
        verb, _, arg = value.partition(" ")
        arg = arg.strip()
        if verb=="/gmail_status" or mail_history.asks_connection(value):
            conversation.pause(self)
            return self.mail_history.connection()
        if verb!="/mailsearch" and mail_history.requested(value) and re.search(r"\boutlook\b",value,re.I) \
                and not re.search(r"\bgmail\b",value,re.I):
            self.mail_history.pause()
            conversation.pause(self)
            return self.texts("Historical search currently covers Gmail. Use /source outlook for a current Outlook preview.")
        if verb=="/mailsearch" or mail_history.requested(value):
            conversation.pause(self)
            return self.mail_history.search(arg if verb=="/mailsearch" else value)
        if historical:=self.mail_history.followup(value):
            conversation.pause(self)
            return historical
        self.mail_history.pause()
        if verb.startswith("/"):
            conversation.pause(self)
        if verb in {"/start","/menu"}:
            return self.texts("Nudge is connected to this private chat. Try “I need to revise arrangements” or use /help.", True)
        if verb == "/help":
            return self.texts("Telegram: /briefing, /agenda, /briefing_time HH:MM|off, /quiet HH:MM HH:MM|off,\n"
                              "/memory_status, /source NAME, /review [APPS], /opportunities, /opportunity_topics, /opportunity_alerts, "
                              "/profile, /opportunity_save ID, /opportunity_dismiss ID, /opportunity_feedback, "
                              "/opportunity_shortlist, /opportunity_track ID, /draft SUBJECT | POINTS, "
                              "/say TEXT and /status. Local Nudge commands also work.\n\n"
                              + self.agent.command("/help"))
        if verb in {"/tasks","/reminders"}:
            return telegram_cards.local_list(self,verb[1:-1],arg)
        if verb == "/memory_status" or RECALL.match(value):
            count = len(self.store.memories(limit=500))
            shared = "on" if self.agent.share_context else "off"
            return self.texts(f"Nudge has {count} saved memories (up to 500 shown). "
                              f"Sharing saved context with Gemini is {shared}. "
                              "Use /memories to see what is saved, /edit-memory to change it, "
                              "or /forget ID confirm to remove it.")
        if verb == "/briefing":
            return self.briefing_replies()
        if verb == "/agenda":
            from .connectors import ConnectorError, render
            agenda=self.briefing()
            if self.connectors is not None:
                try:
                    rows=self.connectors.fetch("calendar")
                    if rows:
                        agenda+="\n\nPrimary calendar (next 48h):\n"+render(rows[:6],max_chars=1500)
                        from .agenda import conflicts
                        collisions=conflicts(self.store, rows)
                        if collisions:
                            agenda+="\n\nLocal deadlines or reminders during busy calendar events:\n"+"\n".join(collisions)
                    else:
                        agenda+="\n\nNo matching events on the primary calendar."
                except ConnectorError:
                    agenda+="\n\nCalendar not available. See /source calendar for setup."
            return self.texts(agenda)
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
        if verb == "/usage":
            return self.texts(self.usage.summary() if self.usage else "Gemini is off.")
        if verb == "/status":
            issues = self.state.issues()
            return self.texts("Delivery queue: " + ", ".join(f"{k} {issues.get(k,0)}"
                              for k in ("queued","failed","uncertain","interrupted")) +
                              ". Uncertain sends aren't repeated automatically. If an earlier command was interrupted, check the saved task or reminder before retrying.")
        if verb=="/say":
            if self.media is None:
                return self.texts("Voice is off. See the media setup guide.")
            return [("sendVoice",{"chat_id":self.owner_id},self.media.speak(arg))]
        if verb in {"/email","/email_priority","/email_settings","/email_status"}:
            if self.mail is None:
                return self.texts("Email monitoring is off. See docs/EMAIL-WATCH.md to configure Gmail or Outlook.")
            if verb=="/email_settings":
                return self.texts(self.mail.settings(arg))
            if verb=="/email_status":
                return self.texts(self.mail.status())
            if verb=="/email_priority":
                return self.texts(self.mail.priority(arg))
            payload=self.mail.view(arg)
            return [("sendMessage",payload,None)] if payload else self.texts("No cached email summaries on this page.")
        if verb in {"/review", "/deadlines"}:
            from .review import report, source_args
            try:
                args=arg.split()
                memory="--memory" in args
                if memory:
                    args.remove("--memory")
                sources=source_args(" ".join(args))
            except ValueError as error:
                return self.texts(str(error))
            return self.texts(report(self.store, self.connectors, sources, memory=memory))
        if verb=="/source":
            from .connectors import ConnectorError, render
            if not self.connectors or arg not in {"gmail","outlook","github","calendar","drive"}:
                return self.texts("Use /source gmail|outlook|github|calendar|drive. See CONNECTORS.md to opt in.")
            try:
                rows=self.connectors.fetch(arg)
                if arg in {"gmail","outlook"}:
                    from .mail_triage import sensitive
                    rows=[{**r,"detail":""} for r in rows if not sensitive(r)]
                return self.texts(render(rows))
            except ConnectorError as error:
                return self.texts(str(error))
        if verb=="/draft":
            from .connectors import ConnectorError, draft_reply
            subj, sep, points = arg.partition("|")
            if not sep:
                return self.texts("Use /draft SUBJECT | POINTS. Nothing is sent or stored in Gmail.")
            try:
                return self.texts(draft_reply(subj.strip(),points.strip()))
            except ConnectorError as error:
                return self.texts(str(error))
        if verb=="/opportunity_alerts":
            if arg:
                mode=arg.casefold()
                if mode not in {"off","classic","smart"}:
                    raise ValueError("Use /opportunity_alerts smart|classic|off.")
                self.state.put(MODE, mode)
            mode=self.state.get(MODE,"classic")
            extra="" if self.watch_opportunities else " The background opportunity watcher is disabled in configuration."
            return self.texts(f"Opportunity alerts: {mode}."+extra)
        if verb.startswith("/opportunity_") or verb == "/profile":
            from .profile import dispatch
            result = dispatch(self.state, verb, arg)
            if result is not None:
                return self.texts(result)
        if verb=="/opportunity_topics":
            from .discovery import phrases
            if len(arg)>900:
                raise ValueError("Use up to 12 short comma-separated topics.")
            default="Using the topics from your configuration. Use /opportunity_topics all to show every topic."
            if arg.casefold()=="reset":
                self.state.put("opportunity-topics",None)
                return self.texts(default)
            topics=self.state.get("opportunity-topics")
            if arg:
                topics=[] if arg.casefold()=="all" else [" ".join(p) for p in phrases(arg.split(","))]
                self.state.put("opportunity-topics",topics)
            if topics is None:
                return self.texts(default)
            return self.texts("Opportunity topics: "+(", ".join(topics) if topics else "all")
                              +". Use /opportunity_topics reset to restore configuration defaults.")
        if verb=="/opportunities":
            if not self.alerts or not self.alerts.feed.feeds:
                return self.texts("No trusted feeds configured. See docs/PROACTIVE-DISCOVERY.md.")
            cards=self.alerts.opportunity_cards()[:5]
            return telegram_cards.opportunities(self,cards,self.alerts.feed.errors)
        if verb=="/edit" and (match:=re.fullmatch(r"task(?:\s+([0-9]+))?(?:\s+(.*))?",arg)):
            if not match[1]:
                return self.texts("Which task? Use /edit task ID or tap Edit task in your list.")
            return start_task_edit(self,match[1],match[2] or "")
        if edit:=task_edit_reply(self,value):
            return edit
        if verb in {"/edit_memory","/clear_history"}:
            value=verb.replace("_","-")+(" "+arg if arg else "")
        if proposal:=conversation.handle(self,value):
            return proposal
        # Keep the Phase 1 logical owner and existing data, not a fresh Telegram-only identity.
        reply = self.agent.handle(self.store.owner,value).replace(
            "; terminal only)", "; Telegram while the bot is running)")
        kind="task" if verb=="/task" else "reminder" if verb in {"/in","/remind"} else None
        if kind and (match:=re.match(rf"{kind.title()} #([1-9][0-9]{{0,14}}) saved(?:[. ]|$)",reply)):
            ident=int(match[1])
            row=telegram_cards._get_local(self.store,kind,ident)
            if row:
                due=row["due"] if kind=="task" else row["next_due"]
                recurrence=row["repeat"] if kind=="reminder" else "once"
                return telegram_cards.saved(self,kind,ident,row["title"],due,repeat=recurrence)
        return self.texts(reply)

    def process(self):
        done=0
        for _ in range(6):
            if self.stop.is_set():
                break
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
            self.state.enqueue(key,"sendMessage",telegram_cards.reminder_notice(self,row),db)
        self.store.claim_due(enqueue)
        if self.mail is not None:
            self.mail.digest()
        briefing = self.state.get("briefing")
        today=moment.date().isoformat()
        if (not quiet and briefing is not None and minute >= briefing
                and self.state.get("briefing-date") != today):
            # Only the current date is queued; no flood of old briefings on restart.
            key="briefing:"+today
            digest=digest_rows(self)
            with self.store.db() as db:
                for i,(method,data,blob) in enumerate(self.briefing_replies(digest)):
                    self.state.enqueue(f"{key}:{i}",method,data,db,blob=blob)
                note_digest(self,digest,db)
                self.state.put("briefing-date",today,db)

    def deliver(self):
        quiet=self.notifications()[2]
        if self.state.get("send-pause",0) > self.store.clock():
            return
        for _ in range(12):
            if self.stop.is_set():
                break
            row=self.state.next_delivery(quiet)
            if row is None:
                break
            try:
                payload=json.loads(row["payload"])
                expires=payload.pop("_nudge_expires_epoch",None)
                if expires is not None and expires<=self.store.clock():
                    self.state.settle(row,"expired")
                    continue
                self.api.request(row["method"],payload,upload=row["blob"])
            except BotError as error:
                if error.status==429 and row["attempt"] < 6:
                    pause = error.retry_after or 30
                    self.state.put("send-pause",self.store.clock()+pause)
                    self.state.settle(row,"queued",retry_in=pause)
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
        if polling and not self.stop.is_set():
            updates=self.api.request("getUpdates",{"offset":self.state.offset(),"timeout":8,
                                                    "limit":30,"allowed_updates":UPDATES},timeout=13)
            if isinstance(updates,list):
                self.state.receive(updates,self.authorized,polling=True)
                self.health.mark("polling",telegram_ok=True)

    def background_alerts(self,stop):
        while not stop.is_set():
            if self.mail is not None and self.state.get("activated",False):
                for source in self.mail.sources:
                    if stop.is_set():
                        break
                    try:
                        self.mail.scan(source)
                    except (OSError,ValueError,sqlite3.Error):
                        LOG.warning("Scheduled mail metadata could not be checked")
            if self.alerts and self.state.get("activated",False) and not self.notifications()[2]:
                sources=list(self.alerts.watches)
                if self.watch_opportunities:
                    sources.append("opportunities")
                for source in sources:
                    if stop.is_set():
                        break
                    try:
                        self.alerts.scan(source)
                    except (OSError,ValueError,sqlite3.Error):
                        LOG.warning("A scheduled source could not be checked")
            stop.wait(30)

    def run(self,polling=True):
        self.state.recover()
        self.state.prune()
        try:
            self.api.request("setMyCommands",{"commands":[{"command":n,"description":d} for n,d in COMMANDS]})
        except BotError as exc:
            if exc.status in (401,403,404):
                raise
            LOG.warning("The Telegram menu could not be registered; typed commands remain usable.")
        LOG.info("Telegram %s ready. Send /start from your authorized private chat.",
                 "poller" if polling else "webhook worker")
        stop=self.stop
        mode="polling" if polling else "webhook"
        self.health.mark(mode)
        watcher=None
        if self.mail is not None or (self.alerts and (self.alerts.watches or self.watch_opportunities)):
            watcher=Thread(target=self.background_alerts,args=(stop,),daemon=True)
            watcher.start()
        backoff=1
        next_prune=time.monotonic()+86400
        try:
            while not stop.is_set():
                self.health.mark(mode)
                if time.monotonic() >= next_prune:
                    self.state.prune()
                    next_prune=time.monotonic()+86400
                try:
                    self.cycle(polling)
                    if not polling:
                        last=self.health.last_ok
                        if last is None or self.store.clock()-last>=120:
                            self.api.request("getMe")
                            self.health.mark(mode,telegram_ok=True)
                        stop.wait(1)
                    backoff=1
                except BotError as err:
                    if err.status in (401,403,404,409):
                        raise
                    wait=(err.retry_after or 30) if err.status==429 else backoff
                    LOG.warning("Telegram retry in %s seconds (status %s)",wait,err.status)
                    stop.wait(wait)
                    backoff=min(backoff*2,60)
        finally:
            stop.set()
            if watcher is not None:
                watcher.join(timeout=2)
            self.health.mark("stopped")


def build(conf, db=None):
    owner=positive_id(conf["TELEGRAM_OWNER_ID"])
    token=conf["TELEGRAM_BOT_TOKEN"]
    api=BotAPI(token)
    store=Store(db or conf["NUDGE_DB"],timezone=conf["NUDGE_TIMEZONE"])
    mode=conf["NUDGE_MODE"]
    if mode not in {"gemini","offline"}:
        raise ValueError("NUDGE_MODE must be offline or gemini.")
    usage=Usage.from_config(store,conf) if mode=="gemini" else None
    provider=Gemini(conf["GEMINI_API_KEY"],conf["GEMINI_MODEL"],usage=usage) if mode=="gemini" else None
    agent=Agent(store,provider,auto_memory=boolean(conf,"NUDGE_AUTO_MEMORY"),
                share_context=boolean(conf,"NUDGE_SHARE_CONTEXT"),reply_format=telegram_cards.conversational,
                context_limits=ChatLimits.from_config(conf))
    from .alerts import Alerts, selected
    from .connectors import Connectors
    from .media import Media
    from .mail_watch import MailWatch, configured, digest_minute
    from .opportunities import OpportunityFeed
    bot=Telegram(store,agent,api,owner,hashlib.sha256(token.encode()).hexdigest()[:20])
    bot.health=Heartbeat(conf.get("NUDGE_HEALTH_FILE"),store.clock)
    bot.usage=usage
    bot.connectors=Connectors(conf)
    raw=conf["NUDGE_WATCH_MINUTES"]
    if not re.fullmatch(r"\d{2,4}",raw) or not 15<=int(raw)<=1440:
        raise ValueError("NUDGE_WATCH_MINUTES must be 15 to 1440.")
    feed=OpportunityFeed.from_config(conf)
    email_sources=configured(conf.get("NUDGE_EMAIL_SOURCES",""))
    watch_names=tuple(name for name in selected(conf["NUDGE_WATCH_SOURCES"]) if name not in email_sources)
    bot.alerts=Alerts(bot,bot.connectors,feed,watch_names,int(raw)*60,
                      deadline_hints=boolean(conf,"NUDGE_DEADLINE_HINTS"))
    if email_sources:
        bot.mail=MailWatch(bot,email_sources,int(raw)*60,digest_minute(conf.get("NUDGE_EMAIL_DIGEST_TIME","08:30")))
    bot.watch_opportunities=boolean(conf,"NUDGE_WATCH_OPPORTUNITIES")
    if boolean(conf,"NUDGE_TELEGRAM_MEDIA"):
        if provider is None:
            raise ValueError("Telegram media requires Gemini mode; leave NUDGE_TELEGRAM_MEDIA=0 for offline.")
        tts=Gemini(conf["GEMINI_API_KEY"],conf["NUDGE_TTS_MODEL"],max_response=6_000_000,usage=usage) if conf["NUDGE_TTS_MODEL"] else None
        bot.media=Media(api,provider,tts,conf["NUDGE_TTS_VOICE"])
    return bot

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
    group=parser.add_mutually_exclusive_group()
    group.add_argument("--identify",action="store_true",help="find your ID using a one-time message to your own bot")
    group.add_argument("--webhook",action="store_true",help="listen on loopback behind your HTTPS proxy")
    group.add_argument("--register-webhook", metavar="HTTPS_URL",help="register your own deployed webhook")
    group.add_argument("--clear-webhook",action="store_true",help="switch Telegram back to polling without dropping updates")
    args=parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO,format="%(levelname)s %(message)s")
    os.umask(0o077)
    try:
        conf=config()
        token=conf.get("TELEGRAM_BOT_TOKEN","")
        # Validate as part of each real entry point. An empty config still
        # receives the existing friendly validation error from build().
        with single_bot(token) if token else nullcontext():
            if args.identify:
                identify(BotAPI(conf["TELEGRAM_BOT_TOKEN"]))
                return 0
            if args.register_webhook or args.clear_webhook:
                api=BotAPI(conf["TELEGRAM_BOT_TOKEN"])
                if args.clear_webhook:
                    api.request("deleteWebhook",{"drop_pending_updates":False})
                    print("Webhook removed; pending updates kept.")
                else:
                    from .webhook import PATH, validate_secret
                    u=urlsplit(args.register_webhook)
                    if u.scheme!="https" or not u.hostname or u.username or u.password or u.query or u.fragment or u.path!=PATH:
                        raise ValueError("Use your deployed HTTPS URL ending in /nudge-telegram.")
                    api.request("setWebhook",{"url":args.register_webhook,
                         "secret_token":validate_secret(conf["TELEGRAM_WEBHOOK_SECRET"]),
                         "max_connections":1,"allowed_updates":UPDATES})
                    print("Webhook registered.")
                return 0
            bot=build(conf,args.db)
            signal.signal(signal.SIGTERM,lambda *_: bot.stop.set())
            signal.signal(signal.SIGINT,lambda *_: bot.stop.set())
            with single_worker(bot.store.path):
                if args.webhook:
                    from .webhook import run_webhook
                    port=int(conf["TELEGRAM_WEBHOOK_PORT"])
                    if not 1024<=port<=65535:
                        raise ValueError("Use a loopback port from 1024 to 65535.")
                    run_webhook(bot,conf["TELEGRAM_WEBHOOK_SECRET"],port)
                else:
                    bot.run()
    except KeyboardInterrupt:
        return 0
    except BotError as exc:
        LOG.error("%s. %s", exc,
                  "Stop the other poller or remove the webhook before polling." if exc.status==409
                  else "Check the bot token and network; no credentials were printed.")
        return 78 if exc.status in {401,403,404,409} else 1
    except DuplicateWorker as exc:
        LOG.error("%s",exc)
        return 78
    except ValueError as exc:
        LOG.error("%s",exc)
        return 1
    except ZoneInfoNotFoundError:
        LOG.error("Use a valid IANA timezone in NUDGE_TIMEZONE; install system timezone data if needed.")
        return 1
    except (OSError,sqlite3.Error):
        LOG.error("Could not open the local database or establish the worker lock.")
        return 1

if __name__=="__main__":
    raise SystemExit(main())
