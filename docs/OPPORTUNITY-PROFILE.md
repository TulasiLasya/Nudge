# Personalize opportunity discovery

These commands work in your owner-only private Telegram chat. They do not
authorize another account or call an AI provider. Start with `/profile` to see
what is set, then optionally add any of these:

```text
/profile interests open source, accessibility
/profile skills Python, Java
/profile goals internship, first contribution
/profile preferences remote, beginner friendly
/profile availability weekends
```

Each text field accepts up to eight short comma-separated phrases. Use weekdays,
weekends or any for availability; it is applied in Nudge's timezone only when a
candidate has an explicit event start. Availability changes the order and is
not a schedule check or an eligibility requirement. To clear one field, use
`/profile skills clear`, or clear the whole profile with `/profile reset confirm`.
Keep private details and credentials out of this profile. The profile is
stored in the local SQLite database (and its backups), not sent to a feed
provider or language model. Matching reasons are visible in your Telegram
chat.

Run `/opportunities` to see candidate cards. The ranking uses complete phrase
matches against available public title/category and, where provided, listing
location metadata. Goals, interests, preferences and skills have fixed
weights; ties retain the source order. The cards explain each matched field
and availability adjustment. These controls reorder only the bounded
candidate list that passed the configured discovery sources and topic filters.
They don't crawl new websites, infer qualifications, or read chat history.

Each card shows a 24-character ID. Copy it into
`/opportunity_save ID` to put that version first while it is still listed, or
`/opportunity_dismiss ID` to hide that version from future matches. A save
doesn't apply, add a calendar entry, or create a reminder. A dismissal doesn't
recall messages already queued or delivered. A changed deadline can create a
new version with a different ID; an older version's feedback doesn't carry
over. Ignoring a message does not count as a dismissal.

Use `/opportunity_feedback` to list saved and dismissed IDs,
`/opportunity_feedback clear ID` to remove one, or
`/opportunity_feedback reset confirm` to clear all feedback. The 100 most
recent explicit feedback entries are kept. Neither clearing command resets
delivery history, and entries are not a permanent archive of closed listings.
