# Edit a task in Telegram

1. Open /tasks, view the task and tap **Edit task**, or send `/edit task 2`.
2. Nudge shows the current title and asks for the new one. A bare number such as `1` is not a new title or a task selection; Nudge keeps asking about task #2. Nothing is saved yet.
3. Type the title. To set a due date in the same edit, append ` | YYYY-MM-DDTHH:MM` (your configured timezone) or ` | clear` to remove it. Without a due-date field the old due date is kept.
4. Check the task ID, old title, new title and due date. Tap **Confirm update** to commit or **Cancel edit** to keep the saved task as-is. A textual “yes” doesn’t confirm a task edit. Repeat taps, replaced drafts and stale edits cannot overwrite other changes.
5. The successful confirmation shows the value that SQLite actually stored after the edit. /tasks reads the saved data again. If the change cannot be verified and committed, Nudge says no edit was made.

Before this fix, `/edit task 2` fell into a one-line command parser with no title. The error didn't open any edit session, so the following “1” went to ordinary conversation. A model could falsely say a task was updated even though no write took place. The new edit flow never calls Gemini; obvious unverified task/reminder success claims from Telegram model prose are suppressed as a separate safeguard. The confirmation card and local task list are authoritative.

Drafts expire after half an hour and may survive bot restart until then. The scope is a single Telegram owner and local task store. Goal edits and exact one-line terminal commands retain their existing interfaces; voice and media are unchanged.
