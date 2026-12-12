"""Bounded feeds for official/user-trusted opportunities; no crawling or model tools."""
import hashlib
import http.client
import ipaddress
import json
import re
import socket
import ssl
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import format_datetime, parsedate_to_datetime
from urllib.error import HTTPError
from urllib.parse import urlsplit, urlunsplit
from urllib.request import HTTPSHandler, ProxyHandler, Request, build_opener

from .discovery import FOSS_EVENTS, has_phrase, key, parse_foss_atom, phrases
from .gemini import NoRedirect
from .program_discovery import ATCODER_CONTESTS, GSOC_TIMELINE, parse_atcoder, parse_gsoc
from .research_calls import CMI, ICTS, parse_cmi, parse_icts
from .student_discovery import MLH, NSP, parse_mlh, parse_nsp

CATEGORIES = frozenset({"internship", "hackathon", "open-source", "scholarship", "contest", "student research"})
BUILT_INS = {
    "foss": (FOSS_EVENTS, "application/atom+xml", parse_foss_atom),
    "gsoc": (GSOC_TIMELINE, "text/html", parse_gsoc),
    "atcoder": (ATCODER_CONTESTS, "text/html", parse_atcoder),
    "cmi": (CMI, "text/html", parse_cmi),
    "icts": (ICTS, "text/html", parse_icts),
    "mlh": (MLH, "text/html", parse_mlh),
    "nsp": (NSP, "text/html", parse_nsp),
}
MAX_FEEDS = 3
MAX_BYTES = 128 * 1024
# These two exact official pages include source-supplied layout and metadata.
# Retain the tighter cap for every other feed, including custom manifests.
BUILT_IN_LARGE = {MLH: 384 * 1024, NSP: 384 * 1024}
MAX_ITEM_AGE_DAYS = 366
FRESH_SECONDS = 300
RETRY_SECONDS = 60
MAX_RETRY_SECONDS = 86400
ETAG = re.compile(r'(?:W/)?"[\x21\x23-\x7e]{0,160}"\Z')
HOST = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{1,61}\Z")
UNSAFE = re.compile(r"[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")
DEADLINE = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d(?::\d\d)?(?:Z|[+-]\d\d:\d\d)\Z")

class FeedError(Exception):
    """Sanitized error; never contains fetched text or credential-like URLs."""

class FeedRetry(FeedError):
    def __init__(self, retry_seconds):
        super().__init__("Public source temporarily unavailable.")
        self.retry_seconds = retry_seconds


@dataclass(frozen=True)
class CachedSource:
    raw: bytes | None = None
    validators: tuple[tuple[str, str], ...] = ()
    fresh_until: float = 0
    retry_at: float = 0


def _http_date(value):
    if not isinstance(value, str) or not 1 <= len(value) <= 80 or UNSAFE.search(value):
        return None
    try:
        result = parsedate_to_datetime(value)
        return result.astimezone(timezone.utc) if result.tzinfo else None
    except (ValueError, TypeError, OverflowError, AttributeError):
        return None


def _conditional_headers(headers):
    headers = headers or {}
    validators = []
    tag = headers.get("ETag")
    if isinstance(tag, str) and len(tag) <= 164 and ETAG.fullmatch(tag):
        validators.append(("If-None-Match", tag))
    modified = _http_date(headers.get("Last-Modified"))
    if modified is not None:
        validators.append(("If-Modified-Since", format_datetime(modified, usegmt=True)))
    return tuple(validators)


def _retry_after(headers):
    value = (headers or {}).get("Retry-After")
    if not isinstance(value, str) or len(value) > 80 or UNSAFE.search(value):
        return RETRY_SECONDS
    value = value.strip()
    if re.fullmatch(r"[0-9]{1,8}", value):
        seconds = int(value)
    else:
        stamp = _http_date(value)
        seconds = stamp.timestamp() - time.time() if stamp is not None else RETRY_SECONDS
    return max(RETRY_SECONDS, min(MAX_RETRY_SECONDS, seconds))


def endpoint(value):
    """Exact, uncredentialed HTTPS URI on a public-looking named host."""
    if not isinstance(value, str) or not value or len(value) > 400 or UNSAFE.search(value):
        raise ValueError("Invalid opportunity URL.")
    url = urlsplit(value)
    host = url.hostname or ""
    if (url.scheme != "https" or not HOST.fullmatch(host) or url.netloc != host
            or url.query or url.fragment or "\\" in value or " " in value
            or host.endswith((".internal", ".local", ".localhost", ".test", ".example"))
            or any(p in {".", ".."} for p in url.path.split("/"))):
        raise ValueError("Opportunity URLs must be exact HTTPS links without a port, query or credentials.")
    return urlunsplit(("https", host, url.path or "/", "", "")), host

def resolve_public(host, port):
    answers = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    if not answers or any(not ipaddress.ip_address(info[4][0]).is_global for info in answers):
        raise FeedError("Feed did not resolve to a public endpoint.")
    return answers

def pinned_connection(address, timeout=None, source_address=None):
    # Connect to the validated numeric address from this exact DNS lookup.
    # HTTPSConnection still verifies TLS against the original DNS hostname.
    host, port = address
    for family, socktype, proto, _, sockaddr in resolve_public(host, port):
        sock = socket.socket(family, socktype, proto)
        try:
            sock.settimeout(timeout)
            if source_address is not None:
                sock.bind(source_address)
            sock.connect(sockaddr)
            return sock
        except OSError:
            sock.close()
    raise OSError("Unable to connect to the configured feed.")

class PublicHTTPS(HTTPSHandler):
    def https_open(self, req):
        def connection(host, **kwargs):
            client = http.client.HTTPSConnection(host, context=ssl.create_default_context(), **kwargs)
            client._create_connection = pinned_connection
            return client
        return self.do_open(connection, req)

def csv(value):
    return tuple(x.strip() for x in value.split(",") if x.strip())

class OpportunityFeed:
    def __init__(self, feeds=(), *, app_hosts=(), opener=None, check_host=None,
                 discovery=False, sources=(), topics=()):
        self.feeds = tuple(dict.fromkeys(endpoint(f)[0] for f in feeds))
        if len(self.feeds) > MAX_FEEDS:
            raise ValueError(f"Configure no more than {MAX_FEEDS} opportunity feeds.")
        names = tuple(dict.fromkeys((("foss",) if discovery else ()) + tuple(sources)))
        if set(names) - BUILT_INS.keys():
            raise ValueError("NUDGE_DISCOVERY_SOURCES accepts "+", ".join(BUILT_INS)+".")
        self.sources = {BUILT_INS[name][0]: BUILT_INS[name][1:] for name in names}
        self.topics = phrases(topics)
        self._source_locks = {url: threading.Lock() for url in self.sources}
        self._cache = {}
        # Do not let built-in HTML sources broaden trusted manifest link hosts.
        self.allowed = {endpoint(f)[1] for f in self.feeds}
        if FOSS_EVENTS in self.sources:
            self.allowed.add(endpoint(FOSS_EVENTS)[1])
        self.allowed.update(endpoint("https://" + h)[1] for h in app_hosts)
        self.feeds = tuple(dict.fromkeys(self.feeds + tuple(self.sources)))
        self.opener = opener or build_opener(ProxyHandler({}), PublicHTTPS(), NoRedirect())
        self.check_host = check_host
        self.errors = 0
        self.source_status = ()

    @classmethod
    def from_config(cls, config, opener=None, check_host=None):
        discovery = config.get("NUDGE_DISCOVERY_FOSS", "0")
        if discovery not in {"0", "1"}:
            raise ValueError("NUDGE_DISCOVERY_FOSS must be 0 or 1.")
        return cls(csv(config.get("NUDGE_OPPORTUNITY_FEEDS", "")),
                   discovery=discovery == "1",
                   sources=csv(config.get("NUDGE_DISCOVERY_SOURCES", "")),
                   topics=csv(config.get("NUDGE_OPPORTUNITY_TOPICS", "")),
                   app_hosts=csv(config.get("NUDGE_OPPORTUNITY_HOSTS", "")),
                   opener=opener, check_host=check_host)

    def _download(self, url, accept, validators=()):
        host = endpoint(url)[1]
        if self.check_host is not None and not self.check_host(host):
            raise FeedError("Feed did not resolve to a public endpoint.")
        headers = {"Accept": accept, "User-Agent": "Nudge-OpportunityFeed/1"}
        if accept == "text/html":
            headers["Accept-Language"] = "en-US,en;q=0.9"
        headers.update(validators)
        request = Request(url, headers=headers)
        cap = BUILT_IN_LARGE.get(url, MAX_BYTES) if url in self.sources else MAX_BYTES
        try:
            with self.opener.open(request, timeout=6) as response:
                if response.geturl() != url:
                    raise FeedError("Redirected opportunity feed.")
                if getattr(response, "status", None) == 304:
                    if not validators:
                        raise FeedError("Unexpected conditional response.")
                    return None, validators
                raw = response.read(cap + 1)
                new = _conditional_headers(getattr(response, "headers", None)) if url in self.sources else ()
        except HTTPError as err:
            try:
                if err.geturl() != url:
                    raise FeedError("Redirected opportunity feed.") from None
                if err.code == 304 and validators:
                    return None, validators
                if err.code in (429,503):
                    raise FeedRetry(_retry_after(err.headers)) from None
                raise FeedError("Public source returned an HTTP error.") from None
            finally:
                err.close()
        if len(raw) > cap:
            raise FeedError("Opportunity feed exceeded the size cap.")
        return raw, new

    def _get(self, url):
        raw, _ = self._download(url, "application/json")
        value = json.loads(raw)
        if not isinstance(value, dict) or not isinstance(value.get("items"), list):
            raise FeedError("Opportunity feed had an invalid shape.")
        return value["items"]

    def _discover(self, url, now):
        # Only refresh the selected source under its own lock. Another command
        # can read independent cached sources without holding a global I/O lock.
        accept, parse = self.sources[url]
        with self._source_locks[url]:
            cached = self._cache.get(url, CachedSource())
            instant = time.monotonic()
            if instant < cached.retry_at:
                raise FeedError("Recent public discovery check failed.")
            if cached.raw is not None and instant < cached.fresh_until:
                return parse(cached.raw, endpoint, now)
            try:
                raw, validators = self._download(url, accept, cached.validators)
                if raw is None:
                    raw = cached.raw
                # Validate a new body before marking it fresh. A previous body
                # is never shown for a failed refresh, only after an explicit 304.
                result = parse(raw, endpoint, now)
            except (OSError, ValueError, RecursionError, FeedError, http.client.HTTPException) as err:
                retry = err.retry_seconds if isinstance(err, FeedRetry) else RETRY_SECONDS
                self._cache[url] = CachedSource(cached.raw, cached.validators, retry_at=time.monotonic()+retry)
                raise
            self._cache[url] = CachedSource(raw, validators, fresh_until=time.monotonic()+FRESH_SECONDS)
            return result

    def _item(self, raw, source, now):
        if not isinstance(raw, dict):
            return None
        title, cat, stamp = (raw.get(k) for k in ("title", "category", "deadline"))
        if (not isinstance(title, str) or not 3 <= len(title.strip()) <= 160
                or UNSAFE.search(title) or not isinstance(cat, str) or cat not in CATEGORIES
                or not isinstance(stamp, str) or not DEADLINE.fullmatch(stamp)):
            return None
        try:
            url, host = endpoint(raw.get("url"))
            evidence, ehost = endpoint(raw.get("evidence_url"))
            instant = datetime.fromisoformat(stamp).astimezone(timezone.utc)
        except (ValueError, OverflowError):
            return None
        if (host not in self.allowed or ehost not in self.allowed
                or instant <= now or (instant - now).total_seconds() > MAX_ITEM_AGE_DAYS * 86400):
            return None
        due = instant.isoformat(timespec="seconds")
        # One alert per canonical application URL per deadline. A new deadline
        # is a deliberate new version; title edits do not resend it.
        ident = hashlib.sha256(f"{url}\n{due}".encode()).hexdigest()[:24]
        return {"id": ident, "title": " ".join(title.split()), "category": cat,
                "deadline": due, "url": url, "source": source, "evidence_url": evidence}

    def fetch(self, now=None, *, topics=None):
        now = now or datetime.now(timezone.utc)
        if now.tzinfo is None:
            raise ValueError("Use a timezone-aware datetime.")
        topics = self.topics if topics is None else phrases(topics)
        results = {}
        errors = 0
        outcome=[]
        label={row[0]:name for name,row in BUILT_INS.items()}
        for pos,feed in enumerate(self.feeds,1):
            source=label.get(feed,f"manifest {pos}") if feed in self.sources else f"manifest {pos}"
            try:
                if feed in self.sources:
                    found = self._discover(feed, now)
                else:
                    found = [self._item(raw, feed, now) for raw in self._get(feed)[:100]]
            except (OSError, ValueError, RecursionError, FeedError, http.client.HTTPException):
                errors += 1
                outcome.append((source,None))
                continue
            outcome.append((source,sum(item is not None for item in found)))
            for item in found:
                if item is None:
                    continue
                if topics:
                    words = key(item.get("search", f'{item["title"]} {item["category"]}'))
                    if not any(has_phrase(topic, words) for topic in topics):
                        continue
                results.setdefault(item["id"], item)
        self.errors = errors
        self.source_status = tuple(outcome)
        return sorted(results.values(), key=lambda item: (
            not item["deadline"], item["deadline"] or item.get("deadline_date") or item.get("starts") or "", item["id"]))[:25]


def main(argv=None):
    """Check configured public sources from the target host without Telegram."""
    import argparse
    from .__main__ import config
    parser = argparse.ArgumentParser(description="Check configured public opportunity sources")
    parser.add_argument("--details",action="store_true",help="show results by source without printing feed URLs")
    args=parser.parse_args(argv)
    try:
        feed = OpportunityFeed.from_config(config())
        if not feed.feeds:
            print("No discovery sources configured. Try NUDGE_DISCOVERY_SOURCES=foss,gsoc,atcoder.")
            return 2
        records = feed.fetch(topics=())
    except (OSError, ValueError):
        print("Invalid or unreadable discovery configuration. See docs/PROACTIVE-DISCOVERY.md.")
        return 2
    if args.details:
        for name,count in feed.source_status:
            detail="could not check" if count is None else f"parsed; {count} upcoming records"
            print(f"{name}: {detail}")
    checked = len(feed.feeds)-feed.errors
    print(f"Sources reachable and parsed: {checked}/{len(feed.feeds)}; upcoming records: {len(records)}.")
    return 1 if feed.errors else 0

if __name__ == "__main__":
    raise SystemExit(main())
