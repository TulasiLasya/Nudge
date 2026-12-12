# Nudge · Telegram checkpoint

A local-first personal assistant you can run on Ubuntu. The terminal build works without accounts or an API key. It saves memories, conversations, tasks, goals and reminders in SQLite. Gemini chat is optional. **Telegram is the new messaging channel.** Start with [Telegram quickstart](docs/TELEGRAM-QUICKSTART.md). There is no WhatsApp integration and Nudge cannot run while its chosen host is off.

## Try it in two minutes

Requires Python 3.11+ with SQLite and system timezone data (tested with Python 3.12 on Linux). No packages to install. From the directory containing this README:

    python3 --version
    python3 -m nudge

Try these in the prompt:

    I prefer short Java examples
    /remember I am learning DSA
    /task Revise sorting
    /goal Contribute to open source
    /goals
    /in 1 Review sorting notes
    /memories
    /quit

Run the same command again and type **/memories** and **/tasks**. Entries should still be there. To see the reminder in real time, leave Nudge running in the terminal (relative times are rounded up to the next minute). Daily and weekly reminders use local wall time. **/help** shows all commands.

Examples:

    /edit task 1 Revise insertion sort | 2027-01-15T18:00
    /progress 2 Opened my first issue
    /edit-memory 1 I prefer short examples with a sample output
    /forget 1 confirm
    /remind 2027-01-15T19:30 daily Review DAA

IDs are assigned as you create entries. Use a future date for reminders. A task due date is metadata; it does not create a reminder automatically. The terminal shows notifications if the process is running. If it wasn't running, the next launch catches up once; missed recurring occurrences are coalesced rather than flooding the terminal.

## Transfer the source into your existing repository

The archive has a top-level **Nudge/** folder with source only. After extracting it beside **~/Downloads/Nudge**, preview the copy into your existing checkout:

    rsync -avn --ignore-existing ~/Downloads/Nudge/ ~/OWNPROJ/Nudge/

Then repeat without the **n** (the dry-run flag), check **git status --short**, and run the tests. If files already exist, **--ignore-existing** preserves them; reconcile any conflicts before committing. Keep your existing **.git** directory. The source was not pushed and includes no API keys or personal database.

## Optional: enable Gemini chat

1. Run **cp -n .env.example .env && chmod 600 .env**. Open **.env** locally.
2. Set **NUDGE_MODE=gemini** and add your existing **GEMINI_API_KEY**. Keep it out of Git and chat. Set **GEMINI_MODEL** to a function-calling model enabled on your [AI Studio project](https://aistudio.google.com/). The default is **gemini-3.1-flash-lite**.
3. Try **python3 -m nudge**, then enter “Hello”, followed by “Add a task to practise binary search.” Run **/tasks** to verify that an action was saved.
4. Only use a Free Tier project if your requirement is ₹0. Check that billing is not enabled and inspect your quota. If the API is unavailable, switch back to **NUDGE_MODE=offline**; local state is unchanged.

In Gemini mode, ordinary chat goes to Google; slash commands and explicit memory commands stay local. History and matching memories are **not** shared by default. If you explicitly set **NUDGE_SHARE_CONTEXT=1**, up to three prior turns and four relevant memories may accompany a request, and Gemini can read a small slice of task, goal, and reminder records. Do not submit sensitive, confidential, or personal content to the unpaid API. The local pattern filter is helpful but cannot recognize all sensitive content. **NUDGE_AUTO_MEMORY=0** disables automatic recall capture. **NUDGE_DB** and **NUDGE_TIMEZONE** optionally override the database and default Asia/Kolkata timezone. The database is access-restricted, not encrypted.

## Test

    python3 -m unittest discover -s tests -v
    python3 -m nudge --once "/help"

Tests use temp databases and mock Gemini replies/HTTP; no keys or network required. See **docs/OVERNIGHT-REPORT.md** for results, research, costs and handoff. **docs/DEPLOYMENT.md** explains the boundary between a private host and a future messaging service.

## Layout

    Nudge/
      .env.example          # Safe config placeholders
      .gitignore            # Secrets and databases excluded
      README.md
      nudge/
        __main__.py         # CLI, config and reminder polling
        agent.py            # Commands, bounded context, function-call allowlist
        gemini.py           # Gemini REST transport
        store.py            # SQLite data, memory matching and reminder claims
      tests/
        test_nudge.py       # Store, mocked API, and terminal subprocess tests
      docs/
        DEPLOYMENT.md
        OVERNIGHT-REPORT.md
        TEST-RESULTS.txt
