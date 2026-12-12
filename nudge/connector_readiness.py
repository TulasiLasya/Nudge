"""One-source local readiness check and an optional status-only GET.

This is deliberately separate from the watcher/summaries: no credential refresh,
mail retrieval, application mutation, watcher configuration or private output.
"""
import argparse
import json
import re

from .connectors import ConnectorError, ConnectorNotFound, ConnectorRateLimit, Connectors
from .oauth import OAuthError, fresh_access, local_config, path_for, private_directory, read_cache

SOURCES = ("outlook", "calendar", "github")
GITHUB_REPO = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})/Nudge\Z", re.I | re.ASCII)
FINE_GRAINED = re.compile(r"github_pat_[A-Za-z0-9_]{12,256}\Z", re.ASCII)
HTTP_STATUS = re.compile(r"^(outlook|calendar|github) returned ([0-9]{3})\.")

GUIDANCE = {
    "ready_to_probe": "Local credential setup looks ready. No provider has been checked.",
    "missing_consent": "No local approval cache. Follow CONNECTORS.md on your own device.",
    "invalid_cache": "The existing local approval cache is unreadable or not owner-private.",
    "cached_access_expired": "The cached access token is expired or unavailable; this diagnostic never refreshes it.",
    "scope_not_nudge": "Configure exactly one OWNER/Nudge repository, not other repositories.",
    "missing_fine_grained_pat": "Configure a fine-grained PAT restricted to your Nudge repository locally.",
    "ready": "A metadata-only GET succeeded. This does not enable any watcher or verify every optional permission.",
    "provider_limited": "Provider asked to slow down; retry later.",
    "provider_denied": "Provider denied access. Check account, tenant consent, or the Nudge-only token scope.",
    "provider_not_found": "Resource not visible to this credential; it may be missing or access may be denied.",
    "provider_unavailable": "Could not confirm the read-only provider connection. Check connectivity or setup.",
    "unexpected_response": "Provider replied but its metadata did not match the requested source.",
}

def result(source, status, *, probed=False):
    return {"source":source, "status":status, "probed":probed, "note":GUIDANCE[status]}

def cached_access(source, values):
    path = path_for(source, values)
    try:
        with private_directory(path.parent) as directory:
            metadata = read_cache(directory, path.name)
    except FileNotFoundError:
        return None, "missing_consent"
    except (OAuthError, OSError, ValueError, RecursionError):
        return None, "invalid_cache"
    token = fresh_access(metadata, margin=0)
    return (token, "ready_to_probe") if token else (None, "cached_access_expired")

def github_scope(values):
    configured = values.get("GITHUB_REPOSITORIES", "")
    names = configured.split() if isinstance(configured, str) else []
    if len(names) != 1 or not GITHUB_REPO.fullmatch(names[0]):
        return None, None, "scope_not_nudge"
    token = values.get("GITHUB_TOKEN", "")
    if not isinstance(token, str) or not FINE_GRAINED.fullmatch(token):
        return None, None, "missing_fine_grained_pat"
    return names[0], token, "ready_to_probe"

def check(source, values, *, probe=False, connectors=None):
    """Return fixed local/probe status; never return provider content."""
    if source not in SOURCES:
        raise ValueError("Choose outlook, calendar, or github.")
    if source == "github":
        repo, token, status = github_scope(values)
    else:
        token, status = cached_access(source, values)
    if not probe or token is None:
        return result(source, status)
    # Passing a cached token explicitly prevents Connectors.get() from doing
    # an OAuth refresh. The adapter makes one read, never retries or pages.
    api = Connectors(values) if connectors is None else connectors
    try:
        if source == "outlook":
            data = api.get("outlook", "/v1.0/me/mailFolders/inbox/messages",
                           {"$top":1, "$select":"id"}, token=token, timeout=8,
                           immutable_mail_ids=True)
            matches = isinstance(data, dict) and isinstance(data.get("value"), list)
        elif source == "calendar":
            data = api.get("calendar","/calendar/v3/calendars/primary/events",
                           {"maxResults":1,"fields":"kind,items(id)"}, token=token, timeout=8)
            matches = isinstance(data, dict) and data.get("kind") == "calendar#events"
        else:
            data = api.get("github",f"/repos/{repo}",token=token,timeout=8)
            raw = data.get("full_name") if isinstance(data, dict) else None
            matches = isinstance(raw,str) and raw.casefold() == repo.casefold()
    except ConnectorRateLimit:
        return result(source,"provider_limited",probed=True)
    except ConnectorNotFound:
        return result(source,"provider_not_found",probed=True)
    except ConnectorError as exc:
        match = HTTP_STATUS.match(str(exc))
        denied = match is not None and match[1] == source and match[2] in {"401","403"}
        return result(source,"provider_denied" if denied else "provider_unavailable",probed=True)
    return result(source,"ready" if matches else "unexpected_response",probed=True)

def main(argv=None):
    parser = argparse.ArgumentParser(description="Assess one optional Nudge connector without revealing records.")
    parser.add_argument("source", choices=SOURCES)
    parser.add_argument("--probe", action="store_true",
                        help="explicitly allow one provider metadata GET with an existing local credential")
    args = parser.parse_args(argv)
    try:
        report = check(args.source,local_config(),probe=args.probe)
    except (OSError,UnicodeError,ValueError):
        report = result(args.source,"invalid_cache")
    print(json.dumps(report,sort_keys=True))
    return 0 if report["status"] in {"ready_to_probe","ready"} else 1

if __name__ == "__main__":
    raise SystemExit(main())
