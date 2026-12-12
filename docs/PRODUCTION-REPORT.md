# Nudge production release candidate

This release adds a staged Ubuntu install, systemd restart and stop handling, private SQLite snapshots with restore, health checks, persistent local Gemini budget controls and an opt-in calendar agenda. It retains the original Telegram workflow and dotted Gemini key support. See [Ubuntu operations](PRODUCTION-OPS.md) and the [hosting comparison](HOSTING-DECISION.md).

Verify a real restart, logout, reminder and restore drill on the chosen host before relying on continuous delivery. No cloud service is provisioned by the installer. The integrations remain read-only and opt-in; media and OAuth provider calls were simulated. No external account or key is needed for local tests. Health state, live configuration, database and account tokens should stay private.

Run **python3 -m unittest discover -s tests -v** from the project root. Tests include migration, reminder restart and deduplication, fake network failures, local OAuth/webhook HTTP, graceful signals, backup and restore, and systemd unit verification where available.

The budget measures local Gemini request attempts and provider-reported tokens, not exact costs. Telegram cannot guarantee exactly-once delivery after an ambiguous response. Feed-based opportunities cover configured sources only and do not independently verify eligibility.
