"""Telegram Bot API transport. Tokens and server response bodies never enter logs."""
import json
import re
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener
from uuid import uuid4

from .gemini import NoRedirect

MAX_MEDIA = 4 * 1024 * 1024

class BotError(Exception):
    def __init__(self, status=0, retry_after=0):
        self.status, self.retry_after = status, retry_after
        super().__init__(f"Telegram HTTP/API status {status}" if status else "Telegram network error")

class BotAPI:
    def __init__(self, token, opener=None):
        if not re.fullmatch(r"[0-9]{5,20}:[A-Za-z0-9_-]{15,120}", token):
            raise ValueError("Set TELEGRAM_BOT_TOKEN locally (BotFather token).")
        self.base = "https://api.telegram.org/bot" + token + "/"
        self.files = "https://api.telegram.org/file/bot" + token + "/"
        self.opener = opener or build_opener(NoRedirect())

    def request(self, method, data=None, timeout=15, upload=None):
        if not re.fullmatch(r"[A-Za-z]+", method):
            raise ValueError("Invalid Bot API method.")
        data = data or {}
        if method=="sendMessage":
            data={"link_preview_options":{"is_disabled":True},**data}
        if upload:
            boundary = uuid4().hex
            def field(k, v):
                return (f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"'
                        f'\r\n\r\n{v}\r\n').encode()
            body = b"".join(field(k, v) for k, v in data.items())
            body += (f'--{boundary}\r\nContent-Disposition: form-data; name="voice"; '
                     'filename="nudge.ogg"\r\nContent-Type: audio/ogg\r\n\r\n').encode()
            body += upload + f"\r\n--{boundary}--\r\n".encode()
            content = "multipart/form-data; boundary=" + boundary
        else:
            body, content = json.dumps(data).encode(), "application/json"
        req = Request(self.base + method, data=body, headers={"Content-Type": content})
        try:
            with self.opener.open(req, timeout=timeout) as response:
                raw = response.read(2_000_001)
            if len(raw) > 2_000_000:
                raise BotError()
            result = json.loads(raw)
            if not isinstance(result, dict):
                raise BotError()
            if not result.get("ok"):
                raise BotError(int(result.get("error_code", 0)),
                               delay(result.get("parameters", {})))
            return result.get("result")
        except HTTPError as exc:
            with exc:
                try:
                    params = json.loads(exc.read(16_384)).get("parameters", {})
                except (ValueError, AttributeError, OSError, HTTPException, RecursionError):
                    params = {}
            raise BotError(exc.code, delay(params)) from None
        except (ValueError, TypeError, OSError, URLError, HTTPException, RecursionError):
            raise BotError() from None

    def download(self, file_id):
        file = self.request("getFile", {"file_id": file_id})
        if not isinstance(file, dict):
            raise BotError()
        path = file.get("file_path", "")
        size = file.get("file_size", 0)
        if (not isinstance(path, str) or not re.fullmatch(r"[A-Za-z0-9_./-]{1,230}", path)
                or path.startswith("/") or ".." in path.split("/")
                or type(size) is not int or not 0 <= size <= MAX_MEDIA):
            raise ValueError("File unavailable or too large.")
        try:
            with self.opener.open(Request(self.files + path), timeout=20) as response:
                blob = response.read(MAX_MEDIA + 1)
        except (OSError, URLError, HTTPException):
            raise BotError() from None
        if len(blob) > MAX_MEDIA:
            raise ValueError("File too large (4 MiB maximum).")
        return blob

def delay(params):
    raw = params.get("retry_after") if isinstance(params, dict) else None
    return max(1, min(raw, 3600)) if type(raw) is int else 30
