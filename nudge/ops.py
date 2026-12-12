"""Local SQLite operations and heartbeat checks. Never calls any external API."""
import argparse
import json
import math
import os
import re
import sqlite3
import stat
import sys
import tempfile
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from .locking import single_worker

NAME = re.compile(r"nudge-(?:backup|pre-restore)-\d{8}T\d{6}Z-[a-f0-9]{8}\.sqlite3\Z")
DEFAULT = Path.home() / ".local/state/nudge"

class OpsError(Exception):
    """Short operation error with no secrets or private data."""

def regular(path):
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        raise OpsError("Required file is missing.") from None
    if not stat.S_ISREG(mode):
        raise OpsError("Refusing a symlink or non-regular file.")

def private_file(path):
    regular(path)
    if path.stat().st_mode & 0o077:
        raise OpsError("File is not private (required mode 0600 or stricter).")

def private_dir(path):
    path.mkdir(parents=True, mode=0o700, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or not info.st_mode & stat.S_IWUSR or info.st_mode & 0o077:
        raise OpsError("Directory must be an owner-only directory (0700).")
    if info.st_uid != os.getuid():
        raise OpsError("Directory must be owned by the invoking account.")

def validate_db(db, *, check="quick_check"):
    db.execute("PRAGMA trusted_schema=OFF")
    if db.execute("PRAGMA " + check).fetchall() != [("ok",)]:
        raise OpsError("SQLite integrity check failed.")
    has_nudge = db.execute("SELECT count(*) FROM sqlite_master WHERE type='table' AND "
                           "name IN ('actions','reminders','turns','memory')").fetchone()[0]
    if has_nudge != 4:
        raise OpsError("SQLite file does not appear to be a Nudge database.")

def connect_read(path):
    private_file(path)
    return sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True, timeout=3)

def snapshot(source, destination, *, kind="backup", clock=time.time):
    """Publish only a complete, verified online SQLite backup."""
    private_file(source)
    private_dir(destination)
    stamp = datetime.fromtimestamp(clock(), timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    output = destination / f"nudge-{kind}-{stamp}-{uuid4().hex[:8]}.sqlite3"
    fd, tmp = tempfile.mkstemp(prefix=".nudge-backup-", dir=destination)
    os.close(fd)
    temporary = Path(tmp)
    try:
        with closing(connect_read(source)) as src, closing(sqlite3.connect(temporary, timeout=3)) as dst:
            deadline = time.monotonic() + 90
            def progress(status, remaining, total):
                if time.monotonic() > deadline:
                    raise OpsError("SQLite backup could not complete within 90 seconds.")
            src.backup(dst, pages=128, progress=progress, sleep=.15)
            dst.commit()
            if dst.execute("PRAGMA journal_mode=DELETE").fetchone()[0] != "delete":
                raise OpsError("Could not finalize a standalone backup file.")
            validate_db(dst)
        with temporary.open("rb") as f:
            os.fsync(f.fileno())
        # link() refuses an existing filename and publishes on the same filesystem.
        os.link(temporary, output)
        sync_dir(destination)
        return output
    finally:
        temporary.unlink(missing_ok=True)
        for suffix in ("-journal", "-wal", "-shm"):
            Path(str(temporary) + suffix).unlink(missing_ok=True)

def sync_dir(path):
    with closing_file_descriptor(os.open(path, os.O_RDONLY | os.O_DIRECTORY)) as fd:
        os.fsync(fd)

class closing_file_descriptor:
    def __init__(self, fd):
        self.fd = fd
    def __enter__(self):
        return self.fd
    def __exit__(self, *_):
        os.close(self.fd)

def prune(directory, *, keep=14):
    if type(keep) is not int or not 1 <= keep <= 1000:
        raise OpsError("Backup retention must be between 1 and 1000.")
    private_dir(directory)
    paths = []
    for p in directory.iterdir():
        if NAME.fullmatch(p.name) and p.name.startswith("nudge-backup-"):
            info = p.lstat()
            if stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o077:
                paths.append((info.st_mtime_ns, p))
    paths.sort(reverse=True)
    for _, path in paths[keep:]:
        path.unlink()
    if len(paths) > keep:
        sync_dir(directory)
    return max(0, len(paths) - keep)

def verify_backup(path, *, max_age_hours=None, now=None):
    """Check an existing standalone backup without writing it or opening the live DB."""
    if max_age_hours is not None and (not math.isfinite(max_age_hours) or max_age_hours <= 0):
        raise OpsError("Backup age limit must be a positive, finite number of hours.")
    with closing_file_descriptor(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)) as fd:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise OpsError("Backup must be an owner-only regular file (0600 or stricter).")
        age = (time.time() if now is None else now) - info.st_mtime
        if age < -30:
            raise OpsError("Backup file timestamp is in the future; check the host clock.")
        if max_age_hours is not None and age > max_age_hours * 3600:
            raise OpsError("Backup is older than the configured freshness limit.")
        if any(os.path.lexists(str(path) + s) for s in ("-journal", "-wal", "-shm")):
            raise OpsError("Backup must be standalone, without SQLite sidecars.")
        # 1/1 are the read/write versions for rollback-journal SQLite files.
        # Do not treat a lone copy of a WAL-mode database as a valid backup.
        header = os.read(fd, 20)
        if not header.startswith(b"SQLite format 3\0") or header[18:20] != b"\x01\x01":
            raise OpsError("Backup must have a standalone SQLite header (not WAL mode).")
        try:
            uri = path.absolute().as_uri() + "?mode=ro&immutable=1"
            with closing(sqlite3.connect(uri, uri=True, timeout=3)) as db:
                deadline = time.monotonic() + 90
                db.set_progress_handler(lambda: time.monotonic() >= deadline, 10_000)
                validate_db(db, check="integrity_check")
        except sqlite3.Error:
            raise OpsError("Backup integrity check could not complete on the standalone SQLite file.") from None
        after = path.lstat()
        if (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns) != (
                after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns):
            raise OpsError("Backup changed during verification; verify a stable copy.")
    return {"verified": True, "sqlite": "ok", "file_age_seconds": max(0, round(age))}


def restore(source, target, destination, *, confirm_stopped=False):
    """Restore a Nudge backup. Operator must first stop all Nudge processes."""
    if not confirm_stopped:
        raise OpsError("Stop the service and every Nudge process, then pass --confirm-stopped.")
    private_file(source)
    private_dir(target.parent)
    try:
        with single_worker(target):
            return _restore_stopped(source,target,destination)
    except ValueError:
        raise OpsError("Another Nudge scheduler holds the database lock; stop it before restoring.") from None

def _restore_stopped(source, target, destination):
    if source.resolve() == target.resolve():
        raise OpsError("Backup and destination must be different files.")
    if any(Path(str(source) + s).exists() for s in ("-journal", "-wal", "-shm")):
        raise OpsError("Backup must be standalone, without SQLite sidecars.")
    with closing(connect_read(source)) as src:
        validate_db(src, check="integrity_check")
    safety = None
    if target.exists() or target.is_symlink():
        safety = snapshot(target, destination, kind="pre-restore")
        # Normalize a stopped WAL database to a single file before any atomic replacement.
        # SQLite refuses the mode change if a live connection still holds it.
        with closing(sqlite3.connect(target, timeout=3)) as current:
            if current.execute("PRAGMA journal_mode=DELETE").fetchone()[0] != "delete":
                raise OpsError("SQLite database is busy. Confirm all Nudge processes are stopped.")
    for suffix in ("-journal", "-wal", "-shm"):
        if Path(str(target) + suffix).exists():
            raise OpsError("Target sidecars remain. Do not delete them; investigate before restoring.")
    # Build a verified replacement beside the target, then atomically publish it.
    staged = snapshot(source, target.parent, kind="pre-restore")
    try:
        os.replace(staged, target)
        sync_dir(target.parent)
    finally:
        staged.unlink(missing_ok=True)
    return safety

def valid_epoch(value):
    return (type(value) in (int, float) and math.isfinite(value) and 0 < value < 1e12)

def health(db_path, heartbeat_path, *, now=None, max_age=240, telegram_age=300):
    """Return a liveness result and explicit Telegram freshness without a network call."""
    if max_age <= 0 or telegram_age <= 0:
        raise OpsError("Health age thresholds must be positive.")
    now = time.time() if now is None else now
    with closing(connect_read(db_path)) as db:
        validate_db(db)
    fd = os.open(heartbeat_path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as file:
        info = os.fstat(file.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:
            raise OpsError("Heartbeat must be a private regular file.")
        info = json.loads(file.read(8193))
    if not isinstance(info, dict):
        raise OpsError("Heartbeat is malformed.")
    epoch = info.get("heartbeat_epoch")
    tg_epoch = info.get("last_telegram_ok_epoch")
    mode = info.get("mode")
    if not valid_epoch(epoch) or (tg_epoch is not None and not valid_epoch(tg_epoch)):
        raise OpsError("Heartbeat timestamps are invalid.")
    if mode not in {"polling", "webhook", "stopped"}:
        raise OpsError("Heartbeat mode is not recognized.")
    age = now - epoch
    tg_age = None if tg_epoch is None else now - tg_epoch
    fresh = -30 <= age <= max_age
    tg_fresh = tg_age is not None and -30 <= tg_age <= telegram_age
    return {"healthy": fresh and tg_fresh and mode != "stopped", "sqlite": "ok", "mode": mode,
            "heartbeat_age_seconds": round(age),
            "telegram_ok_age_seconds": None if tg_age is None else round(tg_age),
            "telegram_fresh": tg_fresh,
            "telegram_health_required": mode != "stopped"}

def main(argv=None):
    os.umask(0o077)
    parser = argparse.ArgumentParser(description="Nudge local service operations")
    parser.add_argument("--db", type=Path, default=Path(os.environ.get("NUDGE_DB", DEFAULT / "data.sqlite3")))
    parser.add_argument("--backups", type=Path, default=DEFAULT / "backups")
    commands = parser.add_subparsers(dest="command", required=True)
    backup = commands.add_parser("backup")
    backup.add_argument("--keep", type=int, default=14)
    prune_parser = commands.add_parser("prune")
    prune_parser.add_argument("--keep", type=int, default=14)
    check = commands.add_parser("health")
    check.add_argument("--heartbeat", type=Path,
                       default=Path(os.environ.get("NUDGE_HEALTH_FILE", DEFAULT / "health.json")))
    check.add_argument("--max-age", type=int, default=240)
    check.add_argument("--telegram-age", type=int, default=300)
    audit = commands.add_parser("verify-backup", help="check a standalone backup without restoring it")
    audit.add_argument("source", type=Path)
    audit.add_argument("--max-age-hours", type=float)
    recovery = commands.add_parser("restore")
    recovery.add_argument("source", type=Path)
    recovery.add_argument("--confirm-stopped", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.command == "health":
            report = health(args.db, args.heartbeat, max_age=args.max_age, telegram_age=args.telegram_age)
            print(json.dumps(report, sort_keys=True))
            return 0 if report["healthy"] else 1
        if args.command == "backup":
            if not 1 <= args.keep <= 1000:
                raise OpsError("Backup retention must be between 1 and 1000.")
            path = snapshot(args.db, args.backups)
            print("Backup published:", path.name)
            print("Old scheduled backups removed:", prune(args.backups, keep=args.keep))
        if args.command == "prune":
            print("Old scheduled backups removed:", prune(args.backups, keep=args.keep))
        if args.command == "verify-backup":
            print(json.dumps(verify_backup(args.source, max_age_hours=args.max_age_hours), sort_keys=True))
            return 0
        if args.command == "restore":
            safety = restore(args.source, args.db, args.backups, confirm_stopped=args.confirm_stopped)
            print("Database restored. Pre-restore safety copy:", safety.name if safety else "no prior DB")
        return 0
    except OpsError as exc:
        print(str(exc), file=sys.stderr)
    except (OSError, sqlite3.Error, ValueError, OverflowError):
        print("Nudge operation failed. Check file permissions, heartbeat contents or SQLite locks.",
              file=sys.stderr)
    return 1

if __name__ == "__main__":
    raise SystemExit(main())
