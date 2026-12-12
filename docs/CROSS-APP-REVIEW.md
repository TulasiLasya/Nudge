# Cross-app deadline review

In your configured private Telegram bot:

- **/review** (also **/deadlines**) shows dated local tasks that are still open. This form calls no external app.
- **/review gmail outlook** requests bounded unread previews from those two apps and relates possible deadline mentions to your open tasks. Pass at most two names from **gmail**, **outlook**, **github**, **calendar**, and **drive**. Set up those apps first: see [CONNECTORS.md](CONNECTORS.md). Use **/source NAME** for the source's normal preview or to troubleshoot consent.
- A card can show a date explicitly stated near deadline wording, a possible match to an open task, a provider highlight, and a link to the original record when it passes the provider-link checks. The review omits source snippets and links embedded in source text.
- This command doesn't create, change, send or schedule anything in connected apps. It does not change tasks/reminders, read saved memories by default, make Gemini calls, or enable periodic watches. Existing Telegram queue logs may contain the report as part of normal bot delivery. Report titles and task names are shared with Telegram, so use the existing local connector preview instead for sensitive source records.

## What to check before acting

Always open the original announcement or thread for the actual deadline, time, timezone, eligibility and any later corrections. The parser only suggests dates with a year in ISO or English month-name form near explicit deadline words; it suppresses relative/slashed, tentative, rescheduled and competing dates. Gmail and Outlook receipt timestamps, Drive modification timestamps and Calendar event starts are not treated as deadlines. A task match needs overlapping distinctive terms or a course-style identifier and never overwrites your own due date. Ambiguous equal matches are omitted.

The preview checks up to 25 open tasks, lists up to five with dates, reads each selected adapter once, considers at most 15 items per app and displays at most four matching cards. Apps still have their own narrower limits and permissions; mail previews and GitHub pages are not exhaustively searched. A missing card or unavailable app means nothing was found in the accessible sample, not that no deadline exists. No private app credentials were used to test this increment.


Optional: `/review gmail --memory` checks up to 50 recent explicitly saved local memories for a unique exact match to a selected item's title after normalizing words. This does not send notes to any provider, print note contents, or learn a preference. Without the flag, review does not read memories. Use `/agenda` for busy-time overlaps and verify any date before creating a reminder.


When fetched previews uniquely match the same open task, the review compares explicit future dates and flags discrepancies between sources or against the local due date. Different dates may refer to different steps. It does not choose a correct date, fetch additional items, or change the task.
