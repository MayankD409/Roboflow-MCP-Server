"""Helpers shared across tool modules."""

from __future__ import annotations

import re
from typing import Any

from ..config import RoboflowSettings
from ..errors import ConfigurationError
from ..guards import check_workspace_allowed

# A single URL path segment. httpx resolves "." and ".." and treats "?" and
# "#" as the end of the path, so a model-supplied project or image id holding
# any of them could send the request to another endpoint or workspace.
_PATH_SEGMENT = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9._-]*")


def api_path(*segments: str) -> str:
    """Join API path segments into ``/a/b/c``, refusing any that could escape.

    Raises ``ValueError`` for an empty segment, one starting with ``.``, or
    one holding anything but letters, digits, ``.``, ``_`` and ``-``.
    """
    for segment in segments:
        if not _PATH_SEGMENT.fullmatch(segment):
            raise ValueError(
                f"Invalid path segment {segment!r}: use letters, digits, "
                "'_', '-' and '.' (not first)."
            )
    return "/" + "/".join(segments)


def resolve_workspace(arg: str | None, settings: RoboflowSettings) -> str:
    """Return an explicit slug, falling back to ``ROBOFLOW_WORKSPACE``.

    Raises ``ConfigurationError`` if neither source provides a slug, and
    ``ToolDisabledError`` if a workspace allowlist is configured and the
    resolved slug isn't on it.
    """
    slug = arg or settings.workspace
    if not slug:
        raise ConfigurationError(
            "No workspace specified. Pass a workspace argument or set "
            "ROBOFLOW_WORKSPACE in the environment."
        )
    check_workspace_allowed(slug, settings.workspace_allowlist)
    return slug


def dry_run_preview(
    tool: str,
    *,
    method: str,
    path: str,
    params: dict[str, Any] | None = None,
    body: Any = None,
) -> dict[str, Any]:
    """Build the preview payload returned when ``dry_run=True``.

    Secrets in ``params`` are redacted so the preview is safe to print or
    forward to a client. This is the only function that constructs a dry-run
    response shape, so the schema stays consistent across every tool.
    """
    safe_params = _redact_params(params or {})
    return {
        "dry_run": True,
        "tool": tool,
        "method": method.upper(),
        "path": path,
        "params": safe_params,
        "body": body,
    }


def _redact_params(params: dict[str, Any]) -> dict[str, Any]:
    redacted: dict[str, Any] = {}
    for key, value in params.items():
        if key.lower() in {"api_key", "apikey", "authorization", "x-api-key"}:
            redacted[key] = "***"
        else:
            redacted[key] = value
    return redacted
