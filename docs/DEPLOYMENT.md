# Deployment and migration

## Keep the Phase 1 database

Stop Nudge before transferring the source. Confirm your DB path (default **.nudge/data.sqlite3**) and back it up privately. Use SQLite's online backup API, or stop every writer normally before copying the file. Verify a restored copy before switching hosts. Do not copy secrets or personal files into the repository.

Copy the source without deleting existing files or overwriting .env; see [Telegram quickstart](TELEGRAM-QUICKSTART.md). On startup the app creates three additive SQLite tables (**tg_state**, **tg_inbox**, **tg_outbox**) and indexes. Original tables are not replaced; there is no SQL to paste. Rolling back code preserves Phase 1 data, but Phase 1 does not send already queued Telegram notices. If changing bot identity or token, do not expect old Telegram queue items to transfer. Keep the DB, its parent directory and OAuth cache private; the database is not encrypted.

## Polling (recommended)

The worker needs outbound HTTPS, not a public port. Use one process per bot/DB on a trusted awake Linux host with persistent disk. Set a fixed working directory and run as an unprivileged account. A sample systemd user unit (adapt paths):

    [Unit]
    Description=Nudge Telegram
    After=network-online.target
    [Service]
    WorkingDirectory=/home/you/OWNPROJ/Nudge
    ExecStart=/usr/bin/python3 -m nudge.telegram
    Restart=on-failure
    RestartSec=10
    UMask=0077
    [Install]
    WantedBy=default.target

User services may stop on logout unless your host is configured to keep them running. Verify heartbeat, restart and a real reminder on the chosen host. No free always-on hosting was provisioned. See [hosting comparison](TELEGRAM-HOSTING.md).

## Webhook mode, only if needed

Set a separate random **TELEGRAM_WEBHOOK_SECRET** (32–256 URL-safe characters). **python3 -m nudge.telegram --webhook** listens only on 127.0.0.1 (default 8080). Use a trusted HTTPS reverse proxy on a Telegram-supported port, forwarding the secret header at **/nudge-telegram** only. Limit request bodies to 128 KiB and enforce connection/time limits. Do not expose the Python port or put the bot token in the URL.

Start the worker, stop any pollers, and run **python3 -m nudge.telegram --register-webhook https://YOUR-HOST/nudge-telegram** to register your own HTTPS endpoint. To switch back, run **python3 -m nudge.telegram --clear-webhook** before restarting polling. Pending updates are not deliberately dropped. Local secret validation, persistence and deduplication were tested. Public proxy/TLS and Telegram registration were not live-tested.

## Delivery limits

The runtime commits authorized incoming updates before advancing the poll offset. It adds due reminders to the outbox in the same SQLite transaction that marks each occurrence. Explicit rate limits are retried; ambiguous network or server failures are flagged rather than automatically risking duplicate alerts. **/status** shows failures, uncertain sends and interrupted commands. An interrupted action may already have updated a task; inspect before retrying. This is not an emergency alarm, exactly-once delivery guarantee or high-availability deployment.
