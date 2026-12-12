"""Single-host scheduler lock. Shared across Nudge entry points."""
from contextlib import contextmanager
from pathlib import Path
import fcntl
import os

@contextmanager
def single_worker(db_path):
    # Share one scheduler per SQLite database across the terminal and Telegram.
    path=str(Path(db_path).resolve())+".telegram.lock"
    fd=os.open(path,os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
    try:
        try:
            fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("Another Telegram worker is using this database.") from None
        yield
    finally:
        os.close(fd)
