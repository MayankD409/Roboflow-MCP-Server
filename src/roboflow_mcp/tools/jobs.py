"""Annotation-job tools.

Roboflow's Annotate tab organises labeling work into *jobs*. The public
REST API exposes job state (``GET /{ws}/{project}/jobs``), which
``roboflow_list_annotation_jobs`` reads with the ordinary API key.

Moving reviewed images into the dataset ("Add to Dataset") has no public
REST endpoint, so this server leaves it to Roboflow's web app or its own
MCP server.
"""

from __future__ import annotations

from typing import Any

from mcp.server.fastmcp import FastMCP

from ..audit import AuditLogger
from ..client import RoboflowClient
from ..config import RoboflowSettings
from ..guards import is_tool_enabled, validate_bounds
from ..models.jobs import AnnotationJob, JobsList
from ._common import api_path, dry_run_preview, resolve_workspace


async def list_annotation_jobs_impl(
    project: str,
    *,
    workspace: str | None,
    status: str | None = None,
    dry_run: bool = False,
    client: RoboflowClient,
    settings: RoboflowSettings,
) -> JobsList | dict[str, Any]:
    """List a project's annotation jobs with review-queue state."""
    validate_bounds(
        {"project": project, "workspace": workspace, "status": status},
        max_string=settings.max_string_length,
        max_list=settings.max_list_length,
    )
    slug = resolve_workspace(workspace, settings)
    path = api_path(slug, project, "jobs")
    if dry_run:
        return dry_run_preview("roboflow_list_annotation_jobs", method="GET", path=path)
    jobs = await _fetch_jobs(path, client)
    if status:
        jobs = [job for job in jobs if job.status == status]
    ready = [job for job in jobs if job.ready_to_add]
    return JobsList(
        project=f"{slug}/{project}",
        total=len(jobs),
        ready_to_add_jobs=len(ready),
        ready_to_add_images=sum(job.num_images for job in ready),
        jobs=jobs,
    )


async def _fetch_jobs(path: str, client: RoboflowClient) -> list[AnnotationJob]:
    response = await client.request("GET", path)
    payload = response if isinstance(response, dict) else {}
    raw_jobs = payload.get("jobs")
    if not isinstance(raw_jobs, list):
        raw_jobs = []
    return [AnnotationJob.model_validate(item) for item in raw_jobs]


def register(
    mcp: FastMCP,
    client: RoboflowClient,
    settings: RoboflowSettings,
    audit: AuditLogger | None = None,
) -> None:
    """Attach the annotation-job tools to ``mcp``."""
    from .image import _audited

    if is_tool_enabled("roboflow_list_annotation_jobs", settings):

        @mcp.tool()
        async def roboflow_list_annotation_jobs(
            project: str,
            workspace: str | None = None,
            status: str | None = None,
            dry_run: bool = False,
        ) -> JobsList | dict[str, Any]:
            """List a project's annotation jobs (Annotate-tab batches).

            Each job reports labeling / review progress; ``ready_to_add``
            marks jobs sitting in review with every image approved, i.e.
            ready for Roboflow's "Add to Dataset" step. Optionally filter
            by ``status`` (e.g. "assigned", "review", "complete").
            """
            args = {
                "project": project,
                "workspace": workspace,
                "status": status,
                "dry_run": dry_run,
            }
            with _audited(
                audit, "roboflow_list_annotation_jobs", settings, workspace, args
            ) as span:
                result = await list_annotation_jobs_impl(
                    project,
                    workspace=workspace,
                    status=status,
                    dry_run=dry_run,
                    client=client,
                    settings=settings,
                )
                span.outcome = "dry_run" if dry_run else "ok"
                return result
