# Bounded Gmail history search

**Connectors.search_gmail(query)** is a metadata-only adapter for an explicit
historical lookup. It accepts a printable non-empty Gmail query up to 240
characters from the local query parser. Do not route arbitrary email,
website, model output, or injected controls to this method. Uses the existing
read-only Gmail scope; no new consent or connected account setup is implied.

The adapter reads a single page from Gmail's native search, then checks up to
12 unique message records with **format=metadata**, the same restricted
header allowlist used by the watcher and explicit response fields. The
first-page results can include archived or already-read mail. Spam and trash
are excluded. Gmail evaluates its search on Google's side; Nudge never asks
the API to download a message body, snippet, or attachment and does not send
the results to a model. Results are sorted newest receipt first among the
examined candidates, not a promise that Gmail's entire mailbox was read.

The returned **(rows, truncated)** carries the same receipt metadata contract
as [the watcher transport](MAIL-RECEIPT-TRANSPORT.md), with Gmail links using
the **All Mail** route. When Gmail provides a valid thread ID, the link uses that ID to open the original thread; deduplication still uses the message ID. The current unread status is unknown if Gmail omits or malforms the label projection. The browser's account picker may be needed if the
authorized Gmail mailbox is not the first signed-in account. The adapter
doesn't read at all without a configured local token. Auth or rate limiting
errors propagate to the caller rather than masquerading as zero results.
A next page, malformed or vanished candidate, or exhausted 25-second
request-start budget marks the result truncated. **truncated=False** means
only that the bounded result had no visible continuation or skipped candidate.
The adapter is separate from mail notifications and does not advance watcher
cursors, mark messages read, alter settings, or maintain a second cache.

Official: [Gmail message search](https://developers.google.com/workspace/gmail/api/guides/filtering),
[Gmail messages.list](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users.messages/list),
[Gmail metadata fields](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users.messages/get),
[Gmail message and thread identifiers](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users.messages).
Tests use mock responses; no real Gmail account or credentials were used.
