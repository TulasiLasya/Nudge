"""Owner-scoped SQLite storage. No network or model access."""
import os
import re
import sqlite3
import stat
import time
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

SENSITIVE = re.compile(
    r"password|passcode|passphrase|api[\s_-]?key|secret|private[\s_-]?key|"
    r"bearer\s|access[\s_-]?token|refresh[\s_-]?token|otp\b|aadhaar|"
    r"credit[\s_-]?card|bank[\s_-]?account|medical|diagnos|prescri|medicat|"
    r"suicid|health|phone number|home address|@|AIza[\w-]{15,}|"
    r"gh[pousr]_[\w-]{15,}|sk-[\w-]{15,}|[0-9][0-9 .-]{7,}[0-9]",
    re.I,
)
AUTO = re.compile(
    r"(?:(?:for future reference[:,]?\s*)?i (?:prefer|usually|am learning|study)\b"
    r"|my (?:long-term )?goal is\b)", re.I,
)
CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")
WORD = re.compile(r"\w+", re.UNICODE)
STOP = set("a an and are at can do for from how i in is it me my of on "
           "or our that the this to want was what when where with you your".split())

def clean(value, limit=240):
    if not isinstance(value, str):
        raise ValueError("Expected text.")
    value = " ".join(CONTROL.sub(" ", value).split())
    if not value or len(value) > limit:
        raise ValueError(f"Enter between 1 and {limit} characters.")
    return value

def is_sensitive(value):
    # ISO dates/times alone are not telephone numbers or account IDs.
    value = re.sub(r"\b\d{4}-\d\d-\d\d(?:[T ]\d\d:\d\d(?::\d\d)?(?:Z|[+-]\d\d:\d\d)?)?", "", value)
    return bool(SENSITIVE.search(value))

def words(text):
    return {word for word in WORD.findall(text.casefold()) if word not in STOP}

def as_id(value):
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise ValueError("Use a positive numeric ID.")
    if isinstance(value, str) and not re.fullmatch(r"[0-9]{1,15}", value):
        raise ValueError("Use a positive numeric ID.")
    value = int(value)
    if not 0 < value < 10**15:
        raise ValueError("Use a positive numeric ID.")
    return value

def when(value, tz):
    value = clean(value, 45)
    if not re.match(r"^\d{4}-\d\d-\d\d[T ]\d\d:\d\d", value):
        raise ValueError("Use YYYY-MM-DDTHH:MM (local time), optionally with an offset.")
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        raise ValueError("Invalid date/time; use YYYY-MM-DDTHH:MM.") from None
    return (moment if moment.tzinfo else moment.replace(tzinfo=tz)).timestamp()

class Store:
    def __init__(self, path, owner="local", timezone="Asia/Kolkata", clock=None):
        self.path = Path(path)
        self.owner = clean(owner, 80)
        self.tz = ZoneInfo(timezone)
        self.clock = clock or time.time
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        # The process owner and a private data directory are the Phase 1 auth boundary.
        fd = os.open(self.path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
                raise ValueError("The Nudge database must be a regular file owned by this account.")
            os.fchmod(fd, 0o600)
        finally:
            os.close(fd)
        with self.db() as db:
            db.execute("PRAGMA journal_mode = WAL")
            db.executescript("""
              CREATE TABLE IF NOT EXISTS memory (
                id INTEGER PRIMARY KEY AUTOINCREMENT, owner TEXT NOT NULL,
                text TEXT NOT NULL, norm TEXT NOT NULL, source TEXT NOT NULL,
                updated REAL NOT NULL, UNIQUE(owner,norm));
              CREATE TABLE IF NOT EXISTS turns (
                id INTEGER PRIMARY KEY AUTOINCREMENT, owner TEXT NOT NULL,
                user_text TEXT NOT NULL, answer TEXT NOT NULL);
              CREATE INDEX IF NOT EXISTS turns_owner ON turns(owner,id);
              CREATE TABLE IF NOT EXISTS actions (
                id INTEGER PRIMARY KEY AUTOINCREMENT, owner TEXT NOT NULL,
                kind TEXT NOT NULL, title TEXT NOT NULL, due REAL,
                status TEXT NOT NULL DEFAULT 'open', progress TEXT NOT NULL DEFAULT '');
              CREATE INDEX IF NOT EXISTS actions_owner ON actions(owner,kind,id);
              CREATE TABLE IF NOT EXISTS reminders (
                id INTEGER PRIMARY KEY AUTOINCREMENT, owner TEXT NOT NULL,
                title TEXT NOT NULL, norm TEXT NOT NULL,
                first_due REAL NOT NULL, next_due REAL NOT NULL, repeat TEXT NOT NULL,
                state TEXT NOT NULL DEFAULT 'active', last_notified REAL,
                UNIQUE(owner,norm,first_due,repeat));
              CREATE INDEX IF NOT EXISTS reminders_owner ON reminders(owner,state,next_due);
            """)

    @contextmanager
    def db(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def memory_save(self, value, source="manual"):
        value = clean(value)
        if is_sensitive(value):
            raise ValueError("That may be sensitive and wasn't saved.")
        with self.db() as db:
            db.execute("INSERT INTO memory(owner,text,norm,source,updated) VALUES(?,?,?,?,?) "
                       "ON CONFLICT(owner,norm) DO UPDATE SET updated=excluded.updated",
                       (self.owner, value, value.casefold(), source, self.clock()))
            return db.execute("SELECT id FROM memory WHERE owner=? AND norm=?",
                              (self.owner, value.casefold())).fetchone()[0]

    def maybe_remember(self, value):
        if len(value) > 180 or not AUTO.match(value) or "?" in value or is_sensitive(value):
            return None
        return self.memory_save(value, "auto")

    def memories(self, query="", limit=25):
        terms = words(query)
        with self.db() as db:
            rows = [dict(row) for row in db.execute(
                "SELECT id,text,source FROM memory WHERE owner=? ORDER BY updated DESC,id DESC LIMIT 500",
                (self.owner,))]
        if terms:
            rows = sorted((row for row in rows if terms & words(row["text"])),
                          key=lambda row: -len(terms & words(row["text"])))
        return rows[:limit]

    def memory_edit(self, ident, value):
        value = clean(value)
        if is_sensitive(value):
            raise ValueError("That may be sensitive and wasn't saved.")
        try:
            with self.db() as db:
                return bool(db.execute("UPDATE memory SET text=?,norm=?,source='manual',updated=? "
                                       "WHERE owner=? AND id=?",
                                       (value, value.casefold(), self.clock(), self.owner,
                                        as_id(ident))).rowcount)
        except sqlite3.IntegrityError:
            raise ValueError("That memory already exists.") from None

    def forget(self, ident):
        with self.db() as db:
            return bool(db.execute("DELETE FROM memory WHERE owner=? AND id=?",
                                   (self.owner, as_id(ident))).rowcount)

    def remember_turn(self, value, answer):
        if is_sensitive(value) or is_sensitive(answer):
            return
        with self.db() as db:
            db.execute("INSERT INTO turns(owner,user_text,answer) VALUES(?,?,?)",
                       (self.owner, value[:2500], answer[:2500]))
            db.execute("DELETE FROM turns WHERE owner=? AND id NOT IN ("
                       "SELECT id FROM turns WHERE owner=? ORDER BY id DESC LIMIT 100)",
                       (self.owner, self.owner))

    def history(self, limit=5):
        with self.db() as db:
            rows = db.execute("SELECT user_text,answer FROM turns WHERE owner=? ORDER BY id DESC LIMIT ?",
                              (self.owner, limit)).fetchall()
        return [tuple(row) for row in reversed(rows)]

    def clear_history(self):
        with self.db() as db:
            db.execute("DELETE FROM turns WHERE owner=?", (self.owner,))

    def add_action(self, kind, title, due=None, *, db=None):
        if db is None:
            with self.db() as db:
                db.execute("BEGIN IMMEDIATE")
                return self.add_action(kind, title, due, db=db)
        title = clean(title)
        existing = db.execute("SELECT id FROM actions WHERE owner=? AND kind=? "
                              "AND title=? COLLATE NOCASE AND due IS ? AND status='open'",
                              (self.owner, kind, title, due)).fetchone()
        if existing:
            return existing[0]
        return db.execute("INSERT INTO actions(owner,kind,title,due) VALUES(?,?,?,?)",
                          (self.owner, kind, title, due)).lastrowid

    def actions(self, kind, limit=25):
        with self.db() as db:
            return [dict(row) for row in db.execute(
                "SELECT id,title,due,status,progress FROM actions WHERE owner=? AND kind=? "
                "ORDER BY status='open' DESC,due IS NULL,due,id LIMIT ?",
                (self.owner, kind, limit))]

    def task_snapshot(self, ident, *, db):
        row = db.execute("SELECT title,due,status FROM actions WHERE owner=? AND kind='task' AND id=?",
                         (self.owner,as_id(ident))).fetchone()
        return dict(row) if row is not None else None

    def update_task_verified(self, ident, original, changes, *, db):
        """Caller holds a transaction spanning save, readback, and replay state."""
        before = self.task_snapshot(ident,db=db)
        if before is None or before != original:
            return None
        title,due=clean(changes["title"]),changes["due"]
        cursor=db.execute("UPDATE actions SET title=?,due=? WHERE owner=? AND kind='task' AND id=?",
                          (title,due,self.owner,as_id(ident)))
        after=self.task_snapshot(ident,db=db)
        if cursor.rowcount!=1 or after!={**before,"title":title,"due":due}:
            raise ValueError("I couldn’t verify the saved task. The edit was not committed.")
        return after

    def edit_action(self, kind, ident, **changes):
        fields = {}
        for name, value in changes.items():
            if name not in {"title", "due", "status", "progress"}:
                raise ValueError("Unknown action field.")
            if name in {"title", "progress"}:
                value = clean(value)
            if name == "status" and value not in {"open", "done", "archived"}:
                raise ValueError("Status must be open, done, or archived.")
            fields[name] = value
        if not fields:
            raise ValueError("No changes requested.")
        ident=as_id(ident)
        with self.db() as db:
            count=db.execute("UPDATE actions SET " + ",".join(f"{k}=?" for k in fields)
                             + " WHERE owner=? AND kind=? AND id=?",
                             (*fields.values(),self.owner,kind,ident)).rowcount
            if count==0:
                return False
            row=db.execute("SELECT title,due,status,progress FROM actions WHERE owner=? AND kind=? AND id=?",
                           (self.owner,kind,ident)).fetchone()
            if count!=1 or row is None or any(row[key]!=value for key,value in fields.items()):
                raise ValueError("I couldn’t verify the saved record. The edit was not committed.")
            return True

    def delete_action(self, kind, ident):
        with self.db() as db:
            return bool(db.execute("DELETE FROM actions WHERE owner=? AND kind=? AND id=?",
                                   (self.owner, kind, as_id(ident))).rowcount)

    def add_reminder(self, title, due, repeat="once", *, db=None):
        title = clean(title)
        if repeat not in {"once", "daily", "weekly"}:
            raise ValueError("Repeat must be once, daily, or weekly.")
        if due <= self.clock():
            raise ValueError("Choose a future time.")
        if db is None:
            with self.db() as conn:
                return self.add_reminder(title,due,repeat,db=conn)
        db.execute("INSERT OR IGNORE INTO reminders(owner,title,norm,first_due,next_due,repeat) "
                   "VALUES(?,?,?,?,?,?)", (self.owner, title, title.casefold(), due, due, repeat))
        row = db.execute("SELECT id,state FROM reminders WHERE owner=? AND norm=? AND first_due=? "
                         "AND repeat=?", (self.owner, title.casefold(), due, repeat)).fetchone()
        if row["state"] == "cancelled":
            raise ValueError("An identical reminder was cancelled. Choose a different time or title.")
        return row["id"]

    def reminders(self, limit=25):
        with self.db() as db:
            return [dict(row) for row in db.execute(
                "SELECT id,title,next_due,repeat,state,last_notified FROM reminders WHERE owner=? "
                "ORDER BY state='active' DESC,next_due,id LIMIT ?", (self.owner, limit))]

    def cancel_reminder(self, ident):
        with self.db() as db:
            return bool(db.execute("UPDATE reminders SET state='cancelled' WHERE id=? AND owner=? "
                                   "AND state='active'", (as_id(ident), self.owner)).rowcount)

    def claim_due(self, enqueue=None):
        """Claim due occurrences and optionally add them to an outbox in the same transaction."""
        now = self.clock()
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            rows = db.execute("SELECT id,title,next_due,repeat FROM reminders WHERE owner=? "
                              "AND state='active' AND next_due<=? ORDER BY next_due,id LIMIT 100",
                              (self.owner, now)).fetchall()
            for row in rows:
                if enqueue is not None:
                    enqueue(db, row)
                due, repeat = row["next_due"], row["repeat"]
                if repeat == "once":
                    db.execute("UPDATE reminders SET state='fired',last_notified=? WHERE id=?",
                               (now, row["id"]))
                else:
                    step = 1 if repeat == "daily" else 7
                    local = datetime.fromtimestamp(due, self.tz)
                    today = datetime.fromtimestamp(now, self.tz)
                    missed = max(0, (today.date() - local.date()).days // step)
                    next_at = local + timedelta(days=step * missed)
                    while next_at.timestamp() <= now:
                        next_at += timedelta(days=step)
                    db.execute("UPDATE reminders SET next_due=?,last_notified=? WHERE id=?",
                               (next_at.timestamp(), now, row["id"]))
        return [dict(row) for row in rows]

    def display(self, value):
        return datetime.fromtimestamp(value, self.tz).strftime("%Y-%m-%d %H:%M %Z") if value is not None else ""
