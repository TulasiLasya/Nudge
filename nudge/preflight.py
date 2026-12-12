"""Read-only preflight for the standard staged Ubuntu user deployment."""
import json
import os
import sqlite3
import stat
import sys
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .__main__ import boolean, config
from .agent import ChatLimits
from .alerts import selected
from .opportunities import OpportunityFeed
from .gemini import Gemini
from .mail_watch import configured as email_sources, digest_minute as email_digest_minute
from .telegram import positive_id
from .telegram_api import BotAPI


UNITS = ("nudge.service", "nudge-backup.service", "nudge-backup.timer",
         "nudge-health.service", "nudge-health.timer")


def owned(path, predicate, private=False):
    info = path.lstat()
    return (predicate(info.st_mode) and info.st_uid == os.getuid()
            and not info.st_mode & (0o077 if private else 0o022))


def check(home):
    """Return safe, fixed labels; do not create files, start units or send requests."""
    checks = {}

    def record(label, predicate):
        try:
            checks[label] = bool(predicate())
        except (OSError, RuntimeError, ValueError, ZoneInfoNotFoundError):
            checks[label] = False
        return checks[label]

    data = home / ".local/share/nudge"
    state = home / ".local/state/nudge"
    unit_dir = home / ".config/systemd/user"
    private_config = home / ".config/nudge/.env"

    def release_ok():
        releases = data / "releases"
        app = data / "app"
        if not (owned(data, stat.S_ISDIR, private=True)
                and owned(releases, stat.S_ISDIR, private=True) and app.is_symlink()):
            return False
        actual = app.resolve(strict=True)
        return (actual.parent == releases.resolve(strict=True)
                and owned(actual, stat.S_ISDIR, private=True)
                and owned(actual / "nudge/telegram.py", stat.S_ISREG, private=True)
                and (actual / ".env").is_symlink()
                and (actual / ".env").resolve(strict=True) == private_config.resolve(strict=True))

    def config_ok():
        # Installer maintains an owner-only directory. Reading a non-regular .env is never needed.
        return (owned(private_config.parent, stat.S_ISDIR, private=True)
                and owned(private_config, stat.S_ISREG, private=True)
                and private_config.stat().st_size <= 65_536)

    def state_ok():
        for here in (state, state / "oauth", state / "backups"):
            if not owned(here, stat.S_ISDIR, private=True) or not os.access(here, os.W_OK | os.X_OK):
                return False
        for name in ("data.sqlite3", "data.sqlite3-wal", "data.sqlite3-shm", "health.json"):
            try:
                if not owned(state / name, stat.S_ISREG, private=True):
                    return False
            except FileNotFoundError:
                pass  # First start creates its state as needed.
        return True

    record("current_python_and_sqlite", lambda: sys.version_info >= (3, 11) and
           sqlite3.sqlite_version_info >= (3, 24, 0))
    record("staged_release", release_ok)
    record("user_unit_files", lambda: all(owned(unit_dir / unit, stat.S_ISREG) for unit in UNITS))
    record("private_state", state_ok)
    if record("private_config", config_ok):
        try:
            # The standard units set their paths; interactive shell variables aren't read.
            conf = config(dotenv=private_config, environ={})
        except (OSError, ValueError):
            checks["config_syntax"] = False
        else:
            checks["config_syntax"] = True
            record("timezone", lambda: ZoneInfo(conf["NUDGE_TIMEZONE"]))
            record("telegram_token_format", lambda: BotAPI(conf["TELEGRAM_BOT_TOKEN"]))
            record("telegram_owner_id_format", lambda: positive_id(conf["TELEGRAM_OWNER_ID"]))
            record("gemini_chat_limits",lambda: ChatLimits.from_config(conf))
            record("mode", lambda: conf["NUDGE_MODE"] in {"offline", "gemini"})
            record("boolean_settings", lambda: all(
                isinstance(boolean(conf, name), bool) for name in (
                    "NUDGE_AUTO_MEMORY", "NUDGE_SHARE_CONTEXT", "NUDGE_TELEGRAM_MEDIA",
                    "NUDGE_WATCH_OPPORTUNITIES", "NUDGE_DEADLINE_HINTS")))
            record("opportunity_config", lambda: OpportunityFeed.from_config(conf))
            record("email_sources",lambda: email_sources(conf["NUDGE_EMAIL_SOURCES"]) is not None)
            record("email_digest_time",lambda: (email_digest_minute(conf["NUDGE_EMAIL_DIGEST_TIME"]),))
            record("watch_sources", lambda: selected(conf["NUDGE_WATCH_SOURCES"]) is not None)
            record("media_mode", lambda: conf["NUDGE_TELEGRAM_MEDIA"] != "1"
                   or conf["NUDGE_MODE"] == "gemini")
            if conf["NUDGE_MODE"] == "gemini":
                record("gemini_credential_format", lambda: Gemini(
                    conf["GEMINI_API_KEY"], conf["GEMINI_MODEL"]))
    return {"ready": all(checks.values()), "checks": checks,
            "scope": "static only; no network, credential acceptance, systemd runtime, or liveness checks"}


def main():
    result = check(Path.home().resolve())
    print(json.dumps(result, sort_keys=True))
    return 0 if result["ready"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
