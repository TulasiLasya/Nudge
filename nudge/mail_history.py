"""Read-only Gmail search in private chat. No model and no watcher state."""
from collections import OrderedDict
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta
import re
from secrets import token_hex

from .connectors import ConnectorError, ConnectorRateLimit
from .mail_triage import classify, sensitive
from .mail_presentation import summary_line
from .store import is_sensitive

DATE = r"20[0-9]{2}-[0-9]{2}-[0-9]{2}"
RANGE = re.compile(rf"\b(?:between|from) ({DATE}) (?:and|to|through|until) ({DATE})\b",re.I)
SINGLE_DATE = re.compile(rf"\b(since|after|before|on) ({DATE})\b",re.I)
RELATIVE = re.compile(r"\b(?:(?:from|in|over|during|for) )?(today|yesterday|(?:last|this) (?:week|month)|(?:the )?(?:last|past) (?:[1-9][0-9]{0,2}) days)\b",re.I)
SENDER = re.compile(r"\b(?:from|sent by)\s+(\"[^\"\n]+\"|[^,;]+?)(?=\s+(?:about|containing|with|during|between|since|after|before|unread)\b|[,.!?;]*$)",re.I)
ADDRESS = re.compile(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}\Z")
MAIL_WORD = r"\b(?:e-?mails?|mails?|gmail|inbox)\b"
MAIL_REQUEST = re.compile(r"^(?:please )?(?:find|search|show|list|summari[sz]e|look up|tell me|"
                          r"what(?:['’]s| is| are)|any|do i have|can you|could you|check|read|"
                          r"recent|latest|new|unread|my|gmail|inbox)\b",re.I)
GENERIC_RECENT = re.compile(r"\b(?:recent|latest|new|unread)\s+(?:inbox\s+)?messages\b",re.I)
OTHER_CHAT = re.compile(r"\b(?:telegram|whatsapp|slack|discord|sms|chat history)\b",re.I)
SERVICE_STATUS = re.compile(r"^(?=.*\b(?:gmail|e-?mails?|mailbox|inbox)\b)(?=.*\b(?:connect(?:ed|ion)|access|working)\b)"
                            r"(?:is|do|can|are|check|verify|status)\b.{0,140}$",re.I)

QUOTED = re.compile(r'"[^"\r\n]*"')
WEEKDAY = r"(?:mon(?:day)?|tue(?:sday)?|wed(?:nesday)?|thu(?:rsday)?|fri(?:day)?|sat(?:urday)?|sun(?:day)?)"
MONTH = r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
UNSUPPORTED_WHEN = re.compile(
    rf"\b(?:tomorrow|(?:last|this|next) year|next (?:week|month)|"
    rf"(?:on|since|after|before|last|this|next) {WEEKDAY}|"
    rf"(?:on|since|after|before) (?:{MONTH}(?:\.?\s+\d{{1,2}})?|\d{{1,2}}\s+{MONTH})|"
    rf"(?:on|since|after|before) (?:19|20)\d{{2}}(?![\w-]))\b|"
    r"(?<![\w/])(?:\d{1,4}/\d{1,2}(?:/\d{2,4})?|\d{1,4}\.\d{1,2}\.\d{2,4})(?![\w/])", re.I,
)
CALLBACK = re.compile(r"v1:h:([a-f0-9]{16}):([1-3])\Z")
CATEGORIES = {
    "academic": (r"academics?|courses?|faculty|classes", ("assignment","exam","professor","course")),
    "career": (r"internships?|placements?|careers?|recruitment", ("internship","placement","interview","application")),
    "research": (r"research|fellowships?", ("research","fellowship","lab")),
    "club": (r"club(?: activities)?|amfoss", ("club","amfoss","workshop","committee")),
    "open-source": (r"open[- ]source|contributions?", ("github","pull request","gsoc","maintainer")),
}
PAGE = 4
CACHE_MAX = 10
TTL = 5*60
HELP = ("Try “Find unread internship emails from last week” or “Summarize emails from "
        "name@example.org about schedules between 2026-12-01 and 2026-12-10”. "
        "Dates use your Nudge timezone; default: last 30 days.")


@dataclass(frozen=True)
class Criteria:
    start: date
    end: date
    unread: bool
    sender: str
    keywords: tuple
    category: str

    def query(self,tz):
        start,end=self.bounds(tz)
        parts=[f"after:{int(start)-1}",f"before:{int(end)}"]
        if self.unread:
            parts.append("is:unread")
        if self.sender:
            parts.append('from:"'+self.sender+'"')
        if self.category:
            parts.append("{"+' '.join('subject:"'+v+'"' for v in CATEGORIES[self.category][1])+"}")
        parts.extend('"'+value+'"' for value in self.keywords)
        query=" ".join(parts)
        if len(query)>240:
            raise ValueError("That search is too long. Try fewer keywords or a shorter sender name.")
        return query

    def bounds(self,tz):
        return (datetime.combine(self.start,time.min,tz).timestamp(),
                datetime.combine(self.end,time.min,tz).timestamp())


def requested(text):
    if not isinstance(text,str) or not MAIL_REQUEST.search(text):
        return False
    if re.match(r"^(?:show|list|find) (?:my |the )?(?:tasks|reminders)\b",text,re.I):
        return False
    if OTHER_CHAT.search(text) and not re.search(r"\bgmail\b",text,re.I):
        return False
    return bool(re.search(MAIL_WORD,text,re.I) or GENERIC_RECENT.search(text))


def asks_connection(text):
    return isinstance(text,str) and bool(SERVICE_STATUS.search(text)) and not bool(
        re.search(r"\b(?:find|list|summari[sz]e|recent|latest|unread|from|about|containing)\b",text,re.I))


def valid_callback(value):
    return isinstance(value,str) and CALLBACK.fullmatch(value) is not None


def _outside_quotes(text):
    """Mask quoted words without shifting their offsets or treating them as limits."""
    return QUOTED.sub(lambda hit: " " * len(hit[0]), text)


def _dates(text,today):
    floor,ceiling=today-timedelta(days=29),today+timedelta(days=1)
    outside=_outside_quotes(text)
    ranges=list(RANGE.finditer(outside))
    relatives=list(RELATIVE.finditer(outside))
    # A range contains two endpoints, not separate single-date clauses. Only
    # recognize independent single clauses outside that already parsed span.
    singles=list(SINGLE_DATE.finditer(RANGE.sub(lambda hit: " "*len(hit[0]),outside)))
    if (len(ranges)>1 or len(relatives)>1
            or sum(bool(matches) for matches in (ranges,relatives,singles))>1):
        raise ValueError("Use one clear date range.")
    used=[]
    if ranges:
        hit=ranges[0]
        floor=date.fromisoformat(hit[1])
        ceiling=date.fromisoformat(hit[2])+timedelta(days=1)
        used.append(hit.span())
    elif relatives:
        hit=relatives[0]
        label=hit[1].casefold()
        if label=="today":
            floor=today
        elif label=="yesterday":
            floor,ceiling=today-timedelta(days=1),today
        elif label in {"last week","this week"}:
            monday=today-timedelta(days=today.weekday())
            floor,ceiling=(monday-timedelta(days=7),monday) if label=="last week" else (monday,ceiling)
        elif label in {"last month","this month"}:
            first=today.replace(day=1)
            floor,ceiling=((first-timedelta(days=1)).replace(day=1),first) if label=="last month" else (first,ceiling)
        else:
            amount=int(re.search(r"[0-9]+",label)[0])
            floor=today-timedelta(days=amount-1)
        used.append(hit.span())
    else:
        seen=set()
        for hit in singles:
            op,raw=hit[1].casefold(),hit[2]
            if (op in seen or seen and (op=="on" or "on" in seen) or
                    op in {"since","after"} and seen.intersection({"since","after"})):
                raise ValueError("Use one clear date range.")
            seen.add(op)
            value=date.fromisoformat(raw)
            if op=="on":
                floor,ceiling=value,value+timedelta(days=1)
            elif op in {"since","after"}:
                floor=value+(timedelta(days=1) if op=="after" else timedelta(0))
            elif op=="before":
                ceiling=value
                if not seen.intersection({"since","after"}):
                    floor=ceiling-timedelta(days=30)
            used.append(hit.span())
    for start, stop in reversed(used):
        text=text[:start]+" "*(stop-start)+text[stop:]
    remainder=_outside_quotes(text)
    # Unsupported dates should not silently widen the Gmail request.
    if (re.search(DATE,remainder) or UNSUPPORTED_WHEN.search(remainder)
            or re.search(r"\b(?:since|after|before|between)\s*(?=$|[,.?!])",remainder,re.I)):
        raise ValueError("Use a clear date range such as between 2026-12-01 and 2026-12-10.")
    if not 1 <= (ceiling-floor).days <= 366 or floor > today:
        raise ValueError("Use an ordered date range of at most 366 days that starts no later than today.")
    return text,floor,ceiling


def _date_refinement(value):
    # Deliberately no fuzzy matching or reinterpretation of other chat follow-ups.
    return bool(RANGE.fullmatch(value) or SINGLE_DATE.fullmatch(value) or RELATIVE.fullmatch(value))


def parse(text,today):
    if not isinstance(text,str) or not 1<=len(text)<=260 or "\n" in text or "\r" in text:
        raise ValueError(HELP)
    raw=" ".join(text.strip().rstrip("?!.,").split())
    try:
        raw,start,end=_dates(raw,today)
    except (OverflowError,ValueError) as exc:
        if isinstance(exc,ValueError) and str(exc).startswith("Use"):
            raise
        raise ValueError("Use valid calendar dates in YYYY-MM-DD format.") from None
    outside=_outside_quotes(raw)
    unread=bool(re.search(r"\bunread\b",outside,re.I))
    if re.search(r"\b(?:not unread|read only|only read|(?:already )?read (?:emails?|messages?|mail)|"
                 r"include spam|include trash)\b",outside,re.I):
        raise ValueError("Use unread to limit results, or omit it to search read and unread messages.")
    sender=""
    if hit:=SENDER.search(raw):
        sender=hit[1].strip(' "').casefold()
        if not ADDRESS.fullmatch(sender) and not re.fullmatch(r"[\w .'-]{2,55}",sender,re.UNICODE):
            raise ValueError("Use one sender email address or a short sender name.")
        if "@" not in sender and is_sensitive(sender):
            raise ValueError("Use a non-sensitive sender name or email address.")
        raw=raw[:hit.start()]+" "+raw[hit.end():]
    # Never send authentication terms or secret-looking data as keywords.
    if sensitive({"title":raw}) or is_sensitive(raw):
        raise ValueError("I won’t search for passwords, login codes or sensitive data from Telegram.")
    about=re.search(r"\b(?:about|containing|with keywords?|keywords?[: ]+)\s*(.+)$",raw,re.I)
    prefix=raw[:about.start()] if about else raw
    categories=[name for name,(synonyms,_words) in CATEGORIES.items() if re.search(r"\b(?:"+synonyms+r")\b",prefix,re.I)]
    if len(categories)>1:
        raise ValueError("Pick one category per search, or use keywords after ‘about’.")
    if about:
        term=about[1].strip(' "').strip()
    else:
        term=re.sub(r"\bwhat['’]s\b","what is",prefix,flags=re.I)
        term=re.sub(r"\b(?:please|find|search|show|list|summarize|summarise|look up|my|for|me|old|previous|historical|"
                    r"e-?mails?|mails?|gmail|inbox|unread|received|messages?|in|from|and|tell|what|are|is|"
                    r"recent|latest|new|the|some|any|do|have|can|could|i|you|check|read|see|get)\b"," ",term,flags=re.I)
        if categories:
            term=re.sub(r"\b(?:"+CATEGORIES[categories[0]][0]+r")\b"," ",term,flags=re.I)
        term=" ".join(term.split())
    if term and (len(term)>90 or not re.fullmatch(r"[\w .'-]+",term,re.UNICODE)):
        raise ValueError("Use plain words for keywords, or name a sender with ‘from name@example.org’.")
    words=tuple(dict.fromkeys(term.casefold().split()))
    if len(words)>6 or (term and not any(ch.isalnum() for ch in term)):
        raise ValueError("Try up to six plain keyword words.")
    return Criteria(start,end,unread,sender,words,categories[0] if categories else "")


def _matches(row,criteria,start,end):
    stamp=row.get("received_epoch")
    if type(stamp) not in (int,float) or not start<=stamp<end:
        return False
    if criteria.unread and row.get("is_unread") is not True:
        return False
    if criteria.sender:
        address=(row.get("sender_email") or "").casefold()
        name=(row.get("sender_name") or "").casefold()
        if ("@" in criteria.sender and criteria.sender!=address or
            "@" not in criteria.sender and criteria.sender not in (name+" "+address)):
            return False
    return not sensitive(row)


class History:
    def __init__(self,bot):
        self.bot=bot
        self.cache=OrderedDict()
        self.last=None
        self.last_page=1
        self.retry_at=0
        self.observation=None

    def has_verified_access(self):
        observed=self.observation
        if observed is not None:
            return observed[0]=="ok" and self.bot.store.clock()-observed[1]<TTL
        last=self.bot.state.get("mail-status:gmail",{})
        return last.get("status")=="ok" and self.bot.store.clock()-last.get("at",0)<3600

    def connection(self):
        self.pause()
        if self.bot.connectors is None:
            return self.bot.texts("The Gmail connector isn’t configured for this bot.")
        try:
            if self.bot.connectors.check_gmail() is not True:
                raise ConnectorError("The connector did not confirm access.")
        except ConnectorError as exc:
            self.observation=("unverified", self.bot.store.clock())
            return self.bot.texts("I couldn’t verify Gmail access. "+str(exc))
        self.observation=("ok", self.bot.store.clock())
        return self.bot.texts("Gmail is connected. I verified read-only access without fetching any messages.")

    def pause(self):
        self.last=None

    def _clean_cache(self):
        now=self.bot.store.clock()
        for query,entry in list(self.cache.items()):
            if not 0<=now-entry["made"]<TTL:
                self.cache.pop(query,None)

    def followup(self,text):
        normalized=" ".join(text.strip().casefold().rstrip(".?!").split())
        normalized={
            "and only unread":"only unread","what about unread ones":"only unread",
            "what about the unread ones":"only unread","which ones are unread":"only unread",
            "and which ones are unread":"only unread","show me more":"more results","next page":"more results",
            "show more":"more results"}.get(normalized,normalized)
        review_dates=_date_refinement(normalized)
        if (not self.last or
            normalized not in {"only unread","just unread","include read emails","more results","show more emails"}
            and not review_dates):
            return None
        self._clean_cache()
        if self.last not in self.cache:
            self.pause()
            return None
        prior=self.cache[self.last]
        if normalized in {"more results","show more emails"}:
            return self.render(prior,self.last_page+1)
        if review_dates:
            today=datetime.fromtimestamp(self.bot.store.clock(),self.bot.store.tz).date()
            try:
                _,start,end=_dates(normalized,today)
            except (OverflowError,ValueError) as exc:
                if isinstance(exc,ValueError) and str(exc).startswith("Use"):
                    return self.bot.texts(str(exc))
                return self.bot.texts("Use valid calendar dates in YYYY-MM-DD format.")
            return self._run(replace(prior["criteria"],start=start,end=end))
        wanted=normalized!="include read emails"
        return self._run(replace(prior["criteria"],unread=wanted))

    def search(self,text):
        self.pause()  # An invalid new search must not leave an older query active.
        now=datetime.fromtimestamp(self.bot.store.clock(),self.bot.store.tz)
        if not text:
            return self.bot.texts(HELP)
        criteria=parse(text,now.date())
        return self._run(criteria)

    def _run(self,criteria):
        self.pause()
        self._clean_cache()
        query=criteria.query(self.bot.store.tz)
        if query in self.cache:
            entry=self.cache[query]
            self.cache.move_to_end(query)
        else:
            if self.bot.store.clock()<self.retry_at:
                return self.bot.texts("Gmail asked Nudge to slow down. Try a new search in a minute.")
            if self.bot.connectors is None:
                return self.bot.texts("Connect Gmail first, then try the search again. See the Gmail setup guide.")
            try:
                rows,partial=self.bot.connectors.search_gmail(query)
            except ConnectorRateLimit:
                self.observation=("unverified",self.bot.store.clock())
                self.retry_at=self.bot.store.clock()+60
                return self.bot.texts("Gmail asked Nudge to slow down. Try a new search in a minute.")
            except ConnectorError as exc:
                self.observation=("unverified",self.bot.store.clock())
                return self.bot.texts("Gmail search couldn’t complete. "+str(exc))
            self.observation=("ok",self.bot.store.clock())
            cards=[]
            start,end=criteria.bounds(self.bot.store.tz)
            now=self.bot.store.clock()
            for row in rows[:12]:
                if not _matches(row,criteria,start,end):
                    continue
                card=classify("gmail",row,now)
                if not card:
                    continue
                if criteria.category=="research":
                    if (card["category"]=="promotion" or not re.search(
                            r"\b(?:research|fellowships?|lab)\b",row.get("title") or "",re.I)):
                        continue
                    card={**card,"category":"career"}
                elif criteria.category and card["category"]!=criteria.category:
                    continue
                cards.append((row["received_epoch"],card))
            cards.sort(key=lambda row:-row[0])
            entry={"id":token_hex(8),"made":now,"criteria":criteria,"results":cards,"partial":partial}
            self.cache[query]=entry
            while len(self.cache)>CACHE_MAX:
                self.cache.popitem(last=False)
        self.last=query
        return self.render(entry,1)

    def page(self,action):
        hit=CALLBACK.fullmatch(action) if isinstance(action,str) else None
        if hit is None:
            return self.bot.texts("That search page is unavailable. Run the search again.")
        self._clean_cache()
        for key,value in self.cache.items():
            if value["id"]==hit[1]:
                self.last=key
                return self.render(value,int(hit[2]))
        return self.bot.texts("That search preview has expired. Run the search again.")

    def render(self,entry,page):
        rows=entry["results"]
        criteria=entry["criteria"]
        pages=max(1,(len(rows)+PAGE-1)//PAGE)
        if not rows:
            text="No safe matches in the Gmail messages checked. Try different keywords or dates."
            if entry["partial"]:
                text+=" There may be more results; narrow the dates or sender."
            return self.bot.texts(text)
        if page>pages:
            return self.bot.texts("No more cached results. Narrow your search if you expected additional matches.")
        self.last_page=page
        keyboard=[]
        through=criteria.end-timedelta(days=1)
        lines=[f"🔎 Gmail history · {page}/{pages}",f"{criteria.start.isoformat()} to {through.isoformat()}"]
        offset=(page-1)*PAGE
        for idx,(stamp,card) in enumerate(rows[offset:page*PAGE],offset+1):
            lines+=["",summary_line(self.bot.store,"","gmail",card,quote=True,index=idx),
                    "Received: "+self.bot.store.display(stamp)]
            if card["url"]:
                keyboard.append([{"text":f"Open Email {idx}","url":card["url"]}])
        nav=[]
        if page>1:
            nav.append({"text":"Previous","callback_data":f'v1:h:{entry["id"]}:{page-1}'})
        if page<pages:
            nav.append({"text":"Next","callback_data":f'v1:h:{entry["id"]}:{page+1}'})
        if nav:
            keyboard.append(nav)
        if entry["partial"]:
            lines+=["","Showing a limited sample. Narrow the date or sender for more detail."]
        lines+=["","Summary uses message headers, not the email body."]
        return [("sendMessage",{"chat_id":self.bot.owner_id,"text":"\n".join(lines),
                 **({"reply_markup":{"inline_keyboard":keyboard}} if keyboard else {})},None)]
