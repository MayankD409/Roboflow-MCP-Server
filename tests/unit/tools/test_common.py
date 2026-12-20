"""Tests for roboflow_mcp.tools._common."""

from __future__ import annotations

import pytest

from roboflow_mcp.tools._common import api_path


def test_api_path_joins_segments() -> None:
    assert (
        api_path("acme", "widgets", "images", "img_abc", "tags")
        == "/acme/widgets/images/img_abc/tags"
    )


@pytest.mark.parametrize(
    "segment",
    ["..", ".", "", "../other-ws", "a/b", "a\\b", "x?y", "x#y", "%2e%2e", "a b"],
)
def test_api_path_rejects_segments_that_could_retarget_the_request(
    segment: str,
) -> None:
    with pytest.raises(ValueError, match="path segment"):
        api_path("acme", segment)
