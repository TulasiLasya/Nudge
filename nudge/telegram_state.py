"""Additive Telegram migration and durable inbox/outbox using Phase 1 SQLite."""
import json
from datetime import datetime
from collections.abc import Mapping

class State:
    def __init__(self, store, namespace):
        self.s, self.ns = store, namespace
        with store.db() as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS tg_state (
                ns TEXT, key TEXT, value TEXT NOT NULL, PRIMARY KEY(ns,key));
            CREATE TABLE IF NOT EXISTS tg_inbox (
                ns TEXT, id INTEGER, payload TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'queued',
                created REAL NOT NULL, PRIMARY KEY(ns,id));
            CREATE TABLE IF NOT EXISTS tg_outbox (
                ns TEXT, key TEXT, method TEXT NOT NULL, payload TEXT NOT NULL, blob BLOB,
                status TEXT NOT NULL DEFAULT 'queued', attempt INTEGER NOT NULL DEFAULT 0,
                ready REAL NOT NULL, created REAL NOT NULL, PRIMARY KEY(ns,key));
            CREATE INDEX IF NOT EXISTS tg_outbox_due ON tg_outbox(ns,status,ready);
            """)

    def get(self, key, default=None, db=None):
        if db is None:
            with self.s.db() as conn:
                return self.get(key, default, conn)
        row = db.execute("SELECT value FROM tg_state WHERE ns=? AND key=?", (self.ns,key)).fetchone()
        return json.loads(row[0]) if row else default

    def put(self, key, value, db=None):
        if db is None:
            with self.s.db() as conn:
                return self.put(key, value, conn)
        db.execute("INSERT OR REPLACE INTO tg_state VALUES(?,?,?)", (self.ns,key,json.dumps(value)))

    def receive(self, updates, authorize, polling=False):
        """Persist authorized updates before advancing Telegram's long-poll offset."""
        now = self.s.clock()
        with self.s.db() as db:
            db.execute("BEGIN IMMEDIATE")
            offset = (self.get("offset", 0, db) if now-self.get("offset_seen", 0, db) <= 6*86400 else 0)
            for update in updates:
                if not isinstance(update, Mapping) or type(update.get("update_id")) is not int:
                    continue
                uid = update["update_id"]
                if uid < 0 or uid >= 2**62:
                    continue
                body = authorize(update)
                if body is not None:
                    db.execute("INSERT OR IGNORE INTO tg_inbox(ns,id,payload,created) VALUES(?,?,?,?)",
                               (self.ns, uid, json.dumps(body), now))
                if polling:
                    offset = max(offset, uid+1)
            if polling and updates:
                self.put("offset", offset, db)
                self.put("offset_seen", now, db)

    def offset(self):
        # Telegram may choose a fresh random update_id after a week without updates.
        if self.s.clock() - self.get("offset_seen", 0) > 6 * 86400:
            return 0
        return self.get("offset", 0)

    def next_update(self):
        with self.s.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT id,payload FROM tg_inbox WHERE ns=? AND status='queued' ORDER BY id LIMIT 1",
                             (self.ns,)).fetchone()
            if row:
                db.execute("UPDATE tg_inbox SET status='processing' WHERE ns=? AND id=?",
                           (self.ns,row["id"]))
                return row["id"], json.loads(row["payload"])
            return None

    def enqueue(self, key, method, data, db=None, blob=None):
        if db is None:
            with self.s.db() as conn:
                return self.enqueue(key, method, data, conn, blob=blob)
        now = self.s.clock()
        return bool(db.execute("INSERT OR IGNORE INTO tg_outbox(ns,key,method,payload,blob,ready,created)"
                               " VALUES(?,?,?,?,?,?,?)",
                               (self.ns,key,method,json.dumps(data),blob,now,now)).rowcount)

    def finish_update(self, ident, responses):
        with self.s.db() as db:
            for i, (method, data, blob) in enumerate(responses):
                self.enqueue(f"update:{ident}:{i}", method, data, db, blob=blob)
            db.execute("UPDATE tg_inbox SET status='done',payload='{}' WHERE ns=? AND id=?",
                       (self.ns,ident))

    def recover(self):
        """Do not replay writes or sends with an unknowable outcome."""
        with self.s.db() as db:
            db.execute("UPDATE tg_inbox SET status='interrupted',payload='{}' WHERE ns=? AND status='processing'",
                       (self.ns,))
            db.execute("UPDATE tg_outbox SET status='uncertain',payload='{}',blob=NULL "
                       "WHERE ns=? AND status='sending'", (self.ns,))

    def prune(self):
        cutoff = self.s.clock() - 10 * 86400
        now=self.s.clock()
        with self.s.db() as db:
            for key in ("conversation-pending-v1","conversation-last-action-v1","task-edit-draft-v1"):
                value=self.get(key,None,db)
                if value and now>=value["expires"]:
                    self.put(key,None,db)
            db.execute("DELETE FROM tg_inbox WHERE ns=? AND created<? AND status IN ('done','interrupted')",
                       (self.ns,cutoff))
            db.execute("DELETE FROM tg_outbox WHERE ns=? AND created<? "
                       "AND status='expired' AND key LIKE 'opportunity:%'", (self.ns,cutoff))
            # Keep other alert and briefing dedupe keys; purge completed per-update response keys.
            db.execute("DELETE FROM tg_outbox WHERE ns=? AND created<? "
                       "AND status='sent' AND key LIKE 'update:%'", (self.ns,cutoff))

    def next_delivery(self, quiet=False):
        with self.s.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM tg_outbox WHERE ns=? AND status='queued' AND ready<=? "
                             "AND (?=0 OR key LIKE 'update:%') ORDER BY ready,rowid LIMIT 1",
                             (self.ns,self.s.clock(),int(quiet))).fetchone()
            if not row:
                return None
            db.execute("UPDATE tg_outbox SET status='sending' WHERE ns=? AND key=?", (self.ns,row["key"]))
            return dict(row)

    def settle(self, row, state, retry_in=0):
        with self.s.db() as db:
            db.execute("UPDATE tg_outbox SET status=?,attempt=attempt+1,ready=?,"
                       " payload=CASE WHEN ?='queued' THEN payload ELSE '{}' END,"
                       " blob=CASE WHEN ?='queued' THEN blob ELSE NULL END"
                       " WHERE ns=? AND key=?",
                       (state,self.s.clock()+retry_in,state,state,self.ns,row["key"]))

    def issues(self):
        with self.s.db() as db:
            rows = db.execute("SELECT status, COUNT(*) FROM tg_outbox WHERE ns=? AND status IN "
                              "('queued','failed','uncertain') GROUP BY status", (self.ns,))
            counts = dict(rows)
            counts["interrupted"] = db.execute(
                "SELECT count(*) FROM tg_inbox WHERE ns=? AND status='interrupted'", (self.ns,)).fetchone()[0]
            return counts

def local_minutes(clock, timezone):
    moment = datetime.fromtimestamp(clock, timezone)
    return moment, moment.hour*60 + moment.minute
