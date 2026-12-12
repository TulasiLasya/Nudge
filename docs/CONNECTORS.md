# Phase 2 read-only connectors

Each adapter can be used locally before enabling Telegram for private previews. Test one with:

    python3 -m nudge.connectors github
    python3 -m nudge.connectors gmail

No connector sends email, posts on GitHub, updates calendars, creates remote drafts, modifies files, or contacts third parties on your behalf. Excerpts are deterministic (no Gemini cost and no external mail/document content sent to Gemini by these adapters). Importance, opportunities, deadline mentions and conflicts are signals to check, not authoritative summaries or verified dates. Do not paste OAuth tokens into Telegram or any chat.

## Google (Gmail, Calendar and Drive)

1. In an eligible Google Cloud project, enable the APIs you want individually. Configure OAuth consent for your own account and add it as a test user if using external Testing. Create an OAuth client with type **Desktop app**.
2. Set **GOOGLE_CLIENT_ID** and **GOOGLE_CLIENT_SECRET** in your private local .env. Run the login commands only for the APIs you want. Open the CLI's Google URL in a browser on the same computer and confirm the displayed account/scopes.

       python3 -m nudge.oauth login gmail
       python3 -m nudge.oauth login calendar
       python3 -m nudge.oauth login drive

3. Permission slices: Gmail uses **gmail.readonly**, Calendar uses **calendar.events.readonly**, Drive uses **drive.readonly**. Gmail/Drive are restricted scopes; Google may require app verification or restrict usage, and external Testing refresh tokens may expire after seven days. Don't work around controls. Drive's grant is broader than the program's file allowlist: the code only requests file IDs you explicitly put in **DRIVE_FILE_IDS** (space-separated, up to five). Leave Drive disconnected if that scope is too broad. A future Google Picker integration could make per-file consent practical.
4. Gmail shows up to five unread subject/snippet previews; Calendar checks up to 15 primary-calendar events in the next 48 hours and flags overlapping opaque timed events; Drive previews Google Docs exports and small text records; other types show metadata. No calendar writes, cross-calendar scanning, Google Drive folder crawl, attachment download, or archived mail search. Verify actual deadlines with the originals.

Official: [Desktop OAuth / PKCE](https://developers.google.com/identity/protocols/oauth2/native-app), [Gmail scopes](https://developers.google.com/workspace/gmail/api/auth/scopes), [Calendar scopes](https://developers.google.com/workspace/calendar/api/auth), [Drive scopes](https://developers.google.com/workspace/drive/api/guides/api-specific-auth).

## Outlook (Microsoft Graph)

1. Register an app in Microsoft Entra for the account types you need. For a university account, preferably use its approved single-tenant app, put the tenant ID in **OUTLOOK_TENANT**, and check university policy. Default **common** is only suitable if your registration allows the account type. Do not bypass administrator consent or use app-only permissions.
2. Configure the **Mobile and desktop applications** public-client redirect as **http://localhost:8765/** (change both registration and **OUTLOOK_LOOPBACK_PORT** if needed). Use delegated **Mail.Read** and **offline_access**; no secret or **Mail.Send** permission is needed. Mail.ReadBasic does not supply the message body preview.
3. Set **OUTLOOK_CLIENT_ID** and run:

       python3 -m nudge.oauth login outlook
       python3 -m nudge.connectors outlook

   This reads up to five unread Inbox subject/body previews and flags importance/academic terms. It does not download attachments or attempt Outlook automation if the tenant rejects consent.

Official: [Authorization code and PKCE](https://learn.microsoft.com/en-us/entra/identity-platform/v2-oauth2-auth-code-flow), [Redirect URI restrictions](https://learn.microsoft.com/en-us/entra/identity-platform/reply-url), [Graph delegated permissions](https://learn.microsoft.com/en-us/graph/permissions-reference#mailread).

## GitHub

Configure **GITHUB_REPOSITORIES** with one to three space-separated OWNER/REPO values; the public API works without a token where it permits anonymous access. For private repositories or lower rate-limit friction, create a short-lived fine-grained PAT as **GITHUB_TOKEN**, restrict it to selected repositories, and grant only **Pull requests: Read**, **Issues: Read**, and **Checks: Read**. Organization policy may require approval. No OAuth app is needed for this PAT mode. Each repository preview includes up to two open PRs, sampled recent/open issues, up to ten review results and up to 15 check runs per PR. It is not exhaustive, is not actor-specific, and cannot access records the token cannot see. You may see base PR results even if some checks/reviews are restricted.

Official: [Pull requests](https://docs.github.com/en/rest/pulls/pulls), [Reviews](https://docs.github.com/en/rest/pulls/reviews), [Issues](https://docs.github.com/en/rest/issues/issues), [Checks](https://docs.github.com/en/rest/checks/runs).

## Cache, cadence and privacy

- OAuth cache defaults to **.nudge/oauth**. The directory must be owned by you and mode 0700; cache files are 0600, written atomically, and credentials refresh when needed. This cache isn't encrypted. Set **NUDGE_OAUTH_DIR** to a private persistent directory for separate deployments; never put it in a repository or share it alongside source.
- Enable connectors one at a time. Live data goes into Telegram only if you deliberately use the bot to request it or configure a proactive connector; use the local terminal for private mail/document content when that's inappropriate. Bot chats are not Secret Chats. Data generated by unaudited external senders is never treated as a command.
- To disconnect OAuth, revoke access in the provider's account settings and remove that provider's local cache. To disconnect GitHub, revoke the PAT and remove it from .env. The program cannot bypass revoked or expired credentials. Refreshes sharing a provider cache on one host are serialized: a waiting reader reuses the latest token instead of refreshing twice. Keep one bot worker per Telegram token and use separate, private caches across hosts. A lost or rejected token still requires your own consent.
- Prototype tests simulate all five APIs, HTTP authorization failures, private cache use, refresh and a real localhost callback with a mocked token endpoint. No user credentials or live provider accounts were accessed.
