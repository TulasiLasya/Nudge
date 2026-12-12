"""Minimal Gemini Developer API transport; no SDK or external dependencies."""
import json
import re
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .usage import BudgetExceeded

class ProviderError(Exception):
    """Sanitized provider error, safe to print."""

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None  # Never forward the API key to a different origin.

class Gemini:
    def __init__(self, key, model, opener=None, *, max_response=262144, usage=None):
        if not key or not re.fullmatch(r"[A-Za-z0-9_.-]+", key):
            raise ValueError("Set GEMINI_API_KEY in your local environment.")
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,79}", model):
            raise ValueError("Use a Gemini model ID without a URL or models/ prefix.")
        self._key = key
        self.usage = usage
        self.max_response = min(max_response,6_000_000)
        self.url = (
            "https://generativelanguage.googleapis.com/v1beta/models/"
            f"{model}:generateContent"
        )
        self.opener = opener or build_opener(NoRedirect())

    def generate(self, body):
        request = Request(self.url, data=json.dumps(body).encode("utf-8"),
                          headers={"Content-Type": "application/json", "x-goog-api-key": self._key})
        try:
            day = self.usage.reserve() if self.usage else None
        except BudgetExceeded as exc:
            raise ProviderError(str(exc)) from None
        try:
            with self.opener.open(request, timeout=20) as response:
                raw = response.read(self.max_response+1)
                if len(raw) > self.max_response:
                    raise ProviderError("Gemini returned an unexpectedly large response.")
                result = json.loads(raw)
        except HTTPError as exc:
            with exc:
                code = exc.code
                if code == 429:
                    if self.usage:
                        retry = (exc.headers.get("Retry-After") or "").strip() if exc.headers else ""
                        seconds = max(1, min(int(retry), 3600)) if re.fullmatch(r"[0-9]{1,8}", retry) else 60
                        self.usage.pause(seconds)
                    raise ProviderError(
                        "Gemini rate limit reached. Retry later or check your project's quota in AI Studio."
                    ) from None
                if code in {401, 403}:
                    raise ProviderError("Gemini rejected the key or project access. Check AI Studio.") from None
                if code == 404:
                    raise ProviderError("Gemini model unavailable. Check GEMINI_MODEL in AI Studio.") from None
                if code >= 500:
                    raise ProviderError("Gemini is temporarily unavailable. Retry later.") from None
                raise ProviderError(f"Gemini rejected the request (HTTP {code}).") from None
        except (OSError, URLError, HTTPException):
            raise ProviderError("Could not reach Gemini. Check your connection or use offline mode.") from None
        except (UnicodeError, ValueError, RecursionError):
            raise ProviderError("Gemini returned invalid JSON.") from None
        if not isinstance(result, dict):
            raise ProviderError("Gemini returned an invalid response.")
        if self.usage:
            self.usage.observe(day,result)
        return result
