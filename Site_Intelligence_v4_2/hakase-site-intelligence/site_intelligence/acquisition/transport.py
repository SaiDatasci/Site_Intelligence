"""
HTTP transport for registry APIs.

* ``UrllibTransport`` — standard library, retries 429/5xx/network errors with
  exponential backoff (honouring Retry-After), spaces requests out.
* ``CurlTransport``   — the same contract via the system ``curl`` binary.
  The legacy client (api/services/ctgov.py) found ClinicalTrials.gov refusing
  Python's TLS client while accepting curl; this keeps that escape hatch.
* ``AutoTransport``   — urllib first; on HTTP 403 switches to curl for the
  rest of the session.

Failures raise ``TransportError``. Nothing here ever substitutes data.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from .. import ENGINE_VERSION

USER_AGENT = f"HakaseSiteIntelligence/{ENGINE_VERSION} (+registry ingestion)"
RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504})


class TransportError(RuntimeError):
    def __init__(self, message: str, *, status: int | None = None, url: str | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.url = url


class Transport(Protocol):
    def get_json(self, url: str, params: Mapping[str, Any] | None = None) -> Any: ...

    def post_json(self, url: str, body: Any) -> Any: ...


def build_url(url: str, params: Mapping[str, Any] | None) -> str:
    clean = {k: v for k, v in (params or {}).items() if v is not None and v != ""}
    return f"{url}?{urllib.parse.urlencode(clean)}" if clean else url


@dataclass
class RetryPolicy:
    attempts: int = 4
    base_delay: float = 1.0
    max_delay: float = 30.0

    def delay(self, attempt: int, retry_after: str | None = None) -> float:
        if retry_after and retry_after.strip().isdigit():
            return min(float(retry_after), self.max_delay)
        return min(self.base_delay * (2 ** attempt), self.max_delay)


class _Spacer:
    """Enforce a minimum interval between requests (simple client-side rate limit)."""

    def __init__(self, min_interval: float, clock: Callable[[], float], sleep: Callable[[float], None]) -> None:
        self.min_interval, self.clock, self.sleep = min_interval, clock, sleep
        self._last: float | None = None

    def wait(self) -> None:
        if self._last is not None:
            remaining = self.min_interval - (self.clock() - self._last)
            if remaining > 0:
                self.sleep(remaining)
        self._last = self.clock()


class UrllibTransport:
    def __init__(
        self,
        *,
        timeout: float = 30.0,
        min_interval: float = 0.35,
        retry: RetryPolicy | None = None,
        opener: Callable[..., Any] = urllib.request.urlopen,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.timeout, self.retry, self.opener, self.sleep = timeout, retry or RetryPolicy(), opener, sleep
        self._spacer = _Spacer(min_interval, clock, sleep)

    def get_json(self, url: str, params: Mapping[str, Any] | None = None) -> Any:
        return self._request(build_url(url, params), None)

    def post_json(self, url: str, body: Any) -> Any:
        return self._request(url, json.dumps(body).encode("utf-8"))

    def _request(self, full: str, data: bytes | None) -> Any:
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        if data is not None:
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(full, data=data, headers=headers, method="POST" if data else "GET")
        last_error: Exception | None = None
        for attempt in range(self.retry.attempts):
            self._spacer.wait()
            try:
                with self.opener(request, timeout=self.timeout) as response:
                    body = response.read()
                return json.loads(body)
            except urllib.error.HTTPError as exc:
                if exc.code not in RETRYABLE_STATUS or attempt == self.retry.attempts - 1:
                    raise TransportError(f"HTTP {exc.code} for {full}", status=exc.code, url=full) from exc
                last_error = exc
                self.sleep(self.retry.delay(attempt, exc.headers.get("Retry-After") if exc.headers else None))
            except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
                last_error = exc
                if attempt == self.retry.attempts - 1:
                    break
                self.sleep(self.retry.delay(attempt))
            except json.JSONDecodeError as exc:
                raise TransportError(f"non-JSON response from {full}", url=full) from exc
        raise TransportError(f"request failed after {self.retry.attempts} attempts: {last_error}", url=full)


class CurlTransport:
    def __init__(
        self,
        *,
        curl_path: str | None = None,
        timeout: float = 30.0,
        min_interval: float = 0.35,
        retry: RetryPolicy | None = None,
        runner: Callable[..., subprocess.CompletedProcess] = subprocess.run,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.curl = curl_path or shutil.which("curl") or "curl"
        self.timeout, self.retry, self.runner, self.sleep = timeout, retry or RetryPolicy(), runner, sleep
        self._spacer = _Spacer(min_interval, clock, sleep)

    def get_json(self, url: str, params: Mapping[str, Any] | None = None) -> Any:
        return self._request(build_url(url, params), None)

    def post_json(self, url: str, body: Any) -> Any:
        return self._request(url, json.dumps(body))

    def _request(self, full: str, data: str | None) -> Any:
        marker = "\n__HTTP_STATUS__:"
        cmd = [self.curl, "-sS", "--compressed", "-A", USER_AGENT, "-H", "Accept: application/json",
               "--max-time", str(int(self.timeout)), "-w", f"{marker}%{{http_code}}"]
        if data is not None:
            cmd += ["-X", "POST", "-H", "Content-Type: application/json", "--data-binary", data]
        cmd.append(full)
        last_error = "unknown error"
        for attempt in range(self.retry.attempts):
            self._spacer.wait()
            try:
                proc = self.runner(cmd, capture_output=True, timeout=self.timeout + 5, check=False)
            except (subprocess.TimeoutExpired, OSError) as exc:
                last_error = str(exc)
            else:
                out = proc.stdout.decode("utf-8", errors="replace")
                body, _, status_text = out.rpartition(marker)
                status = int(status_text) if status_text.strip().isdigit() else 0
                if proc.returncode == 0 and status == 200:
                    try:
                        return json.loads(body)
                    except json.JSONDecodeError as exc:
                        raise TransportError(f"non-JSON response from {full}", url=full) from exc
                if status and status not in RETRYABLE_STATUS:
                    raise TransportError(f"HTTP {status} for {full}", status=status, url=full)
                last_error = f"curl exit {proc.returncode}, HTTP {status}: {proc.stderr.decode(errors='replace')[:200]}"
            if attempt < self.retry.attempts - 1:
                self.sleep(self.retry.delay(attempt))
        raise TransportError(f"request failed after {self.retry.attempts} attempts: {last_error}", url=full)


class AutoTransport:
    """urllib first; permanently switch to curl after a 403 (TLS-fingerprint blocking)."""

    def __init__(self, primary: Transport | None = None, fallback: Transport | None = None) -> None:
        self.primary = primary or UrllibTransport()
        self.fallback = fallback or CurlTransport()
        self.using_fallback = False

    def get_json(self, url: str, params: Mapping[str, Any] | None = None) -> Any:
        return self._call("get_json", url, params)

    def post_json(self, url: str, body: Any) -> Any:
        return self._call("post_json", url, body)

    def _call(self, method: str, url: str, arg: Any) -> Any:
        if not self.using_fallback:
            try:
                return getattr(self.primary, method)(url, arg)
            except TransportError as exc:
                if exc.status != 403:
                    raise
                self.using_fallback = True
        return getattr(self.fallback, method)(url, arg)


def make_transport(kind: str = "auto") -> Transport:
    if kind == "urllib":
        return UrllibTransport()
    if kind == "curl":
        return CurlTransport()
    if kind == "auto":
        return AutoTransport()
    raise ValueError(f"unknown transport {kind!r} (auto | urllib | curl)")
