# Optional 24-hour test: Outlook, Calendar and GitHub

These are separate, opt-in checks. Nudge can run without all three, and this
check doesn't enable any watch schedules or authorize a connector. Run it
locally in your Nudge project, using its existing private configuration.
Keep credentials out of command arguments, chat, test reports, commits, and screenshots.

## 1. Local checks (no network)

    python3 -m nudge.connector_readiness outlook
    python3 -m nudge.connector_readiness calendar
    python3 -m nudge.connector_readiness github

The Outlook and Calendar checks read the existing private OAuth caches without
refreshing them. The GitHub check requires exactly one **OWNER/Nudge** in
**GITHUB_REPOSITORIES** and a locally stored **GITHUB_TOKEN** in the fine-grained
PAT format. Token syntax isn't proof of permission: in GitHub, verify the
token is restricted to your Nudge repository with no write permissions. Keep
other repositories and classic tokens out of this diagnostic. See
[CONNECTORS.md](CONNECTORS.md) for the existing read-only scopes and setups.

A staged Ubuntu systemd install sets **NUDGE_OAUTH_DIR** for its own processes.
To point a manual check at the same cache without disclosing any secret, use
the existing private directory:

    cd ~/.local/share/nudge/app
    NUDGE_OAUTH_DIR="$HOME/.local/state/nudge/oauth" python3 -m nudge.connector_readiness outlook

Expected **ready_to_probe** says local setup looks ready; it does not imply
any provider approved the request. **missing_consent**, **invalid_cache** and
**cached_access_expired** tell you to check your local setup separately. The
probe never refreshes a credential; if the normal connector has already
refreshed it, repeat the probe. Otherwise complete existing authorization
deliberately on your own computer. If the university tenant blocks Outlook
consent, skip that source rather than using workarounds.

## 2. Owner-run minimal provider checks (optional)

After the local check, add **--probe** for any single source you want to use:

    python3 -m nudge.connector_readiness outlook --probe
    python3 -m nudge.connector_readiness calendar --probe
    python3 -m nudge.connector_readiness github --probe

Choose only sources you intentionally connected. The expected success is
**status: ready** with **probed: true**, including when Outlook's inbox or
Calendar has no first result. The program makes one HTTPS GET and never
follows a next page. Outlook asks for an Inbox item ID only; Calendar asks for
the primary-calendar collection marker and at most one event ID; GitHub
checks only its selected Nudge repository's REST metadata. The output never
prints mailbox/calendar items, IDs, repository names, tokens, account names,
or error response bodies. It contains only the selected source name, a short
readiness status, whether a probe was attempted, and a fixed note.

**provider_denied**, **provider_not_found**, **provider_limited**,
**provider_unavailable** or **unexpected_response** means no positive read
confirmation. Don't mark that source tested, grant broader access to force a
pass, or retry repeatedly. These probes do not demonstrate GitHub PR/Checks
permissions, mailbox triage quality, event accuracy or overnight scheduling.
If a source matters, record **ready** or the status alone in your 24-hour
checklist. Verify the actual bot, reminders, and schedules separately. The
project's automated checks here only used mock responses; real service and
credential acceptance remain unverified until you run your chosen checks.

Official docs: [Microsoft Graph List messages](https://learn.microsoft.com/en-us/graph/api/user-list-messages?view=graph-rest-1.0),
[Google Calendar Events.list](https://developers.google.com/workspace/calendar/api/v3/reference/events/list),
[GitHub repository metadata](https://docs.github.com/en/rest/repos/repos#get-a-repository),
and [GitHub fine-grained token management](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/managing-your-personal-access-tokens).
