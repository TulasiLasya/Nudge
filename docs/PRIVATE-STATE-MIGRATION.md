# Move Nudge to a new host without losing private state

Source, SQLite snapshots, the private `.env`, and OAuth cache are separate. The source archive should contain none of the last three. A DB snapshot contains your records and Telegram delivery state, but not OAuth tokens or the `.env`. Only you should handle credentials. Do not paste them into chat, command arguments, logs or screenshots.

## 1. Stabilize the old instance

- Confirm the new host is under your control and verify its SSH host key. Stage the tested release without starting it. Confirm its `~/.local/state/nudge/` and `oauth/` directories exist, are owned by the service account and are mode 0700.
- Pause the old poller and any manual watcher/connector processes before the final snapshot and token transfer. Keep them off while the new host owns this bot token. This prevents Telegram 409s and avoids copying an OAuth refresh token while it is being rotated.
- If old records are wanted, run the following from the updated checkout on the old machine. Replace `SOURCE_DB` with the configured path and type the exact new snapshot filename from the backup command:

      umask 077
      python3 -m nudge.ops --db /path/to/SOURCE_DB --backups "$HOME/nudge-move" backup
      python3 -m nudge.ops verify-backup "$HOME/nudge-move/EXACT-BACKUP-FILENAME.sqlite3" --max-age-hours 30

- Keep a verified encrypted off-host copy. Copy only the snapshot over verified SSH into a private 0700 directory, not a running DB with its WAL files. On the host, ensure the snapshot is 0600, verify readback again, keep the bot stopped, and use the explicit restore described in [PRODUCTION-OPS.md](PRODUCTION-OPS.md). A restored database may contain queued Telegram messages; inspect the old bot's actual status before retrying an interrupted or uncertain delivery. Treat the first live start as a cutover, not a parallel test.

## 2. Enable OAuth only after offline Telegram works

Start with the text/reminder bot, media and watchers off. OAuth is optional. The safest option is a new authorization on an owner-controlled computer with a GUI, using [CONNECTORS.md](CONNECTORS.md). Keep callbacks loopback-only. The fallback below migrates an existing grant without exposing a public callback. The same registered OAuth client must remain available on the destination; changing the client ID or secret does not retarget a refresh token. For Microsoft keep the tenant and client values aligned, too.

1. Privately edit `~/.config/nudge/.env` on the host. Set only the necessary values for your OAuth client and connector. Leave other connectors and proactive watchers off. Do not copy the whole local `.env` or source it as shell code.
2. Choose **one** cache file, `gmail.json`, `calendar.json`, `drive.json` or `outlook.json`. From the service account on the host, create a private inbound directory, then note the path printed:

       umask 077
       mktemp -d "$HOME/.local/state/nudge/.oauth-incoming-XXXXXXXX"

   From the source machine, confirm the selected cache is your own regular 0600 file. If `NUDGE_OAUTH_DIR` was customized, use that location instead of `.nudge/oauth/`. Copy the chosen file to the exact private inbound directory over the verified SSH connection, for example:

       scp -p .nudge/oauth/gmail.json ubuntu@HOST:/home/ubuntu/.local/state/nudge/.oauth-incoming-EXACT/gmail.json

   Copy **no** `.lock` files or other providers' caches. Use your own account, host, and private inbound path in place of the example.
3. Keep the old and new workers stopped. On the host, from `~/.local/share/nudge/app`, import the file below. The target must not already exist. Review any existing grant before changing it, and preserve it privately if you still need it; do not overwrite by default.

       set -eu
       umask 077
       file=gmail.json
       oauth="$HOME/.local/state/nudge/oauth"
       incoming="$HOME/.local/state/nudge/.oauth-incoming-EXACT"
       test -f "$incoming/$file" && test ! -L "$incoming/$file"
       chmod 600 "$incoming/$file"
       ln -T -- "$incoming/$file" "$oauth/$file"
       unlink "$incoming/$file"
       rmdir -- "$incoming"

   The hard link publishes the 0600 file without replacing an existing destination; both directories are on the same filesystem under the default setup. An unexpected existing file should make the sequence stop. Do not force it. No token ever appears in the command output.
4. From the staged app, run `NUDGE_OAUTH_DIR="$HOME/.local/state/nudge/oauth" python3 -m nudge.connectors gmail` (substitute the chosen provider). Use a trusted private terminal because a live response can contain private metadata. If authorization or refresh fails, reauthorize the grant or leave it disconnected. Avoid copying the same refresh-token cache back and forth after another host may have rotated it. Leave the old bot stopped before enabling the new one.

## 3. Preserve a rollback before each staged upgrade

Run on an existing host before staging the new release. Stop the timers and old worker, then save the **exact current release link**, units, and a verified state snapshot:

```bash
umask 077
appbase="$HOME/.local/share/nudge"
units="$HOME/.config/systemd/user"
checkpoint="$(mktemp -d "$HOME/.local/state/nudge/.rollback-XXXXXXXX")"
readlink -f "$appbase/app" > "$checkpoint/previous-release"
install -d -m 700 "$checkpoint/units"
for unit in nudge.service nudge-backup.service nudge-health.service nudge-backup.timer nudge-health.timer; do
    install -m 600 "$units/$unit" "$checkpoint/units/$unit"
done
systemctl --user stop nudge-backup.timer nudge-health.timer
systemctl --user stop nudge.service nudge-backup.service nudge-health.service
(cd "$appbase/app" && python3 -m nudge.ops --backups "$checkpoint" backup)
```

Add the exact snapshot name to your private rollout notes and verify it with `verify-backup` before the upgrade. If upgrading **from a version without** `verify-backup`, run it from the new tested **source checkout**; staging or starting the candidate is not necessary. State backups contain private records. Keep encrypted off-host copies, and make a separate encrypted copy of the private config only if necessary for recovery.

**Code-only rollback, when state is compatible:** Stop the candidate plus timers before changing anything, confirm the checkpoint is the correct one, and reselect the previous release without altering the DB:

```bash
set -eu
appbase="$HOME/.local/share/nudge"
units="$HOME/.config/systemd/user"
checkpoint="/absolute/path/to/your/rollback-checkpoint"
previous="$(cat "$checkpoint/previous-release")"
case "$previous" in "$appbase"/releases/*) ;; *) exit 1 ;; esac
test -f "$previous/nudge/telegram.py"
swap="$(mktemp -d "$appbase/.rollback-link-XXXXXXXX")"
ln -s -- "$previous" "$swap/app"
mv -T -- "$swap/app" "$appbase/app"
rmdir -- "$swap"
for unit in nudge.service nudge-backup.service nudge-health.service nudge-backup.timer nudge-health.timer; do
    install -m 644 "$checkpoint/units/$unit" "$units/$unit"
done
systemctl --user daemon-reload
(cd "$appbase/app" && python3 -m nudge.preflight)
```

Read the output before starting only the previously running service and enabled timers. If the previous release predates preflight, compare the staged path and use the previous release's acceptance procedure. If the database is **not** compatible, do not start the old binary against it. Use [the explicit stopped restore](PRODUCTION-OPS.md) with the verified pre-upgrade snapshot and check the safety copy. Restoring a database rewinds queue state; do not promise exactly-once history across a rewind. A code/DB rollback should not blindly roll back cached OAuth refresh tokens.

**Acceptance remains live:** Confirm one worker, owner-only Telegram replies, one reminder across a restart, health, both timers, persistence after logout/reboot, and an isolated restore from a verified copy. The staging and copy steps were exercised with temporary files and synthetic data; no account was authorized, no token was transferred over SSH, and no running service was altered in those tests.
