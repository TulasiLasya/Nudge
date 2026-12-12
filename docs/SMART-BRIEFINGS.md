# Smart briefings and opportunity alerts

Nudge asks no model to prepare this briefing. It shows up to five local open task deadlines or active reminder occurrences due in the next 48 hours. Usual briefings, persistent reminders and quiet hours still work. Set an owner-local morning time with `/briefing_time 08:00`.

1. Enable a public discovery source, set your topic/profile settings, and verify `/opportunities` before setting `NUDGE_WATCH_OPPORTUNITIES=1` in private configuration. Restart the one bot worker as usual.
2. In the private bot, send `/opportunity_alerts smart`. Nothing enables paid services, new connector scopes, outbound mail, or applications to events.
3. **Urgent:** Up to one new matching opportunity with a specific deadline within 48 hours gets a separate notification per local day. The earliest eligible deadline wins among candidates. If delivery stays queued past its deadline it is dropped. Items without a known, future deadline do not trigger an alert.
4. **Ordinary:** The morning briefing adds up to two previously unseen matching deadlines beyond 48 hours from the recent background scan. It does not fetch feeds while preparing the briefing. No briefing is also no ordinary push, though `/opportunities` previews still work. An already briefed card is not repeated as urgent.
5. `/opportunity_alerts off` stops future opportunity scans and notifications (not existing queued deliveries); `classic` retains the older up-to-three-per-scan policy. The current setting is visible with `/opportunity_alerts`, and it persists in local SQLite. Quiet hours apply to urgent and ordinary messages. Saving, dismissing, enabling a source, and choosing smart mode are explicit choices; nothing infers dislike from silence.

Review deadlines and eligibility on organizer pages. Ranking and scan caps mean this is an aid, not a guarantee you see every event or deadline. A host that sleeps, an unavailable feed or a Telegram delivery whose outcome is unknown may delay or suppress a message.
