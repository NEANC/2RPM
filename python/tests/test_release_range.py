"""验证发布摘要按发布类型选择可达的 GitHub Release。"""

import re
from pathlib import Path
from runpy import run_path

import pytest

release = run_path(str(Path(__file__).resolve().parents[2] / "tools/release-range.py"))


@pytest.mark.parametrize("current, expected", [
    ("v5.1.0", "v5.0.1"),
    ("v5.1.0-rc.2", "v5.1.0-rc.1"),
])
def test_previous_release(current, expected):
    """跳过当前、草稿和不可达版本，正式版还要跳过预发布。"""
    releases = [
        {"tag_name": "v5.0.9", "published_at": "01"},
        {"tag_name": "v5.0.0", "published_at": "02"},
        {"tag_name": "v5.0.1", "published_at": "02"},
        {"tag_name": "v5.0.2", "published_at": "03", "prerelease": True},
        {"tag_name": "v5.1.0-rc.1", "published_at": "03"},
        {"tag_name": "v5.0.3", "published_at": "04"},
        {"tag_name": "v5.0.4", "published_at": "05", "draft": True},
        {"tag_name": current, "published_at": "06"},
    ]
    reachable = {item["tag_name"] for item in releases} - {"v5.0.3"}
    assert release["previous_release"](current, releases, reachable) == expected


def test_first_release():
    """没有已发布的可达版本时不借用其他 Git 标签。"""
    assert release["previous_release"]("v5.1.0", [], {"v5.0.0"}) is None


def test_prerelease_after_stable():
    """新一轮预发布应从最近的正式版开始。"""
    releases = [
        {"tag_name": "v5.0.1-rc.1", "published_at": "01", "prerelease": True},
        {"tag_name": "v5.0.1", "published_at": "02"},
    ]
    assert release["previous_release"](
        "v5.1.0-beta.1", releases, {"v5.0.1-rc.1", "v5.0.1"}
    ) == "v5.0.1"


def test_v5_launch_range():
    """首版保留已确认的跨版本对比，不匹配其他标签。"""
    pattern = release["tag_pattern"]("v5.0.0")
    assert re.fullmatch(pattern, "v5.0.0")
    assert re.fullmatch(pattern, "v4.0.0-RC.2")
    assert not re.fullmatch(pattern, "v4.0.0-RC.1")
    assert not re.fullmatch(pattern, "v5.0.0-beta.1")
