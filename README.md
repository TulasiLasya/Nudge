# Nudge · production release candidate

Phase 1's terminal, SQLite memory, task/goal manager, scheduler and optional Gemini chat now work through a **private, single-owner Telegram bot**. This is source you run, not a hosted service. It needs Python 3.11+ on Linux with SQLite and system timezone data. No pip/npm packages or paid infrastructure are needed for the local bot. FFmpeg with libopus is optional for voice output.

## Deploy on Ubuntu

To run without your laptop, first review [the hosting comparison](docs/HOSTING-DECISION.md), then use the [Ubuntu installation and operations guide](docs/PRODUCTION-OPS.md). It includes systemd, private state, backups, restore and rollout checks. The source is not hosted yet.

## Run Telegram

1. Follow [Telegram quickstart](docs/TELEGRAM-QUICKSTART.md) to copy the source safely and keep the same .env and SQLite data.
2. Stop the Phase 1 terminal process. Put your BotFather token in your local .env. Use **python3 -m nudge.telegram --identify** to find your numeric Telegram ID and add it to .env. Never share the token.
3. Run **python3 -m nudge.telegram** and send **/start** in the bot's private chat. Confirm you see a menu and unrelated accounts get no response.
4. Try **/task Read DAA**, **/remember I prefer concise replies**, **/in 1 Test reminder**, and **/memory_status**. Restart and check **/tasks**, **/reminders**, and **/memories**. Use the same repo or NUDGE_DB path as Phase 1.
5. Use **/briefing_time 08:00** or **/quiet 22:30 07:00** to opt in. Quiet hours delay proactive messages, not replies. **/status** reports queued, rejected, or uncertain deliveries. **/usage** shows local Gemini request and token limits. **/agenda** combines your local briefing and the primary calendar once connected.

Do not run the old console scheduler and Telegram together against the same DB. To use the original CLI instead, stop the bot and run **python3 -m nudge**. Offline mode does not call a model; Telegram still uses the Bot API. Gemini mode sends ordinary chat to Google. Stored context stays private unless you set NUDGE_SHARE_CONTEXT=1. Generic memory questions and **/memory_status** are answered locally. Use **/help** for commands.

## Optional capabilities

- [Credentials and permissions](docs/CONNECTORS.md): local OAuth/PKCE for Gmail, Outlook, Calendar and Drive; optional GitHub PAT for selected repos. Preview with **/source github** in Telegram or **python3 -m nudge.connectors github** in a terminal. **/draft SUBJECT | POINTS** makes a local text draft; nothing is sent.
- [Media](docs/MEDIA.md): opt-in voice transcription, photo/PDF/text summaries and **/say TEXT**. Attachments cannot execute actions.
- [Hosting and opportunities](docs/TELEGRAM-HOSTING.md): compare free tiers, configure trusted deadline feeds and choose a host.
- [Deployment and migration](docs/DEPLOYMENT.md): backup, additive database migration, polling and optional webhook setup.
- [Production readiness](docs/PRODUCTION-REPORT.md): audited features, credentials and live checks.

Run **python3 -m unittest discover -s tests -v**. The release includes real subprocess and localhost HTTP tests, mocked provider transactions, and a saved test log.

    nudge/__main__.py, agent.py, store.py, gemini.py    existing core
    nudge/telegram.py, telegram_api.py, telegram_state.py    Telegram and queues
    nudge/webhook.py, media.py    optional webhook and attachments
    nudge/connectors.py, oauth.py    read-only app integrations and local OAuth
    nudge/alerts.py, opportunities.py    opt-in proactive checks
    tests/    unit, fake-provider, and loopback tests
    docs/     setup, migration, costs, test output and limits

Store tokens only in your private local .env or OAuth cache. The ZIP contains placeholders, not credentials, chat history, or a database.
