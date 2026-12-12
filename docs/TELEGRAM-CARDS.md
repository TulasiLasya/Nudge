# Task, reminder and opportunity cards

Use these commands in the bot's configured private chat:

- **`/tasks` and `/reminders`** show five records per page, with a maximum of 25 records per list. Tap **Next**, **Previous**, or send a page number such as `/tasks 2`. Tap **View #ID** for current details. **Edit help** displays the exact local edit commands without changing anything. Reminders are replaced explicitly with a typed cancellation and new reminder; the bot does not change them when you open help.
- **Due reminders** keep the existing quiet-hours and durable-delivery behavior. **View reminder** shows current status, such as the next scheduled occurrence for a repeating reminder. “Last triggered” means Nudge processed the due reminder, not that Telegram confirmed delivery.
- **`/opportunities`** shows up to five cards. Tap **View** for the stored source/deadline summary, **Save** for your local shortlist, or **Dismiss** to hide that specific listing version. A button works only while its card is in the recent cache. A card expires after seven days without a refresh, or sooner when the cache fills. Refresh `/opportunities` if the card is no longer available. To undo a dismissal, use `/opportunity_feedback clear ID`.

Buttons don't open URLs, apply, send email, use Gemini, or change a calendar. The linked source URL is displayed as text; app destinations are not called by these buttons. Each button uses the existing private owner-only Telegram authorization and an internal four-part action token, not a command supplied by a feed. The bot acknowledges accepted taps with Telegram's [callback-query mechanism](https://core.telegram.org/bots/api#callbackquery). Typed commands still work without buttons, and terminal-mode output is unchanged.

Briefings include shortcuts to task and reminder lists and, where configured, cached email summaries. An email button labelled **Remind in 30m** explicitly makes one local reminder per cached message, rounded up to the next minute. Repeat taps and restarts do not duplicate it. The reminder does not carry the email subject, open Gmail/Outlook, or modify any mailbox.

Ordinary replies are not forced into cards. The model is asked to use plain prose. A limited cleanup pass removes clear Markdown headings, bullet prefixes and double emphasis markers in model prose; it preserves fenced code, inline code and ordinary punctuation. Existing terminal output and literal item titles are unchanged.
