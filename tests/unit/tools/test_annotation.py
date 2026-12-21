"""Tests for roboflow_mcp.tools.annotation."""

from __future__ import annotations

import json

import httpx
import pytest
import respx

from roboflow_mcp.client import RoboflowClient
from roboflow_mcp.config import ServerMode
from roboflow_mcp.errors import ToolDisabledError
from roboflow_mcp.models.annotation import AnnotationFormat, AnnotationResult
from roboflow_mcp.tools import annotation as annotation_tools
from tests.conftest import SettingsFactory

_ANNOTATE_URL = "https://api.roboflow.com/dataset/widgets/annotate/img_abc"


@respx.mock
async def test_upload_annotation_coco(
    settings_factory: SettingsFactory,
) -> None:
    route = respx.post(_ANNOTATE_URL).mock(
        return_value=httpx.Response(200, json={"success": True})
    )
    coco = {"images": [{"id": 1}], "annotations": []}
    settings = settings_factory(workspace="acme")
    async with RoboflowClient(settings) as client:
        result = await annotation_tools.upload_annotation_impl(
            "widgets",
            "img_abc",
            coco,
            "coco",
            workspace=None,
            client=client,
            settings=settings,
        )
    assert isinstance(result, AnnotationResult)
    assert result.success is True
    assert result.format == "coco"
    request = route.calls.last.request
    assert json.loads(request.content) == {"annotationFile": json.dumps(coco)}
    assert request.headers["content-type"] == "application/json"


@pytest.mark.parametrize(
    ("annotation_format", "file_name"),
    [
        ("coco", "annotation.coco.json"),
        ("yolo", "annotation.txt"),
        ("pascal_voc", "annotation.xml"),
        ("createml", "annotation.createml.json"),
        ("roboflow_json", "annotation.json"),
    ],
)
@respx.mock
async def test_upload_annotation_names_the_file_by_format(
    settings_factory: SettingsFactory,
    annotation_format: AnnotationFormat,
    file_name: str,
) -> None:
    """Roboflow reads the annotation format from the extension in ``name``."""
    route = respx.post(_ANNOTATE_URL).mock(
        return_value=httpx.Response(200, json={"success": True})
    )
    settings = settings_factory(workspace="acme")
    async with RoboflowClient(settings) as client:
        await annotation_tools.upload_annotation_impl(
            "widgets",
            "img_abc",
            "annotation contents",
            annotation_format,
            workspace=None,
            client=client,
            settings=settings,
        )
    assert route.calls.last.request.url.params["name"] == file_name


@respx.mock
async def test_upload_annotation_sends_labelmap_in_the_body(
    settings_factory: SettingsFactory,
) -> None:
    route = respx.post(_ANNOTATE_URL).mock(
        return_value=httpx.Response(200, json={"success": True})
    )
    settings = settings_factory(workspace="acme")
    async with RoboflowClient(settings) as client:
        await annotation_tools.upload_annotation_impl(
            "widgets",
            "img_abc",
            "0 0.5 0.5 0.2 0.2\n",
            "yolo",
            workspace=None,
            labelmap={"0": "widget"},
            client=client,
            settings=settings,
        )
    request = route.calls.last.request
    assert "labelmap" not in request.url.params
    assert json.loads(request.content) == {
        "annotationFile": "0 0.5 0.5 0.2 0.2\n",
        "labelmap": {"0": "widget"},
    }


@respx.mock
async def test_upload_annotation_refuses_readonly_mode(
    settings_factory: SettingsFactory,
) -> None:
    route = respx.post(_ANNOTATE_URL).mock(
        return_value=httpx.Response(200, json={"success": True})
    )
    settings = settings_factory(workspace="acme", mode=ServerMode.READONLY)
    async with RoboflowClient(settings) as client:
        with pytest.raises(ToolDisabledError, match="readonly"):
            await annotation_tools.upload_annotation_impl(
                "widgets",
                "img_abc",
                "0 0.5 0.5 0.2 0.2\n",
                "yolo",
                workspace=None,
                client=client,
                settings=settings,
            )
    assert not route.called


async def test_upload_annotation_rejects_bad_format(
    settings_factory: SettingsFactory,
) -> None:
    settings = settings_factory(workspace="acme")
    async with RoboflowClient(settings) as client:
        with pytest.raises(ValueError, match="Unknown annotation_format"):
            await annotation_tools.upload_annotation_impl(
                "widgets",
                "img_abc",
                "x",
                "bogus",  # type: ignore[arg-type]
                workspace=None,
                client=client,
                settings=settings,
            )


async def test_upload_annotation_rejects_oversize(
    settings_factory: SettingsFactory,
) -> None:
    settings = settings_factory(workspace="acme")
    huge = "x" * (9 * 1024 * 1024)
    async with RoboflowClient(settings) as client:
        with pytest.raises(ValueError, match="exceeds"):
            await annotation_tools.upload_annotation_impl(
                "widgets",
                "img_abc",
                huge,
                "yolo",
                workspace=None,
                client=client,
                settings=settings,
            )


async def test_upload_annotation_dry_run(
    settings_factory: SettingsFactory,
) -> None:
    settings = settings_factory(workspace="acme")
    async with RoboflowClient(settings) as client:
        preview = await annotation_tools.upload_annotation_impl(
            "widgets",
            "img_abc",
            "0 0.5 0.5 0.2 0.2",
            "yolo",
            workspace=None,
            dry_run=True,
            client=client,
            settings=settings,
        )
    assert isinstance(preview, dict)
    assert preview["dry_run"] is True
    assert preview["params"].get("name") == "annotation.txt"
    assert preview["params"].get("api_key") == "***"
