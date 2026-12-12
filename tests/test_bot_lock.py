import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from nudge.locking import DuplicateWorker, single_bot, single_worker
from nudge.telegram import main

class WorkerLocks(unittest.TestCase):
    def test_private_token_lock_is_independent_of_database_and_releases(self):
        with tempfile.TemporaryDirectory() as name:
            folder=Path(name)
            tokens=folder/"token-locks"
            with single_worker(folder/"first.db"), single_bot("fixture-token",tokens):
                with single_worker(folder/"second.db"):
                    with self.assertRaisesRegex(DuplicateWorker,"Stop it first"):
                        with single_bot("fixture-token",tokens):
                            self.fail("duplicate token")
                    with single_bot("fixture-other",tokens):
                        pass
            with single_bot("fixture-token",tokens):
                pass
            self.assertEqual(tokens.stat().st_mode & 0o777,0o700)
            for lock in tokens.iterdir():
                self.assertNotIn("fixture",lock.name)
                self.assertEqual(lock.stat().st_mode & 0o777,0o600)
                self.assertEqual(lock.read_bytes(),b"")

    def test_cli_duplicate_rejects_before_build_or_api_and_stops_restart_retries(self):
        with tempfile.TemporaryDirectory() as name, patch.dict(os.environ,{"HOME":name}):
            with single_bot("fixture-token"), patch("nudge.telegram.config",return_value={
                    "TELEGRAM_BOT_TOKEN":"fixture-token"}), patch("nudge.telegram.build") as build:
                self.assertEqual(main([]),78)
                build.assert_not_called()
