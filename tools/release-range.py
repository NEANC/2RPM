"""只让 git-cliff 按当前标签和上一条可达的 GitHub Release 划分提交。"""

import json
import re
import subprocess
import sys
from itertools import chain

STABLE = re.compile(r"v[0-9]+\.[0-9]+\.[0-9]+")


def previous_release(current, releases, reachable):
    """按发布时间和标签倒序选择基线，正式版仅与正式版比较。"""
    stable = STABLE.fullmatch(current)
    candidates = []
    for item in releases:
        tag = item["tag_name"]
        if item.get("draft") or tag == current or tag not in reachable:
            continue
        if stable and (item.get("prerelease") or not STABLE.fullmatch(tag)):
            continue
        candidates.append((item["published_at"], tag))
    return max(candidates)[1] if candidates else None


def tag_pattern(current):
    """固定 v5 首版的对比范围，之后排除未发布标签和不在当前历史中的版本。"""
    if current == "v5.0.0":
        previous = "v4.0.0-RC.2"
    else:
        pages = json.loads(subprocess.check_output([
            "gh", "api", "--paginate", "--slurp", "repos/{owner}/{repo}/releases?per_page=100",
        ]))
        reachable = subprocess.check_output(
            ["git", "tag", "--merged", "HEAD"], encoding="utf-8"
        ).splitlines()
        previous = previous_release(current, chain.from_iterable(pages), set(reachable))
    tags = [current, previous] if previous else [current]
    return "^(" + "|".join(map(re.escape, tags)) + ")$"


if __name__ == "__main__":
    print(tag_pattern(sys.argv[1]))
