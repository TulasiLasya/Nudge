import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from nudge.preflight import check


BASE = Path(__file__).resolve().parents[1]
FIXTURE_TOKEN = "12345:synthetic-preflight-fixture"


class PreflightTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        self.env = {**os.environ, "HOME": str(self.home)}
        result = subprocess.run(["bash", "deploy/install.sh"], cwd=BASE, env=self.env,
                                capture_output=True, text=True, timeout=25)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.app = self.home / ".local/share/nudge/app"
        self.state = self.home / ".local/state/nudge"
        self.config = self.home / ".config/nudge/.env"

    def configure(self, text=""):
        self.config.write_text(
            f"TELEGRAM_BOT_TOKEN={FIXTURE_TOKEN}\nTELEGRAM_OWNER_ID=777000001\n" + text,
            encoding="utf-8",
        )

    def preflight(self):
        result = subprocess.run([sys.executable, "-m", "nudge.preflight"], cwd=self.app,
                                env=self.env, capture_output=True, text=True, timeout=10)
        self.assertEqual(result.stderr, "")
        self.assertNotIn(FIXTURE_TOKEN, result.stdout)
        self.assertNotIn("777000001", result.stdout)
        return result.returncode, json.loads(result.stdout)

    def test_blank_template_reports_only_static_format_failures(self):
        status, report = self.preflight()
        self.assertEqual(status, 1)
        self.assertEqual({name for name, ok in report["checks"].items() if not ok},
                         {"telegram_token_format", "telegram_owner_id_format"})
        self.assertFalse(report["ready"])
        self.assertFalse((self.state / "data.sqlite3").exists())

    def test_configured_release_is_read_only_and_ignores_shell_config_overrides(self):
        self.configure()
        self.env["TELEGRAM_BOT_TOKEN"] = ""
        self.env["NUDGE_MODE"] = "gemini"
        previous = self.config.read_bytes()
        status, report = self.preflight()
        self.assertEqual(status, 0)
        self.assertTrue(report["ready"])
        self.assertEqual(previous, self.config.read_bytes())
        self.assertFalse((self.state / "data.sqlite3").exists())
        self.assertFalse((self.state / "health.json").exists())
        with patch("socket.socket", side_effect=AssertionError("no network")):
            self.assertTrue(check(self.home)["ready"])

    def test_invalid_settings_are_redacted(self):
        self.configure('NUDGE_MODE=gemini\nGEMINI_API_KEY="need not print"\nNUDGE_TIMEZONE=Invalid/Name\n')
        status, report = self.preflight()
        self.assertEqual(status, 1)
        self.assertFalse(report["checks"]["gemini_credential_format"])
        self.assertFalse(report["checks"]["timezone"])
        self.assertNotIn("need not print", json.dumps(report))
        self.assertNotIn("Invalid/Name", json.dumps(report))

    def test_public_or_nonregular_config_is_not_read(self):
        self.configure()
        self.config.chmod(0o644)
        with patch("nudge.preflight.config", side_effect=AssertionError("should not read")):
            self.assertFalse(check(self.home)["checks"]["private_config"])
        self.config.unlink()
        os.mkfifo(self.config, 0o600)
        status, report = self.preflight()
        self.assertEqual(status, 1)
        self.assertFalse(report["checks"]["private_config"])

    def test_reject_loose_state_and_missing_unit_without_touching_state(self):
        self.configure()
        self.state.chmod(0o755)
        (self.home / ".config/systemd/user/nudge-health.timer").unlink()
        status, report = self.preflight()
        self.assertEqual(status, 1)
        self.assertFalse(report["checks"]["private_state"])
        self.assertFalse(report["checks"]["user_unit_files"])
        self.assertEqual(self.state.stat().st_mode & 0o777, 0o755)

    def test_invalid_new_watch_configuration_fails_before_activation(self):
        self.configure("NUDGE_DISCOVERY_FOSS=yes\nNUDGE_DEADLINE_HINTS=wrong\nNUDGE_WATCH_SOURCES=drive\n")
        status, report = self.preflight()
        self.assertEqual(status, 1)
        for name in ("opportunity_config", "boolean_settings", "watch_sources"):
            self.assertIs(report["checks"][name], False)
