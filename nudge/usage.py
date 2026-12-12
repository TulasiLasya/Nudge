"""Content-free usage counters and a conservative daily request budget."""
from datetime import datetime, timezone
import re

class BudgetExceeded(Exception):
    pass

class ProviderCooldown(BudgetExceeded):
    pass

class Usage:
    def __init__(self,store,requests=75,tokens=50000):
        self.store,self.requests,self.tokens=store,requests,tokens
        with store.db() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS gemini_usage (
                       owner TEXT NOT NULL, day TEXT NOT NULL, attempts INTEGER NOT NULL,
                       known_tokens INTEGER NOT NULL, PRIMARY KEY(owner,day))""")

            db.execute("""CREATE TABLE IF NOT EXISTS gemini_pause (
                       owner TEXT PRIMARY KEY, until_epoch REAL NOT NULL)""")

    def pause(self, seconds):
        with self.store.db() as db:
            db.execute("INSERT INTO gemini_pause VALUES(?,?) ON CONFLICT(owner) "
                       "DO UPDATE SET until_epoch=max(until_epoch,excluded.until_epoch)",
                       (self.store.owner,self.store.clock()+seconds))

    @classmethod
    def from_config(cls,store,conf):
        def parse(name,default,upper):
            raw=conf.get(name,str(default))
            if not isinstance(raw,str) or not re.fullmatch(r"\d{1,8}",raw) or int(raw)>upper:
                raise ValueError(f"{name} must be an integer from 0 to {upper}.")
            return int(raw)
        return cls(store,parse("NUDGE_GEMINI_DAILY_CALLS",75,100000),
                  parse("NUDGE_GEMINI_DAILY_KNOWN_TOKENS",50000,10000000))

    def day(self):
        return datetime.fromtimestamp(self.store.clock(),timezone.utc).date().isoformat()

    def reserve(self):
        day=self.day()
        with self.store.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row=db.execute("SELECT attempts,known_tokens FROM gemini_usage WHERE owner=? AND day=?",
                           (self.store.owner,day)).fetchone()
            attempts,tokens=tuple(row) if row else (0,0)
            if attempts>=self.requests or tokens>=self.tokens:
                raise BudgetExceeded("Nudge's local Gemini budget is reached for today (UTC). Local commands still work.")
            paused=db.execute("SELECT until_epoch FROM gemini_pause WHERE owner=?",
                              (self.store.owner,)).fetchone()
            if paused and paused[0]>self.store.clock():
                raise ProviderCooldown("Gemini rate limit cooling down. Local commands still work; retry later.")
            db.execute("INSERT INTO gemini_usage VALUES(?,?,1,0) ON CONFLICT(owner,day) "
                       "DO UPDATE SET attempts=attempts+1",(self.store.owner,day))
        return day

    def observe(self,day,result):
        meta=result.get("usageMetadata")
        amount=meta.get("totalTokenCount") if isinstance(meta,dict) else None
        if type(amount) is int and 0<=amount<=100000000:
            with self.store.db() as db:
                db.execute("UPDATE gemini_usage SET known_tokens=known_tokens+? WHERE owner=? AND day=?",
                           (amount,self.store.owner,day))

    def summary(self):
        day=self.day()
        with self.store.db() as db:
            row=db.execute("SELECT attempts,known_tokens FROM gemini_usage WHERE owner=? AND day=?",
                           (self.store.owner,day)).fetchone()
        calls,tokens=tuple(row) if row else (0,0)
        return (f"Gemini on {day} UTC: {calls}/{self.requests} request attempts, "
                f"{tokens}/{self.tokens} provider-reported tokens. Token threshold is checked before the next call.")
