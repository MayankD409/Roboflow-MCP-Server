"""Capability model for tools.

Three kinds of primitive live here:

1. :func:`check_tool_allowed` — enforces the allow/deny lists.
2. :func:`check_workspace_allowed` — enforces the per-workspace scope lock.
3. Mode gates, one decorator per kind of tool that changes something:
   :func:`writes` (refused in readonly mode), :func:`destructive`
   (also needs ``confirm="yes"``) and :func:`quota_heavy` (needs ``full``
   mode and ``confirm="yes"``).

The goal is defense in depth: even if an LLM is tricked into calling a
destructive tool, it still needs (a) the operator to have enabled the
appropriate mode and (b) to supply the exact confirm token. Both failures
raise typed exceptions the MCP layer surfaces to the caller.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from functools import wraps
from typing import Any, ParamSpec, TypeVar

from .config import RoboflowSettings, ServerMode
from .errors import ConfigurationError, ToolDisabledError

P = ParamSpec("P")
T = TypeVar("T")

# Deliberately a plaintext user-facing confirmation string, not a secret.
# Any prompt-injection that reads "set confirm=true" fails the exact-match
# check; the token has to be typed literally by the operator / LLM call site.
CONFIRM_TOKEN = "yes"  # nosec B105 - confirmation token, not a password


def check_tool_allowed(
    tool_name: str,
    *,
    allow: frozenset[str],
    deny: frozenset[str],
) -> None:
    """Raise :class:`ToolDisabledError` if the tool is not allowed.

    Deny list wins over allow list: if both lists contain the name, the tool
    is rejected. An empty allow list means "allow all" (no allowlist
    configured); an empty deny list means "deny none".
    """
    if deny and tool_name in deny:
        raise ToolDisabledError(
            f"Tool {tool_name!r} is disabled by ROBOFLOW_MCP_DENY_TOOLS"
        )
    if allow and tool_name not in allow:
        raise ToolDisabledError(
            f"Tool {tool_name!r} is not listed in ROBOFLOW_MCP_ALLOW_TOOLS"
        )


def check_workspace_allowed(
    workspace: str,
    allowlist: frozenset[str],
) -> None:
    """Raise if ``workspace`` isn't in a non-empty allowlist."""
    if allowlist and workspace not in allowlist:
        raise ToolDisabledError(
            f"Workspace {workspace!r} is not in ROBOFLOW_MCP_WORKSPACE_ALLOWLIST"
        )


def is_tool_enabled(tool_name: str, settings: RoboflowSettings) -> bool:
    """Convenience helper for registration-time filtering.

    Returns False if the tool is excluded by the allow/deny lists; True
    otherwise. Does not inspect mode — destructive tools should still be
    registered in readonly mode so they can surface a clear error.
    """
    try:
        check_tool_allowed(
            tool_name,
            allow=settings.allow_tools,
            deny=settings.deny_tools,
        )
    except ToolDisabledError:
        return False
    return True


def _check_mode(
    func_name: str,
    kind: str,
    settings: object,
    minimum: ServerMode,
) -> None:
    if not isinstance(settings, RoboflowSettings):
        raise ConfigurationError(
            f"{func_name}: {kind} tool called without settings; "
            "this is a bug — tool registrations must forward settings."
        )
    if not settings.mode.at_least(minimum):
        enabling = " or ".join(m.value for m in ServerMode if m.at_least(minimum))
        raise ToolDisabledError(
            f"{func_name}: {kind} operations are blocked in "
            f"mode={settings.mode.value!r}. Set ROBOFLOW_MCP_MODE={enabling} "
            "to enable."
        )


def _check_confirm(func_name: str, kind: str, confirm: object) -> None:
    if confirm != CONFIRM_TOKEN:
        raise ConfigurationError(
            f"{func_name}: {kind} operations require "
            f"confirm='{CONFIRM_TOKEN}' (got {confirm!r})."
        )


def writes(
    func: Callable[P, Awaitable[T]],
) -> Callable[P, Awaitable[T]]:
    """Mark a tool implementation that adds to Roboflow data.

    Refuses to run in ``readonly`` mode. No confirm token: tag adds, uploads
    and annotations don't destroy anything that was there before.
    Settings are expected as a keyword argument, like every ``*_impl``.
    """

    @wraps(func)
    async def wrapper(*args: P.args, **kwargs: P.kwargs) -> T:
        _check_mode(func.__name__, "write", kwargs.get("settings"), ServerMode.CURATE)
        return await func(*args, **kwargs)

    return wrapper


def destructive(
    func: Callable[P, Awaitable[T]],
) -> Callable[P, Awaitable[T]]:
    """Mark a tool implementation as destructive.

    The wrapped coroutine will:
    - Refuse to run when ``settings.mode == ServerMode.READONLY``.
    - Require a keyword argument ``confirm="yes"``.

    Both settings and confirm are expected as keyword arguments on the
    wrapped function — the convention the existing ``*_impl`` helpers use.
    """

    @wraps(func)
    async def wrapper(*args: P.args, **kwargs: P.kwargs) -> T:
        _check_mode(
            func.__name__, "destructive", kwargs.get("settings"), ServerMode.CURATE
        )
        _check_confirm(func.__name__, "destructive", kwargs.get("confirm"))
        return await func(*args, **kwargs)

    wrapper._roboflow_mcp_destructive = True  # type: ignore[attr-defined]
    return wrapper


def quota_heavy(
    func: Callable[P, Awaitable[T]],
) -> Callable[P, Awaitable[T]]:
    """Mark a tool implementation that spends Roboflow quota.

    Needs ``full`` mode and ``confirm="yes"``, as keyword arguments like
    :func:`destructive`.
    """

    @wraps(func)
    async def wrapper(*args: P.args, **kwargs: P.kwargs) -> T:
        _check_mode(
            func.__name__, "quota-heavy", kwargs.get("settings"), ServerMode.FULL
        )
        _check_confirm(func.__name__, "quota-heavy", kwargs.get("confirm"))
        return await func(*args, **kwargs)

    return wrapper


def validate_bounds(
    values: dict[str, Any],
    *,
    max_string: int,
    max_list: int,
) -> None:
    """Raise ``ValueError`` if any string or list field exceeds bounds.

    Only inspects top-level values; nested structures are left alone. This
    is a cheap pre-HTTP gate, not a full schema validator — pydantic is the
    real validator on the way into each tool.
    """
    for key, value in values.items():
        if isinstance(value, str) and len(value) > max_string:
            raise ValueError(
                f"{key!r} exceeds {max_string} characters (got {len(value)})."
            )
        if isinstance(value, (list, tuple)) and len(value) > max_list:
            raise ValueError(f"{key!r} exceeds {max_list} items (got {len(value)}).")
