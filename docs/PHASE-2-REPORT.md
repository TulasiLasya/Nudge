# Phase 2 candidate handoff · December 12, 2026 IST

## Implemented

- Phase 1 terminal/Gemini/SQLite functionality remains. Telegram adds owner-only private chat, command buttons, tasks, reminders, local recall, a daily briefing and quiet hours. Polling is default; optional localhost webhook requires a verified secret. Queues and notification settings survive restarts.
- Read-only Gmail/Outlook unread previews, GitHub PR/issues/checks/reviews, primary Calendar with overlap hints, and Drive excerpts for selected files. Google/Outlook OAuth login and refresh; GitHub anonymous public or scoped PAT. No remote writes. Local text drafts never send mail.
- **NUDGE_WATCH_SOURCES** explicitly enables highlights for gmail, outlook, github and/or calendar. **NUDGE_WATCH_MINUTES** sets 15–1440 minute cadence (default 60). First successful scan baselines existing highlights; new highlights are deduplicated. Email alerts omit bodies, but a title can still be private. Quiet hours hold proactive delivery. Daily briefings summarize local tasks, goals and reminders; request calendar separately with **/source calendar**. Monitoring samples bounded result sets and uses rules rather than robust semantic classification.
- Trusted opportunity manifests require explicit deadlines and evidence URLs. **/opportunities** reads configured feeds; **NUDGE_WATCH_OPPORTUNITIES=1** opts into proactive alerts. It doesn't search the open web, independently verify organizer claims or check eligibility. The first three eligible new results per scan are queued.
- Optional voice input understanding, photo/PDF/text summaries and explicit **/say** support. Media cannot trigger task actions, and is off by default.

## Verification

**75 tests passed** on Python 3.12/Linux in the cloud. These include all 32 Phase 1 tests, fake Telegram polling/rate limits, fake app providers and media, real terminal subprocesses, real loopback OAuth and webhook HTTP with simulated credentials, and real local FFmpeg PCM-to-Opus conversion. [Saved test log](TEST-RESULTS.txt). No live bot, Google/Microsoft OAuth tenant, GitHub token or paid product was used. Nothing was deployed or pushed.

## Credentials or approvals you may need

1. **Telegram:** place your existing BotFather token and numeric user ID in local .env; pair with **--identify**, then check /start, a reminder and restart. Never share the token.
2. **Gemini and media:** keep your existing local key. Confirm the selected chat, media and optional TTS models are enabled and fit your Free Tier. **/say** also needs FFmpeg. The offline bot does not need a Gemini key.
3. **Google:** create a Desktop OAuth client, enable only chosen APIs and consent to each [scope](CONNECTORS.md) separately. Drive consent may be broader than the IDs the app reads; skip it if you don't want that grant.
4. **Outlook:** use a permitted public-client Entra app with delegated Mail.Read. Your university may require admin approval. Don't bypass that restriction.
5. **GitHub:** start on one configured public repository without a PAT if allowed. For private repos or higher limits, use a read-only fine-grained PAT for selected repositories. See the exact scopes in [CONNECTORS.md](CONNECTORS.md).
6. **Always-on delivery:** choose and verify a host with persistent storage. Test polling before considering webhooks. No host or billing was activated; 24/7 at zero cost isn't guaranteed.

## Remaining work

Run the live Telegram smoke test and validate an actual host. Add live sources individually and compare each preview to its original. Broader verified opportunity discovery, semantic email/deadline prioritization, sending mail, calendar writes, and automatic voice replies are not part of this candidate. All remote writes remain disabled.
