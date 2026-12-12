# Gemini chat limits

Nudge does not send saved chat history or memories unless you set
**NUDGE_SHARE_CONTEXT=1**. Setting the budget variables does not turn sharing on.
They apply to ordinary text chat, not media or speech synthesis.

| Setting | Default | Allowed | What it controls |
| --- | ---: | ---: | --- |
| NUDGE_GEMINI_HISTORY_TURNS | 3 | 0–6 | Maximum recent user/assistant pairs from saved history. Set 0 for no old turns. |
| NUDGE_GEMINI_CONTEXT_CHARS | 4000 | 0–8000 | Combined character cap on supplemental history and selected memory excerpts, including memory labels/wrapping. Set 0 for no automatic history or memories even if sharing is on. |
| NUDGE_GEMINI_MAX_OUTPUT_TOKENS | 1024 | 64–2048 | Output token cap sent with each Gemini chat generation. Nudge also caps model text displayed locally at 2,400 characters. |

The most recent exchanges take priority. An older pair or memory may be left
out if it doesn't fit. Nudge keeps your current message intact within its
existing 2,500-character input policy. The character limit is not a token or
billing limit: system instructions, tool schemas, explicit tool results in a
chat, and your current message aren't part of that saved-context character
budget. The separate daily request and provider-reported-token budgets still
apply. Typing a slash command stays local as before.

If Gemini reports a quota or connection error, Nudge shows the reason and local
commands you can keep using. It does not retry the text for you, switch models,
or guess at local changes. Failed model responses are not fed back as old chat
context. No live provider credentials were used to test these controls.
