"""Small JSON HTTP client for public market-data endpoints. No API keys."""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request


class HttpError(RuntimeError):
    def __init__(self, url: str, status: int, body: str):
        super().__init__(f"HTTP {status} {url}: {body[:240]}")
        self.url = url
        self.status = status


def get_json(
    url: str,
    *,
    timeout: int,
    headers: dict[str, str] | None = None,
    attempts: int = 3,
) -> object:
    last_error: Exception | None = None
    for attempt in range(attempts):
        request = urllib.request.Request(url, headers={"User-Agent": "altmomentum/0.1", "Accept": "application/json", **(headers or {})})
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            last_error = HttpError(url, exc.code, body)
            if exc.code not in {429, 500, 502, 503, 504} or attempt + 1 == attempts:
                raise last_error from exc
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            last_error = exc
            if attempt + 1 == attempts:
                raise
        time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"请求失败: {url}") from last_error


def coingecko_headers(api_key_env: str) -> dict[str, str]:
    """Optional header. Empty config means no key is read and none is sent."""
    name = (api_key_env or "").strip()
    if not name:
        return {}
    key = os.environ.get(name, "").strip()
    if not key:
        return {}
    return {"x-cg-demo-api-key": key}
