# Proactive discovery pilot

Nudge can independently check seven fixed public organizer sources without a JSON manifest, a provider account or a model call:

| Source name | What Nudge can read |
| --- | --- |
| `foss` | [FOSS United event timeline](https://fossunited.org/events/timeline) and its [official Atom feed](https://fossunited.org/events/timeline/rss.xml), for India-based open-source events. |
| `gsoc` | [Google Summer of Code's official timeline](https://developers.google.com/open-source/gsoc/timeline) for the dated **contributor** application window. Generic descriptions and organization milestones do not count. GSoC is an online mentorship program, not an internship. [Official eligibility and FAQ](https://developers.google.com/open-source/gsoc/faq#eligibility). |
| `atcoder` | [AtCoder's upcoming contests](https://atcoder.jp/contests/) for scheduled contest starts. Start time is not a registration deadline; no background alerts are sent for those starts. |
| `cmi` | [Chennai Mathematical Institute](https://www.cmi.ac.in/admissions/internships.php) CS summer internship date. |
| `icts` | [ICTS-TIFR undergraduate research fellowship](https://icts.res.in/opportunities/snbhatt2027) official applicant deadline for the 2027 edition. |
| `mlh` | [Major League Hacking's 2027 season calendar](https://www.mlh.com/seasons/2027/events): in-person events listed in India and digital or hybrid events on the first public results page. Preview only. |
| `nsp` | India's [National Scholarship Portal](https://scholarships.gov.in/All-Scholarships): student application dates for PM-USP CSSS and the AICTE Pragati, Saksham, and Swanath technical-degree schemes, when listed as open. Preview only. |

These are opt-in checks, not an open-web search or a comprehensive feed for jobs, scholarships, or hackathons.

## Try it

1. In your private Nudge environment file, set the following. Leave background alerts off for the first preview. This works with `NUDGE_MODE=offline`: no Gemini key or model calls are needed.
   ```dotenv
   NUDGE_DISCOVERY_SOURCES=foss,gsoc,atcoder,cmi,icts,mlh,nsp
   NUDGE_OPPORTUNITY_TOPICS=Kerala,Chennai,hackathon,GSOC,DSA,scholarship
   NUDGE_WATCH_OPPORTUNITIES=0
   ```
2. Restart the existing bot normally. In your private bot chat, send `/opportunities`. Expect up to five matching cards. A discovered event shows the start in your Nudge timezone and either an explicitly labelled deadline or “No explicit registration deadline found.” If there are no matches, clear the topics filter and retry. If a source cannot be reached, the bot reports a partial/source failure rather than misreporting it as no events.
3. If previews are useful, set `NUDGE_WATCH_OPPORTUNITIES=1` and restart. Quiet hours still apply. Use the smart-alert mode described in SMART-BRIEFINGS.md for bounded urgent pushes and a digest; classic mode keeps the earlier cap of three per scan. Discovery events without a future, explicit, unambiguous deadline stay in manual previews and do not send alerts. Existing trusted JSON manifests continue to work.
4. To stop, clear `NUDGE_DISCOVERY_SOURCES` and set `NUDGE_DISCOVERY_FOSS=0` and `NUDGE_WATCH_OPPORTUNITIES=0`. The older FOSS flag remains supported. Existing manifest configuration, if any, is separate. The topics setting applies to both manifests and official discovery, as a case-insensitive OR of up to 12 comma-separated whole-word phrases. Discovery matches titles, locations from the feed, and categories; manifests match titles and categories.

## Personalize in Telegram
- `/opportunity_topics Kerala, Python, open source` sets explicit phrases for future previews and checks. A full phrase must match; the list is OR, not AND.
- `/opportunity_topics` shows the saved override; `/opportunity_topics all` ignores config filters; `/opportunity_topics reset` restores the configured default. This setting is stored locally for your private bot and survives restart. It does not upload your interests, enable any sources or watchers, cancel already queued notices, or resend prior notices.
- On your deployment host, run `python3 -m nudge.opportunities --details` from the staged app after enabling at least one source in its private config. Exit 0 means all configured sources could be read and parsed, even if they have zero upcoming entries; exit 1 indicates a source failure and exit 2 indicates missing or invalid configuration. This check needs no BotFather token, OAuth or Gemini key and intentionally ignores topic filters. Check `/opportunities` afterward for the owner-filtered view.

## Optional email deadline hints

If Gmail or Outlook is already connected and monitored under `NUDGE_WATCH_SOURCES`, add `NUDGE_DEADLINE_HINTS=1` and restart. A **new** highlighted email may include a “Possible email deadline” in the watch alert. The first successful source check is still baseline only. The date must be explicit, future and accompanied by a time and unambiguous timezone. The match is not a confirmation that the sender is authoritative or that you are eligible: open the original email to verify. If one of your first 50 local open tasks has exactly the same normalized title (three or more words), the alert points out that match without changing your task. The email snippet itself is not sent to Telegram; watch alerts still include the original email title, which may be private.

## Calendar and local deadlines
Use `/agenda` after connecting Google Calendar. For the events already in the primary-calendar preview, Nudge checks whether an upcoming open task deadline or active reminder falls inside a timed busy event. It identifies the overlap without moving anything, contacting any additional API, or calling Gemini. All-day, free, cancelled, and unparseable events are not considered busy. An event ending at a deadline does not count as overlapping. Results cover only the primary calendar and the bounded local records shown by this build.

## Boundaries

- Built-in discovery contacts only the selected official source URLs, not contest details, trackers, images, or applicant pages. For external FOSS events, the preview links back to FOSS United's official timeline. Responses are capped at 128 KiB each except the two exact MLH and NSP listing URLs, whose public HTML has a 384 KiB cap; HTTPS pins public DNS resolution, verifies TLS, forbids redirects and sends no credentials. Successful built-in responses are reused for five minutes and filtered by current time on each read. After that, Nudge revalidates with the source’s ETag or Last-Modified header when available, so a 304 reuses the previous body without downloading it again. On a failed refresh, Nudge does not show the previous body as current. Requests for that source pause for at least one minute, or up to 24 hours when a 429/503 response asks the client to wait. Other sources can still return results. Official page layouts can change and may cause a source check to fail independently.
- Deadline extraction recognizes clearly labelled application, registration or submission deadlines using ISO timestamps with UTC offset or an English month the parser recognizes, a 24-hour or AM/PM time and a timezone. IST is accepted only for this Indian public feed (not in email). Dates without time and zone, relative phrases, tentative dates, expired and conflicting dates are not promoted. The feed's publication timestamp represents an event start for this adapter, never a registration deadline.
- There is no page crawl, automated application, eligibility check, calendar write or model reasoning. Alerts correlate matching email titles with local tasks only; arbitrary cross-application inference and broad web discovery remain future work. Feed and email deadlines may change between checks; always confirm with the organizer.

## Additional India-focused sources

Set `NUDGE_DISCOVERY_SOURCES=foss,gsoc,atcoder,cmi,icts,mlh,nsp` using only the sources you want (FOSS United can still be enabled using its original flag). These are public, opt-in adapters: no scraping private accounts, no automatic sign-up, and no model calls.

- **CMI CS summer internship:** [Official internship page](https://www.cmi.ac.in/admissions/internships.php). The parser distinguishes Computer Science from Mathematics, extracts the published date without inventing a cutoff time, and links the official form if present. Date-only cards are preview-only; no timed reminders or opportunity pushes are created.
- **ICTS undergraduate research fellowship:** [Official 2027 call](https://icts.res.in/opportunities/snbhatt2027). The parser requires the specifically identified edition and the explicit applicant deadline, not the separate reference deadline. This adapter returns nothing after that edition closes; it does not assume the next edition's dates or requirements.
- **Google Summer of Code** and **AtCoder** use their official schedule pages. A contest start is not an application deadline. The GSoC card links the official contributor eligibility rules; an online format or a stipend is not treated as proof of fee-free participation.

- **Major League Hacking:** The parser uses the calendar's published structured start with timezone, plus location/format when supplied. It does not fetch event websites, pagination, or registration forms. A scheduled start is not a signup cutoff: confirm timing, eligibility, availability, and fees with the organizer. The fixed 2027 season URL requires updating for a new season; future editions are not assumed.
- **National Scholarship Portal:** The parser takes the exact `Student Application Open till` field from each selected scheme row, never a later institute/verification date. A date without a time is shown as a date only and never pushed. Verify fresh versus renewal status and eligibility using the scheme specifications; Nudge does not access application pages, ask for IDs or check your eligibility.

Eligibility is shown only as a summary when the expected official evidence is present, not a personal determination. Missing fees and other metadata remain unknown. Some opportunities still depend on trusted manifests: there is no general scholarship or hackathon search apart from the opt-in source results, and sources are not exhaustive. Start the host probe with just your chosen source(s), check all return reachable, then preview before enabling notifications.
