# Nudge on an Ubuntu host: staged setup and operations

This setup targets an unprivileged account on an always-on Ubuntu host with Python 3.11+, SQLite support, and a functioning systemd user manager. The default is Telegram long polling: no public app port, webhook, web server, or domain is needed. It does not create an account, VM, keys, firewall rule, paid product, or running service for you. You control the actual host and credentials. The packaging and units were tested statically with a temporary home; host availability and real Telegram startup still require a live check.

## 1. Prepare secure host access

- Use a dedicated non-root login and hold your SSH private key locally. Add only the public key via your chosen host's documented mechanism. Before accepting the first SSH host key, compare the fingerprint through a trusted provider console or other independent channel. Don't disable strict host-key checking.
- At the cloud firewall and on the host, allow inbound TCP 22 only from trusted source addresses when practical; account for IPv6 rules too. Nudge does not listen on a public port in polling mode. Outbound HTTPS to the APIs you enable is needed, plus normal DNS/time sync.
- Never drop your last access path: verify recovery-console access and a second key-based login before changing SSH authentication. If you administer the host, consider disabling password and keyboard-interactive authentication and direct root SSH only after this verification. Use the distro's SSH configuration mechanism, validate with **sshd -t** and keep the original session open while testing a new one. Do not expose ports 8080, 8765, the OAuth callback, SQLite or the heartbeat to the public internet. See [Ubuntu's OpenSSH guide](https://documentation.ubuntu.com/server/how-to/security/openssh-server/).
- Bring OS security updates, host billing/spend limits, and disk encryption or encrypted off-host backups into the deployment decision. The service itself is no promise of free compute, uptime or a protected host. Do not register a VM, enable billing or change policy purely to run this guide.

## 2. Stage release files and configure privately

On the target account, copy/extract the release containing this guide. Copy the source archive, not an existing .env, database sidecars, or key files. Be in the Nudge directory, then run:

    bash deploy/install.sh
    nano ~/.config/nudge/.env

The script stages a fresh release under **~/.local/share/nudge/releases/** and selects it via **~/.local/share/nudge/app**. It installs per-user units into **~/.config/systemd/user/** and preserves any existing private **.env**, database and OAuth cache. It never invokes systemctl, activates units or requests sudo. New config is copied from the example only once; for updates add new options to your existing config only as needed. Never paste tokens into chat, terminal arguments or shell history.

Set **TELEGRAM_BOT_TOKEN** and **TELEGRAM_OWNER_ID** locally. Set **NUDGE_MODE=gemini** only if you choose to send chat text to Gemini for natural-language responses; the offline command bot does not require a model key. Leave configured connectors, media, watcher sources and webhooks off unless you intentionally set them up. Configure optional connector consent with [CONNECTORS.md](CONNECTORS.md). The units explicitly place the database, OAuth cache and heartbeat under **~/.local/state/nudge/** so these survive code staging and reboot; the database and config are not encrypted by Nudge.

Use only one polling worker per bot token. Stop your laptop polling instance before starting the host worker or Telegram may report HTTP 409. If the bot already has a webhook, explicitly remove it using an authorized local configuration process before running long polling; do not put a bot token into a URL pasted into chat or browser history. An explicit webhook deployment is optional and needs HTTPS/reverse-proxy planning separately.

## 3. Run a static preflight before activation

    cd ~/.local/share/nudge/app
    python3 -m nudge.preflight

Success is exit 0 and `"ready": true`. A false check identifies the settings or layout to fix, without printing secret values. This check uses the staged .env and the default unit layout, without taking interactive shell overrides into account. It neither starts the service nor reads or changes SQLite data, validates live credentials, or confirms network, linger, or systemd runtime health. The format-only tests are safe with a synthetic test config. To check staged unit syntax, optionally run:

    cd ~/.config/systemd/user
    systemd-analyze --user verify --man=no nudge.service nudge-backup.service \
        nudge-backup.timer nudge-health.service nudge-health.timer

A host without `systemd-analyze` cannot run this optional static unit check. A missing user-manager session is a separate deployment issue; inspect `systemctl --user status` and the host's login/linger setup. FFmpeg is optional and not required for the offline text/reminder pilot. In verbose unittest output, any skipped test includes its specific reason.

## 4. Activate deliberately and perform a real acceptance test

After configuration and stopping any other polling worker:

    systemctl --user daemon-reload
    systemctl --user enable --now nudge.service
    systemctl --user status nudge.service --no-pager
    journalctl --user -u nudge.service -n 60 --no-pager

Send the bot **/start** from your authorized private Telegram chat, then a local command (**/tasks**) and a short reminder (**/in 1 Test deployment**). Restart the service after the bot accepts the reminder, confirm one notification, then verify health and enable the auxiliary timers:

    systemctl --user restart nudge.service
    systemctl --user start nudge-health.service
    journalctl --user -u nudge-health.service -n 10 --no-pager
    systemctl --user start nudge-backup.service
    journalctl --user -u nudge-backup.service -n 10 --no-pager
    systemctl --user enable --now nudge-backup.timer nudge-health.timer
    systemctl --user list-timers --all 'nudge-*'

The runtime uses a graceful stop budget of 120 seconds. Telegram success must become recent before health passes; one check during initial startup can be red. The health timer reports to journald/service status only and does not alert your phone or restart the app; red health is actionable diagnostics, not a production pager. The health report checks the SQLite database, recent loop heartbeat (default four minutes), and recent Telegram communication (five minutes) without making a network call itself. It exits 1 on failure and does not print tokens.

**Test logout and reboot:** A user service only starts at boot and stays up after logout when the host's user manager is configured to do so. Check **loginctl show-user "$(id -un)" -p Linger**. If it says **Linger=no**, use **loginctl enable-linger "$(id -un)"** only if your host permits it and you want it. Some hosts require an administrator; if it is denied, ask the host owner or choose a managed process supervisor instead. Do not try to bypass policy. Check status again from a fresh SSH session and perform a controlled reboot test only when you own the machine and can recover it. The project does not claim 24/7 operation until this passes. [loginctl documentation](https://www.freedesktop.org/software/systemd/man/latest/loginctl.html).

## 5. Data migration, backup and restore

For a move between hosts, see [the private-state migration and rollback checklist](PRIVATE-STATE-MIGRATION.md), including safe OAuth cache transfer.

**Existing laptop state:** either start on the host with a blank database or explicitly migrate an online SQLite snapshot. Run this from the release root on the laptop, replacing placeholders by your actual paths (the command creates a private backup directory if needed):

    python3 -m nudge.ops --db "$HOME/OWNPROJ/Nudge/.nudge/data.sqlite3" \
        --backups "$HOME/nudge-migration" backup

Transfer only the newly generated 0600 SQLite backup over your verified SSH connection to the host. Keep a local copy. On the host, restore **before** starting the bot or after stopping every Nudge process. Do not copy a live WAL-mode database file on its own. The backup command uses SQLite's [Online Backup API](https://www.sqlite.org/backup.html), verifies the resulting file, publishes it atomically, and retains 14 scheduled backups. It is safe alongside the running bot. Pre-restore safety snapshots are never automatically pruned. Disk capacity still needs oversight; a backup kept only on the same host doesn't survive host loss.

    cd ~/.local/share/nudge/app
    python3 -m nudge.ops backup
    ls -lt ~/.local/state/nudge/backups

To restore after stopping all users of the database (including auxiliary timers and any manual processes):

    systemctl --user stop nudge-backup.timer nudge-health.timer
    systemctl --user stop nudge.service nudge-backup.service nudge-health.service
    cd ~/.local/share/nudge/app
    chmod 600 /path/to/approved-snapshot.sqlite3
    python3 -m nudge.ops restore /path/to/approved-snapshot.sqlite3 --confirm-stopped

The tool validates that the snapshot is a Nudge database, takes a pre-restore backup when a current DB exists, and refuses a busy target or unexplained journal sidecars. **Do not delete WAL or SHM files to force a restore.** Credentials and OAuth tokens are not included in SQLite snapshots; reauthorize connectors on the host or handle them separately with protected storage. Restore rewinds queued work, memory and Telegram offsets together. Review possible old reminders or queued sends before reactivating a restored production copy; provider-side duplicate prevention cannot be guaranteed across a rewind. Run a fresh health/backup check after service restart, then restart timers you previously enabled.

Do a restore drill with **a separate private test DB**: run the same restore with **--db /private/test-dir/data.sqlite3** before the subcommand and verify the expected records using a command or SQLite query against that test DB. Do not reuse your production bot token for a second worker.

### Verify backup readback before depending on it

Use the exact snapshot filename from the backup log, not `data.sqlite3`. The offline verifier checks the file is private, standalone and uncorrupted and has the Nudge schema. It can run without the production bot or provider credentials:

    cd ~/.local/share/nudge/app
    python3 -m nudge.ops verify-backup \
        "$HOME/.local/state/nudge/backups/EXACT-BACKUP-FILENAME.sqlite3" --max-age-hours 30

Expect exit 0 with `"verified": true` and `"sqlite": "ok"`. Use the 30-hour freshness limit for daily on-host backups; if it fails, check the backup timer and journal rather than changing the file timestamp. The age is based on the file's modification time, not cryptographic provenance. You can also verify a detached copy retrieved from encrypted off-host storage; preserve its original timestamp if checking freshness there. The verifier makes no database writes and doesn't prove you can recover your expected records, so also run the isolated restore drill during initial acceptance and after changes to the backup procedure.

### Production go/no-go for the 24/7 pilot

- **Code-tested only:** Automated tests, preflight, staged systemd verification and a synthetic SQLite readback exercise do not validate your bot token, provider consent or server uptime.
- **Confirm on your host:** The selected host stays awake without your laptop; confirm SSH/recovery access, persistent disk, one bot process per token, and allowed costs. Check `Linger=yes`, an active service and both timers. Make sure the worker starts after logout and one planned reboot without an SSH login.
- **Confirm in live Telegram:** In the owner’s private chat check `/start`, a task readback and one disposable reminder scheduled before restarting the worker. Confirm exactly one receipt and that the health command reports polling, healthy SQLite and recent Telegram contact. Do not leave a second poller running. Optional Gmail or Gemini authorizations are separate.
- **Confirm recoverability:** Repeat backup readback against a fresh on-host snapshot and verify at least one private off-host copy. Restore only to an isolated test DB and check expected records. If service launch, live reminder, persistent startup or backup recovery fails, stop the rollout and retain the known-good data backup; don't replace the live database to make a check pass.

## 6. Upgrade and roll back

1. Back up, stop the bot during the change, and note the durable version location with **readlink -f ~/.local/share/nudge/app**.
2. Run the new release's installer; it changes the app symlink, not the stored credentials or DB. Run **systemctl --user daemon-reload** and start the bot. Repeat the smoke test.
3. If code rollback is compatible with the database version, point the app symlink to the exact known previous release using a temporary link and an atomic move, reload units if their contents changed, then start. If tables are incompatible, restore the verified pre-upgrade DB with the service stopped. Reinstall matching units from that release if needed. Keep old releases until you have verified a stable version. Never overwrite another branch or sync the service state back to a public source repository.
