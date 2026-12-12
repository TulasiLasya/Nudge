"""Bounded read-only cloud adapters. External text is data, never instructions."""
import hashlib
import json
import math
import re
import time
from http.client import HTTPException
from datetime import datetime, timedelta, timezone
from email.utils import parseaddr
from html import unescape
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, quote, unquote, urlencode, urlsplit
from urllib.request import Request, build_opener

from .gemini import NoRedirect
from .oauth import OAuthError, local_config, read_token

HOSTS = {"gmail": "gmail.googleapis.com", "calendar": "www.googleapis.com",
         "drive": "www.googleapis.com", "outlook": "graph.microsoft.com", "github": "api.github.com"}
SAFE_LINKS = {"mail.google.com", "outlook.office.com", "outlook.office365.com",
              "outlook.live.com", "github.com", "calendar.google.com",
              "drive.google.com", "docs.google.com"}
ID = r"[A-Za-z0-9_-]{1,200}"
GRAPH_INBOX = "/v1.0/me/mailFolders/inbox/messages"
MAIL_METADATA_HEADERS = ("Subject", "From", "List-Id", "List-Unsubscribe", "Precedence")
MAIL_PAGE_SIZE = 25
MAIL_MAX_PAGES = 4
MAIL_MAX_ROWS = MAIL_PAGE_SIZE * MAIL_MAX_PAGES
MAIL_FETCH_BUDGET = 40
GMAIL_BASE = "/gmail/v1/users/me/messages"
GMAIL_SEARCH_LIMIT = 12
GMAIL_SEARCH_QUERY_CHARS = 240
GMAIL_SEARCH_BUDGET = 25
MAX_RECEIPT_EPOCH = 253402300798  # End of Python and provider's Gregorian range.
ADDRESS = re.compile(r"[A-Za-z0-9.!#$%&'*+/=?^_~-]{1,64}@[A-Za-z0-9.-]{1,190}\.[A-Za-z]{2,63}\Z")
LIST_ID = re.compile(r"[A-Za-z0-9.-]{1,200}\.[A-Za-z0-9.-]{1,63}\Z")
GRAPH_MAIL_ID = re.compile(r"[A-Za-z0-9_+=/-]{1,1024}\Z")

class ConnectorError(Exception):
    """Safe to show in local UI or to the authenticated owner."""

class ConnectorNotFound(ConnectorError):
    pass

class ConnectorRateLimit(ConnectorError):
    pass

class MailWindowIncomplete(ConnectorError):
    """Window could not be scanned exhaustively. Do not move its cursor."""

def clean(value, limit=450):
    if not isinstance(value, str):
        return ""
    value = unescape(re.sub(r"<[^>]{0,150}>", " ", value[:limit * 4]))
    value = re.sub(r"[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]", " ", value)
    return " ".join(value.split())[:limit]

def link(value):
    if not isinstance(value, str) or len(value) > 600 or re.search(r"[\s\x00-\x1f\x7f]", value):
        return ""
    try:
        url = urlsplit(value)
        if url.scheme == "https" and url.hostname in SAFE_LINKS and not (url.username or url.password):
            return value
    except ValueError:
        pass
    return ""

def item(ident, title, detail="", url="", when="", *, highlight=False):
    return {"id": clean(ident, 250), "title": clean(title, 180) or "(untitled)",
            "detail": clean(detail), "url": link(url), "when": clean(when, 80),
            "highlight": bool(highlight)}

def render(rows, max_chars=3000):
    if not rows:
        return "No matching records."
    parts = []
    for row in rows:
        title = ("• " + row["title"] + (" — " + row["when"] if row["when"] else ""))
        block = "\n".join(p for p in (title, row["detail"], row["url"]) if p)
        if sum(map(len, parts)) + len(parts) + len(block) > max_chars:
            break
        parts.append(block)
    return "\n".join(parts) or "Records found; preview is too long."

def rows(data, key=None):
    if key:
        data = data.get(key) if isinstance(data, dict) else None
    return [obj for obj in data if isinstance(obj, dict)] if isinstance(data, list) else []

def date(value):
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (TypeError, ValueError, AttributeError):
        return None

def permitted_id(value):
    return isinstance(value, str) and re.fullmatch(ID, value)

def strip_html(value):
    return clean(re.sub(r"<[^>]*>", " ", value), 900)

def valid_epoch(value):
    return type(value) in {int, float} and 0 <= value <= MAX_RECEIPT_EPOCH and math.isfinite(value)

def utc_iso(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat().replace("+00:00", "Z")

def safe_graph_continuation(value, original):
    if not isinstance(value, str) or len(value) > 8192 or re.search(r"[\s\x00-\x1f\x7f]", value):
        return False
    try:
        parsed = urlsplit(value)
        if not (parsed.scheme == "https" and parsed.netloc.lower() == "graph.microsoft.com"
                and not parsed.fragment and bool(parsed.query)
                and unquote(parsed.path).lower() in {GRAPH_INBOX.lower(), "/v1.0/me/mailfolders('inbox')/messages"}):
            return False
        query = parse_qs(parsed.query, keep_blank_values=True, max_num_fields=12)
        if set(query) - {"$top", "$orderby", "$filter", "$select", "$skip", "$skiptoken"}:
            return False
        if len(query.get("$select", [])) != 1 or query.get("$filter") != [original.get("$filter")]:
            return False
        # Preserve the explicit metadata projection: never expand into bodies or attachments.
        if set(query["$select"][0].split(",")) != set(original.get("$select", "").split(",")):
            return False
        top = query.get("$top")
        return top is None or (len(top) == 1 and top[0].isascii() and top[0].isdigit()
                               and len(top[0]) <= 2 and 1 <= int(top[0]) <= MAIL_PAGE_SIZE)
    except ValueError:
        return False

def mail_page(payload, key, *, allow_omitted=False):
    if not isinstance(payload, dict) or "error" in payload:
        raise MailWindowIncomplete("Mail service returned unrecognized inbox data.")
    if allow_omitted and key not in payload:
        # Gmail omits the repeated messages field on an empty result.
        return []
    items = payload.get(key)
    if not isinstance(items, list) or len(items) > MAIL_PAGE_SIZE or any(not isinstance(row, dict) for row in items):
        raise MailWindowIncomplete("Mail service returned a malformed or oversized inbox page.")
    return items

def mail_headers(advertised):
    # An ambiguous duplicate header is not a classification signal.
    attrs, dup = {}, set()
    for entry in advertised[:250]:
        name, value = entry.get("name"), entry.get("value")
        if not isinstance(name, str) or not isinstance(value, str):
            continue
        name = name.casefold()
        if name not in {"subject", "from", "list-id", "list-unsubscribe", "precedence"}:
            continue
        if name in attrs:
            dup.add(name)
        attrs[name] = value[:1024].strip()
    return {k:v for k,v in attrs.items() if k not in dup}

def mail_sender(value, display=None):
    if not isinstance(value, str) or re.search(r"[\x00-\x1f\x7f]", value):
        return "", ""
    name, addr = parseaddr(value) if display is None else (display, value)
    return clean(name,120), addr.casefold() if ADDRESS.fullmatch(addr) else ""

def original_mail_link(source, value):
    if not link(value):
        return ""
    try:
        parsed = urlsplit(value)
        whitelist = ({"mail.google.com"} if source == "gmail" else
                     {"outlook.office.com", "outlook.office365.com", "outlook.live.com"})
        if parsed.hostname not in whitelist or parsed.port is not None:
            return ""
        path = parsed.path.casefold()
        if not path.startswith(("/mail/", "/owa/")):
            return ""
        return value
    except ValueError:
        return ""

def receipt(source, ident, title, epoch, sender_name, sender_email, headers, url, *, important=False,
            promotion=False):
    raw_list = headers.get("list-id", "")
    match = re.search(r"<([^<>]+)>\s*$", raw_list)
    suffix = (match[1] if match else raw_list).strip().casefold()
    list_id = suffix if LIST_ID.fullmatch(suffix) else ""
    # Never surface or follow the unsubscribe target itself.
    unsubscribe = bool(re.search(r"<(?:https?://|mailto:)[^<>\s]+>", headers.get("list-unsubscribe", ""), re.I))
    precedence = headers.get("precedence", "").casefold()
    bulk = bool(list_id or (unsubscribe and precedence in {"bulk", "list", "junk"}))
    row = item(source + ":" + ident, title, "", original_mail_link(source, url), utc_iso(epoch),
               highlight=important or (isinstance(title, str) and is_relevant(title)))
    return dict(row, source=source, subject=row["title"], received_epoch=epoch, sender_name=sender_name,
                sender_email=sender_email, list_id=list_id, has_list_unsubscribe=unsubscribe, is_bulk=bulk,
                is_promotion=promotion, is_important=important)

def gmail_metadata_query(*, include_thread=False):
    fields = "id,internalDate,labelIds,payload(headers(name,value))"
    return {"format":"metadata", "metadataHeaders":MAIL_METADATA_HEADERS,
            "fields":fields+(",threadId" if include_thread else "")}

def gmail_receipt(data, ident, *, folder="inbox"):
    if not isinstance(data, dict) or data.get("id") != ident:
        raise MailWindowIncomplete("Gmail returned inconsistent message metadata.")
    value = data.get("internalDate")
    if (not isinstance(value, str) or not re.fullmatch(r"\d{1,15}", value, re.ASCII)
            or not valid_epoch(int(value) / 1000)):
        raise MailWindowIncomplete("Gmail message receipt timestamp is unavailable.")
    epoch = int(value) / 1000
    label_values = data.get("labelIds")
    labels = {x for x in label_values if isinstance(x, str)} if isinstance(label_values, list) else set()
    meta = mail_headers(rows(data.get("payload"), "headers"))
    sender_name, sender_email = mail_sender(meta.get("from", ""))
    thread = data.get("threadId")
    # The Gmail UI opens the thread; keep the immutable message ID for dedupe.
    destination = thread if folder == "all" and permitted_id(thread) else ident
    return receipt("gmail", ident, meta.get("subject"), epoch, sender_name, sender_email, meta,
                   f"https://mail.google.com/mail/u/0/#{folder}/{destination}",
                   important="IMPORTANT" in labels, promotion="CATEGORY_PROMOTIONS" in labels)

def draft_reply(subject, body):
    """A local draft template; no provider can write, draft, or send remotely."""
    subject, body = clean(subject, 160), clean(body, 1000)
    if not body:
        raise ConnectorError("Provide the text or points you want the reply to contain.")
    if not subject.lower().startswith("re:"):
        subject = "Re: " + subject
    return f"LOCAL DRAFT (not sent)\nSubject: {subject}\n\nHi,\n\n{body}\n\nThanks,\n[Your name]"

class Connectors:
    def __init__(self, config=None, *, opener=None, tokens=None, clock=None):
        self.config = local_config() if config is None else config
        self.opener = opener or build_opener(NoRedirect())
        self.tokens = tokens or (lambda provider: read_token(provider, self.config, self.opener))
        self.clock = clock or (lambda: datetime.now(timezone.utc))

    def fetch(self, name):
        if name not in HOSTS:
            raise ConnectorError("Use gmail, outlook, github, calendar or drive.")
        try:
            return getattr(self, "_" + name)()[:15]
        except OAuthError as exc:
            raise ConnectorError(str(exc)) from None
        except (AttributeError, KeyError, TypeError, ValueError):
            raise ConnectorError(f"{name} returned unexpected data.") from None

    def fetch_mail_since(self, source, since, until=None):
        """Read explicitly requested inbox metadata over UTC epoch seconds [since, until).

        A returned list is a complete scan of the bounded provider result, including
        an empty list. Provider or pagination errors raise; no partial list is returned.
        """
        if source not in {"gmail", "outlook"}:
            raise ConnectorError("Receipt windows are supported only for Gmail or Outlook.")
        if until is None:
            until = self.clock().timestamp()
        if not (valid_epoch(since) and valid_epoch(until) and since < until):
            raise ConnectorError("Use a non-empty receipt window in UTC epoch seconds.")
        try:
            token = self.tokens(source)
        except OAuthError as exc:
            raise ConnectorError(str(exc)) from None
        if not token:
            raise ConnectorError(f"{source} is not authenticated for receipt scanning.")
        deadline = time.monotonic() + MAIL_FETCH_BUDGET
        def read(path, query=None, **kwargs):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise MailWindowIncomplete("Mail scan budget exhausted. Retry this receipt window or shorten it.")
            return self.get(source, path, query, token=token, timeout=min(8, remaining), **kwargs)
        records = self._gmail_receipts(since, until, read) if source == "gmail" else self._outlook_receipts(since, until, read)
        return sorted(records, key=lambda row: (row["received_epoch"], row["id"]))

    def check_gmail(self):
        """Prove current authorization without retrieving or returning messages."""
        try:
            token=self.tokens("gmail")
        except OAuthError as exc:
            raise ConnectorError(str(exc)) from None
        if not token:
            raise ConnectorError("Gmail has not been authorized for this bot.")
        info=self.get("gmail","/gmail/v1/users/me/profile",{"fields":"historyId"},token=token,timeout=8)
        if (not isinstance(info,dict) or not isinstance(info.get("historyId"),str)
                or not info["historyId"].isascii() or not info["historyId"].isdigit()):
            raise ConnectorError("Gmail returned an unrecognized connection check.")
        return True

    def search_gmail(self, query):
        """Search one bounded Gmail history page from a trusted local query parser.

        Returns (metadata_rows, truncated); no body, attachment or mailbox mutation.
        This method deliberately does not change receipt-window cursors or watches.
        """
        if (not isinstance(query, str) or not query.strip()
                or len(query) > GMAIL_SEARCH_QUERY_CHARS or not query.isprintable()):
            raise ConnectorError("Gmail search needs a short printable query from the local parser.")
        try:
            token = self.tokens("gmail")
        except OAuthError as exc:
            raise ConnectorError(str(exc)) from None
        if not token:
            raise ConnectorError("Gmail is not authenticated for historical search.")
        deadline = time.monotonic() + GMAIL_SEARCH_BUDGET
        page = self.get("gmail", GMAIL_BASE, {
            "q":query.strip(), "maxResults":GMAIL_SEARCH_LIMIT, "includeSpamTrash":"false",
            "fields":"messages(id),nextPageToken",
        }, token=token, timeout=min(8, GMAIL_SEARCH_BUDGET))
        if not isinstance(page, dict) or "error" in page:
            raise ConnectorError("Gmail returned unrecognized search results.")
        matches = page.get("messages", [])
        if not isinstance(matches, list):
            raise ConnectorError("Gmail returned malformed search results.")
        truncated = len(matches) > GMAIL_SEARCH_LIMIT or "nextPageToken" in page
        selected = set()
        output = []
        for candidate in matches[:GMAIL_SEARCH_LIMIT]:
            ident = candidate.get("id") if isinstance(candidate, dict) else None
            if not permitted_id(ident):
                truncated = True
                continue
            if ident in selected:
                continue
            selected.add(ident)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                truncated = True
                break
            try:
                info = self.get("gmail", f"{GMAIL_BASE}/{ident}", gmail_metadata_query(include_thread=True),
                                token=token, timeout=min(8, remaining))
                row = gmail_receipt(info, ident, folder="all")
            except (ConnectorNotFound, MailWindowIncomplete):
                truncated = True
                continue
            # A message may have moved since the list request; don't surface trash/spam.
            labels = info.get("labelIds")
            if isinstance(labels, list) and ("SPAM" in labels or "TRASH" in labels):
                truncated = True
                continue
            # If the projection is missing or malformed, an unread-only preview
            # cannot establish whether the candidate still meets the query.
            row["is_unread"] = "UNREAD" in labels if isinstance(labels,list) else None
            output.append(row)
        output.sort(key=lambda row: (-row["received_epoch"], row["id"]))
        return output, truncated

    def get(self, source, path, query=None, *, token=None, binary=False, accept=None,
            timeout=12, continuation=None, immutable_mail_ids=False):
        if not re.fullmatch(r"/[A-Za-z0-9_./%-]+", path) or path.startswith("//"):
            raise ConnectorError("Invalid connector path.")
        if token is None:
            token = self.config.get("GITHUB_TOKEN", "") if source == "github" else self.tokens(source)
        if token and (not isinstance(token, str) or re.search(r"[\s\x00-\x1f\x7f]", token)):
            raise ConnectorError("Invalid connector token.")
        headers = {"Accept": accept or "application/json"}
        if source == "github":
            headers["Accept"] = "application/vnd.github+json"
            headers["X-GitHub-Api-Version"] = "2026-03-10"
        if token:
            headers["Authorization"] = "Bearer " + token
        if immutable_mail_ids:
            headers["Prefer"] = 'IdType="ImmutableId"'
        if continuation is not None:
            if source != "outlook" or path != GRAPH_INBOX or not safe_graph_continuation(continuation, query or {}):
                raise MailWindowIncomplete("Outlook returned an invalid inbox continuation.")
            url = continuation
        else:
            url = "https://" + HOSTS[source] + path + ("?" + urlencode(query, doseq=True) if query else "")
        request = Request(url, headers=headers, method="GET")
        try:
            with self.opener.open(request, timeout=timeout) as response:
                raw = response.read(524289)
            if len(raw) > 524288:
                raise ConnectorError(f"{source} response exceeded the preview limit.")
            return raw if binary else json.loads(raw)
        except HTTPError as exc:
            code = exc.code
            limited = code == 429 or (source == "github" and code == 403 and exc.headers and
                       (exc.headers.get("X-RateLimit-Remaining") == "0" or exc.headers.get("Retry-After")))
            exc.close()
            if limited:
                raise ConnectorRateLimit(f"{source} rate limit reached (HTTP {code}). Wait before retrying.") from None
            detail = ("Check account consent and authorized scopes." if code in (401, 403) else
                      "Check the configured repository or file ID." if code == 404 else
                      "Try again later.")
            failure = ConnectorNotFound if code == 404 else ConnectorError
            raise failure(f"{source} returned {code}. {detail}") from None
        except (URLError, OSError, ValueError, HTTPException, RecursionError):
            raise ConnectorError(f"Unable to read {source} right now.") from None

    def _gmail_receipts(self, since, until, read):
        base = "/gmail/v1/users/me/messages"
        # Gmail q granularity is whole seconds, so pad before enforcing the
        # exact half-open range with provider-provided internalDate milliseconds.
        query = {
            "labelIds":"INBOX", "maxResults":MAIL_PAGE_SIZE,
            "q":f"after:{max(0, math.floor(since)-1)} before:{math.ceil(until)+1}",
            "fields":"messages(id),nextPageToken",
        }
        ids, page_tokens = set(), set()
        for _ in range(MAIL_MAX_PAGES):
            page = read(base, query)
            for row in mail_page(page, "messages", allow_omitted=True):
                ident = row.get("id")
                if not permitted_id(ident):
                    raise MailWindowIncomplete("Gmail returned an invalid message identity.")
                ids.add(ident)
            if len(ids) > MAIL_MAX_ROWS:
                raise MailWindowIncomplete("Gmail exceeded the mail receipt row cap.")
            more = page.get("nextPageToken")
            if more is None:
                break
            if (not isinstance(more, str) or not 1 <= len(more) <= 2048
                    or not more.isascii() or re.search(r"[\s\x00-\x1f\x7f]", more) or more in page_tokens):
                raise MailWindowIncomplete("Gmail returned an invalid inbox continuation.")
            page_tokens.add(more)
            query = {**query, "pageToken":more}
        else:
            # No metadata lookup on an already-known incomplete slice.
            raise MailWindowIncomplete("Gmail exceeded the mail receipt page cap. Shorten the window.")
        output = []
        for ident in sorted(ids):
            data = read(base + "/" + ident, gmail_metadata_query())
            row = gmail_receipt(data, ident)
            if since <= row["received_epoch"] < until:
                output.append(row)
        return output

    def _outlook_receipts(self, since, until, read):
        # Keep receivedDateTime first in filter and order by the same field, per Graph.
        query = {
            "$top":MAIL_PAGE_SIZE, "$orderby":"receivedDateTime asc",
            "$filter":f"receivedDateTime ge {utc_iso(since)} and receivedDateTime lt {utc_iso(until)}",
            "$select":"id,subject,from,importance,receivedDateTime,webLink,internetMessageHeaders",
        }
        output, links, seen = [], set(), set()
        continuation = None
        for _ in range(MAIL_MAX_PAGES):
            page = read(GRAPH_INBOX, query, continuation=continuation, immutable_mail_ids=True)
            for data in mail_page(page, "value"):
                ident = data.get("id")
                if not isinstance(ident, str) or not GRAPH_MAIL_ID.fullmatch(ident):
                    raise MailWindowIncomplete("Outlook returned an invalid message identity.")
                received = date(data.get("receivedDateTime"))
                if received is None or received.tzinfo is None:
                    raise MailWindowIncomplete("Outlook message receipt timestamp is unavailable.")
                try:
                    epoch = received.timestamp()
                except (OverflowError, ValueError, OSError):
                    raise MailWindowIncomplete("Outlook message receipt timestamp is invalid.") from None
                if not valid_epoch(epoch):
                    raise MailWindowIncomplete("Outlook message receipt timestamp is invalid.")
                if ident in seen:
                    continue
                seen.add(ident)
                if len(seen) > MAIL_MAX_ROWS:
                    raise MailWindowIncomplete("Outlook exceeded the mail receipt row cap.")
                if not since <= epoch < until:
                    continue
                sender_obj = data.get("from")
                addr = sender_obj.get("emailAddress") if isinstance(sender_obj, dict) else None
                addr = addr if isinstance(addr, dict) else {}
                meta = mail_headers(rows(data, "internetMessageHeaders"))
                sender_name, sender_email = mail_sender(addr.get("address"), addr.get("name"))
                output.append(receipt("outlook", hashlib.sha256(ident.encode()).hexdigest(), data.get("subject"),
                                      epoch, sender_name, sender_email, meta, data.get("webLink"),
                                      important=data.get("importance") == "high"))
            continuation = page.get("@odata.nextLink")
            if continuation is None:
                return output
            if not safe_graph_continuation(continuation, query) or continuation in links:
                raise MailWindowIncomplete("Outlook returned an invalid inbox continuation.")
            links.add(continuation)
        raise MailWindowIncomplete("Outlook exceeded the mail receipt page cap. Shorten the window.")

    def _gmail(self):
        token = self.tokens("gmail")
        base = "/gmail/v1/users/me/messages"
        listing = self.get("gmail", base, {"labelIds": "UNREAD", "maxResults": 5,
                                             "fields": "messages(id)"}, token=token)
        result = []
        for msg in rows(listing, "messages")[:5]:
            ident = msg.get("id")
            if not permitted_id(ident):
                continue
            info = self.get("gmail", base + "/" + ident, {"format": "full",
                "fields": "id,snippet,internalDate,labelIds,payload(headers)"}, token=token)
            title = next((h.get("value") for h in rows(info.get("payload", {}), "headers")
                          if h.get("name", "").lower() == "subject"), "")
            try:
                stamp = datetime.fromtimestamp(float(info.get("internalDate")) / 1000,
                                               timezone.utc).date().isoformat()
            except (ValueError, TypeError, OverflowError, OSError):
                stamp = ""
            detail = info.get("snippet", "")
            flagged = "IMPORTANT" in info.get("labelIds", []) or is_relevant(f"{title} {detail}")
            result.append(item("gmail:" + ident, title, detail,
                               "https://mail.google.com/mail/u/0/#inbox/" + ident, stamp,
                               highlight=flagged))
        return result

    def _outlook(self):
        listing = self.get("outlook", "/v1.0/me/mailFolders/inbox/messages", {
            "$top": 5, "$select": "id,subject,bodyPreview,importance,receivedDateTime,webLink",
            "$filter": "isRead eq false"})
        return [item("outlook:" + msg["id"], msg.get("subject"), msg.get("bodyPreview"),
                     msg.get("webLink"), (msg.get("receivedDateTime") or "")[:10],
                     highlight=msg.get("importance") == "high" or
                     is_relevant(f"{msg.get('subject')} {msg.get('bodyPreview')}"))
                for msg in rows(listing, "value")[:5] if isinstance(msg.get("id"), str)]

    def _github(self):
        repositories = list(dict.fromkeys(self.config.get("GITHUB_REPOSITORIES", "").split()))
        if not repositories or len(repositories) > 3 or any(
                not re.fullmatch(r"[\w.-]{1,80}/[\w.-]{1,100}", repo, re.ASCII)
                or any(p in {".", ".."} for p in repo.split("/")) for repo in repositories):
            raise ConnectorError("Set GITHUB_REPOSITORIES to 1–3 space-separated OWNER/REPO values.")
        result = []
        for repo in repositories:
            base = "/repos/" + repo
            pulls = self.get("github", base + "/pulls", {"state": "open", "per_page": 2})
            for pr in rows(pulls)[:2]:
                no, head = pr.get("number"), pr.get("head")
                if type(no) is not int or no < 1:
                    continue
                detail = "Open pull request"
                changed = pr.get("updated_at")
                signature = str(changed)
                highlight = False
                try:
                    reviews = self.get("github", f"{base}/pulls/{no}/reviews", {"per_page": 10})
                    reviews = rows(reviews)
                    if reviews:
                        states = sorted({review.get("state", "") for review in reviews} - {"", "PENDING"})
                        if states:
                            detail += "; review states (first page): " + ", ".join(states)
                        highlight = any(review.get("state") in {"CHANGES_REQUESTED", "COMMENTED"}
                                        for review in reviews)
                        signature += repr([(r.get("id"), r.get("state")) for r in reviews])
                    sha = head.get("sha") if isinstance(head, dict) else None
                    if isinstance(sha, str) and re.fullmatch(r"[a-f0-9]{40,64}", sha):
                        checks = rows(self.get("github", f"{base}/commits/{sha}/check-runs",
                                               {"per_page": 15}), "check_runs")
                        failed = [clean(c.get("name"), 70) for c in checks if c.get("conclusion")
                                  in {"failure", "timed_out", "action_required", "startup_failure"}]
                        if failed:
                            detail += "; failed checks: " + ", ".join(failed[:4])
                            highlight = True
                        signature += repr((sha, failed))
                except ConnectorRateLimit:
                    raise
                except ConnectorError:
                    detail += "; review/check details incomplete or inaccessible"
                import hashlib
                key = hashlib.sha256(signature.encode()).hexdigest()[:16]
                result.append(item(f"github:{repo}:pr:{no}:{key}", f"{repo} #{no}: {pr.get('title','')}",
                                   detail, pr.get("html_url"), changed, highlight=highlight))
            issues = self.get("github", base + "/issues", {"state": "open", "per_page": 5})
            for entry in [i for i in rows(issues) if "pull_request" not in i][:2]:
                result.append(item(f"github:{repo}:issue:{entry.get('number')}:{entry.get('updated_at')}",
                                   f"{repo} issue #{entry.get('number')}: {entry.get('title','')}",
                                   "Open issue", entry.get("html_url"), entry.get("updated_at")))
        return result

    def _calendar(self):
        now = self.clock()
        start, end = now.isoformat(), (now + timedelta(days=2)).isoformat()
        listing = self.get("calendar", "/calendar/v3/calendars/primary/events", {
            "timeMin": start, "timeMax": end, "maxResults": 15, "singleEvents": "true",
            "orderBy": "startTime", "fields": "items(id,summary,htmlLink,start,end,status,transparency)"})
        entries = rows(listing, "items")[:15]
        result = []
        for i, event in enumerate(entries):
            begins, ends = event.get("start", {}), event.get("end", {})
            start_a, end_a = date(begins.get("dateTime")), date(ends.get("dateTime"))
            overlaps = []
            if start_a and end_a and start_a.tzinfo and end_a.tzinfo and event.get("transparency") != "transparent":
                for j, other in enumerate(entries):
                    if i == j or other.get("transparency") == "transparent" or other.get("status") == "cancelled":
                        continue
                    start_b, end_b = date(other.get("start", {}).get("dateTime")), date(other.get("end", {}).get("dateTime"))
                    if start_b and end_b and start_b.tzinfo and end_b.tzinfo and start_a < end_b and start_b < end_a:
                        overlaps.append(clean(other.get("summary"), 65))
            detail = "Possible conflict: " + ", ".join(overlaps[:3]) if overlaps else "Upcoming calendar event"
            record = item("calendar:" + str(event.get("id", "")) + ":" + (begins.get("dateTime") or begins.get("date") or ""),
                          event.get("summary"), detail, event.get("htmlLink"),
                          begins.get("dateTime") or begins.get("date"), highlight=bool(overlaps))
            if (start_a and end_a and start_a.utcoffset() is not None and end_a.utcoffset() is not None
                    and start_a < end_a and event.get("transparency") != "transparent"
                    and event.get("status") != "cancelled"):
                record["busy_start"] = start_a.isoformat()
                record["busy_end"] = end_a.isoformat()
            if event.get("status") != "cancelled":
                result.append(record)
        return result

    def _drive(self):
        ids = list(dict.fromkeys(self.config.get("DRIVE_FILE_IDS", "").split()))
        if not ids:
            raise ConnectorError("Set DRIVE_FILE_IDS to selected document IDs before requesting a preview.")
        if len(ids) > 5 or any(not permitted_id(value) for value in ids):
            raise ConnectorError("Use up to 5 space-separated Drive file IDs.")
        token = self.tokens("drive")
        result = []
        for ident in ids:
            base = "/drive/v3/files/" + quote(ident)
            data = self.get("drive", base, {"fields": "id,name,mimeType,webViewLink,modifiedTime,size"},
                            token=token)
            detail = "Metadata only; this file type has no text preview."
            kind = data.get("mimeType")
            if kind == "application/vnd.google-apps.document":
                blob = self.get("drive", base + "/export", {"mimeType":"text/plain"}, token=token,
                                binary=True, accept="text/plain")
                detail = "Text preview: " + strip_html(blob.decode("utf-8", errors="replace")[:2000])
            elif kind == "text/plain":
                if str(data.get("size", "")).isdigit() and int(data["size"]) <= 524288:
                    blob = self.get("drive", base, {"alt":"media"}, token=token, binary=True,
                                    accept="text/plain")
                    detail = "Text preview: " + strip_html(blob.decode("utf-8", errors="replace")[:2000])
            result.append(item("drive:" + ident, data.get("name"), detail,
                               data.get("webViewLink"), data.get("modifiedTime")))
        return result

def is_relevant(text):
    return bool(re.search(r"\b(deadline|exam(?:ination)?|reschedul\w*|opportunit\w*|"
                          r"scholarship|internship|application closes|time-sensitive|placement)\b",
                          text, re.I))

def main():
    import argparse
    parser = argparse.ArgumentParser(description="Preview one configured read-only connector")
    parser.add_argument("source", choices=list(HOSTS))
    args = parser.parse_args()
    try:
        print(render(Connectors().fetch(args.source)))
    except ConnectorError as exc:
        parser.exit(1, str(exc) + "\n")

if __name__ == "__main__":
    main()
