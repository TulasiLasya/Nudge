# Read-only email triage for Telegram

Gmail and Outlook monitoring is opt-in and uses the existing OAuth connections. This feature does not send, delete, archive, label, mark messages read, sync attachments or make an AI request. Do not paste tokens into Telegram or commit them. Voice and media are unaffected.

1. Use the provider setup in [CONNECTORS.md](CONNECTORS.md) and validate locally. Existing OAuth refresh in the private token cache is reused wherever the account grants it; if your provider or university blocks refresh/consent, sign in yourself or leave that source disabled. No additional mailbox scopes are required.
2. In your private Nudge environment file, choose the providers and a digest time:
   ```dotenv
   NUDGE_EMAIL_SOURCES=gmail,outlook
   NUDGE_EMAIL_DIGEST_TIME=08:30
   NUDGE_WATCH_MINUTES=15
   ```
   Time is in your Nudge timezone. Use `off` for the digest time if you do not want a daily push. Leave sources blank to turn monitoring off. A source in this list is not polled again by the older generic watcher.
3. Restart the one existing Telegram process, send `/start` if needed, then use `/email` after the next poll. The first poll establishes a starting cursor without sending or processing already received mail. New inbox messages after that time are checked on the configured poll interval, not by a provider webhook. Use a new, synthetic non-sensitive message to try it. `/email 2` through `/email 5` shows additional cached results. Use Next page for additional cached summaries. The **Open Gmail/Outlook** buttons appear only in the on-demand summaries and use vetted provider-record links; they do not click a link inside an email. Pushes only link back to local summaries.
4. Use `/email_priority ID high|normal|mute` from one of the cached summaries to change local ranking for that sender. Nudge stores a limited sender fingerprint and your explicit preference, not a learned identity. This does not change mailbox state, make a sender trusted, or make a message urgent. Maintain interests, skills, career goals and preferences separately in `/profile`; the classifier uses those locally.

## What makes it to your phone

- Deterministic rules look at metadata for academic/course/faculty notices, careers and research, open source, clubs and personal commitments. Newsletter and promotional indicators lower priority. This is not sender authentication, phishing detection, or proof that an opportunity is genuine. No message body, attachments or raw sender address is forwarded or cached by the new watcher.
- New urgent notices are capped at two per day across providers and require a recent message and a recognized, near-term explicit cutoff with action evidence. A deadline without a precise cutoff, or an email that only sounds urgent, does not qualify. Urgent mentions found during quiet hours go into the digest instead. Ordinary relevant items are grouped into one daily digest, ordered by priority, with up to five items. Push notifications use categories/actions, not quoted subject lines. `/email` on demand may show scrubbed subject lines. Known authentication and account-security signals are excluded from modern and legacy Telegram email previews; this is conservative and may omit legitimate mail.
- Mail is fetched in bounded receipt windows with a short overlap for delayed results. Durable IDs prevent reclassification on restart. If a provider reports an incomplete window, Nudge tries smaller windows without jumping past them. A sustained burst can delay a scan, and the 48-hour catch-up limit, provider folder rules and publication delays mean this is not a complete archive. The local cache retains at most 1,800 records for up to seven days during scans and exposes only sanitized summaries. Date changes and access changes should be checked in the original conversation.

Automated tests use fake messages and mocks. No live access, email delivery or paid API is needed for this feature.

## Change notification preferences in Telegram

- `/email_settings mode smart` (default) allows qualifying alerts plus your digest. `mode digest` queues no new urgent pushes; it cancels unsent queued urgent notices and makes those summaries available to the digest again. `mode off` stops pushes and clears unsent email notifications, but continues building your private cache. To stop reading the inbox altogether, remove that provider from `NUDGE_EMAIL_SOURCES` and restart. A notification already in flight cannot be recalled.
- `/email_settings focus academic,career` moves those categories up in the cached list and digest. Other categories remain available. Use `focus all` to remove the boost. Sender feedback also adjusts ranking but does not by itself make a message urgent. Where several new messages from the same inbox qualify for urgent notice in a check, Nudge orders them by your ranking first, then the stated cutoff.
- `/email_settings digest 3` limits future digests to three items (choose 1–5). `/email_status` reports when each enabled inbox last checked, whether it needs to retry, and whether its receipt window was incomplete. The status contains no source error text, mail contents or credential.
- Very busy receipt windows are narrowed over successive checks. Each poll bounds the number of split attempts; an incomplete or failed check does not move the cursor past the missing interval. As with earlier versions, catch-up beyond 48 hours is intentionally not exhaustive.
