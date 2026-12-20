"""Thin async HTTP client around the Roboflow REST API.

The client does five things and nothing else:

1. Injects ``api_key`` into requests for the API host, and only that host.
2. Maps Roboflow status codes onto typed exceptions from :mod:`roboflow_mcp.errors`.
3. Retries transient failures (429 / network blips) with exponential backoff.
4. Enforces a client-side quota (token bucket, per-minute and per-hour).
5. Trips a circuit breaker after repeated server errors so the LLM can't
   chew through a workspace's quota on a broken endpoint.

Tools call this client; they do not talk to ``httpx`` directly. That keeps
retry and error-mapping logic in one place.
"""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Awaitable, Callable
from pathlib import Path
from types import TracebackType
from typing import Any

import anyio
import httpx
from tenacity import (
    AsyncRetrying,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from .config import RoboflowSettings
from .errors import (
    AuthenticationError,
    CircuitOpenError,
    ConfigurationError,
    NotFoundError,
    QuotaExceededError,
    RateLimitError,
    RoboflowAPIError,
)

_DEFAULT_TIMEOUT = 30.0
_MAX_ATTEMPTS = 3
_MAX_REDIRECTS = 5
# Error bodies are only read to build a message; an untrusted download host
# could otherwise answer with an endless one.
_ERROR_BODY_LIMIT = 64 * 1024

_SESSION_COOKIE_MISSING_MSG = (
    "This tool needs ROBOFLOW_SESSION_COOKIE: the Cookie header value from "
    "an authenticated app.roboflow.com browser session (DevTools -> Network "
    "-> any app.roboflow.com request; the __session pair is the essential "
    "part). Roboflow has no public API for this action."
)
_SESSION_REJECTED_MSG = (
    "Roboflow app session was rejected. Session cookies expire; refresh "
    "ROBOFLOW_SESSION_COOKIE from a logged-in app.roboflow.com browser "
    "session and retry."
)


class _TokenBucket:
    """Two-window sliding counter. Rejects with :class:`QuotaExceededError`."""

    def __init__(self, per_minute: int, per_hour: int) -> None:
        self._per_minute = per_minute
        self._per_hour = per_hour
        self._minute: deque[float] = deque()
        self._hour: deque[float] = deque()
        self._lock = anyio.Lock()

    async def acquire(self) -> None:
        async with self._lock:
            now = time.monotonic()
            self._drain(now)
            if len(self._minute) >= self._per_minute:
                retry_after = 60.0 - (now - self._minute[0])
                raise QuotaExceededError(
                    f"Client-side rate limit reached: "
                    f"{self._per_minute} requests/minute.",
                    retry_after=max(retry_after, 0.0),
                )
            if len(self._hour) >= self._per_hour:
                retry_after = 3600.0 - (now - self._hour[0])
                raise QuotaExceededError(
                    f"Client-side rate limit reached: {self._per_hour} requests/hour.",
                    retry_after=max(retry_after, 0.0),
                )
            self._minute.append(now)
            self._hour.append(now)

    def _drain(self, now: float) -> None:
        while self._minute and now - self._minute[0] >= 60.0:
            self._minute.popleft()
        while self._hour and now - self._hour[0] >= 3600.0:
            self._hour.popleft()


class _CircuitBreaker:
    """Simple consecutive-failure circuit breaker.

    Trips open after ``threshold`` consecutive 5xx responses. Stays open for
    ``cooldown_s`` seconds, then allows exactly one probe through
    (half-open). A successful probe closes the circuit; a failing probe
    reopens it.
    """

    def __init__(self, threshold: int, cooldown_s: float) -> None:
        self._threshold = threshold
        self._cooldown_s = cooldown_s
        self._consecutive_failures = 0
        self._opened_at: float | None = None
        self._lock = anyio.Lock()

    async def before_request(self) -> None:
        async with self._lock:
            if self._opened_at is None:
                return
            elapsed = time.monotonic() - self._opened_at
            if elapsed < self._cooldown_s:
                raise CircuitOpenError(
                    "Circuit breaker is open after repeated server errors.",
                    retry_after=self._cooldown_s - elapsed,
                )
            # Cooldown elapsed: allow this request through as a probe.
            # We leave `_opened_at` set until `record_outcome` resets it on
            # success, so an overlapping probe during the cooldown still
            # counts as a single attempt.
            self._opened_at = None
            self._consecutive_failures = 0

    async def record_outcome(self, *, success: bool) -> None:
        async with self._lock:
            if success:
                self._consecutive_failures = 0
                self._opened_at = None
                return
            self._consecutive_failures += 1
            if self._consecutive_failures >= self._threshold:
                self._opened_at = time.monotonic()


class RoboflowClient:
    """Async HTTP client for the Roboflow REST API."""

    def __init__(
        self,
        settings: RoboflowSettings,
        *,
        timeout: float = _DEFAULT_TIMEOUT,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._settings = settings
        self._check_tls(settings)
        self._client = httpx.AsyncClient(
            base_url=settings.api_url,
            timeout=timeout,
            transport=transport,
            verify=True,
        )
        self._bucket = _TokenBucket(
            per_minute=settings.rate_limit_per_minute,
            per_hour=settings.rate_limit_per_hour,
        )
        self._breaker = _CircuitBreaker(
            threshold=settings.circuit_breaker_threshold,
            cooldown_s=settings.circuit_breaker_cooldown_s,
        )

    @staticmethod
    def _check_tls(settings: RoboflowSettings) -> None:
        for url in (settings.api_url, settings.app_url):
            if url.lower().startswith("https://"):
                continue
            if settings.allow_insecure:
                # Operator opted in to HTTP for local dev against a proxy or
                # self-hosted endpoint. We don't fail, but we also don't try
                # to paper over the risk — the audit log will still record
                # the cleartext URL, and anyone reading the code knows it
                # happened.
                continue
            raise ConfigurationError(
                f"{url!r} must use https:// . Set "
                "ROBOFLOW_MCP_ALLOW_INSECURE=1 to override for local "
                "development against a trusted proxy."
            )

    def _is_api_host(self, url: str) -> bool:
        """True when ``url`` resolves to the configured ``ROBOFLOW_API_URL`` host.

        httpx joins relative paths onto ``base_url``, so only an absolute URL
        can point anywhere else.
        """
        target = httpx.URL(url)
        if not target.is_absolute_url:
            return True
        base = self._client.base_url
        return (target.scheme, target.host, target.port) == (
            base.scheme,
            base.host,
            base.port,
        )

    def _api_params(self, path: str, params: dict[str, Any] | None) -> dict[str, Any]:
        """Return ``params`` plus the API key, refusing any host but the API's.

        The key grants access to the whole workspace, so it must never reach
        a host the operator didn't configure.
        """
        if not self._is_api_host(path):
            raise ConfigurationError(
                "Refusing to send an API request to a host other than ROBOFLOW_API_URL."
            )
        merged = dict(params or {})
        merged.setdefault("api_key", self._settings.api_key.get_secret_value())
        return merged

    async def close(self) -> None:
        await self._client.aclose()

    async def __aenter__(self) -> RoboflowClient:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.close()

    async def request(
        self,
        method: str,
        path: str,
        **kwargs: Any,
    ) -> Any:
        """Send a request, auto-authenticated, quota-gated, auto-retried."""
        kwargs["params"] = self._api_params(path, kwargs.pop("params", None))

        await self._bucket.acquire()
        await self._breaker.before_request()

        retrying = AsyncRetrying(
            stop=stop_after_attempt(_MAX_ATTEMPTS),
            wait=wait_exponential(multiplier=0.5, min=0, max=5),
            retry=retry_if_exception_type((RateLimitError, httpx.TransportError)),
            reraise=True,
        )
        try:
            async for attempt in retrying:
                with attempt:
                    response = await self._client.request(method, path, **kwargs)
                    self._raise_for_status(response)
                    await self._breaker.record_outcome(success=True)
                    return _parse_response(response)
        except (RoboflowAPIError, httpx.TransportError):
            # Any 5xx or transport failure that survives retry counts against
            # the circuit breaker. 4xx responses (auth, not-found, etc.) are
            # caller errors, not server errors — don't trip the breaker.
            await self._breaker.record_outcome(success=False)
            raise
        except Exception:
            raise

        # Unreachable: AsyncRetrying with reraise=True either returns or raises.
        raise RuntimeError("retry loop exited without a result")  # pragma: no cover

    async def request_app_session(
        self,
        method: str,
        path: str,
        *,
        json: Any = None,
    ) -> Any:
        """Send a request to the app host, authenticated by session cookie.

        A few curation actions (moving reviewed annotation-job images into
        the dataset) have no public API: the web app performs them through
        internal endpoints on ``app.roboflow.com`` authenticated by the
        operator's browser session, not the API key. This method mirrors
        :meth:`request` but targets ``ROBOFLOW_APP_URL``, sends
        ``ROBOFLOW_SESSION_COOKIE`` as the ``Cookie`` header, and never
        injects ``api_key``. Retry is disabled because these endpoints
        mutate dataset state and are not idempotent.
        """
        cookie = self._settings.session_cookie
        if cookie is None or not cookie.get_secret_value():
            raise ConfigurationError(_SESSION_COOKIE_MISSING_MSG)
        url = self._settings.app_url.rstrip("/") + path
        headers = {"Cookie": cookie.get_secret_value()}

        await self._bucket.acquire()
        await self._breaker.before_request()

        try:
            response = await self._client.request(
                method, url, json=json, headers=headers
            )
            self._raise_for_status(response)
        except AuthenticationError as exc:
            # Caller error (expired cookie), not a server fault — mirror
            # `request`, which keeps 4xx away from the circuit breaker.
            raise AuthenticationError(_SESSION_REJECTED_MSG) from exc
        except (RoboflowAPIError, httpx.TransportError):
            await self._breaker.record_outcome(success=False)
            raise
        else:
            await self._breaker.record_outcome(success=True)
            return _parse_response(response)

    async def request_multipart(
        self,
        method: str,
        path: str,
        *,
        files: dict[str, Any],
        data: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
    ) -> Any:
        """Multipart POST, auto-authenticated, quota-gated, **NOT retried**.

        Retry is disabled here because multipart uploads aren't
        idempotent — a retry after a partial receive can result in
        duplicate images being ingested. The server-side 429/5xx story
        is therefore the caller's to handle, but this is the correct
        default for uploads.

        ``files`` follows httpx's semantics: map of field-name to either
        ``bytes``, ``(filename, bytes)``, or ``(filename, bytes,
        content_type)``.
        """
        merged_params = self._api_params(path, params)

        await self._bucket.acquire()
        await self._breaker.before_request()

        try:
            response = await self._client.request(
                method,
                path,
                files=files,
                data=data,
                params=merged_params,
            )
            self._raise_for_status(response)
        except (RoboflowAPIError, httpx.TransportError):
            await self._breaker.record_outcome(success=False)
            raise
        else:
            await self._breaker.record_outcome(success=True)
            return _parse_response(response)

    async def stream_to_file(
        self,
        method: str,
        path: str,
        *,
        dest: Path,
        params: dict[str, Any] | None = None,
        max_bytes: int | None = None,
        check_url: Callable[[str], Awaitable[object]] | None = None,
    ) -> int:
        """Stream a response body into ``dest`` and return the byte count.

        Used by the export-download path to save a potentially large zip
        without buffering the whole thing in memory. Honours the same
        quota + circuit-breaker plumbing as :meth:`request`, but retry is
        disabled because half-written files are hard to recover.

        Unlike :meth:`request`, ``path`` may be an absolute URL on another
        host (Roboflow's export links redirect to signed storage). The API
        key is only attached when the URL is on the API host, and never
        follows a redirect. Redirects are followed by hand, at most
        ``_MAX_REDIRECTS``, so that ``check_url`` vets every URL off the API
        host before it is fetched.
        """
        destination = Path(dest)
        destination.parent.mkdir(parents=True, exist_ok=True)

        merged_params = dict(params or {})
        if self._is_api_host(path):
            merged_params.setdefault(
                "api_key", self._settings.api_key.get_secret_value()
            )

        await self._bucket.acquire()
        await self._breaker.before_request()

        try:
            # httpx swaps a URL's whole query string for `params`, so pass
            # None when there is nothing to add: a signed link keeps its
            # signature.
            bytes_written = await self._fetch_to_file(
                method,
                path,
                params=merged_params or None,
                destination=destination,
                max_bytes=max_bytes,
                check_url=check_url,
            )
        except (RoboflowAPIError, httpx.TransportError):
            # Tidy up a half-written file so the next retry starts clean.
            destination.unlink(missing_ok=True)
            await self._breaker.record_outcome(success=False)
            raise
        else:
            await self._breaker.record_outcome(success=True)
            return bytes_written

    async def _fetch_to_file(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None,
        destination: Path,
        max_bytes: int | None,
        check_url: Callable[[str], Awaitable[object]] | None,
    ) -> int:
        redirects = 0
        while True:
            if check_url is not None and not self._is_api_host(url):
                await check_url(url)
            async with self._client.stream(method, url, params=params) as response:
                if not response.is_redirect:
                    if not response.is_success:
                        self._raise_for_status(await _buffer_error(response))
                    return await _save_body(response, destination, max_bytes)
                if redirects == _MAX_REDIRECTS:
                    raise RoboflowAPIError(
                        response.status_code,
                        f"Gave up after {_MAX_REDIRECTS} redirects.",
                    )
                redirects += 1
                url = str(response.url.join(response.headers["location"]))
                params = None

    @staticmethod
    def _raise_for_status(response: httpx.Response) -> None:
        if response.is_success:
            return

        status = response.status_code
        payload = _safe_json(response)
        message = _extract_message(payload, response)

        if status in (401, 403):
            raise AuthenticationError(message)
        if status == 404:
            raise NotFoundError(message)
        if status == 429:
            retry_after = _parse_retry_after(response)
            raise RateLimitError(message, retry_after=retry_after)
        raise RoboflowAPIError(status, message, payload=payload)


async def _save_body(
    response: httpx.Response, destination: Path, max_bytes: int | None
) -> int:
    written = 0
    with destination.open("wb") as fh:
        async for chunk in response.aiter_bytes():
            if max_bytes is not None and written + len(chunk) > max_bytes:
                raise RoboflowAPIError(
                    response.status_code, f"Stream exceeds {max_bytes} bytes"
                )
            fh.write(chunk)
            written += len(chunk)
    return written


async def _buffer_error(response: httpx.Response) -> httpx.Response:
    """Read the start of a streamed error body into a plain response.

    A streamed body can't be inspected until it is read; this reads at most
    ``_ERROR_BODY_LIMIT`` bytes so :meth:`RoboflowClient._raise_for_status`
    can build its message.
    """
    body = bytearray()
    async for chunk in response.aiter_bytes():
        body.extend(chunk)
        if len(body) >= _ERROR_BODY_LIMIT:
            break
    return httpx.Response(
        response.status_code,
        headers={"content-type": response.headers.get("content-type", "")},
        content=bytes(body[:_ERROR_BODY_LIMIT]),
        request=response.request,
    )


def _parse_response(response: httpx.Response) -> Any:
    content_type = response.headers.get("content-type", "")
    if content_type.startswith("application/json"):
        return response.json()
    return response.content


def _safe_json(response: httpx.Response) -> dict[str, object]:
    if not response.content:
        return {}
    try:
        data = response.json()
    except ValueError:
        return {"raw": response.text}
    return data if isinstance(data, dict) else {"body": data}


def _extract_message(payload: dict[str, object], response: httpx.Response) -> str:
    for key in ("message", "error"):
        value = payload.get(key)
        if isinstance(value, str) and value:
            return value
    return response.reason_phrase or f"HTTP {response.status_code}"


def _parse_retry_after(response: httpx.Response) -> float | None:
    raw = response.headers.get("retry-after")
    if not raw:
        return None
    try:
        value = float(raw)
    except ValueError:
        return None
    return value if value > 0 else None
