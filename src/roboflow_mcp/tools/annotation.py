"""Annotation-upload tool.

Roboflow's ``POST /dataset/{project}/annotate/{image_id}`` takes the
annotation file's contents plus a ``name`` query parameter holding the
file *name*: Roboflow picks the parser (COCO, YOLO, Pascal VOC, CreateML)
from its extension. We send ``{"annotationFile": ..., "labelmap": ...}``
as JSON, the same shape Roboflow's Python SDK sends, and pass the content
through verbatim after a size check — the parsing is Roboflow's job, not
ours, and re-parsing client-side would just add a brittle
double-validation layer.

Callers typically read the annotation file themselves and pass its
contents as the ``annotation`` string. To keep the contract simple
we accept either a plain ``str`` or a dict (serialized to JSON before
sending).
"""

from __future__ import annotations

import json
from typing import Any

from mcp.server.fastmcp import FastMCP

from ..audit import AuditLogger
from ..client import RoboflowClient
from ..config import RoboflowSettings
from ..guards import is_tool_enabled, validate_bounds, writes
from ..models.annotation import AnnotationFormat, AnnotationResult
from ._common import api_path, dry_run_preview, resolve_workspace

# Per-annotation-file cap — defensive, not contractual. Roboflow will set
# its own limits server-side.
_MAX_ANNOTATION_BYTES = 8 * 1024 * 1024  # 8 MiB

# The `name=` file name per format: Roboflow reads the format from the
# extension. COCO and CreateML use the names Roboflow's Python SDK sends;
# plain `.json` leaves Roboflow to detect the JSON flavour from the content.
_FILE_NAMES: dict[AnnotationFormat, str] = {
    "coco": "annotation.coco.json",
    "yolo": "annotation.txt",
    "pascal_voc": "annotation.xml",
    "createml": "annotation.createml.json",
    "roboflow_json": "annotation.json",
}


@writes
async def upload_annotation_impl(
    project: str,
    image_id: str,
    annotation: str | dict[str, Any],
    annotation_format: AnnotationFormat,
    *,
    workspace: str | None,
    labelmap: dict[str, str] | None = None,
    dry_run: bool = False,
    client: RoboflowClient,
    settings: RoboflowSettings,
) -> AnnotationResult | dict[str, Any]:
    """Push an annotation onto an existing image."""
    validate_bounds(
        {
            "project": project,
            "image_id": image_id,
            "workspace": workspace,
        },
        max_string=settings.max_string_length,
        max_list=settings.max_list_length,
    )
    if annotation_format not in _FILE_NAMES:
        raise ValueError(
            f"Unknown annotation_format {annotation_format!r}; "
            f"expected one of {list(_FILE_NAMES)}"
        )

    annotation_file = (
        json.dumps(annotation) if isinstance(annotation, dict) else annotation
    )
    payload: dict[str, Any] = {"annotationFile": annotation_file}
    if labelmap:
        payload["labelmap"] = labelmap
    body_bytes = json.dumps(payload).encode("utf-8")
    if len(body_bytes) > _MAX_ANNOTATION_BYTES:
        raise ValueError(
            f"Annotation body of {len(body_bytes)} bytes exceeds "
            f"{_MAX_ANNOTATION_BYTES} cap."
        )

    resolve_workspace(workspace, settings)  # enforces the allowlist
    path = api_path("dataset", project, "annotate", image_id)
    params: dict[str, Any] = {"name": _FILE_NAMES[annotation_format]}

    if dry_run:
        return dry_run_preview(
            "roboflow_upload_annotation",
            method="POST",
            path=path,
            params={**params, "api_key": "***"},
            body={
                "format": annotation_format,
                "body_bytes": len(body_bytes),
            },
        )

    # Send the exact bytes the size cap measured.
    response = await client.request(
        "POST",
        path,
        params=params,
        content=body_bytes,
        headers={"Content-Type": "application/json"},
    )
    return AnnotationResult(
        image_id=image_id,
        project=project,
        format=annotation_format,
        success=bool((response or {}).get("success", True))
        if isinstance(response, dict)
        else True,
        raw=response if isinstance(response, dict) else {"raw": str(response)},
    )


def register(
    mcp: FastMCP,
    client: RoboflowClient,
    settings: RoboflowSettings,
    audit: AuditLogger | None = None,
) -> None:
    from .image import _audited

    if is_tool_enabled("roboflow_upload_annotation", settings):

        @mcp.tool()
        async def roboflow_upload_annotation(
            project: str,
            image_id: str,
            annotation: str | dict[str, Any],
            annotation_format: AnnotationFormat,
            workspace: str | None = None,
            labelmap: dict[str, str] | None = None,
            dry_run: bool = False,
        ) -> AnnotationResult | dict[str, Any]:
            """Attach an annotation to an image.

            Supported formats (``annotation_format`` literal):
            - ``"coco"`` (COCO JSON)
            - ``"yolo"`` (YOLOv5/v8/v11-compatible .txt)
            - ``"pascal_voc"`` (XML)
            - ``"createml"`` (Apple CreateML JSON)
            - ``"roboflow_json"`` (other JSON; Roboflow detects the flavour)

            Pass ``annotation`` as a string (raw file contents) or a dict
            (Python object; we serialize to JSON). ``labelmap`` maps class
            ids to names for formats that store ids, e.g. YOLO:
            ``{"0": "widget"}``. Needs ROBOFLOW_MCP_MODE=curate or full.
            """
            args = {
                "project": project,
                "image_id": image_id,
                "annotation_format": annotation_format,
                "workspace": workspace,
                "has_labelmap": labelmap is not None,
                "dry_run": dry_run,
            }
            with _audited(
                audit, "roboflow_upload_annotation", settings, workspace, args
            ) as span:
                result = await upload_annotation_impl(
                    project,
                    image_id,
                    annotation,
                    annotation_format,
                    workspace=workspace,
                    labelmap=labelmap,
                    dry_run=dry_run,
                    client=client,
                    settings=settings,
                )
                span.outcome = "dry_run" if dry_run else "ok"
                return result
