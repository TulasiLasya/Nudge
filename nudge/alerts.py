"""Opt-in polling for connector highlights and trusted opportunity manifests."""
from datetime import datetime, timezone
from hashlib import sha256

from .connectors import ConnectorError, render
from .briefing import MODE, scan_smart
from .discovery import explicit_deadline, key as title_key
from .profile import FEEDBACK_KEY, IDENT, Profile, ranked
from .shortlist import remember

SOURCES={"gmail","outlook","github","calendar","drive"}
WATCHABLE=SOURCES-{"drive"}

def selected(value):
    names=tuple(dict.fromkeys(value.replace(","," ").split()))
    if set(names)-WATCHABLE:
        raise ValueError("NUDGE_WATCH_SOURCES accepts gmail, outlook, github, calendar.")
    return names

class Alerts:
    def __init__(self,bot,connectors,feed,watches=(),interval=3600,*,deadline_hints=False):
        self.bot,self.connectors,self.feed=bot,connectors,feed
        self.watches,self.interval=watches,interval
        self.deadline_hints=deadline_hints

    def opportunity_cards(self, *, require_deadline=False):
        return [(row["id"], text) for row, text in
                self.opportunity_candidates(require_deadline=require_deadline)]

    def opportunity_candidates(self, *, require_deadline=False):
        now=datetime.fromtimestamp(self.bot.store.clock(),timezone.utc)
        topics=self.bot.state.get("opportunity-topics")
        items=self.feed.fetch(now=now) if topics is None else self.feed.fetch(now=now,topics=topics)
        cards=[]
        for r, reasons in ranked(items, Profile(self.bot.state), self.bot.store.tz):
            due=r["deadline"]
            if require_deadline and not due:
                continue
            if r.get("official_listing") or r.get("publisher"):
                publisher=r.get("publisher") or "FOSS United"
                lines=[f'{r["title"]} [{r["category"]}]']
                if r.get("starts"):
                    start=datetime.fromisoformat(r["starts"])
                    lines.append(f'{r.get("start_label","Starts")}: {self.bot.store.display(start.timestamp())}')
                if due:
                    cutoff=self.bot.store.display(datetime.fromisoformat(due).timestamp())
                    lines.append(f"Listed deadline: {cutoff}. Confirm on the event page.")
                elif r.get("deadline_date"):
                    lines.append(f'Listed deadline date: {r["deadline_date"]}. No cutoff time published.')
                else:
                    lines.append("No explicit registration deadline found.")
                if r.get("mode"):
                    lines.append("Location or format: "+r["mode"])
                if r.get("eligibility"):
                    lines.append("Eligibility: "+r["eligibility"])
                if r.get("eligibility_url") and r["eligibility_url"]!=r["evidence_url"]:
                    lines.append("Official eligibility: "+r["eligibility_url"])
                if r.get("application_url"):
                    lines.append("Official application: "+r["application_url"])
                if r.get("participation_cost"):
                    lines.append("Participation cost: "+r["participation_cost"])
                elif publisher!="FOSS United":
                    lines.append("Participation cost: not verified.")
                lines.append(f'{publisher} listing: {r["evidence_url"]}')
                text="\n".join(lines)
            else:
                text=(f'{r["title"]} [{r["category"]}]\nDeadline: {due}\n'
                      f'Apply: {r["url"]}\nEvidence: {r["evidence_url"]}')
            if reasons:
                text+="\nWhy shown: "+"; ".join(reasons)+"."
            text+=f'\nID: {r["id"]}'
            cards.append((r,text))
        remember(self.bot.state, (row for row, _ in cards), IDENT.fullmatch, FEEDBACK_KEY)
        return cards

    def email_deadline_hint(self, row, now, tasks):
        # Read connector previews already in memory. Do not send snippets,
        # make additional remote requests, or treat a hint as a confirmed date.
        if not self.deadline_hints:
            return ""
        due=explicit_deadline(str(row.get("title",""))+"\n"+str(row.get("detail","")))
        if not due or not now < due.timestamp() <= now+366*86400:
            return ""
        title=title_key(row["title"])
        hint=f'\nPossible email deadline: {self.bot.store.display(due.timestamp())}. Verify in the original.'
        if len(title)>=3 and title in tasks:
            hint+=" An open Nudge task has the same title."
        return hint

    def scan(self,source):
        now=self.bot.store.clock()
        state=self.bot.state
        key="watch-next:"+source
        if now<state.get(key,0):
            return
        state.put(key,now+self.interval)  # do not hammer expired tokens or quotas
        if source=="opportunities":
            mode=state.get(MODE,"classic")
            if mode=="off":
                return
            if mode=="smart":
                scan_smart(self.bot,self.opportunity_candidates(require_deadline=True))
                return
            queued=0
            for ident,text in self.opportunity_cards(require_deadline=True):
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
        is_email=source in {"gmail","outlook"}
        tasks={title_key(row["title"]) for row in self.bot.store.actions("task",limit=50)
               if row["status"]=="open"} if baseline and is_email and self.deadline_hints else set()
        with self.bot.store.db() as db:
            for row in records:
                if not row.get("highlight"):
                    continue
                if is_email:
                    from .mail_triage import sensitive
                    if sensitive(row):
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
                detail={**row,"detail":""} if is_email else row
                hint=self.email_deadline_hint(row,now,tasks) if is_email else ""
                state.enqueue(key,"sendMessage",{"chat_id":self.bot.owner_id,
                              "text":source.title()+" update\n"+render([detail])+hint},db)
                state.put(key,True,db)
            state.put("watch-base:"+source,True,db)
