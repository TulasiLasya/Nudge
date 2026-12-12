"""Opt-in polling for connector highlights and trusted opportunity manifests."""
from datetime import datetime, timezone
from hashlib import sha256

from .connectors import ConnectorError, render

SOURCES={"gmail","outlook","github","calendar","drive"}
WATCHABLE=SOURCES-{"drive"}

def selected(value):
    names=tuple(dict.fromkeys(value.replace(","," ").split()))
    if set(names)-WATCHABLE:
        raise ValueError("NUDGE_WATCH_SOURCES accepts gmail, outlook, github, calendar.")
    return names

class Alerts:
    def __init__(self,bot,connectors,feed,watches=(),interval=3600):
        self.bot,self.connectors,self.feed=bot,connectors,feed
        self.watches,self.interval=watches,interval

    def opportunity_cards(self):
        items=self.feed.fetch(now=datetime.fromtimestamp(self.bot.store.clock(),timezone.utc))
        return [(r["id"],f'{r["title"]} [{r["category"]}]\nDeadline: {r["deadline"]}\n'
                          f'Apply: {r["url"]}\nEvidence: {r["evidence_url"]}') for r in items]

    def scan(self,source):
        now=self.bot.store.clock()
        state=self.bot.state
        key="watch-next:"+source
        if now<state.get(key,0):
            return
        state.put(key,now+self.interval)  # do not hammer expired tokens or quotas
        if source=="opportunities":
            queued=0
            for ident,text in self.opportunity_cards():
                queued+=state.enqueue("opportunity:"+ident,"sendMessage",
                                      {"chat_id":self.bot.owner_id,"text":text[:1700]})
                if queued>=3:
                    break
            return
        try:
            records=self.connectors.fetch(source)
        except ConnectorError:
            if not state.get("watch-error:"+source,False):
                state.enqueue(f"watch-error:{source}:{int(now)}","sendMessage",
                              {"chat_id":self.bot.owner_id,"text":
                               f"{source.title()} could not be checked. Try /source {source} for setup details."})
                state.put("watch-error:"+source,True)
            return
        state.put("watch-error:"+source,False)
        baseline=state.get("watch-base:"+source,False)
        with self.bot.store.db() as db:
            for row in records:
                if not row.get("highlight"):
                    continue
                ident=sha256((str(row["id"])+"\n"+str(row.get("when",""))+"\n"
                              +str(row.get("detail",""))).encode()).hexdigest()
                key=f"watch-alert:{source}:{ident}"
                # First pass only establishes what is already known.
                if not baseline:
                    state.put(key,True,db)
                    continue
                if state.get(key,False,db):
                    continue
                # Do not push private email bodies/excerpts; preview requires a separate command.
                detail={**row,"detail":""} if source in {"gmail","outlook"} else row
                state.enqueue(key,"sendMessage",{"chat_id":self.bot.owner_id,
                              "text":source.title()+" update\n"+render([detail])},db)
                state.put(key,True,db)
            state.put("watch-base:"+source,True,db)
