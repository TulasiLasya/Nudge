"""User-run local authorization-code flow with PKCE; never authorize over Telegram."""
import argparse
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import stat
from http.client import HTTPException
import tempfile
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import Request, build_opener

from .gemini import NoRedirect

GOOGLE_SCOPES = {
    "gmail": "https://www.googleapis.com/auth/gmail.readonly",
    "calendar": "https://www.googleapis.com/auth/calendar.events.readonly",
    "drive": "https://www.googleapis.com/auth/drive.readonly",
}
PROVIDERS = (*GOOGLE_SCOPES, "outlook")
CONFIG = {
    "NUDGE_OAUTH_DIR": ".nudge/oauth",
    "GOOGLE_CLIENT_ID": "",
    "GOOGLE_CLIENT_SECRET": "",
    "OUTLOOK_CLIENT_ID": "",
    "OUTLOOK_TENANT": "common",
    "OUTLOOK_LOOPBACK_PORT": "8765",
    "GITHUB_TOKEN": "",
    "GITHUB_REPOSITORIES": "",
    "DRIVE_FILE_IDS": "",
}

class OAuthError(Exception):
    """Credential-safe error."""

def settings(provider, values):
    if provider in GOOGLE_SCOPES:
        client = values.get("GOOGLE_CLIENT_ID", "")
        if not client or not values.get("GOOGLE_CLIENT_SECRET"):
            raise OAuthError("Configure GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET for a Desktop app.")
        return {
            "auth": "https://accounts.google.com/o/oauth2/v2/auth",
            "token": "https://oauth2.googleapis.com/token",
            "scope": GOOGLE_SCOPES[provider],
            "client_id": client,
            "client_secret": values["GOOGLE_CLIENT_SECRET"],
            "port": 0,
        }
    if provider == "outlook":
        client = values.get("OUTLOOK_CLIENT_ID", "")
        tenant = values.get("OUTLOOK_TENANT", "common")
        if not client or not re.fullmatch(r"[a-zA-Z0-9.-]{1,100}", tenant):
            raise OAuthError("Configure OUTLOOK_CLIENT_ID and a valid OUTLOOK_TENANT.")
        try:
            port = int(values.get("OUTLOOK_LOOPBACK_PORT", "8765"))
            if not 1024 <= port <= 65535:
                raise ValueError
        except ValueError:
            raise OAuthError("OUTLOOK_LOOPBACK_PORT must be between 1024 and 65535.") from None
        base = f"https://login.microsoftonline.com/{tenant}/oauth2/v2.0/"
        return {"auth": base + "authorize", "token": base + "token", "scope": "offline_access Mail.Read",
                "client_id": client, "port": port}
    raise OAuthError("Unknown OAuth connector.")

def path_for(provider, values):
    if provider not in PROVIDERS:
        raise OAuthError("Unknown OAuth connector.")
    return Path(values.get("NUDGE_OAUTH_DIR", CONFIG["NUDGE_OAUTH_DIR"])) / (provider + ".json")

def save_token(path, data):
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".new-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)

def post_token(cfg, fields, opener=None):
    data = {"client_id": cfg["client_id"], **fields}
    if cfg.get("client_secret"):
        data["client_secret"] = cfg["client_secret"]
    req = Request(cfg["token"], data=urlencode(data).encode(), headers={
        "Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"})
    try:
        with (opener or build_opener(NoRedirect())).open(req, timeout=15) as response:
            raw = response.read(65537)
        if len(raw) > 65536:
            raise ValueError
        payload = json.loads(raw)
        if not isinstance(payload, dict) or not payload.get("access_token"):
            raise ValueError
        payload["expires_at"] = time.time() + int(payload.get("expires_in", 3600))
        return payload
    except HTTPError as exc:
        code = exc.code
        exc.close()
        raise OAuthError(f"OAuth endpoint returned {code}. Check consent and client settings.") from None
    except (URLError, OSError, ValueError, TypeError, OverflowError, HTTPException, RecursionError):
        raise OAuthError("OAuth token request failed. Check connection and client settings.") from None

def challenge(verifier):
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")

def read_token(provider, values, opener=None):
    path = path_for(provider, values)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
                raise OAuthError("OAuth cache must be a regular file owned by this account.")
            if info.st_mode & 0o077:
                raise OAuthError("OAuth cache is not private; set its permissions to 0600.")
            with os.fdopen(fd, "rb", closefd=False) as f:
                raw = f.read(65537)
            if len(raw) > 65536:
                raise OAuthError("OAuth cache is unexpectedly large. Run the local login again.")
            item = json.loads(raw)
        finally:
            os.close(fd)
    except FileNotFoundError:
        raise OAuthError(f"Not connected. Run python3 -m nudge.oauth login {provider} on your computer.") from None
    except (OSError, ValueError, RecursionError):
        raise OAuthError("OAuth cache is unreadable. Run the local login again.") from None
    try:
        if float(item.get("expires_at", 0)) > time.time() + 60 and item.get("access_token"):
            return item["access_token"]
        old_refresh = item.get("refresh_token")
    except (AttributeError, TypeError, ValueError):
        raise OAuthError("OAuth cache is unreadable. Run the local login again.") from None
    if not old_refresh:
        raise OAuthError(f"OAuth consent expired. Run python3 -m nudge.oauth login {provider} again.")
    cfg = settings(provider, values)
    fields = {"grant_type": "refresh_token", "refresh_token": old_refresh}
    if provider == "outlook":
        fields["scope"] = cfg["scope"]
    fresh = post_token(cfg, fields, opener)
    fresh.setdefault("refresh_token", old_refresh)
    try:
        save_token(path, fresh)
    except OSError:
        raise OAuthError("Cannot update private OAuth cache.") from None
    return fresh["access_token"]

def login(provider, values, *, wait=180, show=print, opener=None):
    cfg = settings(provider, values)
    verifier, state = secrets.token_urlsafe(48), secrets.token_urlsafe(32)
    callback_path = "/" if provider == "outlook" else "/callback"
    result = {}

    class Callback(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass  # Callback URL contains a one-time authorization code.

        def do_GET(self):
            parsed = urlsplit(self.path)
            args = parse_qs(parsed.query)
            valid = parsed.path == callback_path and hmac.compare_digest(
                args.get("state", [""])[0].encode(), state.encode())
            if valid:
                result["code"] = args.get("code", [""])[0]
            self.send_response(200 if valid else 404)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(
                b"Nudge authorization callback received. You can close this tab." if valid else b"Not found.")

    with HTTPServer(("127.0.0.1", cfg["port"]), Callback) as server:
        redirect = (f"http://localhost:{server.server_port}/" if provider == "outlook" else
                    f"http://127.0.0.1:{server.server_port}{callback_path}")
        query = {"client_id": cfg["client_id"], "redirect_uri": redirect, "scope": cfg["scope"],
                 "response_type": "code", "code_challenge": challenge(verifier),
                 "code_challenge_method": "S256", "state": state}
        if provider in GOOGLE_SCOPES:
            query.update(access_type="offline", prompt="consent")
        show("Open this URL in a browser on this same computer:\n" + cfg["auth"] + "?" + urlencode(query))
        end = time.monotonic() + wait
        server.timeout = 1
        while not result and time.monotonic() < end:
            server.handle_request()
    if not result.get("code"):
        raise OAuthError("Consent was not completed; no credentials were saved.")
    fresh = post_token(cfg, {"grant_type": "authorization_code", "code": result["code"],
                             "code_verifier": verifier, "redirect_uri": redirect}, opener)
    if not fresh.get("refresh_token"):
        raise OAuthError("No refresh token was granted; repeating credentials cannot be assumed.")
    save_token(path_for(provider, values), fresh)
    show(f"{provider} connected locally. No external records were changed.")

def local_config(dotenv=Path(".env")):
    values = dict(CONFIG)
    if dotenv.is_file():
        for line in dotenv.read_text(encoding="utf-8").splitlines():
            if not line.lstrip().startswith("#"):
                key, mark, value = line.partition("=")
                if mark and key.strip() in values:
                    values[key.strip()] = value.strip().strip("\"'")
    return {key: os.environ.get(key, value) for key, value in values.items()}

def main():
    parser = argparse.ArgumentParser(description="Authorize one read-only connector locally")
    parser.add_argument("action", choices=["login"])
    parser.add_argument("provider", choices=PROVIDERS)
    args = parser.parse_args()
    try:
        login(args.provider, local_config())
    except (OAuthError, OSError) as exc:
        parser.exit(1, (str(exc) if isinstance(exc, OAuthError) else "Local OAuth setup failed.") + "\n")

if __name__ == "__main__":
    main()
