# Natural tasks and reminders in Telegram

These flows work without Gemini:

- **I have to do 10 aptitude questions on arrangements.** Nudge offers to save that as a task. It does not assume you want a task or save anything from the first message. Confirm on the inline card. When Gemini is configured, an applicable task can also offer **Help me practice**; that choice asks for practice and saves no task.
- **Actually, make it 15.** If that task has exactly one number and the proposal is still open, Nudge updates the proposal, not the database task. Old buttons no longer apply. A phrase with several numbers needs your clarification.
- **Remind me about that in 30 minutes.** Nudge uses the pending item or last recently confirmed item, shows the actual title and local time, then waits for **Set reminder**. With no recent item it asks what to use. If the proposed time falls between minutes, it rounds up to the next minute.
- You can say **save it**, **set it**, or **yes** immediately after a proposal. If you have moved on to another topic, use the proposal's labeled button; a stray “yes” does not save it. **Never mind** dismisses an open proposal.

The private owner check applies to each button. Proposals expire after 30 minutes, local referents stop being usable after two hours, and a small replay history prevents duplicate effects. The local SQLite state is not encrypted. An expired title is not used for context and is cleaned by worker maintenance. These limited patterns are not a general natural language date parser; an ambiguous time such as “tomorrow at 6” does not create anything. Existing slash commands still work, including for exact local dates and recurring reminders. Saving through an explicit task or reminder command also shows the stored details and a View button.

Gemini cannot directly change Telegram tasks or reminders, and the prompt tells it not to claim a save. Local confirmations are the source of truth. The usual opt-in for sharing saved history and memories still applies, and the bounded local proposal state is not sent to Gemini. Explicitly choosing **Help me practice** sends that chosen topic to Gemini if configured. Forwarded text cannot trigger a command or a proposal. Voice and media are unchanged.
