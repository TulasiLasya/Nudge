"""Concurrent, private OAuth cache checks using fake token endpoints only."""
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier, Event, Lock
from unittest.mock import patch
from urllib.parse import parse_qs

from nudge.oauth import OAuthError, read_token, save_token


class MockEndpoint:
    def __init__(self, callback):
        self.callback = callback
        self.calls = []
        self.lock = Lock()

    def open(self, request, timeout):
        with self.lock:
            self.calls.append((request,timeout))
        return io.BytesIO(json.dumps(self.callback(request)).encode())


def expired():
    return {"access_token":"mock-expired", "refresh_token":"mock-original-refresh", "expires_at":0}


class RefreshLockTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.config = {"NUDGE_OAUTH_DIR":str(self.root),
                       "GOOGLE_CLIENT_ID":"mock.apps.googleusercontent.com",
                       "GOOGLE_CLIENT_SECRET":"fake-secret"}

    def test_concurrent_same_provider_one_exchange_and_rotated_token_persists(self):
        path = self.root/"gmail.json"
        save_token(path, expired())
        ready = Barrier(8)
        def exchange(request):
            values = parse_qs(request.data.decode())
            self.assertEqual(values["refresh_token"], ["mock-original-refresh"])
            # Keep the gate occupied long enough for other threads to see a stale cache.
            time.sleep(.10)
            return {"access_token":"mock-new", "refresh_token":"mock-rotated", "expires_in":3600}
        endpoint = MockEndpoint(exchange)
        def use(_):
            ready.wait(3)
            return read_token("gmail",self.config,endpoint)
        with ThreadPoolExecutor(max_workers=8) as pool:
            self.assertEqual(list(pool.map(use,range(8))), ["mock-new"] * 8)
        self.assertEqual(len(endpoint.calls),1)
        self.assertEqual(json.loads(path.read_text())["refresh_token"],"mock-rotated")
        gate = self.root/"gmail.json.lock"
        self.assertEqual(gate.stat().st_mode & 0o777,0o600)
        self.assertEqual(path.stat().st_mode & 0o777,0o600)
        self.assertEqual(list(self.root.glob(".new-*")),[])

    def test_providers_have_independent_gates(self):
        for name in ("gmail","calendar"):
            save_token(self.root/(name+".json"), expired())
        sync = Barrier(2)
        endpoint = MockEndpoint(lambda _: (
            sync.wait(2), {"access_token":"mock-fresh","expires_in":180})[1])
        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [pool.submit(read_token,name,self.config,endpoint) for name in ("gmail","calendar")]
            self.assertEqual([job.result(timeout=3) for job in jobs], ["mock-fresh"] * 2)
        self.assertEqual(len(endpoint.calls),2)

    def test_held_by_other_process_times_out_no_call_then_reuses_fresh_cache(self):
        path = self.root/"gmail.json"
        save_token(path, expired())
        child = subprocess.Popen([sys.executable,"-u","-c",
            "import fcntl,sys; p=open(sys.argv[1],'r+'); fcntl.flock(p,fcntl.LOCK_EX); "
            "print('locked'); sys.stdin.readline()",str(self.root/"gmail.json.lock")],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,text=True)
        endpoint = MockEndpoint(lambda _:{"access_token":"mock-new","expires_in":180})
        try:
            self.assertEqual(child.stdout.readline().strip(),"locked")
            with patch("nudge.oauth.LOCK_WAIT_SECONDS", .10):
                with self.assertRaisesRegex(OAuthError,"Another process is refreshing"):
                    read_token("gmail",self.config,endpoint)
            self.assertEqual(endpoint.calls,[])
        finally:
            child.communicate("\n",timeout=3)
        self.assertEqual(read_token("gmail",self.config,endpoint),"mock-new")
        self.assertEqual(read_token("gmail",self.config,endpoint),"mock-new")
        self.assertEqual(len(endpoint.calls),1)
        self.assertEqual(json.loads(path.read_text())["refresh_token"],"mock-original-refresh")

    def test_reconsent_save_waits_for_existing_refresh(self):
        path = self.root/"gmail.json"
        save_token(path, expired())
        in_flight, release = Event(), Event()
        def exchange(_):
            in_flight.set()
            self.assertTrue(release.wait(3))
            return {"access_token":"mock-after-refresh","refresh_token":"mock-rotated","expires_in":180}
        endpoint = MockEndpoint(exchange)
        after_login = {"access_token":"mock-new-consent","refresh_token":"mock-new-grant",
                       "expires_at":time.time()+3600}
        with ThreadPoolExecutor(max_workers=2) as pool:
            older = pool.submit(read_token,"gmail",self.config,endpoint)
            self.assertTrue(in_flight.wait(2))
            newer = pool.submit(save_token,path,after_login)
            self.assertFalse(newer.done())
            release.set()
            self.assertEqual(older.result(timeout=3),"mock-after-refresh")
            newer.result(timeout=3)
        self.assertEqual(read_token("gmail",self.config,endpoint),"mock-new-consent")
        self.assertEqual(json.loads(path.read_text())["refresh_token"],"mock-new-grant")

    def test_successive_short_lifetime_reads_reuse_a_still_fresh_token(self):
        save_token(self.root/"gmail.json", expired())
        endpoint = MockEndpoint(lambda _:{"access_token":"mock-new","expires_in":"15"})
        self.assertEqual(read_token("gmail",self.config,endpoint),"mock-new")
        self.assertEqual(read_token("gmail",self.config,endpoint),"mock-new")
        self.assertEqual(len(endpoint.calls),1)

    def test_unsafe_directory_lock_and_symlink_are_rejected_before_request(self):
        path = self.root/"gmail.json"
        save_token(path, expired())
        endpoint = MockEndpoint(lambda _:self.fail("token endpoint must not be called"))
        gate = self.root/"gmail.json.lock"
        gate.chmod(0o644)
        with self.assertRaisesRegex(OAuthError,"lock is not private"):
            read_token("gmail",self.config,endpoint)
        gate.unlink()
        unrelated = self.root/"unrelated"
        unrelated.write_text("unchanged")
        gate.symlink_to(unrelated)
        with self.assertRaises(OAuthError):
            read_token("gmail",self.config,endpoint)
        self.assertEqual(unrelated.read_text(),"unchanged")
        self.root.chmod(0o755)
        try:
            with self.assertRaisesRegex(OAuthError,"cache directory"):
                read_token("gmail",self.config,endpoint)
        finally:
            self.root.chmod(0o700)
        alternate = self.root/"alias"
        alternate.symlink_to(self.root,target_is_directory=True)
        with self.assertRaises(OAuthError):
            read_token("gmail",{**self.config,"NUDGE_OAUTH_DIR":str(alternate)},endpoint)
        self.assertEqual(endpoint.calls,[])

    def test_private_fresh_read_does_not_wait_for_or_create_lock(self):
        path = self.root/"gmail.json"
        save_token(path, {"access_token":"mock-cached","expires_at":time.time()+120})
        gate = self.root/"gmail.json.lock"
        gate.unlink()
        endpoint = MockEndpoint(lambda _: self.fail("no token exchange expected"))
        self.assertEqual(read_token("gmail",self.config,endpoint),"mock-cached")
        self.assertFalse(gate.exists())
        self.assertEqual(endpoint.calls,[])

    def test_invalid_token_inputs_are_not_forwarded_and_provider_failure_does_not_overwrite(self):
        path = self.root/"gmail.json"
        bad = {**expired(),"refresh_token":"fake\r\nunsafe"}
        save_token(path,bad)
        endpoint = MockEndpoint(lambda _:{"access_token":"fake\r\nunsafe","expires_in":180})
        with self.assertRaisesRegex(OAuthError,"consent expired"):
            read_token("gmail",self.config,endpoint)
        self.assertEqual(endpoint.calls,[])
        save_token(path,expired())
        with self.assertRaisesRegex(OAuthError,"token request failed"):
            read_token("gmail",self.config,endpoint)
        self.assertEqual(len(endpoint.calls),1)
        self.assertEqual(json.loads(path.read_text()),expired())
