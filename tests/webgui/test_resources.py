#!/usr/bin/env python3
# -_- coding: utf-8 -_-
"""受限资源测试：dist 根隔离、loopback、预览登记与外链协议。"""

import base64
import http.client
from pathlib import Path

import pytest

from modules.webgui import entry
from modules.webgui.bridge import Bridge
from modules.webgui.resources import Resources

PNG_BYTES = b'\x89PNG\r\n\x1a\n' + b'2rpm-preview'


def _build(tmp_path, opener=None):
    dist = tmp_path / 'dist'
    dist.mkdir()
    (dist / 'index.html').write_text('<html>2RPM</html>', encoding='utf-8')
    (dist / 'app.js').write_text('console.log(1)', encoding='utf-8')
    (tmp_path / 'secret.txt').write_text('top-secret', encoding='utf-8')
    shots = tmp_path / 'shots'
    shots.mkdir()
    return Resources(dist, preview_root=shots, opener=opener)


@pytest.fixture
def resources(tmp_path):
    resource = _build(tmp_path)
    try:
        yield resource
    finally:
        resource.stop()


def _request(resource, path, method='GET', headers=None):
    address, port = resource.server_address
    connection = http.client.HTTPConnection(address, port, timeout=5)
    try:
        connection.request(method, path, headers=headers or {})
        response = connection.getresponse()
        return (
            response.status,
            dict(response.getheaders()),
            response.read(),
        )
    finally:
        connection.close()


def _get(resource, path):
    status, _, body = _request(resource, path)
    return status, body


def test_static_entry_serves_dist_root(resources):
    resources.start()

    assert resources.server_address[0] == '127.0.0.1'
    status, body = _get(resources, '/')
    assert status == 200
    assert b'2RPM' in body
    status, body = _get(resources, '/app.js')
    assert status == 200
    assert b'console.log' in body


def test_static_entry_does_not_serve_parent_directory(resources):
    resources.start()

    for path in ('/secret.txt', '/../secret.txt', '/%2e%2e/secret.txt',
                 '/..%2fsecret.txt'):
        status, body = _get(resources, path)
        assert status == 404
        assert b'top-secret' not in body


def test_static_entry_missing_asset(resources):
    resources.start()

    assert _get(resources, '/missing.js')[0] == 404


def test_head_uses_stat_without_reading_file(resources, monkeypatch):
    resources.start()

    def forbidden(self):
        raise AssertionError('HEAD 请求不应读取文件内容')

    monkeypatch.setattr(Path, 'read_bytes', forbidden)

    status, headers, body = _request(resources, '/app.js', method='HEAD')

    assert status == 200
    assert body == b''
    assert int(headers['Content-Length']) == len(b'console.log(1)')


def test_static_asset_cache_headers_and_revalidation(resources):
    resources.start()

    status, headers, body = _request(resources, '/app.js')

    assert status == 200
    assert body == b'console.log(1)'
    assert headers['Cache-Control'] == 'no-cache'
    etag = headers.get('ETag')
    assert etag

    status, headers, body = _request(
        resources, '/app.js', headers={'If-None-Match': etag})

    assert status == 304
    assert body == b''
    assert headers['ETag'] == etag


def test_missing_asset_is_not_cached(resources):
    resources.start()

    status, headers, _ = _request(resources, '/missing.js')

    assert status == 404
    assert headers['Cache-Control'] == 'no-store'


def test_static_entry_rejects_symlink_outside_root(resources, tmp_path):
    link = resources.root / 'link.txt'
    try:
        link.symlink_to(tmp_path / 'secret.txt')
    except (OSError, NotImplementedError):
        pytest.skip('当前环境无法创建符号链接')
    resources.start()

    status, body = _get(resources, '/link.txt')

    assert status == 404
    assert b'top-secret' not in body


def test_preview_root_is_required(tmp_path):
    with pytest.raises(TypeError):
        Resources(tmp_path)
    with pytest.raises(ValueError):
        Resources(tmp_path, preview_root=None)


def test_production_resources_attach_session_preview_root(
        monkeypatch, tmp_path):
    monkeypatch.setattr(entry.tempfile, 'gettempdir', lambda: str(tmp_path))
    resource = entry._build_resources()
    try:
        root = resource.preview_root
        assert root.parent == tmp_path / '2RPM' / 'webgui-previews'
        assert root.is_dir()

        outside = tmp_path / 'outside.png'
        outside.write_bytes(PNG_BYTES)
        inside = root / 'shot.png'
        inside.write_bytes(PNG_BYTES)

        assert resource.register_preview(outside) is None
        preview_id = resource.register_preview(inside)
        assert preview_id is not None
        assert resource.preview(preview_id).startswith('data:image/png;')
    finally:
        resource.stop()


def test_bridge_preview_only_returns_registered(tmp_path):
    resource = _build(tmp_path)
    inside = tmp_path / 'shots' / 'shot.png'
    inside.write_bytes(PNG_BYTES)
    preview_id = resource.register_preview(inside)

    class Dispatcher:
        def poll(self, after_version):
            return {'state_version': 0, 'state': None}

    bridge = Bridge(Dispatcher(), resource)
    try:
        assert bridge.preview(preview_id).startswith('data:image/png;base64,')
        assert bridge.preview('0' * 16) is None
        assert bridge.preview('../shots/shot.png') is None
    finally:
        resource.stop()


def test_start_is_idempotent(resources):
    first = resources.start()
    second = resources.start()

    assert first == second
    assert resources.server_address[0] == '127.0.0.1'


def test_preview_returns_registered_data_url(tmp_path):
    resource = _build(tmp_path)
    image = tmp_path / 'shots' / 'shot.png'
    image.write_bytes(PNG_BYTES)
    try:
        preview_id = resource.register_preview(image)
        assert preview_id
        url = resource.preview(preview_id)
        assert url.startswith('data:image/png;base64,')
        assert base64.b64decode(url.split(',', 1)[1]) == PNG_BYTES
    finally:
        resource.stop()


def test_preview_rejects_unknown_and_out_of_root(tmp_path):
    resource = _build(tmp_path)
    inside = tmp_path / 'shots' / 'shot.png'
    inside.write_bytes(PNG_BYTES)
    outside = tmp_path / 'outside.png'
    outside.write_bytes(PNG_BYTES)
    try:
        assert resource.register_preview(outside) is None
        assert resource.preview('../outside.png') is None
        assert resource.preview('..\\outside.png') is None
        assert resource.preview('0' * 16) is None
        assert resource.preview(123) is None
        assert resource.preview(None) is None
    finally:
        resource.stop()


def test_preview_rejects_non_image(tmp_path):
    resource = _build(tmp_path)
    text = tmp_path / 'shots' / 'note.txt'
    text.write_text('not an image', encoding='utf-8')
    try:
        assert resource.register_preview(text) is None
    finally:
        resource.stop()


def test_document_switch_clears_previews(tmp_path):
    resource = _build(tmp_path)
    image = tmp_path / 'shots' / 'shot.png'
    image.write_bytes(PNG_BYTES)
    try:
        resource.observe_document({'document_id': 'a', 'generation': 1})
        preview_id = resource.register_preview(image)
        assert resource.preview(preview_id) is not None
        resource.observe_document({'document_id': 'a', 'generation': 1})
        assert resource.preview(preview_id) is not None
        resource.observe_document({'document_id': 'b', 'generation': 1})
        assert resource.preview(preview_id) is None
    finally:
        resource.stop()


def test_register_preview_id_accepts_only_known_images(tmp_path):
    """按预览标识登记会话目录内的已知图片，不提供任意路径入口。"""
    resource = _build(tmp_path)
    shots = tmp_path / 'shots'
    preview_id = 'a1b2c3d4e5f60718'
    (shots / f'{preview_id}.png').write_bytes(PNG_BYTES)
    try:
        assert resource.register_preview_id(preview_id) == preview_id
        assert resource.register_preview_id(preview_id) == preview_id
        assert resource.preview(preview_id).startswith('data:image/png;base64,')
        for invalid in ('A1B2C3D4E5F60718', 'a1b2c3d4e5f6071',
                        f'{preview_id}.png', f'../{preview_id}', 123, None,
                        'g' * 16):
            assert resource.register_preview_id(invalid) is None
        assert resource.register_preview_id('f' * 16) is None
        (shots / ('b' * 16 + '.png')).mkdir()
        assert resource.register_preview_id('b' * 16) is None
    finally:
        resource.stop()


def test_register_preview_id_short_circuits_known_id(monkeypatch, tmp_path):
    """已登记的预览标识直接复用，不重复解析或检查文件。"""
    resource = _build(tmp_path)
    preview_id = 'a1b2c3d4e5f60719'
    (tmp_path / 'shots' / f'{preview_id}.jpg').write_bytes(PNG_BYTES)
    try:
        assert resource.register_preview_id(preview_id) == preview_id

        def forbidden(self):
            raise AssertionError('重复登记不应再次检查文件')

        monkeypatch.setattr(Path, 'is_file', forbidden)
        assert resource.register_preview_id(preview_id) == preview_id
    finally:
        resource.stop()


def test_bridge_registers_preview_and_document_switch_clears(tmp_path):
    """桥接从连续轮询状态登记预览，文档切换后同一标识不可再取。"""
    resource = _build(tmp_path)
    preview_id = 'e1f2a3b4c5d60789'
    (tmp_path / 'shots' / f'{preview_id}.jpg').write_bytes(PNG_BYTES)

    class Dispatcher:
        """首次返回文档 a 的预览，随后返回文档 b 且不带结果。"""

        def __init__(self):
            self.version = 0

        def poll(self, after_version):
            self.version += 1
            if self.version == 1:
                state = {
                    'document': {'document_id': 'a', 'generation': 1},
                    'test': {'result': {'preview_id': preview_id}},
                }
            else:
                state = {
                    'document': {'document_id': 'b', 'generation': 1},
                    'test': None,
                }
            return {'state_version': self.version, 'state': state}

    bridge = Bridge(Dispatcher(), resource)
    try:
        bridge.poll(0)
        assert bridge.preview(preview_id).startswith('data:image/jpeg;base64,')
        bridge.poll(1)
        assert bridge.preview(preview_id) is None
    finally:
        resource.stop()


def test_external_url_scheme_limited(tmp_path):
    opened = []
    resource = _build(tmp_path, opener=opened.append)
    try:
        assert resource.open_external('javascript:alert(1)') is False
        assert resource.open_external('file:///C:/Windows/win.ini') is False
        assert resource.open_external('data:text/html,hello') is False
        assert resource.open_external('https://example.com/page') is True
        assert resource.open_external('http://127.0.0.1:8080/x') is True
        assert resource.open_external(
            'https://example.com/\r\nheader') is False
        assert resource.open_external(None) is False
        assert opened == ['https://example.com/page',
                          'http://127.0.0.1:8080/x']
    finally:
        resource.stop()
