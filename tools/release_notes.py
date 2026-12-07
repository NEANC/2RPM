#!/usr/bin/env python3
# -_- coding: utf-8 -_-
"""发布辅助：以 GitHub Release 为基线检测 GUI 变更并生成分类更新日志。

所有取数函数均为模块级，测试通过替换它们保持离线。脚本只使用标准库，
Git 仅执行只读命令。
"""

import argparse
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

_GUI_PREFIXES = ('modules/webgui/', 'frontend/')
_GUI_ENTRY = '2RPM_gui.py'
_CLI_FILES = ('2RPM.py', '2RPM.spec')
_CLI_PREFIX = 'modules/'
_STABLE_LIMIT = 15
_PRERELEASE_LIMIT = 8
_STABLE_TAG = re.compile(r'^v\d+\.\d+\.\d+$')
_REVERT = re.compile(r'This reverts commit ([0-9a-f]{40})')
_COMMIT_HEADER = re.compile(r'^commit ([0-9a-f]{40})$')
_API_ROOT = 'https://api.github.com'
_API_PAGE_SIZE = 100
_EMPTY_TREE = '4b825dc642cb6eb9a060e54bf8d69288fbee4904'
_GROUPS = (('gui', '### GUI'), ('cli', '### CLI'), ('misc', '### 杂项'))


class ReleaseError(Exception):
    """发布辅助无法完成；消息只含安全文案。"""


def _is_gui_path(path):
    """判断单个路径是否属于 GUI 变更范围。

    Args:
        path: 仓库相对路径。

    Returns:
        bool: 位于 GUI 目录或为 GUI 入口时为 True。
    """
    return path == _GUI_ENTRY or path.startswith(_GUI_PREFIXES)


def _is_cli_path(path):
    """判断单个路径是否属于 CLI 变更范围。

    Args:
        path: 仓库相对路径。

    Returns:
        bool: 为 CLI 入口或位于非 GUI 的 modules 目录时为 True。
    """
    if path in _CLI_FILES:
        return True
    return path.startswith(_CLI_PREFIX) and not path.startswith(_GUI_PREFIXES[0])


def gui_paths_changed(paths):
    """判断一组变更路径是否触及 GUI。

    Args:
        paths: 仓库相对路径序列。

    Returns:
        bool: 任一合法路径命中 GUI 范围时为 True。
    """
    return any(_is_gui_path(path) for path in paths)


def classify_commit(paths):
    """按触及路径对单条提交分类。

    Args:
        paths: 该提交触及的仓库相对路径。

    Returns:
        str: 仅 GUI 为 ``gui``，仅 CLI 为 ``cli``，其余或混合为 ``misc``。
    """
    if not paths:
        return 'misc'
    if all(_is_gui_path(path) for path in paths):
        return 'gui'
    if all(_is_cli_path(path) for path in paths):
        return 'cli'
    return 'misc'


def previous_release_tag(candidates, *, current_tag, target_sha, reachable):
    """选出目标提交可达的上一发布 tag。

    Args:
        candidates: 候选发布，键为 ``tag``、``commit``、``published_at``、
            ``draft``。
        current_tag: 当前正在发布的 tag，始终排除。
        target_sha: 目标提交；用于调用方对齐，不参与筛选。
        reachable: 目标提交可达的完整 commit 集合。

    Returns:
        str | None: 上一发布 tag；无符合条件的候选时为 None。
    """
    eligible = [
        item for item in candidates
        if not item['draft']
        and item['tag'] != current_tag
        and item['commit'] in reachable
    ]
    if not eligible:
        return None
    eligible.sort(
        key=lambda item: (item['published_at'], item['tag']), reverse=True)
    return eligible[0]['tag']


def _subject(message):
    """返回提交信息的第一行。

    Args:
        message: 完整提交信息。

    Returns:
        str: 首行主题；空信息返回空串。
    """
    return message.splitlines()[0] if message else ''


def _without_revert_pairs(commits):
    """移除 revert 提交及其回退的原提交。

    Args:
        commits: 提交列表，键为 ``sha``、``message``、``paths``。

    Returns:
        list[dict]: 按原顺序保留未构成回退对的提交。
    """
    reverted = set()
    reverts = set()
    for commit in commits:
        match = _REVERT.search(commit['message'])
        if match:
            reverted.add(match.group(1))
            reverts.add(commit['sha'])
    return [
        commit for commit in commits
        if commit['sha'] not in reverted and commit['sha'] not in reverts
    ]


def render_changelog(commits, *, tag, version, prerelease, first_release,
                     comparison_base, repository):
    """渲染分类更新日志。

    Args:
        commits: 提交列表，键为 ``sha``、``message``、``paths``，按新到旧排列。
        tag: 发布 tag。
        version: 完整版本；保留用于与调用方对齐，不参与正文渲染。
        prerelease: 是否为预发布。
        first_release: 是否为首次发布。
        comparison_base: 比较基线 tag；首次发布为 None。
        repository: ``owner/name`` 形式的仓库。

    Returns:
        str: Markdown 更新日志。
    """
    stable = not prerelease
    limit = _STABLE_LIMIT if stable and not first_release else _PRERELEASE_LIMIT
    filtered = _without_revert_pairs(commits)
    filtered_total = len(filtered)
    grouped = {'gui': [], 'cli': [], 'misc': []}
    for commit in filtered[:limit]:
        category = classify_commit(commit['paths'])
        grouped[category].append(
            f"- {commit['sha'][:7]} {_subject(commit['message'])}")
    lines = ["## What's Changed"]
    for category, title in _GROUPS:
        if not grouped[category]:
            continue
        lines.append('')
        lines.append(title)
        lines.extend(grouped[category])
    show_link = False
    if not first_release and comparison_base:
        show_link = stable or filtered_total > limit
    if show_link:
        lines.append('')
        lines.append(
            f'**Full Changelog**: https://github.com/{repository}/compare/'
            f'{comparison_base}...{tag}')
    return '\n'.join(lines)


def fetch_releases(repository):
    """分页读取仓库的全部 GitHub 发布。

    Args:
        repository: ``owner/name`` 形式的仓库。

    Returns:
        list[dict]: GitHub 发布对象列表。

    Raises:
        ReleaseError: 缺少令牌或任一页读取失败。
    """
    token = os.environ.get('GH_TOKEN')
    if not token:
        raise ReleaseError('缺少 GH_TOKEN')
    releases = []
    page = 1
    while True:
        url = (
            f'{_API_ROOT}/repos/{repository}/releases'
            f'?per_page={_API_PAGE_SIZE}&page={page}')
        request = urllib.request.Request(url, headers={
            'Authorization': f'Bearer {token}',
            'Accept': 'application/vnd.github+json',
        })
        try:
            with urllib.request.urlopen(request) as response:
                batch = json.load(response)
        except (urllib.error.HTTPError, urllib.error.URLError, OSError,
                ValueError) as error:
            raise ReleaseError(f'读取 GitHub 发布失败：{error}') from None
        releases.extend(batch)
        if len(batch) < _API_PAGE_SIZE:
            return releases
        page += 1


def _git(*args):
    """执行只读 Git 命令并返回标准输出。

    Args:
        args: 传给 git 的参数。

    Returns:
        str: 命令的标准输出。

    Raises:
        ReleaseError: Git 命令以非零退出。
    """
    result = subprocess.run(
        ['git', *args], capture_output=True, text=True, check=False,
        encoding='utf-8', errors='replace')
    if result.returncode != 0:
        raise ReleaseError(result.stderr.strip() or 'Git 命令失败')
    return result.stdout


def _parse_name_status(text):
    """从 ``git diff --name-status -M`` 输出提取路径。

    Args:
        text: 命令标准输出。

    Returns:
        list[str]: 变更路径；重命名同时包含旧路径与新路径。
    """
    paths = []
    for line in text.splitlines():
        if not line.strip():
            continue
        fields = line.split('\t')
        status = fields[0]
        if status.startswith('R'):
            paths.extend(fields[1:3])
        else:
            paths.append(fields[1])
    return paths


def _git_paths(base_ref, target_ref):
    """返回两个引用之间的变更路径。

    Args:
        base_ref: 基线引用。
        target_ref: 目标引用。

    Returns:
        list[str]: 变更路径集合。
    """
    return _parse_name_status(
        _git('diff', '--name-status', '-M', base_ref, target_ref))


def _candidate_releases(releases, *, current_tag, stable_only, reachable):
    """惰性选取目标提交可达的上一发布候选。

    先过滤草稿、当前 tag 与非正式发布，再按 ``(published_at, tag)``
    倒序逐个解析 tag；命中首个可达提交即停止，不再解析更旧的候选，
    避免历史坏 tag 拖垮发布链。

    Args:
        releases: GitHub 发布对象列表。
        current_tag: 当前正在发布的 tag，始终排除。
        stable_only: 是否只保留 ``vX.Y.Z`` 正式发布。
        reachable: 目标提交可达的完整 commit 集合。

    Returns:
        list[dict]: 至多一个候选发布（首个可达者），键为 ``tag``、
            ``commit``、``published_at``、``draft``；无可达候选时为空。

    Raises:
        ReleaseError: 被检查的候选 tag 无法解析为提交。
    """
    selected = []
    for release in releases:
        tag = release.get('tag_name')
        if not tag or release.get('draft') or tag == current_tag:
            continue
        if stable_only and not _STABLE_TAG.match(tag):
            continue
        selected.append(release)
    selected.sort(
        key=lambda item: (item.get('published_at') or '', item['tag_name']),
        reverse=True)
    for release in selected:
        tag = release['tag_name']
        commit = _git('rev-parse', f'{tag}^{{commit}}').strip()
        if commit in reachable:
            return [{
                'tag': tag,
                'commit': commit,
                'published_at': release.get('published_at') or '',
                'draft': bool(release.get('draft')),
            }]
    return []


def _parse_messages(text):
    """解析 ``git rev-list --format=%B`` 输出中的提交信息。

    Args:
        text: 命令标准输出。

    Returns:
        dict[str, str]: 提交 SHA 到完整信息的映射。
    """
    messages = {}
    current = None
    buffer = []
    for line in text.splitlines():
        match = _COMMIT_HEADER.match(line)
        if match:
            if current is not None:
                messages[current] = '\n'.join(buffer).strip()
            current = match.group(1)
            buffer = []
        elif current is not None:
            buffer.append(line)
    if current is not None:
        messages[current] = '\n'.join(buffer).strip()
    return messages


def _load_commits(rev_range):
    """读取范围内非合并提交的信息与路径。

    Args:
        rev_range: 传给 ``git rev-list`` 的提交范围。

    Returns:
        list[dict]: 提交列表，键为 ``sha``、``message``、``paths``。
    """
    parents_output = _git(
        'rev-list', '--no-merges', '--parents', rev_range)
    messages = _parse_messages(
        _git('rev-list', '--no-merges', '--format=%B', rev_range))
    commits = []
    for line in parents_output.splitlines():
        fields = line.split()
        sha = fields[0]
        base_ref = fields[1] if len(fields) > 1 else _EMPTY_TREE
        commits.append({
            'sha': sha,
            'message': messages.get(sha, ''),
            'paths': _git_paths(base_ref, sha),
        })
    return commits


def _repository():
    """读取当前仓库标识。

    Returns:
        str: ``owner/name`` 形式的仓库。

    Raises:
        ReleaseError: 缺少 ``GITHUB_REPOSITORY``。
    """
    repository = os.environ.get('GITHUB_REPOSITORY')
    if not repository:
        raise ReleaseError('缺少 GITHUB_REPOSITORY')
    return repository


def detect_gui(current_tag, target_sha, *, repository):
    """检测目标提交相对上一发布是否改动 GUI。

    Args:
        current_tag: 当前正在发布的 tag。
        target_sha: 目标提交。
        repository: ``owner/name`` 形式的仓库。

    Returns:
        bool: 有 GUI 变更或首次构建时为 True。

    Raises:
        ReleaseError: API 或 Git 失败；不得退化为“无变化”。
    """
    releases = fetch_releases(repository)
    target = _git('rev-parse', f'{target_sha}^{{commit}}').strip()
    reachable = set(_git('rev-list', target).split())
    candidates = _candidate_releases(
        releases, current_tag=current_tag, stable_only=False,
        reachable=reachable)
    previous = previous_release_tag(
        candidates, current_tag=current_tag, target_sha=target,
        reachable=reachable)
    if previous is None:
        return True
    base = next(
        item['commit'] for item in candidates if item['tag'] == previous)
    return gui_paths_changed(_git_paths(base, target))


def build_changelog(tag, version, target_sha, output, *, repository):
    """生成更新日志并写入文件。

    Args:
        tag: 发布 tag。
        version: 完整版本。
        target_sha: 目标提交。
        output: 日志写入路径。
        repository: ``owner/name`` 形式的仓库。

    Returns:
        str: 写入的日志文本。

    Raises:
        ReleaseError: API 或 Git 失败。
    """
    releases = fetch_releases(repository)
    target = _git('rev-parse', f'{target_sha}^{{commit}}').strip()
    reachable = set(_git('rev-list', target).split())
    stable = bool(_STABLE_TAG.match(tag))
    candidates = _candidate_releases(
        releases, current_tag=tag, stable_only=stable, reachable=reachable)
    previous = previous_release_tag(
        candidates, current_tag=tag, target_sha=target, reachable=reachable)
    first_release = previous is None
    if first_release:
        commits = _load_commits(target)
    else:
        base = next(
            item['commit'] for item in candidates if item['tag'] == previous)
        commits = _load_commits(f'{base}..{target}')
    text = render_changelog(
        commits, tag=tag, version=version, prerelease=not stable,
        first_release=first_release, comparison_base=previous,
        repository=repository)
    Path(output).write_text(text + '\n', encoding='utf-8', newline='\n')
    return text


def main(argv=None):
    """命令行入口：检测 GUI 变更或生成更新日志。

    Args:
        argv: 不含程序名的参数列表；None 时读取 sys.argv。

    Returns:
        int: 成功为 0，取数或 Git 失败为 2。
    """
    parser = argparse.ArgumentParser(description='2RPM 发布辅助脚本')
    subparsers = parser.add_subparsers(dest='command', required=True)
    detect = subparsers.add_parser('detect-gui', help='检测 GUI 变更')
    detect.add_argument('--current-tag', required=True, help='当前发布 tag')
    detect.add_argument('--target', required=True, help='目标提交')
    changelog = subparsers.add_parser('changelog', help='生成更新日志')
    changelog.add_argument('--tag', required=True, help='发布 tag')
    changelog.add_argument('--version', required=True, help='完整版本')
    changelog.add_argument('--target', required=True, help='目标提交')
    changelog.add_argument('--output', required=True, help='日志写入路径')
    args = parser.parse_args(argv)
    try:
        repository = _repository()
        if args.command == 'detect-gui':
            changed = detect_gui(
                args.current_tag, args.target, repository=repository)
            print(f'changed={str(changed).lower()}')
        else:
            build_changelog(
                args.tag, args.version, args.target, args.output,
                repository=repository)
    except ReleaseError as error:
        print(f'发布辅助失败：{error}', file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main())
