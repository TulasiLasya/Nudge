# Local mail triage rules

Mail triage is deterministic. The classifier does not fetch mail, follow links,
call a model, or mark a message as read. Its input is mail metadata supplied by
an authorized read-only connector. It can use a legacy snippet internally if a
caller already has one; the triage result never contains a snippet or sender
address. Only supported message links on the Gmail and Outlook hosts can be
returned. It does not use a link found in email text.

- Academic, career, open-source, club and personal buckets come from phrases
  in a message, not a verified identity or judgment of sender trust. A provider
  promotion/bulk marker or obvious promotional subject goes to the low-priority
  promotion bucket. Relevant newsletters can still be misclassified as bulk.
- Urgent needs a concrete action and either an explicit future cutoff within 48
  hours plus a recognized topic/provider priority, or a recent provider-marked
  message with a recognized topic and an explicit phrase such as "due tomorrow."
  Relative timing never becomes a dated reminder. Labels like "URGENT" alone
  do not change the outcome. Ambiguous or tentative dates are not returned.
- Optional local profile phrases can slightly increase rank within a priority
  band, but cannot escalate urgency. No settings or email contents train a model.
- Recognizable authorization, security and credential messages are suppressed;
  likely private subjects are replaced with a fixed placeholder. These are
  conservative heuristics, not comprehensive secret or sensitive-data
  detection. A message may be misclassified, and unfamiliar codes or private
  wording may evade detection. Leave mail notifications disabled if the
  Telegram chat must not receive mail subjects.
- An apparent cutoff is a hint, not a verified commitment. Check the original
  message before acting. The classifier never sends, drafts or edits mail,
  creates a task or reminder, or verifies eligibility.

## Why a message ranks where it does

Requested previews can distinguish coursework or exams, faculty or teaching, campus or hostel notices, research, and internships based on explicit subject clues. Those labels refine, but do not replace, the broad categories used by focus settings. A campus registration notice is not treated as an instruction to register, and an importance mark is not proof of sender authenticity.

The preview can explain an exact near-term cutoff, apparent action request, provider importance mark, or a match with a locally saved interest. Within the same priority, an exact near cutoff ranks ahead of relative phrasing, and a concrete action outranks a provider importance mark alone. It does not include which private interest matched. A relative deadline such as “tomorrow” does not become a clock time or qualify for an immediate push by itself. Current notices retain their existing closed vocabulary and omit subjects and mailbox links. Older cached messages may not include the new explanation.
