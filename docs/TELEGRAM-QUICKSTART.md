# Nudge Telegram checkpoint

This extends the same SQLite database and keeps the existing Gemini key. No third-party Python packages are needed. Tested on Linux with simulated Telegram traffic; a live Telegram credential or account was not used.

1. Stop the old Nudge terminal process and any other poller for this bot.
2. Back up your existing SQLite database and .env before copying. Extract the ZIP; from inside the extracted Nudge directory, preview the copy with `rsync -avn --exclude='.env' --exclude='.nudge/' ./ ~/OWNPROJ/Nudge/`. Review the changed files, then repeat without the dry-run flag `n`. Do not use `--delete`. If you changed the Phase 1 source locally, commit or stash your changes first and review the diff.
3. In your repository, keep your existing .env. Add `TELEGRAM_BOT_TOKEN=` and set it to your existing BotFather token. Run `chmod 600 .env`. Never paste the token into chat or run it in a shell command.
4. To find your numeric ID without using someone else's bot, run `python3 -m nudge.telegram --identify`, then send the printed one-time code to your bot in a private chat. Add its displayed `TELEGRAM_OWNER_ID=...` line to your .env. This pairing step may consume previously queued messages from the bot. Stop other instances before pairing.
5. Run `python3 -m nudge.telegram`; open your bot's private chat and send `/start`. Users other than your configured ID and chats outside this private DM are silently ignored. Telegram bots cannot start an unsolicited chat; send /start first.
6. Try `/task Read DAA`, `/tasks`, `/remember I prefer brief answers`, `/in 1 Check Nudge` (rounds up to a minute boundary), and `/memory_status`. Use `/briefing_time 08:00` and `/quiet 22:30 07:00` if wanted. The defaults are off. Telegram uses underscores for custom command names; existing typed slash commands remain accepted.

If you already had Gemini working, keep your prior NUDGE_MODE, GEMINI_MODEL and GEMINI_API_KEY settings. If needed, use NUDGE_MODE=offline to test commands without Gemini. Telegram bot chats are not end-to-end encrypted; avoid secrets and personal/sensitive content. AI chat sends ordinary messages to Gemini as before; contextual memory sharing remains opt-in.

**Migration:** Phase 2 creates new Telegram tables in the existing database. No SQL command or database reset is needed. Launch from the same project folder as Phase 1 or set NUDGE_DB to the same absolute path. Do not leave the Phase 1 terminal scheduler running alongside Telegram on the same database; they would compete for reminders. A restart preserves queued updates and reminders, but Telegram cannot deliver while the bot process/host is offline. The outbox retries explicit rate-limit rejections; ambiguous sends are marked uncertain instead of automatically duplicated. See /status.

**First live check:** confirm /start and a reminder from your configured account, then that an unrelated account receives no response. No token or screenshot containing credentials needs to be shared. If startup reports 409, stop another poller or clear an existing webhook through your own bot configuration before running long polling. [Telegram Bot API](https://core.telegram.org/bots/api#getupdates).

**Tests:** python3 -m unittest discover -s tests -v
