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
    RoboflowMCPError,
)
from .safety.urlguard import validate_url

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

    Trips open after ``threshold`` consecutive 5xx or transport failures;
    any other answer resets the count. Stays open for ``cooldown_s``
    seconds, then goes half-open: requests are let through again, one
    failure short of the threshold, so the first failure reopens the
    circuit at once and the first healthy answer closes it.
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
            # Cooldown elapsed: let this request through as the probe, one
            # failure short of the threshold, so a failing probe reopens the
            # circuit straight away and a success resets the count.
            self._opened_at = None
            self._consecutive_failures = self._threshold - 1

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

    async def _record_error(self, exc: RoboflowMCPError | httpx.TransportError) -> None:
        """Tell the circuit breaker how a call that raised went.

        5xx answers and transport failures count against the breaker. Any
        other answer, such as a 4xx from bad model arguments or an expired
        link, shows the server is up, so it counts as healthy: it must not
        lock every caller out, and it closes a half-open circuit. Errors
        raised before anything was sent (an SSRF refusal) aren't recorded.
        """
        if isinstance(exc, httpx.TransportError) or (
            isinstance(exc, RoboflowAPIError) and exc.status >= 500
        ):
            await self._breaker.record_outcome(success=False)
        elif isinstance(
            exc, (RoboflowAPIError, AuthenticationError, NotFoundError, RateLimitError)
        ):
            await self._breaker.record_outcome(success=True)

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
        except (RoboflowMCPError, httpx.TransportError) as exc:
            await self._record_error(exc)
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
        except (RoboflowMCPError, httpx.TransportError) as exc:
            await self._record_error(exc)
            if isinstance(exc, AuthenticationError):
                # Session cookies expire: say how to refresh it.
                raise AuthenticationError(_SESSION_REJECTED_MSG) from exc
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
        except (RoboflowMCPError, httpx.TransportError) as exc:
            await self._record_error(exc)
            raise
        else:
            await self._breaker.record_outcome(success=True)
            return _parse_response(response)

    async def stream_to_file(
        self,
        method: str,
        url: str,
        *,
        dest: Path,
        max_bytes: int | None = None,
    ) -> int:
        """Stream a download link's body into ``dest`` and return the byte count.

        Used by the export-download path to save a potentially large zip
        without buffering the whole thing in memory. Honours the same
        quota + circuit-breaker plumbing as :meth:`request`, but retry is
        disabled because half-written files are hard to recover.

        ``url`` is an absolute download link (Roboflow's export links
        redirect to signed storage) that may come from a model, so it is
        treated as untrusted: every URL, the first one and each redirect
        target, goes through the SSRF guard before it is fetched, redirects
        are followed by hand (at most ``_MAX_REDIRECTS``), and the API key is
        never attached.

        The body goes to ``<dest>.part`` and replaces ``dest`` only once it
        is complete: export zips have fixed names, so a failed re-download
        must not destroy the copy already on disk.
        """
        destination = Path(dest)
        destination.parent.mkdir(parents=True, exist_ok=True)
        partial = destination.with_name(destination.name + ".part")
        partial.unlink(missing_ok=True)  # a leftover from an earlier crash

        await self._bucket.acquire()
        await self._breaker.before_request()

        try:
            try:
                bytes_written = await self._fetch_to_file(
                    method, url, destination=partial, max_bytes=max_bytes
                )
                partial.replace(destination)
            finally:
                partial.unlink(missing_ok=True)  # gone already on success
        except (RoboflowMCPError, httpx.TransportError) as exc:
            await self._record_error(exc)
            raise
        else:
            await self._breaker.record_outcome(success=True)
            return bytes_written

    async def _fetch_to_file(
        self,
        method: str,
        url: str,
        *,
        destination: Path,
        max_bytes: int | None,
    ) -> int:
        redirects = 0
        while True:
            await validate_url(url, allow_insecure=self._settings.allow_insecure)
            async with self._client.stream(method, url) as response:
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
    # "x" (exclusive create) refuses an existing path, so a symlink planted
    # at this name can't redirect the write.
    with destination.open("xb") as fh:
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
