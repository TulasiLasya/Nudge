"""Opt-in, read-only receipt monitoring with a bounded private summary cache."""
import json
import re
from math import ceil
from collections.abc import Mapping
from hashlib import sha256

from .connectors import ConnectorError
from .profile import Profile

SOURCES = {"gmail":"Gmail", "outlook":"Outlook"}
DAY = 86400
LAG = 60
OVERLAP = 180
MAX_AGE = 7*DAY
MAX_ROWS = 1800
MAX_FEEDBACK = 100
MAX_DIGEST = 5
KEY = re.compile(r"[0-9a-f]{16}\Z")
# For unsolicited notices use a closed vocabulary, not a quoted email subject.
LABELS = {"academic":"Academic", "career":"Career or research", "open-source":"Open source",
          "club":"Club or community", "personal":"Personal", "promotion":"Promotion"}


def configured(value):
    names=tuple(dict.fromkeys(value.replace(","," ").split()))
    if set(names)-SOURCES.keys():
        raise ValueError("NUDGE_EMAIL_SOURCES accepts gmail and outlook.")
    return names


def digest_minute(value):
    if value=="off":
        return None
    if not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]",value):
        raise ValueError("Use HH:MM or off for NUDGE_EMAIL_DIGEST_TIME.")
    hours,minutes=map(int,value.split(":"))
    return hours*60+minutes


def _record(source, row, now, profile):
    from .mail_triage import classify
    # Current adapters intentionally return header metadata only.
    raw={**row,"received":row.get("received_epoch"),"sender":row.get("sender_email"),
         "promotion":bool(row.get("is_promotion") or row.get("is_bulk")),
         "priority":row.get("priority") or bool(row.get("is_important"))}
    return classify(source,raw,now,profile)


class MailWatch:
    def __init__(self, bot, sources, interval, digest_at):
        self.bot,self.sources,self.interval,self.digest_at=bot,sources,interval,digest_at
        self.state,self.s=bot.state,bot.store
        with self.s.db() as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS tg_mail (
                ns TEXT NOT NULL, id TEXT NOT NULL, source TEXT NOT NULL,
                received REAL NOT NULL, payload TEXT, noticed INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY(ns,id));
            CREATE INDEX IF NOT EXISTS tg_mail_recency ON tg_mail(ns,received);
            """)

    def cursor(self, source, db=None):
        return self.state.get("mail-cursor:"+source,None,db)

    def scan(self, source):
        from .connectors import MailWindowIncomplete
        if source not in self.sources:
            return
        now=self.s.clock()
        guard="mail-next:"+source
        if self.state.get(guard,0)>now:
            return
        self.state.put(guard,now+self.interval)
        cursor=self.cursor(source)
        if cursor is None:
            # Begin at enable time, not with pre-existing unread mail.
            self.state.put("mail-cursor:"+source,now)
            return
        head=now-LAG
        if head<=cursor:
            return
        start=max(cursor-OVERLAP,now-2*DAY)
        # Never let the overlap fetch messages from before initial enable.
        floor=self.state.get("mail-floor:"+source)
        if floor is None:
            floor=cursor
            self.state.put("mail-floor:"+source,floor)
        start=max(start,floor)
        if head<=start:
            return
        end=min(head,start+6*3600)
        lower=end
        for _ in range(9):
            try:
                rows=self.bot.connectors.fetch_mail_since(source,start,lower)
                break
            except MailWindowIncomplete:
                # Retry a smaller window instead of silently skipping a page.
                lower=start+(lower-start)/2
                if lower<=max(cursor,start)+1:
                    # An overlap with a heavy burst must not stall a newer scan.
                    # Retry the same unprocessed range without the overlap.
                    if start>=cursor:
                        return
                    start=max(cursor,start)
                    lower=end
            except ConnectorError:
                return
        else:
            return
        if lower<=cursor:
            return
        profile=Profile(self.state).values()
        moment,_,quiet=self.bot.notifications()
        day=moment.date().isoformat()
        with self.s.db() as db:
            db.execute("BEGIN IMMEDIATE")
            urgent=self.state.get("mail-urgent-day",{},db)
            count=urgent.get("count",0) if urgent.get("day")==day else 0
            feedback=self.state.get("mail-feedback",{},db)
            for row in rows:
                ident=row.get("id") if isinstance(row,Mapping) else None
                received=row.get("received_epoch") if isinstance(row,Mapping) else None
                if (not isinstance(ident,str) or not ident or type(received) not in {int,float}
                    or not start<=received<lower):
                    continue
                ident=sha256(f"{source}\n{ident}".encode()).hexdigest()[:16]
                if db.execute("SELECT 1 FROM tg_mail WHERE ns=? AND id=?",(self.state.ns,ident)).fetchone():
                    continue  # Never reclassify a previously observed message.
                card=_record(source,row,now,profile)
                if card:
                    card={k:card.get(k) for k in ("title","category","priority","score","action","deadline","url","sender_key")}
                noted=0
                if (card and card["priority"]=="urgent" and not quiet and count<2
                        and feedback.get(card["sender_key"])!="mute" and now-received<=2*3600
                        and type(card["deadline"]) in {int,float} and now<card["deadline"]<=now+DAY):
                    title="🔔 Time-sensitive email\n"+self.line(ident,source,card,quote=False)
                    message={"chat_id":self.bot.owner_id,"text":title,
                             "_nudge_expires_epoch":min(card["deadline"],now+2*3600)}
                    buttons=self.buttons([(ident,source,card)])
                    if buttons:
                        message["reply_markup"]=buttons
                    if self.state.enqueue("mail-urgent:"+ident,"sendMessage",message,db):
                        noted=1
                        count+=1
                db.execute("INSERT OR IGNORE INTO tg_mail VALUES(?,?,?,?,?,?)",
                           (self.state.ns,ident,source,received,json.dumps(card) if card else None,noted))
            self.state.put("mail-urgent-day",{"day":day,"count":count},db)
            self.state.put("mail-cursor:"+source,lower,db)
            db.execute("DELETE FROM tg_mail WHERE ns=? AND received<?",(self.state.ns,now-MAX_AGE))
            db.execute("DELETE FROM tg_mail WHERE ns=? AND id IN "
                       "(SELECT id FROM tg_mail WHERE ns=? ORDER BY received DESC LIMIT -1 OFFSET ?)",
                       (self.state.ns,self.state.ns,MAX_ROWS))
            db.execute("DELETE FROM tg_outbox WHERE ns=? AND key LIKE 'mail-%' AND created<? "
                       "AND status IN ('sent','expired','failed','uncertain')",(self.state.ns,now-MAX_AGE))

    def line(self, ident, source, card, *, quote):
        label=LABELS.get(card["category"],"Email")
        title=card["title"] if quote else label+" email"
        action=card["action"]
        due=card["deadline"]
        note=f" · stated cutoff {self.s.display(due)}" if due is not None else ""
        return f'{SOURCES[source]} · {title} [{ident}]\n{action}{note}'

    def buttons(self, rows):
        # The classifier validates links against source-specific account hosts.
        keyboard=[]
        for index,(ident,source,card) in enumerate(rows,1):
            buttons=[]
            if card.get("url"):
                buttons.append({"text":f"Open {SOURCES[source]} email {index}","url":card["url"]})
            buttons.append({"text":f"Remind in 30m · {index}","callback_data":f"v1:m:r:{ident}"})
            keyboard.append(buttons)
        return {"inline_keyboard":keyboard} if keyboard else None

    def ranked(self, db, *, unseen=False, max_age=MAX_AGE, limit=MAX_DIGEST):
        if not self.sources:
            return []
        now=self.s.clock()
        feedback=self.state.get("mail-feedback",{},db)
        placeholders=",".join("?"*len(self.sources))
        candidates=[]
        rows=db.execute(f"SELECT id, source, received, payload FROM tg_mail WHERE ns=? "
                        f"AND source IN ({placeholders}) AND payload IS NOT NULL AND received>=? "
                        "AND (?=0 OR noticed=0) ORDER BY received DESC LIMIT ?",
                        (self.state.ns,*self.sources,now-max_age,int(unseen),MAX_ROWS))
        for ident,source,received,payload in rows:
            card=json.loads(payload)
            setting=feedback.get(card["sender_key"])
            if setting=="mute" or card["category"]=="promotion" or (unseen and card["priority"]=="low" and setting!="high"):
                continue
            score=card["score"]+(5 if setting=="high" else 0)
            candidates.append((-score,-received,ident,source,card))
        candidates.sort(key=lambda item:item[:3])
        return [x[2:] for x in candidates[:limit]]

    def digest(self):
        if self.digest_at is None:
            return
        moment,minute,quiet=self.bot.notifications()
        if quiet or minute<self.digest_at:
            return
        day=moment.date().isoformat()
        with self.s.db() as db:
            db.execute("BEGIN IMMEDIATE")
            if self.state.get("mail-digest-day",None,db)==day:
                return
            # Do not send an empty daily notice.
            rows=self.ranked(db,unseen=True,max_age=36*3600)
            if not rows:
                return
            self.state.enqueue("mail-digest:"+day,"sendMessage",
                               self.payload("✉️ Email digest",rows,quote=False),db)
            db.executemany("UPDATE tg_mail SET noticed=1 WHERE ns=? AND id=?",
                           ((self.state.ns,ident) for ident,_,_ in rows))
            self.state.put("mail-digest-day",day,db)

    def payload(self, heading, rows, *, quote):
        text=heading+"\n\n"+"\n\n".join(self.line(*row,quote=quote) for row in rows)
        payload={"chat_id":self.bot.owner_id,"text":text}
        buttons=self.buttons(rows)
        if buttons:
            payload["reply_markup"]=buttons
        return payload

    def view(self, arg=""):
        if arg and not re.fullmatch(r"[1-5]",arg):
            raise ValueError("Use /email or /email PAGE (1–5).")
        page=int(arg or "1")
        with self.s.db() as db:
            rows=self.ranked(db,limit=page*MAX_DIGEST)
        rows=rows[(page-1)*MAX_DIGEST:]
        return self.payload(f"✉️ Recent email summaries · page {page}",rows,quote=True) if rows else None

    def priority(self, arg):
        parts=arg.split()
        if len(parts)!=2 or not KEY.fullmatch(parts[0]) or parts[1] not in {"high","normal","mute"}:
            raise ValueError("Use /email_priority ID high|normal|mute. Changes apply locally to that sender.")
        ident,setting=parts
        with self.s.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row=db.execute("SELECT payload FROM tg_mail WHERE ns=? AND id=? AND payload IS NOT NULL",
                           (self.state.ns,ident)).fetchone()
            if not row or not (key:=json.loads(row[0]).get("sender_key")):
                raise ValueError("No recent sender to prioritize for that email.")
            feedback=self.state.get("mail-feedback",{},db)
            feedback.pop(key,None)
            if setting!="normal":
                feedback[key]=setting
            self.state.put("mail-feedback",dict(list(feedback.items())[-MAX_FEEDBACK:]),db)
        return f"Saved local email priority: {setting}. This does not change your mailbox."


    def remind(self, ident):
        """The explicit owner button adds at most one local reminder per cached mail."""
        if not KEY.fullmatch(ident):
            raise ValueError("That email button is no longer available.")
        now=self.s.clock()
        placeholders=",".join("?"*len(self.sources))
        due=60*ceil((now+1800)/60)
        with self.s.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row=db.execute(f"SELECT payload FROM tg_mail WHERE ns=? AND id=? AND received>=? "
                           f"AND source IN ({placeholders}) AND payload IS NOT NULL",
                           (self.state.ns,ident,now-MAX_AGE,*self.sources)).fetchone()
            if not row:
                raise ValueError("That email summary is no longer cached. Use /email for current summaries.")
            card=json.loads(row[0])
            feedback=self.state.get("mail-feedback",{},db)
            if card["category"]=="promotion" or feedback.get(card["sender_key"])=="mute":
                raise ValueError("That email summary is no longer in your active view.")
            known=self.state.get("mail-reminders",{},db)
            if ident in known:
                return f"Already created local reminder #{known[ident]} for this email. No duplicate added."
            label=LABELS.get(card["category"],"selected")
            saved=self.s.add_reminder(f"Check {label.lower()} email [{ident}]",due,db=db)
            known[ident]=saved
            self.state.put("mail-reminders",dict(list(known.items())[-MAX_ROWS:]),db)
        return f"Local reminder #{saved} saved for {self.s.display(due)}. Your mailbox was not changed."
