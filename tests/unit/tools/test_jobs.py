"""Tests for roboflow_mcp.tools.jobs."""

from __future__ import annotations

from typing import Any

import httpx
import respx

from roboflow_mcp.client import RoboflowClient
from roboflow_mcp.models.jobs import JobsList
from roboflow_mcp.tools import jobs as jobs_tools
from tests.conftest import SettingsFactory

_JOBS_URL = "https://api.roboflow.com/acme/widgets/jobs"


def _job(
    job_id: str,
    *,
    status: str = "review",
    num_images: int = 10,
    approved: int | None = None,
) -> dict[str, Any]:
    return {
        "id": job_id,
        "name": f"batch-{job_id}",
        "status": status,
        "project": "internal-project-id",
        "numImages": num_images,
        "unannotated": 0,
        "annotated": num_images - (num_images if approved is None else approved),
        "approved": num_images if approved is None else approved,
        "rejected": 0,
    }


def _mock_jobs(payload: list[dict[str, Any]]) -> None:
    respx.get(_JOBS_URL).mock(return_value=httpx.Response(200, json={"jobs": payload}))


@respx.mock
async def test_list_jobs_reports_ready_to_add(
    settings_factory: SettingsFactory,
) -> None:
    _mock_jobs(
        [
            _job("full", num_images=10),
            _job("partial", num_images=5, approved=0),
            _job("empty", num_images=0, approved=0),
            _job("done", status="complete", num_images=3),
        ]
    )
    settings = settings_factory(workspace="acme")
    async with RoboflowClient(settings) as client:
        result = await jobs_tools.list_annotation_jobs_impl(
            "widgets", workspace=None, client=client, settings=settings
        )
    assert isinstance(result, JobsList)
    assert result.total == 4
    assert result.ready_to_add_jobs == 1
    assert result.ready_to_add_images == 10
    ready_flags = {job.id: job.ready_to_add for job in result.jobs}
    assert ready_flags == {
        "full": True,
        "partial": False,
        "empty": False,
        "done": False,
    }


async def test_list_jobs_dry_run(settings_factory: SettingsFactory) -> None:
    settings = settings_factory(workspace="acme")
    async with RoboflowClient(settings) as client:
        preview = await jobs_tools.list_annotation_jobs_impl(
            "widgets", workspace=None, dry_run=True, client=client, settings=settings
        )
    assert isinstance(preview, dict)
    assert preview["dry_run"] is True
    assert preview["path"] == "/acme/widgets/jobs"
