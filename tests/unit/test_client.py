"""Tests for roboflow_mcp.client."""

from __future__ import annotations

import ipaddress
from pathlib import Path
from typing import Any

import anyio
import httpx
import pytest
import respx
from pydantic import SecretStr

from roboflow_mcp.client import RoboflowClient
from roboflow_mcp.config import RoboflowSettings, ServerMode
from roboflow_mcp.errors import (
    AuthenticationError,
    CircuitOpenError,
    ConfigurationError,
    NotFoundError,
    QuotaExceededError,
    RateLimitError,
    RoboflowAPIError,
    UrlGuardError,
)
from roboflow_mcp.safety import urlguard


def _make_settings(
    api_key: str = "k_test",
    url: str = "https://api.roboflow.com",
    **overrides: Any,
) -> RoboflowSettings:
    defaults: dict[str, Any] = dict(
        api_key=SecretStr(api_key),
        workspace=None,
        api_url=url,
        log_level="INFO",
        mode=ServerMode.CURATE,
        allow_tools=frozenset(),
        deny_tools=frozenset(),
        workspace_allowlist=frozenset(),
        allow_insecure=False,
        audit_log_path=None,
        rate_limit_per_minute=600,
        rate_limit_per_hour=10_000,
        circuit_breaker_threshold=100,
        circuit_breaker_cooldown_s=30.0,
        max_string_length=4096,
        max_list_length=1000,
    )
    defaults.update(overrides)
    return RoboflowSettings.model_construct(**defaults)


@respx.mock
async def test_api_key_is_appended_to_params() -> None:
    route = respx.get("https://api.roboflow.com/foo").mock(
        return_value=httpx.Response(200, json={"ok": True})
    )
    async with RoboflowClient(_make_settings("secret_key")) as client:
        result = await client.request("GET", "/foo")

    assert result == {"ok": True}
    assert route.called
    sent_params = dict(route.calls.last.request.url.params)
    assert sent_params["api_key"] == "secret_key"


async def _public(_host: str) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    return [ipaddress.ip_address("8.8.8.8")]


@respx.mock
async def test_stream_to_file_keeps_api_key_off_other_hosts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Export links live on other hosts; the key must never ride along, and
    a signed query string must reach the host untouched."""
    monkeypatch.setattr(urlguard, "_resolve_host", _public)
    route = respx.get("https://storage.example/export.zip").mock(
        return_value=httpx.Response(200, content=b"zip-bytes")
    )
    async with RoboflowClient(_make_settings("secret_key")) as client:
        written = await client.stream_to_file(
            "GET",
            "https://storage.example/export.zip?X-Goog-Signature=sig",
            dest=tmp_path / "export.zip",
        )

    assert written == len(b"zip-bytes")
    sent = route.calls.last.request.url
    assert "secret_key" not in str(sent)
    assert dict(sent.params) == {"X-Goog-Signature": "sig"}


@respx.mock
async def test_stream_to_file_never_attaches_the_api_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Download URLs come from callers, so not even the API host gets the key:
    that would make the download tool a generic authenticated GET."""
    monkeypatch.setattr(urlguard, "_resolve_host", _public)
    route = respx.get("https://api.roboflow.com/acme/widgets/1/coco").mock(
        return_value=httpx.Response(200, content=b"zip-bytes")
    )
    async with RoboflowClient(_make_settings("secret_key")) as client:
        await client.stream_to_file(
            "GET",
            "https://api.roboflow.com/acme/widgets/1/coco",
            dest=tmp_path / "export.zip",
        )

    assert "api_key" not in route.calls.last.request.url.params


@respx.mock
async def test_stream_to_file_url_guards_relative_urls(tmp_path: Path) -> None:
    route = respx.get("https://api.roboflow.com/other-ws/secret/1/coco").mock(
        return_value=httpx.Response(200, content=b"x")
    )
    async with RoboflowClient(_make_settings("secret_key")) as client:
        with pytest.raises(UrlGuardError, match="scheme"):
            await client.stream_to_file(
                "GET", "/other-ws/secret/1/coco", dest=tmp_path / "export.zip"
            )

    assert not route.called


@respx.mock
async def test_stream_to_file_maps_error_statuses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(urlguard, "_resolve_host", _public)
    respx.get("https://storage.example/export.zip").mock(
        return_value=httpx.Response(500, json={"message": "storage down"})
    )
    async with RoboflowClient(_make_settings()) as client:
        with pytest.raises(RoboflowAPIError, match="storage down"):
            await client.stream_to_file(
                "GET",
                "https://storage.example/export.zip",
                dest=tmp_path / "export.zip",
            )

    assert not (tmp_path / "export.zip").exists()


@respx.mock
async def test_request_refuses_other_hosts() -> None:
    route = respx.get("https://evil.example/steal").mock(
        return_value=httpx.Response(200, json={})
    )
    async with RoboflowClient(_make_settings("secret_key")) as client:
        with pytest.raises(ConfigurationError, match="ROBOFLOW_API_URL"):
            await client.request("GET", "https://evil.example/steal")

    assert not route.called


@respx.mock
async def test_request_multipart_refuses_other_hosts() -> None:
    route = respx.post("https://evil.example/steal").mock(
        return_value=httpx.Response(200, json={})
    )
    async with RoboflowClient(_make_settings("secret_key")) as client:
        with pytest.raises(ConfigurationError, match="ROBOFLOW_API_URL"):
            await client.request_multipart(
                "POST", "https://evil.example/steal", files={"file": b"x"}
            )

    assert not route.called


@respx.mock
async def test_401_raises_authentication_error() -> None:
    respx.get("https://api.roboflow.com/foo").mock(
        return_value=httpx.Response(401, json={"message": "bad key"})
    )
    async with RoboflowClient(_make_settings()) as client:
        with pytest.raises(AuthenticationError, match="bad key"):
            await client.request("GET", "/foo")


@respx.mock
async def test_403_raises_authentication_error() -> None:
    respx.get("https://api.roboflow.com/foo").mock(
        return_value=httpx.Response(403, json={"message": "forbidden"})
    )
    async with RoboflowClient(_make_settings()) as client:
        with pytest.raises(AuthenticationError):
            await client.request("GET", "/foo")


@respx.mock
async def test_404_raises_not_found() -> None:
    respx.get("https://api.roboflow.com/missing").mock(
        return_value=httpx.Response(404, json={"message": "gone"})
    )
    async with RoboflowClient(_make_settings()) as client:
        with pytest.raises(NotFoundError):
            await client.request("GET", "/missing")


@respx.mock
async def test_429_retries_then_raises_rate_limit() -> None:
    respx.get("https://api.roboflow.com/busy").mock(
        return_value=httpx.Response(
            429, json={"message": "slow down"}, headers={"retry-after": "2"}
        )
    )
    async with RoboflowClient(_make_settings()) as client:
        with pytest.raises(RateLimitError) as ei:
            await client.request("GET", "/busy")

    assert ei.value.retry_after == 2.0


@respx.mock
async def test_500_raises_api_error_with_payload() -> None:
    respx.get("https://api.roboflow.com/boom").mock(
        return_value=httpx.Response(500, json={"message": "kaboom", "trace": "..."})
    )
    async with RoboflowClient(_make_settings()) as client:
        with pytest.raises(RoboflowAPIError) as ei:
            await client.request("GET", "/boom")

    assert ei.value.status == 500
    assert ei.value.payload["trace"] == "..."


@respx.mock
async def test_non_json_response_returns_bytes() -> None:
    respx.get("https://api.roboflow.com/blob").mock(
        return_value=httpx.Response(
            200, content=b"\x89PNG\r\n", headers={"content-type": "image/png"}
        )
    )
    async with RoboflowClient(_make_settings()) as client:
        result = await client.request("GET", "/blob")

    assert isinstance(result, bytes)
    assert result.startswith(b"\x89PNG")


@respx.mock
async def test_retry_succeeds_after_transient_rate_limit() -> None:
    route = respx.get("https://api.roboflow.com/flaky").mock(
        side_effect=[
            httpx.Response(429, json={"message": "wait"}, headers={"retry-after": "0"}),
            httpx.Response(200, json={"ok": True}),
        ]
    )
    async with RoboflowClient(_make_settings()) as client:
        result = await client.request("GET", "/flaky")

    assert result == {"ok": True}
    assert route.call_count == 2


@respx.mock
async def test_custom_api_url_is_honoured() -> None:
    respx.get("https://proxy.example/api/foo").mock(
        return_value=httpx.Response(200, json={"ok": True})
    )
    async with RoboflowClient(
        _make_settings(url="https://proxy.example/api")
    ) as client:
        result = await client.request("GET", "/foo")

    assert result == {"ok": True}


def test_http_url_rejected_by_default() -> None:
    """TLS is mandatory unless the operator explicitly opts in."""
    with pytest.raises(ConfigurationError, match="https://"):
        RoboflowClient(_make_settings(url="http://api.roboflow.com"))


def test_http_url_allowed_with_override() -> None:
    client = RoboflowClient(
        _make_settings(url="http://localhost:4000", allow_insecure=True)
    )
    # No exception: the operator accepted the risk.
    assert client is not None


@respx.mock
async def test_quota_exceeded_raises_before_http() -> None:
    respx.get("https://api.roboflow.com/foo").mock(
        return_value=httpx.Response(200, json={"ok": True})
    )
    async with RoboflowClient(
        _make_settings(rate_limit_per_minute=2, rate_limit_per_hour=1000)
    ) as client:
        await client.request("GET", "/foo")
        await client.request("GET", "/foo")
        with pytest.raises(QuotaExceededError):
            await client.request("GET", "/foo")


@respx.mock
async def test_circuit_breaker_opens_after_consecutive_500s() -> None:
    respx.get("https://api.roboflow.com/boom").mock(
        return_value=httpx.Response(500, json={"message": "kaboom"})
    )
    async with RoboflowClient(
        _make_settings(circuit_breaker_threshold=1, circuit_breaker_cooldown_s=60.0)
    ) as client:
        with pytest.raises(RoboflowAPIError):
            await client.request("GET", "/boom")
        with pytest.raises(CircuitOpenError):
            await client.request("GET", "/boom")


@respx.mock
async def test_4xx_errors_do_not_trip_breaker() -> None:
    """401/403/404 are caller errors, not server errors — breaker stays closed."""
    respx.get("https://api.roboflow.com/missing").mock(
        return_value=httpx.Response(404, json={"message": "gone"})
    )
    async with RoboflowClient(
        _make_settings(circuit_breaker_threshold=1, circuit_breaker_cooldown_s=60.0)
    ) as client:
        with pytest.raises(NotFoundError):
            await client.request("GET", "/missing")
        # Breaker still closed: another 404 should raise NotFoundError, not
        # CircuitOpenError.
        with pytest.raises(NotFoundError):
            await client.request("GET", "/missing")


@respx.mock
async def test_400s_do_not_trip_breaker() -> None:
    """Bad arguments from a model are caller errors: they must not lock the
    whole server out of the API."""
    route = respx.get("https://api.roboflow.com/bad").mock(
        return_value=httpx.Response(400, json={"message": "bad request"})
    )
    async with RoboflowClient(
        _make_settings(circuit_breaker_threshold=1, circuit_breaker_cooldown_s=60.0)
    ) as client:
        for _ in range(3):
            with pytest.raises(RoboflowAPIError, match="bad request"):
                await client.request("GET", "/bad")

    assert route.call_count == 3


@respx.mock
async def test_multipart_4xx_does_not_trip_breaker() -> None:
    route = respx.post("https://api.roboflow.com/dataset/widgets/upload").mock(
        return_value=httpx.Response(422, json={"message": "unprocessable"})
    )
    async with RoboflowClient(
        _make_settings(circuit_breaker_threshold=1, circuit_breaker_cooldown_s=60.0)
    ) as client:
        for _ in range(2):
            with pytest.raises(RoboflowAPIError, match="unprocessable"):
                await client.request_multipart(
                    "POST", "/dataset/widgets/upload", files={"file": b"x"}
                )

    assert route.call_count == 2


@respx.mock
async def test_stream_to_file_4xx_does_not_trip_breaker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(urlguard, "_resolve_host", _public)
    route = respx.get("https://storage.example/export.zip").mock(
        return_value=httpx.Response(410, json={"message": "link expired"})
    )
    async with RoboflowClient(
        _make_settings(circuit_breaker_threshold=1, circuit_breaker_cooldown_s=60.0)
    ) as client:
        for _ in range(2):
            with pytest.raises(RoboflowAPIError, match="link expired"):
                await client.stream_to_file(
                    "GET",
                    "https://storage.example/export.zip",
                    dest=tmp_path / "export.zip",
                )

    assert route.call_count == 2


@respx.mock
async def test_failed_probe_after_cooldown_reopens_circuit() -> None:
    """After the cooldown, one failure must re-open the circuit at once,
    not another `threshold` of them."""
    route = respx.get("https://api.roboflow.com/boom").mock(
        return_value=httpx.Response(500, json={"message": "kaboom"})
    )
    async with RoboflowClient(
        _make_settings(circuit_breaker_threshold=3, circuit_breaker_cooldown_s=0.01)
    ) as client:
        for _ in range(3):
            with pytest.raises(RoboflowAPIError):
                await client.request("GET", "/boom")
        with pytest.raises(CircuitOpenError):
            await client.request("GET", "/boom")

        await anyio.sleep(0.05)
        with pytest.raises(RoboflowAPIError):  # the half-open probe
            await client.request("GET", "/boom")
        with pytest.raises(CircuitOpenError):
            await client.request("GET", "/boom")

    assert route.call_count == 4


@respx.mock
async def test_successful_probe_closes_circuit() -> None:
    """After a good probe the count starts from zero: it takes a full
    `threshold` of new failures to open the circuit again."""
    kaboom = httpx.Response(500, json={"message": "kaboom"})
    route = respx.get("https://api.roboflow.com/flaky").mock(
        side_effect=[kaboom] * 3
        + [httpx.Response(200, json={"ok": True})]
        + [kaboom] * 3
    )
    async with RoboflowClient(
        _make_settings(circuit_breaker_threshold=3, circuit_breaker_cooldown_s=0.01)
    ) as client:
        for _ in range(3):
            with pytest.raises(RoboflowAPIError):
                await client.request("GET", "/flaky")
        with pytest.raises(CircuitOpenError):
            await client.request("GET", "/flaky")

        await anyio.sleep(0.05)
        assert await client.request("GET", "/flaky") == {"ok": True}
        for _ in range(3):  # two don't open it; the third does
            with pytest.raises(RoboflowAPIError):
                await client.request("GET", "/flaky")
        with pytest.raises(CircuitOpenError):
            await client.request("GET", "/flaky")

    assert route.call_count == 7


@respx.mock
async def test_4xx_probe_closes_circuit() -> None:
    """A 4xx answer proves the server is up: it closes a half-open circuit
    instead of leaving it one failure from open."""
    route = respx.get("https://api.roboflow.com/thing").mock(
        side_effect=[
            httpx.Response(500, json={"message": "kaboom"}),
            httpx.Response(500, json={"message": "kaboom"}),
            httpx.Response(404, json={"message": "gone"}),
            httpx.Response(500, json={"message": "kaboom"}),
            httpx.Response(200, json={"ok": True}),
        ]
    )
    async with RoboflowClient(
        _make_settings(circuit_breaker_threshold=2, circuit_breaker_cooldown_s=0.01)
    ) as client:
        for _ in range(2):
            with pytest.raises(RoboflowAPIError):
                await client.request("GET", "/thing")
        with pytest.raises(CircuitOpenError):
            await client.request("GET", "/thing")

        await anyio.sleep(0.05)
        with pytest.raises(NotFoundError):  # the probe
            await client.request("GET", "/thing")
        with pytest.raises(RoboflowAPIError):  # one failure: still closed
            await client.request("GET", "/thing")
        assert await client.request("GET", "/thing") == {"ok": True}

    assert route.call_count == 5


@respx.mock
async def test_failed_download_keeps_the_previous_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Export zips have fixed names, so a failed re-download must not destroy
    the copy already on disk, nor leave a partial file behind."""
    monkeypatch.setattr(urlguard, "_resolve_host", _public)
    dest = tmp_path / "export.zip"
    dest.write_bytes(b"previous good export")
    respx.get("https://storage.example/export.zip").mock(
        return_value=httpx.Response(500, json={"message": "storage down"})
    )
    async with RoboflowClient(_make_settings()) as client:
        with pytest.raises(RoboflowAPIError):
            await client.stream_to_file(
                "GET", "https://storage.example/export.zip", dest=dest
            )

    assert dest.read_bytes() == b"previous good export"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["export.zip"]


@respx.mock
async def test_interrupted_download_leaves_no_partial_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(urlguard, "_resolve_host", _public)
    respx.get("https://storage.example/export.zip").mock(
        return_value=httpx.Response(200, content=b"x" * 100)
    )
    async with RoboflowClient(_make_settings()) as client:
        with pytest.raises(RoboflowAPIError, match="exceeds"):
            await client.stream_to_file(
                "GET",
                "https://storage.example/export.zip",
                dest=tmp_path / "export.zip",
                max_bytes=10,
            )

    assert list(tmp_path.iterdir()) == []


@respx.mock
async def test_successful_download_replaces_the_previous_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(urlguard, "_resolve_host", _public)
    dest = tmp_path / "export.zip"
    dest.write_bytes(b"old export")
    respx.get("https://storage.example/export.zip").mock(
        return_value=httpx.Response(200, content=b"new export")
    )
    async with RoboflowClient(_make_settings()) as client:
        await client.stream_to_file(
            "GET", "https://storage.example/export.zip", dest=dest
        )

    assert dest.read_bytes() == b"new export"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["export.zip"]
