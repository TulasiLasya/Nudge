# Nudge deployment release candidate: start here

This candidate is built on `feat/nudge-personal-intelligence` at `1c2136eb50e5ecfae376c6f7630f5ea07b0095ea`, tree `41acb31c8982370bbe4ba5f56fe72954c55b3629` (through patch 0014). It includes both reported Telegram fixes, privacy-preserving Gmail improvements, worker conflict handling, backup verification and an operational handoff. Voice and media are unchanged. The cloud did not provision a host or use your live accounts.

## 1. Use the verified candidate

Apply the one 0015 patch to a clean development branch at the above base, not `main`:

```sh
git status --short
git rev-parse 'HEAD^{tree}'
git am /absolute/path/to/0015-nudge-deployment-candidate.patch
python3 -m unittest discover -s tests -v
```

Alternatively, use the included **source-only** tarball when staging on the host. Stage either the patched checkout or the tarball, not both. Compare checksums in the ZIP before copying. Do not copy an active repo checkout with .env, cache, database, SSH keys, private history or SQLite sidecars.

## 2. Pick a host and confirm the bill before creating anything

| Option | Recommendation and cost checks |
| --- | --- |
| Existing always-on Ubuntu host you administer | First choice for no new hosting subscription. It needs persistent disk, outbound HTTPS, power/network, an OS-maintained account, and a process supervisor that survives logout and reboot. Electricity and connectivity still cost money. A laptop that sleeps is not always-on. |
| Oracle Cloud Infrastructure Always Free | A practical no-new-bill pilot **if** home-region capacity and exact resource eligibility are confirmed. For this small Python/SQLite service, test an eligible Ubuntu VM (e.g. one A1 OCPU with 2 GB RAM) with only its boot volume. Oracle documents 1,500 A1 OCPU-hours and 9,000 GB-hours/month and 200 GB eligible combined storage. Review total tenancy usage and the exact image, shape, volume, IP, network egress and backup selections. Sign-up requires identity/card verification and can place a temporary authorization hold. Free capacity can be unavailable, low-use instances can be reclaimed, and the free tier has no uptime SLA. Do not upgrade to Pay As You Go, choose trial-only resources, add paid accessories or generate artificial load. |
| Google Compute Engine Free Tier | Not approved as a guaranteed ₹0 alternative. The tiny eligible VM is region-restricted and a billing account is required. Persistent disk, public IPv4, egress or extra resources can create charges. Decide only after verifying the entire configuration, not the advertised VM price. |
| Render Free / request-driven serverless | Do not use it for this polling+SQLite build. Render free web services spin down when idle and do not provide durable free local SQLite storage. A different serverless runtime and data store would be a redesign, not this deploy. |

Official sources: [OCI Always Free limits, boot storage and idle reclamation](https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm), [Oracle India account verification and SLA FAQ](https://www.oracle.com/in/cloud/free/faq/), [Google Cloud Free Tier](https://cloud.google.com/free/docs/free-cloud-features), [Google VPC pricing](https://cloud.google.com/vpc/network-pricing), [Render free boundaries](https://render.com/docs/free). Billing eligibility and capacity are not verified for your account. If you can't confirm the whole setup is free, do not provision it.

## 3. Stage, migrate, and accept in order

- **Stage privately.** Follow [PRODUCTION-OPS.md](PRODUCTION-OPS.md). Use an authorized non-root account and verify the target SSH host key. Long polling needs no inbound application port. Stage with `bash deploy/install.sh`; the installer does not start a service. Add the token and owner ID only in the private host .env. Start with `NUDGE_MODE=offline`, no webhook/media, and only the sources you actually want. Gemini use remains optional, model-key-controlled and capped; **do not enable billing**. Review [Gemini limits](GEMINI-CHAT-LIMITS.md). Mail uses a bounded metadata-only retrieval and no model.
- **Migrate explicitly.** Use [PRIVATE-STATE-MIGRATION.md](PRIVATE-STATE-MIGRATION.md). Stop the old worker at cutover for a final SQLite snapshot, verify it, transfer only the snapshot over verified SSH, and restore into a stopped target. No raw WAL copies. SQLite snapshots include tasks, reminders, memories and local dedup state, not OAuth or .env. Reauthorize privately or transfer only the selected provider cache with the same OAuth client configuration, never two simultaneous refresh owners across hosts. Protect state at rest; keep at least one encrypted verified backup off the host. Don't import lock files.
- **Check the live bot.** From the staged app run `python3 -m nudge.preflight`; expect `"ready": true`. Confirm the old bot is stopped before `systemctl --user enable --now nudge.service`. Run /start and /tasks from the owner chat. In a disposable task, start `/edit task ID`, enter `1` and verify nothing changes. Send a real new title, confirm once and verify the exact readback in /tasks. Cancel another edit and check the original remains. Schedule a disposable short reminder, restart once, and verify one delivery. Test that the wrong account receives no response. Test a short connectivity disruption or provider failure only in an owned test environment. Check status/journal with no secrets, enable backup/health timers, and verify logout and reboot with linger or your platform's supervisor.
- **Gmail separately.** After your private consent is valid, run /gmail_status. Try “find and tell me what are my recent mails,” a known older non-sensitive subject, a date/unread follow-up and Open Email. Then use a newly received non-sensitive test email to verify watcher and digest behavior; a historical search must generate no watcher item. Outlook/Calendar/GitHub are optional and should stay off until their individual [readiness checks](OPTIONAL-CONNECTOR-READINESS.md) pass. Do not give broader mailbox or GitHub permissions just to pass a probe.

## Go/no-go and rollback

**Go** only if the mounted disk survives reboot, the exact data you migrated reads back, one owner can use one bot, backups can be verified and restored in isolation, and your confirmed resource estimate is acceptable. Check current OAuth access and service restart behavior on your chosen host; a passing static check is not live access. **No-go** if a duplicate worker, authentication error, missing Telegram health, uncertain backup or unreviewed bill appears. A same-user/same-home token lock and unchanged per-DB lock protect local workers; Telegram HTTP 409 stops automated retries, but lock files cannot coordinate distinct hosts or Unix accounts. Cutover remains one host at a time. Ambiguous network deliveries and restoring an old snapshot still cannot promise exactly-once alerts.

Stop the failed target before activating a prior release or restarting the old host. Use the recorded old app link and matching systemd units for code rollback. Restore the verified pre-cutover snapshot only if needed and only with workers stopped; this rewinds tasks, reminder/outbox state and offsets. Re-run preflight, owner smoke tests, one controlled restart and a safe backup. Do not delete live WALs or share logs that contain copied private information.

No free cloud option here guarantees uptime. If none is ready tomorrow, keep the code as a local candidate and defer activation rather than paying or skipping the live checks.
