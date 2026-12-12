# Telegram reliability, deployment choices, and opportunity feeds

Checked against the linked sources on December 12, 2026. No account was created, no bot was linked, no cloud resource was reserved, and no billing was enabled.

## Validate locally first

Use the README's Telegram command with your BotFather token in a private **.env** file (600 permission). Keep the token off Git, URLs you share, terminal transcripts and screenshots. Start the bot from your own Telegram account in a **private** chat. The numeric Telegram **user ID** (not your username, your bot's ID or a phone number) is the allowlist key. Keep it fixed and confirm it before enabling outbound notifications. If the token was disclosed, rotate it with BotFather before use. Disable group joining in BotFather if you don't need it.

The [official Bot API](https://core.telegram.org/bots/api) uses HTTPS. [Polling](https://core.telegram.org/bots/api#getupdates) and [webhooks](https://core.telegram.org/bots/api#setwebhook) are mutually exclusive. Run only one polling instance per bot. On a conflict, stop the other instance or deliberately remove the old webhook without dropping pending updates if switching transports. Telegram retains undelivered incoming updates for no more than 24 hours, so messages sent while the host is down long enough may never reach the bot. That does not erase Nudge's SQLite reminders or memories. Rate-limited requests can report a retry delay; stay below published [bot messaging limits](https://core.telegram.org/bots/faq#broadcasting-to-users).

## Host it without exposing a public port

Polling only needs outbound HTTPS; this is simpler than a public webhook for one user. Choose a trusted Linux host with Python 3.11+, persistent storage and process supervision. Copy **source and .env.example** first, not a local user database. Put the live **.env**, OAuth files, and SQLite database in owner-only paths. Keep the working directory fixed and run the README's Telegram command as an unprivileged user. In production, use a systemd service pointing to the actual Python path and absolute project path, with **WorkingDirectory**, **Restart=on-failure**, and a small **RestartSec** delay. Use a single process and disable any old copy running elsewhere. Back up SQLite using its online backup API, or stop Nudge before copying the database. Test a restore on a separate path and never run both restored and primary copies against the same bot simultaneously.

If needed later, use the webhook mode described in the README if present. Telegram needs a public HTTPS endpoint with a supported port; behind your TLS reverse proxy, accept only the configured route and verify the webhook secret header before accepting an update. Do not map the application port directly to the Internet. Keep the webhook secret distinct from the bot token, preserve query/body size limits, and acknowledge only after durable intake. Use the same persistent queue for polling or webhook. Test crash recovery and retries before relying on reminders as alarms. Telegram does not offer a client-provided idempotency key for sendMessage; an interrupted send can be ambiguous and cannot promise exactly-once phone delivery.

## No-cost operating choices

| Route | Fit for this Python/SQLite implementation | Cost or reliability caveat |
| --- | --- | --- |
| Existing awake Linux computer, polling | Direct; no public web service; local data stays with you. | No recurring hosting invoice, but electricity and network are real costs. Down or asleep means no phone delivery until restart. |
| [Oracle Cloud Always Free VM](https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm) | Direct if your home region has available compute. SQLite can live on an eligible block volume. | Capacity can be unavailable; idle Always Free instances may be reclaimed. Verify region, image/volume limits, egress and account terms before provisioning. No SLA assumed. |
| [Google Compute Engine Free Tier](https://docs.cloud.google.com/free/docs/free-cloud-features#compute) | An eligible US-region e2-micro and standard persistent disk can run it unchanged. | Billing account and quota checks required. The instance allowance does not make an [external IPv4 address, NAT, or networking extras](https://cloud.google.com/vpc/network-pricing) free. Do not enable without proving a zero-bill network design. |
| [Render Free](https://render.com/docs/free) | Demo webhook only, with a suitable external store. | A free web service can sleep after 15 idle minutes and can't attach a persistent disk. A polling worker is not a plain free web service; SQLite data and timing are unsuitable. |
| [Cloudflare Workers + Cron](https://developers.cloudflare.com/workers/configuration/cron-triggers/) + [D1](https://developers.cloudflare.com/d1/platform/limits/) | A future redesign: short-lived webhook/scheduled handlers instead of a continuously running process. | [Free CPU and request limits](https://developers.cloudflare.com/workers/platform/limits/) and D1 quotas apply. Not a drop-in deployment; would need data, scheduling and media changes. |

Recommendation: verify the whole workflow locally first. For a pilot on a borrowed or existing always-on machine, use polling with private storage; if that is unavailable, an eligible free VM is the closest fit, but no verified always-on zero-cost host is provisioned. Don't use ping scripts to paper over service sleep policies. Telegram's normal [bot platform](https://core.telegram.org/bots) is free; avoid paid broadcast features. [Gemini pricing](https://ai.google.dev/gemini-api/docs/pricing) and [per-project limits](https://ai.google.dev/gemini-api/docs/rate-limits) remain separate, including model-specific media charges or unavailable free tiers. Verify each enabled model before sending non-sensitive inputs; disabled/unsupported credentials must never trigger a paid fallback.

## Opportunity feed setup and limitations

The adapter is intentionally **off by default**. Use **NUDGE_OPPORTUNITY_FEEDS** (up to three comma-separated exact public HTTPS URLs) only for organizer-hosted manifests or ones you maintain after checking the source. Optional **NUDGE_OPPORTUNITY_HOSTS** lists extra exact application/evidence domain names without a scheme or path. Links on other hosts are filtered out. No automatic third-party subscriptions, generic internet crawl, search API, scraped claims, or model-driven browsing. The program fetches only configured manifests, not their links. A user can follow the evidence link to check eligibility and the exact closing time. A reachable JSON manifest on its own does not prove an opportunity is official.

Supported manifest example (fictional values; replace with real evidence and a future timestamp):

    {
      "items": [
        {
          "title": "Example summer internship",
          "category": "internship",
          "deadline": "2027-01-22T17:00:00+05:30",
          "url": "https://organizer.example.org/apply",
          "evidence_url": "https://organizer.example.org/program"
        }
      ]
    }

Other categories are **hackathon**, **open-source**, and **scholarship**. No time zone inference, page HTML parsing, or fuzzy dates. The adapter limits response size and time, checks public DNS addresses at connect time, pins the resolved socket, disables redirects/proxies, and checks normal TLS certificates. It rejects duplicate links for the same deadline, expired dates, farther-than-one-year dates, and missing or invalid evidence links; returns at most ten sorted records. Use the returned stable IDs to deduplicate notifications across scans. If a configured feed fails, other feeds still run; inspect the adapter's **errors** count to distinguish that case from a genuinely empty scan.
