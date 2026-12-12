"""Bounded read-only cloud adapters. External text is data, never instructions."""
import json
import re
from http.client import HTTPException
from datetime import datetime, timedelta, timezone
from html import unescape
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import Request, build_opener

from .gemini import NoRedirect
from .oauth import OAuthError, local_config, read_token

HOSTS = {"gmail": "gmail.googleapis.com", "calendar": "www.googleapis.com",
         "drive": "www.googleapis.com", "outlook": "graph.microsoft.com", "github": "api.github.com"}
SAFE_LINKS = {"mail.google.com", "outlook.office.com", "outlook.office365.com",
              "outlook.live.com", "github.com", "calendar.google.com",
              "drive.google.com", "docs.google.com"}
ID = r"[A-Za-z0-9_-]{1,200}"

class ConnectorError(Exception):
    """Safe to show in local UI or to the authenticated owner."""

class ConnectorRateLimit(ConnectorError):
    pass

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

    def get(self, source, path, query=None, *, token=None, binary=False, accept=None):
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
        url = "https://" + HOSTS[source] + path + ("?" + urlencode(query) if query else "")
        request = Request(url, headers=headers, method="GET")
        try:
            with self.opener.open(request, timeout=12) as response:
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
            raise ConnectorError(f"{source} returned {code}. {detail}") from None
        except (URLError, OSError, ValueError, HTTPException, RecursionError):
            raise ConnectorError(f"Unable to read {source} right now.") from None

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
