#!/usr/bin/env python3
# -_- coding: utf-8 -_-
"""候选选择、分页拉取、复用下载器与下载进度回调的测试。"""

import hashlib
import logging
import subprocess
import sys

from pathlib import Path

import pytest
import requests

from modules import cli_update_verify
from modules.webgui import update_service
from modules.webgui.build_identity import BuildIdentity
from modules.webgui.build_identity import release_names
from modules.webgui.download import DownloadError
from modules.webgui.download import manager as download_manager
from modules.webgui.self_updater import catalog as update_catalog
from modules.webgui.self_updater import self_utils
from modules.webgui.self_updater.catalog import Candidate
from modules.webgui.self_updater.catalog import UpdateCatalogError
from modules.webgui.self_updater.catalog import fetch_releases
from modules.webgui.self_updater.catalog import find_updates
from modules.webgui.update_service import UpdateDownloadError
from modules.webgui.update_service import download_candidate

_DIGEST = 'sha256:' + 'a' * 64
_URL = 'https://example.test/download/asset.exe'


def _local_versions():
    """返回 GUI 与 CLI 均声明为 AMD64/PyInstaller 的本地版本映射。"""
    return {
        'gui': {
            'version': 'v4.0.0',
            'tool': 'PyInstaller',
            'architecture': 'AMD64',
        },
        'cli': {
            'version': 'v4.0.0',
            'tool': 'PyInstaller',
            'architecture': 'AMD64',
        },
    }


def _asset(name, *, asset_id=11, size=1024, digest=_DIGEST, url=_URL):
    """构造一条 GitHub 资产对象。

    Args:
        name: 资产文件名。
        asset_id: 资产 ID。
        size: 资产字节数。
        digest: 资产摘要，None 表示缺失。
        url: 资产下载地址。

    Returns:
        dict: 资产对象。
    """
    return {
        'id': asset_id,
        'name': name,
        'size': size,
        'browser_download_url': url,
        'digest': digest,
    }


def _release(component, version, *, release_id=1, tool='PyInstaller',
             prerelease=False, assets=None, **asset_kwargs):
    """构造一条固定 tag 前缀的发布对象。

    Args:
        component: 组件名，gui 或 cli。
        version: 发布版本，例如 v4.0.1。
        release_id: 发布 ID。
        tool: 冻结工具。
        prerelease: 发布预发布标记。
        assets: 显式资产列表；None 时按精确文件名生成单个资产。
        **asset_kwargs: 传给 ``_asset`` 的其余字段。

    Returns:
        dict: GitHub 发布对象。
    """
    if assets is None:
        index = 0 if component == 'gui' else 1
        assets = [_asset(release_names(tool, version)[index], **asset_kwargs)]
    return {
        'id': release_id,
        'tag_name': f'{component}-{version}',
        'prerelease': prerelease,
        'assets': assets,
    }


def _candidate(*, size=8, sha256='0' * 64, url=None):
    """构造下载测试用的 GUI 候选。

    Args:
        size: 资产字节数。
        sha256: 资产 SHA256 十六进制摘要。
        url: 资产下载地址；None 时使用默认地址。

    Returns:
        Candidate: 固定版本的 GUI 候选。
    """
    asset_name = release_names('PyInstaller', 'v4.0.1')[0]
    if url is None:
        url = f'https://example.test/{asset_name}'
    return Candidate(
        component='gui',
        version='v4.0.1',
        tool='PyInstaller',
        architecture='AMD64',
        release_id=1,
        asset_id=2,
        asset_name=asset_name,
        url=url,
        size=size,
        sha256=sha256,
        prerelease=False,
    )


_CASES = [
    pytest.param(
        [
            _release('cli', 'v4.0.2', release_id=11, asset_id=21),
            _release('gui', 'v4.0.1', release_id=12, asset_id=22),
            _release('gui', 'v3.9.9', release_id=13, asset_id=23),
        ],
        False,
        {'gui': 'v4.0.1', 'cli': 'v4.0.2'},
        id='interleaved-components',
    ),
    pytest.param(
        [
            _release('gui', 'v3.9.9', release_id=14, asset_id=24),
            _release('cli', 'v4.0.3', release_id=15, asset_id=25),
        ],
        False,
        {'cli': 'v4.0.3'},
        id='cli-only-newer',
    ),
    pytest.param(
        [_release('gui', 'v4.1.0-rc.1', release_id=16, asset_id=26,
                  prerelease=True)],
        False,
        {},
        id='prerelease-disabled',
    ),
    pytest.param(
        [_release('gui', 'v4.1.0-rc.1', release_id=16, asset_id=26,
                  prerelease=True)],
        True,
        {'gui': 'v4.1.0-rc.1'},
        id='prerelease-enabled',
    ),
    pytest.param(
        [_release('gui', 'v4.1.0-RC.1', release_id=20, asset_id=32)],
        False,
        {},
        id='uppercase-prerelease-disabled',
    ),
    pytest.param(
        [_release('gui', 'v4.1.0-RC.1', release_id=20, asset_id=32)],
        True,
        {'gui': 'v4.1.0-RC.1'},
        id='uppercase-prerelease-enabled',
    ),
    pytest.param(
        [
            _release('gui', 'v4.0.1', release_id=23, asset_id=35),
            _release('gui', 'v4.0.2', release_id=24, asset_id=36),
            _release('gui', 'v4.0.0', release_id=25, asset_id=37),
        ],
        False,
        {'gui': 'v4.0.2'},
        id='highest-version-wins',
    ),
    pytest.param(
        [
            _release('gui', 'v4.0.1-rc.1', release_id=21, asset_id=33,
                     prerelease=True),
            _release('gui', 'v4.0.1', release_id=22, asset_id=34),
        ],
        True,
        {'gui': 'v4.0.1'},
        id='stable-beats-same-numbered-prerelease',
    ),
    pytest.param(
        [_release('gui', 'v4.0.1-alpha1', release_id=26, asset_id=38)],
        False,
        {},
        id='alpha-without-separator-disabled',
    ),
    pytest.param(
        [_release('gui', 'v4.0.1-alpha1', release_id=26, asset_id=38)],
        True,
        {'gui': 'v4.0.1-alpha1'},
        id='alpha-without-separator-enabled',
    ),
    pytest.param(
        [_release('gui', 'v4.0.1-alpha', release_id=27, asset_id=39)],
        False,
        {},
        id='bare-alpha-disabled',
    ),
    pytest.param(
        [_release('gui', 'v4.0.1-alpha', release_id=27, asset_id=39)],
        True,
        {'gui': 'v4.0.1-alpha'},
        id='bare-alpha-enabled',
    ),
    pytest.param(
        [_release('gui', 'v4.0.1', release_id=17, asset_id=27, digest=None)],
        False,
        {},
        id='missing-digest',
    ),
    pytest.param(
        [_release(
            'gui', 'v4.0.1',
            assets=[
                _asset(release_names('PyInstaller', 'v4.0.1')[0], asset_id=28),
                _asset(release_names('PyInstaller', 'v4.0.1')[0], asset_id=29),
            ],
        )],
        False,
        {},
        id='duplicate-asset',
    ),
    pytest.param(
        [_release('gui', 'v4.0.1-build.abc', release_id=18, asset_id=30)],
        False,
        {},
        id='unknown-version-suffix',
    ),
    pytest.param(
        [_release('gui', 'v4.0.1-preview.1', release_id=19, asset_id=31)],
        False,
        {},
        id='unknown-prerelease-label',
    ),
]


@pytest.mark.parametrize(('releases', 'allow_prerelease', 'expected'), _CASES)
def test_find_updates_selects_expected_candidates(releases, allow_prerelease,
                                                  expected):
    """按组件选择最新受检候选并过滤渠道与非法资产。"""
    result = find_updates(releases, _local_versions(), allow_prerelease)
    actual = {component: item.version for component, item in result.items()}
    assert actual == expected


def test_find_updates_binds_exact_asset_metadata():
    """候选应绑定精确文件名、发布/资产身份、大小与摘要。"""
    release = _release('gui', 'v4.0.1', release_id=41, asset_id=42,
                       size=2048, digest=_DIGEST)
    result = find_updates([release], _local_versions(), False)
    assert result['gui'] == Candidate(
        component='gui',
        version='v4.0.1',
        tool='PyInstaller',
        architecture='AMD64',
        release_id=41,
        asset_id=42,
        asset_name=release_names('PyInstaller', 'v4.0.1')[0],
        url=_URL,
        size=2048,
        sha256='a' * 64,
        prerelease=False,
    )


@pytest.mark.parametrize('local', [
    {'version': 'v4.0.0', 'tool': 'PyInstaller'},
    {'version': 'v4.0.0', 'architecture': 'AMD64'},
    {'version': 'v4.0.0', 'tool': 'PyInstaller', 'architecture': 'ARM64'},
    {'version': 'v4.0.0', 'tool': 'Unknown', 'architecture': 'AMD64'},
    None,
], ids=['missing-arch', 'missing-tool', 'arm64', 'unknown-tool',
        'missing-component'])
def test_find_updates_requires_known_local_component(local):
    """缺字段、未知工具或未知架构的本地组件不产出候选。"""
    releases = [_release('gui', 'v4.0.1', release_id=50, asset_id=51)]
    assert find_updates(releases, {'gui': local}, False) == {}


def test_find_updates_unified_release_both_components():
    """统一 v* tag 的同一发布可同时贡献 GUI 与 CLI 候选。"""
    release = {
        'id': 60,
        'tag_name': 'v4.0.1',
        'prerelease': False,
        'assets': [
            _asset(release_names('PyInstaller', 'v4.0.1')[0], asset_id=61),
            _asset(release_names('PyInstaller', 'v4.0.1')[1], asset_id=62),
        ],
    }

    result = find_updates([release], _local_versions(), False)

    assert {component: item.version
            for component, item in result.items()} == {
        'gui': 'v4.0.1', 'cli': 'v4.0.1'}


def test_find_updates_unified_release_gui_nuitka():
    """统一发布同时含两种 GUI 资产时，Nuitka 本地工具选中 Nuitka 资产。"""
    release = {
        'id': 70,
        'tag_name': 'v4.0.1',
        'prerelease': False,
        'assets': [
            _asset(release_names('PyInstaller', 'v4.0.1')[0], asset_id=71),
            _asset(release_names('Nuitka', 'v4.0.1')[0], asset_id=72),
        ],
    }
    local = {
        'gui': {'version': 'v4.0.0', 'tool': 'Nuitka',
                'architecture': 'AMD64'},
    }

    result = find_updates([release], local, False)

    assert result['gui'].asset_name == release_names('Nuitka', 'v4.0.1')[0]
    assert result['gui'].tool == 'Nuitka'
    assert result['gui'].version == 'v4.0.1'


def test_find_updates_unified_release_cli_only_falls_back():
    """统一发布缺 GUI 资产时，GUI 回退到更旧的历史发布。"""
    local = {
        'gui': {'version': 'v3.9.9', 'tool': 'PyInstaller',
                'architecture': 'AMD64'},
        'cli': {'version': 'v3.9.9', 'tool': 'PyInstaller',
                'architecture': 'AMD64'},
    }
    releases = [
        {
            'id': 63,
            'tag_name': 'v4.0.1',
            'prerelease': False,
            'assets': [
                _asset(release_names('PyInstaller', 'v4.0.1')[1],
                       asset_id=64),
            ],
        },
        _release('gui', 'v4.0.0', release_id=65, asset_id=66),
    ]

    result = find_updates(releases, local, False)

    assert {component: item.version
            for component, item in result.items()} == {
        'gui': 'v4.0.0', 'cli': 'v4.0.1'}


def test_find_updates_rejects_component_prefix_mismatch():
    """带另一组件前缀的 tag 只贡献本组件，不串到另一组件。"""
    shared_assets = [
        _asset(release_names('PyInstaller', 'v4.0.1')[0], asset_id=74),
        _asset(release_names('PyInstaller', 'v4.0.1')[1], asset_id=75),
    ]
    gui_tagged = [{
        'id': 76,
        'tag_name': 'gui-v4.0.1',
        'prerelease': False,
        'assets': shared_assets,
    }]
    cli_tagged = [{
        'id': 77,
        'tag_name': 'cli-v4.0.1',
        'prerelease': False,
        'assets': shared_assets,
    }]

    gui_result = find_updates(gui_tagged, _local_versions(), False)
    cli_result = find_updates(cli_tagged, _local_versions(), False)

    assert {component: item.version
            for component, item in gui_result.items()} == {'gui': 'v4.0.1'}
    assert {component: item.version
            for component, item in cli_result.items()} == {'cli': 'v4.0.1'}


def test_unified_tag_prerelease_filtered():
    """统一预发布 tag 受 allow_prerelease 渠道开关控制。"""
    release = {
        'id': 80,
        'tag_name': 'v4.0.1-rc.1',
        'prerelease': False,
        'assets': [
            _asset(release_names('PyInstaller', 'v4.0.1-rc.1')[0],
                   asset_id=81),
            _asset(release_names('PyInstaller', 'v4.0.1-rc.1')[1],
                   asset_id=82),
        ],
    }

    assert find_updates([release], _local_versions(), False) == {}

    result = find_updates([release], _local_versions(), True)

    assert {component: item.version
            for component, item in result.items()} == {
        'gui': 'v4.0.1-rc.1', 'cli': 'v4.0.1-rc.1'}


class _FakeReleaseResponse:
    """发布接口响应替身。"""

    def __init__(self, payload=None, *, status_code=200, json_error=False):
        self.payload = payload
        self.status_code = status_code
        self.json_error = json_error

    def raise_for_status(self):
        """按状态码模拟 HTTP 错误。"""
        if self.status_code >= 400:
            raise requests.HTTPError(f'HTTP {self.status_code}')

    def json(self):
        """返回预设负载或模拟 JSON 解析失败。"""
        if self.json_error:
            raise ValueError('bad json')
        return self.payload


class _FakeReleaseSession:
    """按页返回预设响应的发布接口会话替身。"""

    def __init__(self, pages):
        self.pages = list(pages)
        self.calls = []
        self.closed = False

    def get(self, url, **kwargs):
        """记录一次分页请求并返回下一页响应。"""
        self.calls.append({'url': url, **kwargs})
        page = self.pages.pop(0)
        if isinstance(page, Exception):
            raise page
        return page

    def close(self):
        """记录关闭。"""
        self.closed = True


def test_fetch_releases_reads_all_pages():
    """按 per_page=100 逐页拉取直到返回页不足一页。"""
    first = _FakeReleaseResponse([{'id': index} for index in range(100)])
    second = _FakeReleaseResponse([{'id': 100}, {'id': 101}])
    session = _FakeReleaseSession([first, second])

    releases = fetch_releases(session=session)

    assert [item['id'] for item in releases] == list(range(102))
    assert len(session.calls) == 2
    assert session.calls[0]['params'] == {'per_page': 100, 'page': 1}
    assert session.calls[1]['params'] == {'per_page': 100, 'page': 2}
    assert {call['url'] for call in session.calls} == {
        update_catalog.RELEASES_URL}
    assert '/latest' not in update_catalog.RELEASES_URL


@pytest.mark.parametrize('page', [
    pytest.param(requests.ConnectionError('boom'), id='connection-error'),
    pytest.param(_FakeReleaseResponse(status_code=500), id='http-error'),
    pytest.param(_FakeReleaseResponse(json_error=True), id='json-error'),
])
def test_fetch_releases_fails_without_fallback(page):
    """任一页请求或解析失败抛 UpdateCatalogError，不回退最新版。"""
    session = _FakeReleaseSession([page])
    with pytest.raises(UpdateCatalogError):
        fetch_releases(session=session)
    assert len(session.calls) == 1


class _StubManager:
    """下载管理器替身，记录调用并按需写出预设内容。"""

    def __init__(self, *, result=True, payload=None):
        self.result = result
        self.payload = payload
        self.calls = []

    def download_file_with_progress(self, url, save_path, *, on_progress=None,
                                    console_progress=True):
        """记录一次下载调用并返回预设结果。"""
        self.calls.append({
            'url': url,
            'save_path': save_path,
            'on_progress': on_progress,
            'console_progress': console_progress,
        })
        if self.payload is not None:
            Path(save_path).write_bytes(self.payload)
        return self.result


def _install_stub_download(monkeypatch, download):
    """把 update_service 的 download_file 替换为固定的替身。"""
    monkeypatch.setattr(update_service, 'download_file', download)


class _StubDownload:
    """download_file 替身，写出预设内容、记录调用并可按需抛错。"""

    def __init__(self, *, payload=None, error=None):
        self.payload = payload
        self.error = error
        self.calls = []

    def __call__(self, url, destination, *, on_progress=None):
        """记录一次下载调用并返回预设路径。"""
        target = Path(destination)
        self.calls.append({
            'url': url,
            'destination': target,
            'on_progress': on_progress,
        })
        if self.payload is not None:
            target.write_bytes(self.payload)
        if self.error is not None:
            raise self.error
        return target


def test_download_candidate_raises_on_download_failure(tmp_path, monkeypatch):
    """下载器失败时抛错，保留已下载文件以支持续传。"""
    download = _StubDownload(payload=b'partial', error=DownloadError('boom'))
    _install_stub_download(monkeypatch, download)
    destination = tmp_path / 'gui.exe'
    callback = lambda completed, total: None

    with pytest.raises(UpdateDownloadError):
        download_candidate(
            _candidate(), destination, on_progress=callback)

    assert destination.read_bytes() == b'partial'
    assert download.calls[0]['on_progress'] is callback


def test_download_candidate_rejects_digest_mismatch(tmp_path, monkeypatch):
    """文件大小正确但摘要不符时抛错并删除坏文件。"""
    download = _StubDownload(payload=b'\x00' * 8)
    _install_stub_download(monkeypatch, download)
    destination = tmp_path / 'gui.exe'

    with pytest.raises(UpdateDownloadError):
        download_candidate(_candidate(size=8, sha256='1' * 64), destination)

    assert not destination.exists()


def test_download_candidate_rejects_size_mismatch(tmp_path, monkeypatch):
    """写出字节数与候选大小不符时抛错并删除坏文件。"""
    download = _StubDownload(payload=b'\x00' * 3)
    _install_stub_download(monkeypatch, download)
    destination = tmp_path / 'gui.exe'

    with pytest.raises(UpdateDownloadError):
        download_candidate(_candidate(size=8), destination)

    assert not destination.exists()


_PAYLOAD = b'2RPM'


def _matching_candidate():
    """返回摘要与预设负载一致的候选。"""
    return _candidate(
        size=len(_PAYLOAD),
        sha256=hashlib.sha256(_PAYLOAD).hexdigest())


@pytest.mark.parametrize('identity', [
    None,
    BuildIdentity('v9.9.9', 'PyInstaller', 'AMD64', 'c' * 40),
    BuildIdentity('v4.0.1', 'Nuitka', 'AMD64', 'c' * 40),
    BuildIdentity('v4.0.1', 'PyInstaller', 'ARM64', 'c' * 40),
    BuildIdentity('v4.0.1', 'PyInstaller', 'AMD64', 'c' * 40, 'Other', 'gui'),
    BuildIdentity('v4.0.1', 'PyInstaller', 'AMD64', 'c' * 40, '2RPM', 'cli'),
    BuildIdentity('v4.0.1', 'PyInstaller', 'AMD64', 'c' * 40),
], ids=['missing-identity', 'version-mismatch', 'tool-mismatch',
        'architecture-mismatch', 'product-mismatch', 'component-mismatch',
        'legacy-identity'])
def test_download_candidate_rejects_identity(tmp_path, monkeypatch, identity):
    """身份缺失或 version/tool/architecture 不符时抛错并删除文件。"""
    download = _StubDownload(payload=_PAYLOAD)
    _install_stub_download(monkeypatch, download)
    monkeypatch.setattr(
        self_utils, 'read_identity_resource', lambda path: identity)
    destination = tmp_path / 'gui.exe'

    with pytest.raises(UpdateDownloadError):
        download_candidate(_matching_candidate(), destination)

    assert not destination.exists()


def test_download_candidate_returns_verified_path(tmp_path, monkeypatch):
    """大小、摘要与身份均通过时返回下载路径并透传回调。"""
    download = _StubDownload(payload=_PAYLOAD)
    _install_stub_download(monkeypatch, download)
    monkeypatch.setattr(
        self_utils, 'read_identity_resource',
        lambda path: BuildIdentity(
            'v4.0.1', 'PyInstaller', 'AMD64', 'c' * 40, '2RPM', 'gui'))
    destination = tmp_path / 'gui.exe'
    callback = lambda completed, total: None

    result = download_candidate(
        _matching_candidate(), destination, on_progress=callback)

    assert result == destination
    assert destination.read_bytes() == _PAYLOAD
    assert download.calls[0]['on_progress'] is callback


def test_self_updater_default_download_verifies_candidate(tmp_path,
                                                          monkeypatch):
    """默认下载依次调用 download_file 与 validate_candidate_file。"""
    from modules.webgui.self_updater import self_updater as updater_module

    calls = []

    def fake_download(url, destination, *, on_progress=None):
        calls.append(('download', url, Path(destination), on_progress))
        Path(destination).write_bytes(b'data')
        return Path(destination)

    def fake_validate(candidate, path):
        calls.append(('validate', candidate, Path(path)))
        return Path(path)

    monkeypatch.setattr(updater_module, 'download_file', fake_download)
    monkeypatch.setattr(
        updater_module, 'validate_candidate_file', fake_validate)
    candidate = _candidate(
        size=4, sha256=hashlib.sha256(b'data').hexdigest())
    destination = tmp_path / 'gui.exe'
    callback = lambda completed, total: None

    updater = updater_module.SelfUpdater()
    result = updater._download(candidate, destination, on_progress=callback)

    assert result == destination
    assert calls[0] == ('download', candidate.url, destination, callback)
    assert calls[1] == ('validate', candidate, destination)


def test_download_file_returns_downloaded_path(tmp_path, monkeypatch):
    """download_file 复用下载管理器并返回下载路径。"""
    manager = _StubManager(payload=b'data')
    created = {}

    def factory(**kwargs):
        created.update(kwargs)
        return manager

    monkeypatch.setattr(download_manager, 'DownloadManager', factory)
    destination = tmp_path / 'asset.exe'
    callback = lambda completed, total: None

    result = download_manager.download_file(
        _URL, destination, on_progress=callback)

    assert result == destination
    assert destination.read_bytes() == b'data'
    assert manager.calls[0]['on_progress'] is callback
    assert manager.calls[0]['console_progress'] is False
    assert created['proxy'] == ''
    assert created['temp_folder'] == str(tmp_path)
    assert created['logger'] is logging.getLogger(download_manager.__name__)


def test_download_file_keeps_partial_and_raises_on_failure(tmp_path,
                                                           monkeypatch):
    """下载失败时抛 DownloadError，并保留已下载文件以支持续传。"""
    manager = _StubManager(result=False, payload=b'partial')
    monkeypatch.setattr(
        download_manager, 'DownloadManager', lambda **kwargs: manager)
    destination = tmp_path / 'asset.exe'

    with pytest.raises(DownloadError):
        download_manager.download_file(_URL, destination)

    assert destination.read_bytes() == b'partial'


def test_download_file_raises_when_destination_missing(tmp_path, monkeypatch):
    """管理器声称成功但目标文件缺失时仍抛 DownloadError。"""
    manager = _StubManager(result=True)
    monkeypatch.setattr(
        download_manager, 'DownloadManager', lambda **kwargs: manager)

    with pytest.raises(DownloadError):
        download_manager.download_file(_URL, tmp_path / 'missing.exe')


def test_validate_candidate_file_accepts_matching_staging_copy(tmp_path,
                                                               monkeypatch):
    """大小、摘要与身份均一致的暂存副本校验后原样返回。"""
    target = tmp_path / 'staged.exe'
    target.write_bytes(_PAYLOAD)
    monkeypatch.setattr(
        self_utils, 'read_identity_resource',
        lambda path: BuildIdentity(
            'v4.0.1', 'PyInstaller', 'AMD64', 'c' * 40, '2RPM', 'gui'))

    result = self_utils.validate_candidate_file(_matching_candidate(), target)

    assert result == target
    assert target.exists()


def test_validate_candidate_file_rejects_staged_identity_and_deletes(
        tmp_path, monkeypatch):
    """暂存副本身份不符时删除该文件并拒绝。"""
    target = tmp_path / 'staged.exe'
    target.write_bytes(_PAYLOAD)
    monkeypatch.setattr(
        self_utils, 'read_identity_resource',
        lambda path: BuildIdentity(
            'v4.0.1', 'PyInstaller', 'AMD64', 'c' * 40, '2RPM', 'cli'))

    with pytest.raises(ValueError):
        self_utils.validate_candidate_file(_matching_candidate(), target)

    assert not target.exists()


def test_validate_candidate_file_rejects_missing_file(tmp_path):
    """缺失的暂存副本不是普通文件，直接拒绝。"""
    with pytest.raises(ValueError):
        self_utils.validate_candidate_file(
            _matching_candidate(), tmp_path / 'missing.exe')


class _FakeClock:
    """可手动推进的单调时钟替身。"""

    def __init__(self):
        self.seconds = 0.0

    def __call__(self):
        """返回当前秒数。"""
        return self.seconds

    def advance(self, seconds):
        """推进秒数。"""
        self.seconds += seconds


def test_progress_adapter_reports_first_reset_and_final(monkeypatch):
    """首次、n 回退与最终强制回报，其余按 200ms 节流。"""
    from modules.webgui.download.manager import _ProgressAdapter

    clock = _FakeClock()
    monkeypatch.setattr(download_manager.time, 'monotonic', clock)
    reports = []
    adapter = _ProgressAdapter(
        None, lambda completed, total: reports.append((completed, total)),
        total=100)

    adapter.refresh()
    assert reports == [(0, 100)]

    clock.advance(0.1)
    adapter.update(10)
    adapter.refresh()
    assert reports == [(0, 100)]

    clock.advance(0.1)
    adapter.update(10)
    adapter.refresh()
    assert reports == [(0, 100), (20, 100)]

    clock.advance(0.01)
    adapter.n = 5
    adapter.refresh()
    assert reports[-1] == (5, 100)

    adapter.close()
    assert reports[-1] == (5, 100)
    assert len(reports) == 4


def test_progress_adapter_reports_unknown_total_as_none(monkeypatch):
    """未知总长必须传 None，不能把占位 1 当作真实总量。"""
    from modules.webgui.download.manager import _ProgressAdapter

    clock = _FakeClock()
    monkeypatch.setattr(download_manager.time, 'monotonic', clock)
    reports = []
    adapter = _ProgressAdapter(
        None, lambda completed, total: reports.append((completed, total)),
        total=None)

    adapter.refresh()
    adapter.update(3)
    adapter.close()

    assert reports[0] == (0, None)
    assert reports[-1] == (3, None)


def test_progress_adapter_swallows_callback_errors(caplog):
    """回调异常只记录 debug 日志，不向外传播。"""
    from modules.webgui.download.manager import _ProgressAdapter

    def boom(completed, total):
        raise RuntimeError('callback boom')

    adapter = _ProgressAdapter(None, boom, total=10)
    with caplog.at_level(logging.DEBUG):
        adapter.refresh()
        adapter.update(5)
        adapter.refresh()
        adapter.close()

    assert any(record.levelno == logging.DEBUG for record in caplog.records)


class _FakeResponse:
    """requests 响应替身，支持上下文管理、分块迭代与状态检查。"""

    def __init__(self, *, status_code=200, headers=None, body=b''):
        self.status_code = status_code
        self.headers = dict(headers or {})
        self._body = body

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False

    def raise_for_status(self):
        """按状态码模拟 HTTP 错误。"""
        if self.status_code >= 400:
            raise requests.HTTPError(f'HTTP {self.status_code}')

    def iter_content(self, chunk_size=1):
        """按块产出响应体。"""
        for start in range(0, len(self._body), chunk_size):
            yield self._body[start:start + chunk_size]


class _FakeSession:
    """requests 会话替身，返回预设 HEAD 与 GET 响应。"""

    def __init__(self, head_factory, get_factory):
        self._head_factory = head_factory
        self._get_factory = get_factory

    def head(self, url, **kwargs):
        """返回一次新的 HEAD 响应。"""
        return self._head_factory()

    def get(self, url, **kwargs):
        """返回一次新的 GET 响应。"""
        return self._get_factory()

    def close(self):
        """无资源需要释放。"""


def _install_fake_session(monkeypatch, head_factory, get_factory):
    """替换 requests.Session 为返回预设响应的会话替身。"""
    monkeypatch.setattr(
        download_manager.requests, 'Session',
        lambda: _FakeSession(head_factory, get_factory))


def _reject_progress_bar(*args, **kwargs):
    """在 GUI 模式下创建进度条即视为失败。"""
    raise AssertionError('console_progress=False 时不应创建进度条')


def _test_logger():
    """返回不向控制台输出的隔离日志记录器。"""
    logger = logging.Logger('test-managed-update-download')
    logger.addHandler(logging.NullHandler())
    logger.propagate = False
    return logger


@pytest.mark.parametrize(('head_headers', 'get_headers', 'expected_total'), [
    ({'Content-Length': '16', 'Accept-Ranges': 'bytes'},
     {'Content-Length': '16'}, 16),
    ({}, {}, None),
], ids=['known-total', 'unknown-total'])
def test_download_manager_reports_progress_without_console(
        tmp_path, monkeypatch, capsys, head_headers, get_headers,
        expected_total):
    """关闭终端输出时不创建 tqdm、不打印，并回报首末进度。"""
    body = b'x' * 16
    monkeypatch.setattr(
        download_manager, 'create_download_progress_bar',
        _reject_progress_bar)
    _install_fake_session(
        monkeypatch,
        lambda: _FakeResponse(headers=head_headers),
        lambda: _FakeResponse(headers=get_headers, body=body))
    manager = download_manager.DownloadManager(
        proxy='', temp_folder=str(tmp_path), logger=_test_logger(),
        download_threads=1)
    reports = []
    target = tmp_path / 'asset.exe'

    result = manager.download_file_with_progress(
        'https://example.test/asset.exe', str(target),
        on_progress=lambda completed, total: reports.append(
            (completed, total)),
        console_progress=False)

    assert result is True
    assert target.read_bytes() == body
    assert reports[0] == (0, expected_total)
    assert reports[-1] == (len(body), expected_total)
    captured = capsys.readouterr()
    assert captured.out == ''
    assert captured.err == ''


def test_download_manager_survives_progress_callback_error(tmp_path, monkeypatch):
    """进度回调抛异常不应让下载失败。"""
    body = b'y' * 8
    monkeypatch.setattr(
        download_manager, 'create_download_progress_bar',
        _reject_progress_bar)
    _install_fake_session(
        monkeypatch,
        lambda: _FakeResponse(headers={}),
        lambda: _FakeResponse(headers={}, body=body))
    manager = download_manager.DownloadManager(
        proxy='', temp_folder=str(tmp_path), logger=_test_logger(),
        download_threads=1)
    target = tmp_path / 'asset.exe'

    def boom(completed, total):
        raise RuntimeError('callback boom')

    result = manager.download_file_with_progress(
        'https://example.test/asset.exe', str(target),
        on_progress=boom, console_progress=False)

    assert result is True
    assert target.read_bytes() == body


def test_download_manager_keeps_console_mode_signature():
    """旧调用只传 url 与 save_path 时仍按控制台模式工作。"""
    import inspect

    signature = inspect.signature(
        download_manager.DownloadManager.download_file_with_progress)
    parameters = signature.parameters
    assert parameters['on_progress'].default is None
    assert parameters['console_progress'].default is True
    assert parameters['on_progress'].kind is inspect.Parameter.KEYWORD_ONLY
    assert parameters['console_progress'].kind is inspect.Parameter.KEYWORD_ONLY


_VERIFY = cli_update_verify.VERIFY_FLAG
_SHA = '--expected-sha256'
_VERSION = '--expected-version'
_HEX_A = 'a' * 64
_HEX_B = 'b' * 64

_IDENTITY = BuildIdentity('v4.0.0', 'PyInstaller', 'AMD64', 'c' * 40)

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_CLI_ENTRY = _PROJECT_ROOT / '2RPM.py'


@pytest.mark.parametrize(('actual_digest', 'expected_digest', 'identity',
                          'expected_code'), [
    pytest.param(_HEX_A, _HEX_A, _IDENTITY, 0, id='pass'),
    pytest.param(_HEX_A, _HEX_B, _IDENTITY, 2, id='digest-mismatch'),
    pytest.param(_HEX_A, _HEX_A, None, 1, id='identity-missing'),
    pytest.param(
        _HEX_A, _HEX_A, BuildIdentity('v9.9.9', 'PyInstaller', 'AMD64', 'c' * 40),
        3, id='version-mismatch'),
])
def test_verify_artifact_returns_expected_exit_code(
        tmp_path, actual_digest, expected_digest, identity, expected_code):
    """摘要与身份校验分别映射到 0、2、3；注入函数不触碰真实文件。"""
    artifact = tmp_path / 'artifact.exe'
    artifact.write_bytes(b'payload')

    code = cli_update_verify.verify_artifact(
        artifact, expected_digest, 'v4.0.0',
        identity_reader=lambda path: identity,
        sha256_func=lambda path: actual_digest)

    assert code == expected_code


def test_verify_artifact_read_failure_returns_one(tmp_path):
    """摘要读取异常映射为 1，且不读取身份。"""
    def broken(path):
        raise OSError('denied')

    code = cli_update_verify.verify_artifact(
        tmp_path / 'missing.exe', _HEX_A, 'v4.0.0',
        identity_reader=lambda path: _IDENTITY,
        sha256_func=broken)

    assert code == 1


@pytest.mark.parametrize('argv', [
    pytest.param([], id='missing-flag'),
    pytest.param([_VERIFY], id='missing-both-values'),
    pytest.param([_VERIFY, _SHA, _HEX_A], id='missing-version'),
    pytest.param([_VERIFY, _VERSION, 'v4.0.0'], id='missing-sha'),
    pytest.param([_VERIFY, _SHA], id='missing-sha-value'),
    pytest.param([_VERIFY, _VERSION], id='missing-version-value'),
    pytest.param(
        [_VERIFY, _VERIFY, _SHA, _HEX_A, _VERSION, 'v4.0.0'],
        id='duplicate-flag'),
    pytest.param(
        [_VERIFY, _SHA, _HEX_A, _SHA, _HEX_B, _VERSION, 'v4.0.0'],
        id='duplicate-sha'),
    pytest.param(
        [_VERIFY, _SHA, _HEX_A, _VERSION, 'v4.0.0', _VERSION, 'v4.0.1'],
        id='duplicate-version'),
    pytest.param(
        [_VERIFY, _SHA, _HEX_A, _VERSION, 'v4.0.0', '--unknown'],
        id='unknown-argument'),
    pytest.param(
        [_VERIFY, _SHA, 'xyz', _VERSION, 'v4.0.0'], id='short-digest'),
    pytest.param(
        [_VERIFY, _SHA, 'g' * 64, _VERSION, 'v4.0.0'],
        id='non-hex-digest'),
    pytest.param(
        [_VERIFY, _SHA, _HEX_A, _VERSION, ''], id='empty-version'),
    pytest.param(
        [_VERIFY, _SHA, _HEX_A, _VERSION, '   '], id='blank-version'),
    pytest.param(
        [_VERIFY, _SHA, _HEX_A, _VERSION, '--unknown'],
        id='flag-as-version'),
    pytest.param(
        [_VERIFY, _SHA, _HEX_A, _VERSION, '-c'], id='short-flag-as-version'),
])
def test_parse_verify_args_rejects_invalid_arguments(argv):
    """缺失、重复、未知参数与非法摘要或版本一律抛 ValueError。"""
    with pytest.raises(ValueError):
        cli_update_verify.parse_verify_args(argv)


@pytest.mark.parametrize('argv', [
    pytest.param([_VERIFY], id='missing-values'),
    pytest.param([_VERIFY, _SHA], id='missing-sha-value'),
    pytest.param(
        [_VERIFY, _SHA, _HEX_A, _SHA, _HEX_B, _VERSION, 'v4.0.0'],
        id='duplicate-sha'),
    pytest.param(
        [_VERIFY, _SHA, _HEX_A, _VERSION, 'v4.0.0', '--unknown'],
        id='unknown-argument'),
    pytest.param(
        [_VERIFY, _SHA, 'xyz', _VERSION, 'v4.0.0'], id='bad-digest'),
    pytest.param(
        [_VERIFY, _SHA, _HEX_A, _VERSION, ''], id='empty-version'),
    pytest.param(
        [_VERIFY, _SHA, _HEX_A, _VERSION, '--unknown'],
        id='flag-as-version'),
    pytest.param(
        [_VERIFY, _SHA, _HEX_A, _VERSION, '-c'], id='short-flag-as-version'),
])
def test_handle_early_maps_invalid_arguments_to_one(argv):
    """含验证标记但参数不合法时立即返回 1，不进入业务。"""
    assert cli_update_verify.handle_early(argv) == 1


def test_handle_early_ignores_normal_arguments():
    """不含验证标记时返回 None，交由普通入口继续。"""
    assert cli_update_verify.handle_early(
        ['screenshot', '--source', 'adb:127.0.0.1:16384']) is None


def _run_cli(cwd, *args):
    """在指定工作目录用当前解释器运行 CLI 入口。

    Args:
        cwd: 子进程工作目录。
        *args: 传给 2RPM.py 的参数。

    Returns:
        subprocess.CompletedProcess: 含字节标准输出的完成结果。
    """
    return subprocess.run(
        [sys.executable, str(_CLI_ENTRY), *args],
        cwd=str(cwd), capture_output=True)


def test_cli_help_hides_verify_and_update(tmp_path):
    """--help 不暴露只读验证参数与更新命令。"""
    result = _run_cli(tmp_path, '--help')
    output = result.stdout.decode('utf-8', 'replace')

    assert result.returncode == 0
    assert 'self-update-verify' not in output
    assert '--update' not in output


def test_cli_rejects_update_command(tmp_path):
    """未知的 --update 由 argparse 以非零码拒绝。"""
    result = _run_cli(tmp_path, '--update')

    assert result.returncode != 0


def test_cli_rejects_recover_transaction(tmp_path):
    """CLI 不接受 GUI 内部恢复参数且无副作用。"""
    result = _run_cli(tmp_path, '--recover-transaction', 'a' * 32)

    assert result.returncode != 0
    assert not (tmp_path / 'config.yaml').exists()
    assert not (tmp_path / 'logs').exists()
    assert list(tmp_path.glob('*.log')) == []


def test_cli_verify_mode_returns_read_failure_without_side_effects(
        tmp_path):
    """摘要匹配但身份缺失时返回 3，且不打印、不创建配置或日志。"""
    digest = hashlib.sha256(Path(sys.executable).read_bytes()).hexdigest()

    result = _run_cli(
        tmp_path, _VERIFY, _SHA, digest, _VERSION, 'v0.0.0')

    assert result.returncode == 1
    assert result.stdout == b''
    assert not (tmp_path / 'config.yaml').exists()
    assert not (tmp_path / 'logs').exists()
    assert list(tmp_path.glob('*.log')) == []
