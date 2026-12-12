"""Single-host scheduler lock. Shared across Nudge entry points."""
from contextlib import contextmanager
from pathlib import Path
from hashlib import sha256
import stat
import fcntl
import os

class DuplicateWorker(ValueError):
    """A scheduler or Telegram identity is already active on this host."""


@contextmanager
def single_worker(db_path):
    # Share one scheduler per SQLite database across the terminal and Telegram.
    path=str(Path(db_path).resolve())+".telegram.lock"
    fd=os.open(path,os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
    try:
        try:
            fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            raise DuplicateWorker("Another Nudge worker is using this database.") from None
        yield
    finally:
        os.close(fd)


@contextmanager
def single_bot(token, directory=None):
    # Keep the same lock across DBs or checkout paths under one Unix user.
    # Never place the actual token or private user ID in a file, message or log.
    root=Path(directory) if directory is not None else Path.home()/".local/state/nudge-worker-locks"
    root.mkdir(mode=0o700,parents=True,exist_ok=True)
    meta=root.lstat()
    if not stat.S_ISDIR(meta.st_mode) or meta.st_uid!=os.getuid() or meta.st_mode & 0o077:
        raise ValueError("Telegram worker lock directory must be owner-only.")
    name="poller-"+sha256(token.encode()).hexdigest()+".lock"
    fd=os.open(root/name,os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW|os.O_NONBLOCK,0o600)
    try:
        meta=os.fstat(fd)
        if not stat.S_ISREG(meta.st_mode) or meta.st_uid!=os.getuid() or meta.st_mode & 0o077:
            raise ValueError("Telegram worker lock file must be owner-only.")
        try:
            fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            raise DuplicateWorker("Another local Nudge process already uses this bot token. Stop it first.") from None
        yield
    finally:
        os.close(fd)
