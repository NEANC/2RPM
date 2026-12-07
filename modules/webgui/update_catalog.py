#!/usr/bin/env python3
# -_- coding: utf-8 -_-

"""GUI 组件发布候选：分页拉取固定仓库发布并选择各组件的受检资产。"""

import re

from dataclasses import dataclass

import requests

from .build_identity import release_names
from .self_updater.self_utils import is_prerelease, version_newer_than

RELEASES_URL = 'https://api.github.com/repos/NEANC/2RPM/releases'
RELEASES_PER_PAGE = 100
REQUEST_TIMEOUT = (10, 30)
USER_AGENT = '2RPM-GUI-Updater'
COMPONENTS = ('gui', 'cli')
TAG_PREFIXES = {'gui': 'gui-', 'cli': 'cli-'}
KNOWN_TOOLS = frozenset({'PyInstaller', 'Nuitka'})
KNOWN_ARCHITECTURES = frozenset({'AMD64'})

VERSION_PATTERN = re.compile(
    r'^v\d+\.\d+\.\d+(?:-(?:alpha|beta|rc)(?:[.-]?\d+)?)?$', re.IGNORECASE)
DIGEST_PATTERN = re.compile(r'^sha256:([0-9a-fA-F]{64})$')


class UpdateCatalogError(RuntimeError):
    """发布目录拉取失败。"""


@dataclass(frozen=True)
class Candidate:
    """单个组件的可下载发布候选。

    Attributes:
        component: 组件名，gui 或 cli。
        version: 发布版本，例如 v4.0.1。
        tool: 冻结工具名。
        architecture: 目标架构。
        release_id: 发布 ID。
        asset_id: 资产 ID。
        asset_name: 精确资产文件名。
        url: 资产下载地址。
        size: 资产字节数。
        sha256: 资产 SHA256 十六进制摘要，不含 sha256: 前缀。
        prerelease: 是否预发布。
    """

    component: str
    version: str
    tool: str
    architecture: str
    release_id: int
    asset_id: int
    asset_name: str
    url: str
    size: int
    sha256: str
    prerelease: bool


def fetch_releases(session=None):
    """分页拉取固定仓库的全部发布。

    Args:
        session: 可选 requests 会话；None 时创建并在结束后关闭。

    Returns:
        list[dict]: GitHub 发布对象列表。

    Raises:
        UpdateCatalogError: 任一页请求或 JSON 解析失败。
    """
    owns_session = session is None
    if owns_session:
        session = requests.Session()
    releases = []
    page = 1
    try:
        while True:
            params = {'per_page': RELEASES_PER_PAGE, 'page': page}
            try:
                response = session.get(
                    RELEASES_URL,
                    params=params,
                    headers={'Accept': 'application/vnd.github+json',
                             'User-Agent': USER_AGENT},
                    timeout=REQUEST_TIMEOUT,
                )
                response.raise_for_status()
                payload = response.json()
            except Exception as exc:
                raise UpdateCatalogError(
                    f'拉取第 {page} 页发布失败: {exc}') from exc
            if not isinstance(payload, list):
                raise UpdateCatalogError(f'第 {page} 页发布格式非法')
            releases.extend(payload)
            if len(payload) < RELEASES_PER_PAGE:
                break
            page += 1
    finally:
        if owns_session:
            session.close()
    return releases


def find_updates(releases, local_versions, allow_prerelease):
    """按组件选择比本地更新的受检发布候选。

    Args:
        releases: GitHub 发布对象列表。
        local_versions: 组件到本地版本字段的映射，含 version/tool/architecture。
        allow_prerelease: 是否允许预发布候选。

    Returns:
        dict[str, Candidate]: 仅含存在唯一受检候选的组件。
    """
    selected = {}
    for component in COMPONENTS:
        local = local_versions.get(component)
        if not isinstance(local, dict):
            continue
        version = local.get('version')
        tool = local.get('tool')
        architecture = local.get('architecture')
        if not all(isinstance(value, str) and value
                   for value in (version, tool, architecture)):
            continue
        if tool not in KNOWN_TOOLS or architecture not in KNOWN_ARCHITECTURES:
            continue
        candidates = _collect_candidates(
            releases, component, tool, architecture, version,
            allow_prerelease)
        candidate = _pick_newest(candidates)
        if candidate is not None:
            selected[component] = candidate
    return selected


def _collect_candidates(releases, component, tool, architecture, local_version,
                        allow_prerelease):
    """收集某组件的全部受检候选。

    Args:
        releases: GitHub 发布对象列表。
        component: 组件名，gui 或 cli。
        tool: 本地冻结工具名。
        architecture: 本地架构。
        local_version: 本地版本。
        allow_prerelease: 是否允许预发布。

    Returns:
        list[Candidate]: 通过资产校验且比本地更新的候选。
    """
    prefix = TAG_PREFIXES[component]
    name_index = 0 if component == 'gui' else 1
    candidates = []
    for release in releases:
        if not isinstance(release, dict):
            continue
        tag = release.get('tag_name')
        if not isinstance(tag, str):
            continue
        version = _version_from_tag(tag, prefix)
        if version is None:
            continue
        if not version_newer_than(local_version, version):
            continue
        if not allow_prerelease and (
                release.get('prerelease') or is_prerelease(version)):
            continue
        asset_name = release_names(tool, version)[name_index]
        details = _validated_asset(release, asset_name)
        if details is None:
            continue
        candidates.append(Candidate(
            component=component,
            version=version,
            tool=tool,
            architecture=architecture,
            prerelease=bool(release.get('prerelease')) or is_prerelease(version),
            **details,
        ))
    return candidates


def _version_from_tag(tag, prefix):
    """从发布 tag 提取受支持的版本；非法格式返回 None。

    支持本组件前缀（如 gui-v4.0.1）与统一版本标签（如 v4.0.1）；
    带另一组件前缀的 tag 不贡献本组件。

    Args:
        tag: 发布 tag，例如 gui-v4.0.1 或 v4.0.1。
        prefix: 组件 tag 前缀，例如 gui-。

    Returns:
        str | None: 形如 v4.0.1 的版本；不匹配时为 None。
    """
    lowered = tag.lower()
    for other in TAG_PREFIXES.values():
        if other != prefix and lowered.startswith(other):
            return None
    if lowered.startswith(prefix):
        version = tag[len(prefix):]
    elif lowered.startswith('v'):
        version = tag
    else:
        return None
    if VERSION_PATTERN.match(version) is None:
        return None
    return 'v' + version[1:]


def _validated_asset(release, asset_name):
    """按精确文件名取唯一资产并校验摘要、大小与下载地址。

    Args:
        release: GitHub 发布对象。
        asset_name: 期望的精确资产文件名。

    Returns:
        dict | None: 候选资产字段；缺失、重复或不合法时为 None。
    """
    assets = release.get('assets')
    if not isinstance(assets, list):
        return None
    matches = [asset for asset in assets
               if isinstance(asset, dict) and asset.get('name') == asset_name]
    if len(matches) != 1:
        return None
    asset = matches[0]
    digest = asset.get('digest')
    if not isinstance(digest, str):
        return None
    digest_match = DIGEST_PATTERN.match(digest)
    if digest_match is None:
        return None
    size = asset.get('size')
    if type(size) is not int or size <= 0:
        return None
    url = asset.get('browser_download_url')
    if not isinstance(url, str) or not url:
        return None
    asset_id = asset.get('id')
    release_id = release.get('id')
    if type(asset_id) is not int or type(release_id) is not int:
        return None
    return {
        'release_id': release_id,
        'asset_id': asset_id,
        'asset_name': asset_name,
        'url': url,
        'size': size,
        'sha256': digest_match.group(1).lower(),
    }


def _pick_newest(candidates):
    """从候选中选最新版本；同版本重复视为歧义。

    Args:
        candidates: 候选列表。

    Returns:
        Candidate | None: 唯一最新候选；为空或同版本重复时为 None。
    """
    best = None
    ambiguous = False
    for candidate in candidates:
        if best is None:
            best = candidate
            ambiguous = False
        elif candidate.version.lower() == best.version.lower():
            ambiguous = True
        elif version_newer_than(best.version, candidate.version):
            best = candidate
            ambiguous = False
        elif version_newer_than(candidate.version, best.version):
            continue
        else:
            ambiguous = True
    if best is None or ambiguous:
        return None
    return best
