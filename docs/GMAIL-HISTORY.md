# Historical Gmail search in Telegram

Uses the existing read-only Gmail OAuth connection. No new permissions, paid services or Gemini calls. Outlook historical search is not included; its existing watcher and previews are unchanged.

Try these in your authorized private chat:

- **Find unread internship emails from last week**
- **Summarize emails from name@example.org about schedules between 2026-12-01 and 2026-12-10**
- **Find research emails from last month**
- **Show me academic emails since 2026-12-01**
- **/mailsearch about algorithms from the past 7 days**

If you just searched, **only unread**, **include read emails**, and **more results** refine or page that recent search. A date-only follow-up such as **from last week** or **between 2026-12-01 and 2026-12-10** replaces only the dates, keeping the same sender, unread preference, and topic. An unrelated command or an invalid/failed new search ends this conversational reference. Next/Previous buttons page the same cached results. **Open Email** uses an original Gmail record link, not a URL contained in a message.

Gmail runs the native search. Dates use your Nudge timezone and a default 30 calendar days including today. “Between” includes both dates; “last week” is the previous Monday–Sunday, and “last month” the previous calendar month. “This week” begins Monday, and “this month” begins on the first; both run through today. An unread-only search excludes candidates whose current unread status could not be confirmed. Put date words in double quotes to treat them as keywords rather than receipt dates; unsupported or competing date phrases outside quotes are rejected instead of silently picking one. You can specify at most one category per query. Category matches are approximate and based on explicit subject cues. The summary lists scrubbed subjects, received dates and simple action clues from headers. It does not read or summarize email bodies, attachments, hidden thread context, or links within a message. Known authentication and private-looking items are omitted. Do not search for passwords or codes in Telegram.

Each lookup fetches at most 12 metadata candidates and displays at most four per page. If Gmail has more, narrow your dates, sender or keywords. Identical queries and cached pages are reused for five minutes while the bot process is running. A throttle pauses new historical queries briefly; the history cache remains bounded and in memory. Results do not seed the watcher, affect its cursor, create notifications/digest items or change read status. As with other direct bot replies, approved summaries are delivered through Telegram, so use Gmail directly for sensitive information.

## Live smoke test

With your existing Gmail connection, first choose a non-sensitive older message with a distinctive subject. Search for it by keyword and date, tap **Open Email**, then repeat the same search and page without fetching again. Check that the watcher was not seeded by the search. Keep the watcher separately configured for new mail. If results are surprising, compare against Gmail directly; Gmail's API search can differ from the web UI.

Natural requests also include “find and tell me what are my recent mails,” “what are my latest messages?”, and “check my inbox.” These route to Gmail before conversational AI. A request that explicitly names a different chat service is not treated as Gmail. Use “and which ones are unread?” or a supported date follow-up immediately after a search; paging uses the same cached results. Run `/gmail_status` or ask “Can you access my Gmail?” for an actual read-only profile check. It does not fetch messages, report your address, or imply that older cached results are still live.
