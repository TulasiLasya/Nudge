"""Deployment operations tested offline in throwaway directories."""
import json
import os
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from nudge.ops import OpsError, health, prune, restore, snapshot
from nudge.store import Store

BASE = Path(__file__).resolve().parents[1]

class Operations(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.db = self.root / "active.sqlite3"
        self.backups = self.root / "backups"
        self.store = Store(self.db, "Asia/Kolkata")
        with self.store.db() as db:
            db.execute("INSERT INTO memory(owner,text,norm,source,updated) VALUES(?,?,?,?,?)",
                       ("local","Sample","sample","explicit",1))
        self.hb = self.root / "health.json"

    def _rows(self, path):
        with closing(sqlite3.connect(path)) as db:
            return db.execute("SELECT text FROM memory ORDER BY id").fetchall()

    def _heartbeat(self, **changes):
        data = {"mode":"polling", "heartbeat_epoch":1700000000, "last_telegram_ok_epoch":1700000000}
        self.hb.write_text(json.dumps({**data, **changes}))
        self.hb.chmod(0o600)

    def test_wal_consistent_online_backup_does_not_include_uncommitted_data(self):
        with closing(sqlite3.connect(self.db, timeout=1)) as current:
            current.execute("BEGIN")
            current.execute("INSERT INTO memory(owner,text,norm,source,updated) VALUES(?,?,?,?,?)",
                            ("local","Uncommitted","uncommitted","explicit",2))
            copy = snapshot(self.db, self.backups)
            current.rollback()
        self.assertEqual(self._rows(copy), [("Sample",)])
        self.assertEqual(copy.stat().st_mode & 0o777, 0o600)
        self.assertFalse(Path(str(copy) + "-wal").exists())
        self.assertFalse(Path(str(copy) + "-shm").exists())
        self.assertFalse(list(self.backups.glob(".nudge-*")))

    def test_restore_needs_explicit_confirmation_keeps_old_state(self):
        copy = snapshot(self.db, self.backups)
        with self.store.db() as db:
            db.execute("UPDATE memory SET text='Replacement'")
        with self.assertRaisesRegex(OpsError, "confirm-stopped"):
            restore(copy, self.db, self.backups)
        self.assertEqual(self._rows(self.db), [("Replacement",)])
        safety = restore(copy, self.db, self.backups, confirm_stopped=True)
        self.assertTrue(safety.name.startswith("nudge-pre-restore-"))
        self.assertEqual(self._rows(self.db), [("Sample",)])
        self.assertEqual(self._rows(safety), [("Replacement",)])

    def test_restore_invalid_sqlite_database_leaves_original(self):
        path = self.root / "not-nudge.sqlite3"
        with closing(sqlite3.connect(path)) as db:
            db.execute("CREATE TABLE other (id INT)")
        path.chmod(0o600)
        with self.assertRaisesRegex(OpsError, "Nudge database"):
            restore(path, self.db, self.backups, confirm_stopped=True)
        self.assertEqual(self._rows(self.db), [("Sample",)])

    def test_retention_preserves_unrelated_safety_and_symlink(self):
        first = snapshot(self.db, self.backups)
        second = snapshot(self.db, self.backups)
        safety = snapshot(self.db, self.backups, kind="pre-restore")
        unrelated = self.backups / "my-own.sqlite3"
        unrelated.touch()
        symlink = self.backups / "nudge-backup-20260701T115930Z-deadbeef.sqlite3"
        symlink.symlink_to(unrelated)
        os.utime(first, (1, 1))
        self.assertEqual(prune(self.backups, keep=1), 1)
        self.assertFalse(first.exists())
        self.assertTrue(all(p.exists() for p in [second,safety,unrelated,symlink]))

    def test_open_or_unrelated_backup_directory_is_rejected(self):
        self.backups.mkdir(mode=0o755)
        self.backups.chmod(0o755)
        with self.assertRaisesRegex(OpsError, "owner-only"):
            snapshot(self.db, self.backups)

    def test_heartbeat_requires_recent_loop_and_telegram(self):
        self._heartbeat()
        self.assertTrue(health(self.db, self.hb, now=1700000020)["healthy"])
        self.assertFalse(health(self.db, self.hb, now=1700000350)["healthy"])
        self._heartbeat(mode="webhook", last_telegram_ok_epoch=1699999000)
        failure = health(self.db, self.hb, now=1700000020)
        self.assertEqual(failure["mode"],"webhook")
        self.assertFalse(failure["healthy"])
        self.assertFalse(failure["telegram_fresh"])
        self._heartbeat(mode="stopped")
        self.assertFalse(health(self.db, self.hb, now=1700000000)["healthy"])

    def test_null_future_and_malformed_heartbeat_values(self):
        self._heartbeat(last_telegram_ok_epoch=None)
        self.assertFalse(health(self.db, self.hb, now=1700000050)["healthy"])
        self._heartbeat(heartbeat_epoch=1700000100)
        self.assertFalse(health(self.db, self.hb, now=1700000000)["healthy"])
        self._heartbeat(heartbeat_epoch=True)
        with self.assertRaisesRegex(OpsError,"timestamps"):
            health(self.db, self.hb, now=1700000000)

    def test_cli_health_exit_and_no_credentials(self):
        self._heartbeat(last_telegram_ok_epoch=None)
        result = subprocess.run(["/usr/bin/python3","-m","nudge.ops","--db",str(self.db),
             "health","--heartbeat",str(self.hb)],cwd=BASE,capture_output=True,text=True)
        self.assertEqual(result.returncode,1)
        self.assertIsNone(json.loads(result.stdout)["telegram_ok_age_seconds"])

class Install(unittest.TestCase):
    def test_install_is_staged_and_preserves_existing_config_and_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            env = {**os.environ, "HOME":str(home)}
            for check in range(2):
                r = subprocess.run(["bash","deploy/install.sh"],cwd=BASE,env=env,
                                   capture_output=True,text=True,timeout=25)
                self.assertEqual(r.returncode,0,r.stderr)
                self.assertIn("without starting any service",r.stdout)
                self.assertTrue((home/".config/systemd/user/nudge.service").is_file())
                current = (home/".local/share/nudge/app").resolve()
                self.assertEqual((current/".env").resolve(),home/".config/nudge/.env")
                config = home/".config/nudge/.env"
                self.assertEqual(config.stat().st_mode & 0o777,0o600)
                if check == 0:
                    config.write_text("PRIVATE_PLACEHOLDER=do-not-overwrite")
                    first = current
                else:
                    self.assertEqual(config.read_text(),"PRIVATE_PLACEHOLDER=do-not-overwrite")
                    self.assertNotEqual(first,current)
                    self.assertTrue(first.exists())
            state = home/".local/state/nudge"
            self.assertEqual((state/"oauth").stat().st_mode & 0o777,0o700)
            self.assertFalse((state/"data.sqlite3").exists())

    @unittest.skipUnless(shutil.which("systemd-analyze"),"systemd-analyze not installed")
    def test_unit_static_verification(self):
        with tempfile.TemporaryDirectory() as runtime:
            env = {**os.environ,"XDG_RUNTIME_DIR":runtime}
            names = sorted(str(p) for p in (BASE/"deploy").glob("nudge*"))
            result = subprocess.run(["systemd-analyze","--user","verify","--man=no",*names],
                                    capture_output=True,text=True,env=env,timeout=15)
            self.assertEqual(result.returncode,0,result.stderr)
