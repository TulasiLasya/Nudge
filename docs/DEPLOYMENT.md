# Deployment and the next adapter

## Current supported setup: private terminal

1. Use an existing Linux user account; do not run Nudge as root. Transfer source only and run **python3 -m nudge** as documented in the README.
2. Keep **.env** and the database under a private owner-only directory. The default database is **.nudge/data.sqlite3**. Back it up using SQLite's online backup API (or stop all Nudge processes and copy the database). Keep backups private and check restoration before relying on them.
3. **python3 -m nudge --check-due** is a one-shot due-reminder check for a private host. It **marks** reminders, so only use it if someone will see its output. Do not pipe private reminder text into public logs. It is not a push service.
4. On a trusted, always-on Linux VM the same commands run unchanged over SSH, with **NUDGE_DB** set to an absolute path on durable storage. No public HTTP port is needed and no WhatsApp account is linked. A VM alone does not make reminders reach your phone. No VM was provisioned or tested.

## Production gates before unattended messages

- Verify a provider permits this use and its costs fit; no unofficial WhatsApp Web automation.
- Add a separate messaging adapter with a trusted sender identity. Verify incoming webhook signatures before parsing/dispatch; allowlist the owner; deduplicate inbound provider IDs. No tool may choose an arbitrary recipient.
- Persist an outbound queue with persistent occurrence IDs, explicit retry/expiry/quiet-hour rules and provider-side idempotency where available. The current console claim is intentionally at-most-once and may lose one display if the process dies after committing but before printing.
- Add rate limits, sanitized logs, encrypted backups, health checks, and least-privilege service credentials. Use a retention policy for history instead of relying solely on file permissions.
- Test repeat/restart on a real private host, then end-to-end with an approved test account before enabling any proactive messages.
- If approved WhatsApp access remains unavailable, either keep terminal-only or explicitly choose a different channel. Telegram's [official Bot API](https://core.telegram.org/bots) is a potential fallback, not a WhatsApp substitute assumed to be acceptable.
