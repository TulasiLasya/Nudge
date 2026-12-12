"""Run Nudge using only Python's standard library."""
import argparse
import os
import re
import sqlite3
import sys
import threading
from pathlib import Path
from zoneinfo import ZoneInfoNotFoundError

from .agent import Agent, ChatLimits, CHAT_LIMIT_DEFAULTS
from .gemini import Gemini
from .store import Store
from .usage import Usage
from .locking import single_worker

from .oauth import CONFIG as CONNECTOR_CONFIG

DEFAULTS = {
    **CONNECTOR_CONFIG,
    **CHAT_LIMIT_DEFAULTS,
    "NUDGE_MODE": "offline", "NUDGE_DB": ".nudge/data.sqlite3",
    "NUDGE_TIMEZONE": "Asia/Kolkata", "NUDGE_AUTO_MEMORY": "1",
    "NUDGE_SHARE_CONTEXT": "0", "GEMINI_MODEL": "gemini-3.1-flash-lite",
    "GEMINI_API_KEY": "",
    "NUDGE_GEMINI_DAILY_CALLS": "75", "NUDGE_GEMINI_DAILY_KNOWN_TOKENS": "50000",
    "NUDGE_HEALTH_FILE": "",
    "TELEGRAM_BOT_TOKEN": "", "TELEGRAM_OWNER_ID": "",
    "TELEGRAM_WEBHOOK_SECRET": "", "TELEGRAM_WEBHOOK_PORT": "8080",
    "NUDGE_TELEGRAM_MEDIA": "0", "NUDGE_TTS_MODEL": "", "NUDGE_TTS_VOICE": "Kore",
    "NUDGE_WATCH_SOURCES": "", "NUDGE_WATCH_MINUTES": "60",
    "NUDGE_EMAIL_SOURCES": "", "NUDGE_EMAIL_DIGEST_TIME": "08:30",
    "NUDGE_OPPORTUNITY_FEEDS": "", "NUDGE_OPPORTUNITY_HOSTS": "",
    "NUDGE_WATCH_OPPORTUNITIES": "0", "NUDGE_DISCOVERY_FOSS": "0",
    "NUDGE_DISCOVERY_SOURCES": "", "NUDGE_OPPORTUNITY_TOPICS": "", "NUDGE_DEADLINE_HINTS": "0",
}

def config(dotenv=Path(".env"), environ=None):
    result = dict(DEFAULTS)
    if dotenv.is_file():
        for line in dotenv.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            key, sep, value = line.partition("=")
            if not sep:
                raise ValueError("Use KEY=value lines in .env; the file isn't executed.")
            key, value = key.strip(), value.strip()
            if key in result:
                if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                    value = value[1:-1]
                result[key] = value
    env = os.environ if environ is None else environ
    for key in DEFAULTS:
        if key in env:
            result[key] = env[key]
    return result

def boolean(conf, key):
    if conf[key] not in ("0", "1"):
        raise ValueError(f"{key} must be 0 or 1.")
    return conf[key] == "1"

def safe_terminal(value):
    # Model and stored text may contain ANSI escapes or Unicode bidi overrides.
    return re.sub(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]", "", value)

class Terminal:
    """The console is the only Phase 1 channel. Local OS access authenticates its owner."""
    def __init__(self, store, agent, printer=print):
        self.store, self.agent, self.printer = store, agent, printer
        self.stop = threading.Event()

    def notices(self):
        for row in self.store.claim_due():
            self.printer(safe_terminal(f'\nReminder #{row["id"]}: {row["title"]}'
                                       f' (due {self.store.display(row["next_due"])})'), flush=True)

    def poll(self):
        while not self.stop.wait(1):
            try:
                self.notices()
            except (OSError, sqlite3.Error):
                self.printer("Could not check reminders. Nudge will retry.", file=sys.stderr, flush=True)
                self.stop.wait(4)

    def start(self, mode):
        self.notices()  # Catch up immediately after a restart.
        thread = threading.Thread(target=self.poll, daemon=True)
        thread.start()
        self.printer(f"Nudge ({mode}, {self.store.tz.key}). Type /help for commands.")
        if mode == "gemini":
            self.printer("Ordinary chat goes to Gemini. Slash commands stay local.")
        try:
            while True:
                try:
                    value = input("You> " if sys.stdin.isatty() else "")
                except (KeyboardInterrupt, EOFError):
                    break
                if value.strip() == "/quit":
                    break
                if value.strip():
                    self.printer(safe_terminal(self.agent.handle(self.store.owner, value)), flush=True)
        finally:
            self.stop.set()
            thread.join(timeout=2)

def main(argv=None):
    parser = argparse.ArgumentParser(description="Run the private Nudge terminal prototype")
    options = parser.add_mutually_exclusive_group()
    options.add_argument("--once", metavar="MESSAGE", help="run one message, then exit")
    options.add_argument("--check-due", action="store_true", help="print and mark due reminders, then exit")
    parser.add_argument("--db", type=Path, help="path to the private SQLite database")
    args = parser.parse_args(argv)

    os.umask(0o077)
    try:
        conf = config()
        mode = conf["NUDGE_MODE"]
        if mode not in {"offline", "gemini"}:
            raise ValueError("NUDGE_MODE must be offline or gemini.")
        store = Store(args.db or conf["NUDGE_DB"], timezone=conf["NUDGE_TIMEZONE"])
        usage = Usage.from_config(store,conf) if mode == "gemini" else None
        provider = Gemini(conf["GEMINI_API_KEY"], conf["GEMINI_MODEL"],usage=usage) if mode == "gemini" else None
        agent = Agent(store, provider, auto_memory=boolean(conf, "NUDGE_AUTO_MEMORY"),
                      share_context=boolean(conf, "NUDGE_SHARE_CONTEXT"),
                      context_limits=ChatLimits.from_config(conf))
        console = Terminal(store, agent)
        if args.once is not None:
            print(safe_terminal(agent.handle(store.owner, args.once)))
        else:
            with single_worker(store.path):
                if args.check_due:
                    console.notices()
                else:
                    console.start(mode)
        return 0
    except ZoneInfoNotFoundError:
        print("Invalid NUDGE_TIMEZONE or missing system timezone data (tzdata).", file=sys.stderr)
    except (OSError, sqlite3.Error):
        print("Couldn't open Nudge's local files. Check permissions and the database path.", file=sys.stderr)
    except ValueError as exc:
        print(safe_terminal(str(exc)), file=sys.stderr)
    return 1

if __name__ == "__main__":
    raise SystemExit(main())
