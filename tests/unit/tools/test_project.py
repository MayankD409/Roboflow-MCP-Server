"""Tests for roboflow_mcp.tools.project."""

from __future__ import annotations

import httpx
import pytest
import respx

from roboflow_mcp.client import RoboflowClient
from roboflow_mcp.models.version import ProjectDetail
from roboflow_mcp.tools import project as project_tools
from tests.conftest import SettingsFactory


@respx.mock
async def test_get_project_happy(
    settings_factory: SettingsFactory,
) -> None:
    respx.get("https://api.roboflow.com/acme/widgets").mock(
        return_value=httpx.Response(
            200,
            json={
                "project": {
                    "id": "acme/widgets",
                    "type": "object-detection",
                    "name": "Widgets",
                    "images": 500,
                    "classes": {"widget": 500},
                }
            },
        )
    )
    settings = settings_factory(workspace="acme")
    async with RoboflowClient(settings) as client:
        detail = await project_tools.get_project_impl(
            "widgets",
            workspace=None,
            client=client,
            settings=settings,
        )
    assert isinstance(detail, ProjectDetail)
    assert detail.id == "acme/widgets"
    assert detail.type == "object-detection"
    assert detail.classes == {"widget": 500}


@respx.mock
async def test_get_project_parses_fractional_timestamps(
    settings_factory: SettingsFactory,
) -> None:
    # Roboflow returns epoch floats (e.g. 1719951708.882); the model must
    # not reject them (regression: int-first union raised ValidationError).
    respx.get("https://api.roboflow.com/acme/widgets").mock(
        return_value=httpx.Response(
            200,
            json={
                "project": {
                    "id": "acme/widgets",
                    "type": "object-detection",
                    "name": "Widgets",
                    "created": 1719951708.882,
                    "updated": 1783958324.442,
                }
            },
        )
    )
    settings = settings_factory(workspace="acme")
    async with RoboflowClient(settings) as client:
        detail = await project_tools.get_project_impl(
            "widgets",
            workspace=None,
            client=client,
            settings=settings,
        )
    assert isinstance(detail, ProjectDetail)
    assert detail.created == 1719951708.882
    assert detail.updated == 1783958324.442


@respx.mock
async def test_get_project_cannot_escape_the_workspace_allowlist(
    settings_factory: SettingsFactory,
) -> None:
    """httpx resolves ``..`` in the path, so ``project="../other-ws/secret"``
    would reach a workspace the allowlist forbids."""
    victim = respx.get("https://api.roboflow.com/other-ws/secret").mock(
        return_value=httpx.Response(
            200,
            json={"project": {"id": "x", "type": "object-detection", "name": "x"}},
        )
    )
    settings = settings_factory(
        workspace="acme", workspace_allowlist=frozenset({"acme"})
    )
    async with RoboflowClient(settings) as client:
        with pytest.raises(ValueError, match="path segment"):
            await project_tools.get_project_impl(
                "../other-ws/secret",
                workspace=None,
                client=client,
                settings=settings,
            )
    assert not victim.called


async def test_get_project_dry_run(
    settings_factory: SettingsFactory,
) -> None:
    settings = settings_factory(workspace="acme")
    async with RoboflowClient(settings) as client:
        preview = await project_tools.get_project_impl(
            "widgets",
            workspace=None,
            dry_run=True,
            client=client,
            settings=settings,
        )
    assert isinstance(preview, dict)
    assert preview["dry_run"] is True
    assert preview["path"] == "/acme/widgets"
