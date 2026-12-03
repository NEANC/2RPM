#!/usr/bin/env python3
# -_- coding: utf-8 -_-
"""三种测试动作的离线验证：截图、上传与通知。"""

import copy
import dataclasses
import re
from pathlib import Path
from unittest.mock import Mock
from urllib.parse import quote

import pytest

from modules.image_host.core import ImageHostError
from modules.image_host.core import UploadResult
from modules.screenshot.models import CaptureError
from modules.screenshot.models import CaptureResult
from modules.webgui import test_actions
from modules.webgui import worker
from modules.webgui import worker_protocol
from modules.webgui.contracts import PROTOCOL_VERSION
from modules.webgui.contracts import DocumentKey
from modules.webgui.test_service import TestRequest as Request
from modules.webgui.test_service import TestResult as Result

REQUEST_ID = 'test-' + 'a' * 16
DOCUMENT = DocumentKey('b' * 32, 2)
PREVIEW_ID = re.compile(r'[0-9a-f]{16}')
SECRET = 'synthetic:credential'


def _config(channels=None, hosts=None, template=None):
    """构造带固定模板、通道与图床的配置草稿。

    Args:
        channels: 推送通道列表；None 时使用单个已知通道。
        hosts: 图床列表；None 时使用带凭证的 wmimg 与 catbox。
        template: 结束事件模板；None 时使用带用户内容的最小模板。

    Returns:
        dict: 测试动作所需的最小配置。
    """
    return {'push': {
        'templates': {'on_end': template if template is not None else {
            'enable': True, 'capture_screenshot': True,
            'title': '用户标题 {host_name}',
            'content': '用户正文 <b>{process_name}</b>'}},
        'push_channel_settings': {'channels': (
            channels if channels is not None
            else [{'provider': 'serverchan', 'sckey': SECRET}])},
        'screenshot': {
            'targets': [],
            'image_host': hosts if hosts is not None else [
                {'provider': 'wmimg', 'token': SECRET},
                {'provider': 'catbox'}],
        },
        'retry': {'max_count': 1},
    }}


def _request(tmp_path, kind, parameters=None, *, config=None,
             request_id=REQUEST_ID, session_dir=None):
    """构造固定身份与绝对会话目录的测试请求。

    Args:
        tmp_path: 临时目录。
        kind: 测试类型。
        parameters: 测试参数。
        config: 配置快照。
        request_id: 请求标识。
        session_dir: 覆盖会话目录字符串。

    Returns:
        TestRequest: 测试请求。
    """
    session = tmp_path / 'session'
    session.mkdir(exist_ok=True)
    return Request(
        PROTOCOL_VERSION, request_id, DOCUMENT, 3,
        config if config is not None else _config(),
        str(tmp_path), str(session if session_dir is None else session_dir),
        kind, dict(parameters or {}))


def _forbidden(*_args, **_kwargs):
    """拦截与当前测试动作无关的业务入口。

    Raises:
        AssertionError: 任何不应发生的业务调用。
    """
    pytest.fail('测试动作触发了其他业务入口')


@pytest.mark.parametrize('results, expected', [
    ([], 'failure'),
    ([('a', True)], 'success'),
    ([('a', False)], 'failure'),
    ([('a', True), ('b', False)], 'partial'),
])
def test_summarize_notification(results, expected):
    """空结果与全假不当作已发送成功。"""
    assert test_actions.summarize_notification(results) == expected


def test_notification_snapshot_forces_fixed_template():
    """通知快照关闭截图并写入固定标题正文，原配置不变。"""
    config = _config(template={
        'enable': False, 'capture_screenshot': True,
        'title': '{broken}', 'content': '{unknown}'})
    original = copy.deepcopy(config)

    snapshot = test_actions.prepare_notification_snapshot(config)

    assert snapshot['push']['templates']['on_end'] == {
        'enable': True, 'capture_screenshot': False,
        'title': '2RPM推送测试',
        'content': '这是一个测试，当你收到时表明一切正常。'}
    assert config == original


def test_notify_sends_fixed_message_per_channel(monkeypatch, tmp_path):
    """字符串旧式通道与字典通道逐项发送固定通知并保留索引。"""
    config = _config(channels=[
        '[serverchan, synthetic-secret]',
        {'provider': 'bark', 'key': 'other-secret'}])
    sent = []

    def sender(snapshot, key, **_kwargs):
        """记录逐项传入的标准通道与固定测试模板。"""
        channel = snapshot['push']['push_channel_settings']['channels']
        template = snapshot['push']['templates'][key]
        sent.append((copy.deepcopy(channel), template['title'],
                     template['content']))
        return [(channel[0]['provider'], True)]

    monkeypatch.setattr(test_actions, 'send_notification', sender)
    before = copy.deepcopy(config)

    result = test_actions.run_test(_request(tmp_path, 'notify', config=config))

    assert sent == [
        ([{'provider': 'serverchan', 'sckey': 'synthetic-secret'}],
         '2RPM推送测试', '这是一个测试，当你收到时表明一切正常。'),
        ([{'provider': 'bark', 'key': 'other-secret'}],
         '2RPM推送测试', '这是一个测试，当你收到时表明一切正常。'),
    ]
    assert result.status == 'success'
    assert result.channels == [
        {'index': 0, 'provider': 'serverchan', 'status': 'success',
         'reason': ''},
        {'index': 1, 'provider': 'bark', 'status': 'success', 'reason': ''},
    ]
    assert 'synthetic-secret' not in repr(result)
    assert 'other-secret' not in repr(result)
    assert config == before


def test_notify_sends_all_channels_in_one_legacy_item(monkeypatch, tmp_path):
    """单条分号配置解析出的每个通道都独立发送。"""
    config = _config(channels=[
        '[serverchan, first-secret];[bark, second-secret]'])
    sent = []

    def sender(snapshot, _key, **_kwargs):
        """记录实际进入发送器的通道。"""
        channel = snapshot['push']['push_channel_settings']['channels'][0]
        sent.append(channel['provider'])
        return [(channel['provider'], True)]

    monkeypatch.setattr(test_actions, 'send_notification', sender)
    result = test_actions.run_test(_request(tmp_path, 'notify', config=config))

    assert sent == ['serverchan', 'bark']
    assert result.status == 'success'
    assert [(item['index'], item['provider']) for item in result.channels] == [
        (0, 'serverchan'), (0, 'bark')]


def test_notify_partial_failure_keeps_fixed_message_and_yaml(
        monkeypatch, tmp_path):
    """部分通道失败不报整体成功，且不触发截图、上传、清理或外部动作。"""
    import modules.monitor as monitor
    import modules.screenshot.pipeline as pipeline
    import modules.screenshot.retention as retention
    import modules.utils as utils

    yaml_path = tmp_path / 'config.yaml'
    original = b'push:\n  templates: untouched\n'
    yaml_path.write_bytes(original)
    config = _config(channels=[
        {'provider': 'serverchan', 'sckey': SECRET},
        {'provider': 'bark', 'key': 'other-secret'}])
    before = copy.deepcopy(config)
    sent = []

    def sender(snapshot, _key, **_kwargs):
        """按通道返回混合结果并记录固定消息。"""
        template = snapshot['push']['templates']['on_end']
        provider = snapshot['push']['push_channel_settings']['channels'][0][
            'provider']
        sent.append((provider, template['title'], template['content']))
        return [(provider, provider == 'serverchan')]

    for module, name in (
            (test_actions, 'capture'), (test_actions, 'upload_with_fallback'),
            (retention, 'cleanup_retention'), (monitor, 'monitor_processes'),
            (utils, 'run_external_action'), (pipeline, 'capture')):
        monkeypatch.setattr(module, name, _forbidden)
    monkeypatch.setattr(test_actions, 'send_notification', sender)

    result = test_actions.run_test(_request(tmp_path, 'notify', config=config))

    assert result.status == 'partial'
    assert result.problem == '部分通道发送失败'
    assert sent == [
        (provider, '2RPM推送测试', '这是一个测试，当你收到时表明一切正常。')
        for provider in ('serverchan', 'bark')]
    assert [(item['index'], item['status']) for item in result.channels] == [
        (0, 'success'), (1, 'failure')]
    assert result.channels[1]['reason'] == '发送失败'
    assert yaml_path.read_bytes() == original
    assert config == before


def test_notify_empty_channels_does_not_send(monkeypatch, tmp_path):
    """无通道时不调用发送入口并提示先添加通道。"""
    monkeypatch.setattr(test_actions, 'send_notification', _forbidden)
    config = _config(channels=[])

    result = test_actions.run_test(_request(tmp_path, 'notify', config=config))

    assert result.status == 'failure'
    assert result.problem == '请先添加推送通道'
    assert result.channels == []


@pytest.mark.parametrize('channels', ['broken', {'provider': 'bark'}])
def test_notify_invalid_channel_structure_is_rejected(
        monkeypatch, tmp_path, channels):
    """通道结构非法时按空通道处理，不尝试发送。"""
    monkeypatch.setattr(test_actions, 'send_notification', _forbidden)
    config = _config()
    config['push']['push_channel_settings']['channels'] = channels

    result = test_actions.run_test(_request(tmp_path, 'notify', config=config))

    assert result.status == 'failure'
    assert result.problem == '请先添加推送通道'
    assert result.channels == []


def test_invalid_channel_does_not_skip_remaining(monkeypatch, tmp_path):
    """非法通道记失败，后续通道仍发送且按原索引报告。"""
    config = _config(channels=[
        {'provider': 'bad\nsecret-value'}, {'provider': 'bark', 'key': 'ok'}])
    sent = []

    def sender(snapshot, _key, **_kwargs):
        """模拟有效通道的真实发送入口。"""
        provider = snapshot['push']['push_channel_settings']['channels'][0][
            'provider']
        sent.append(provider)
        return [(provider, True)]

    monkeypatch.setattr(test_actions, 'send_notification', sender)

    result = test_actions.run_test(_request(tmp_path, 'notify', config=config))

    assert result.status == 'partial'
    assert sent == ['bark']
    assert result.channels == [
        {'index': 0, 'provider': 'unknown', 'status': 'failure',
         'reason': '通道配置无效'},
        {'index': 1, 'provider': 'bark', 'status': 'success', 'reason': ''},
    ]
    assert 'secret-value' not in repr(result)


def test_notify_exception_marks_only_that_channel(monkeypatch, tmp_path):
    """单通道异常只记该通道失败，后续通道继续发送。"""
    config = _config(channels=[
        {'provider': 'serverchan', 'sckey': SECRET},
        {'provider': 'bark', 'key': 'ok'}])
    calls = []

    def sender(snapshot, _key, **_kwargs):
        """首个通道抛出携带敏感原文的异常。"""
        provider = snapshot['push']['push_channel_settings']['channels'][0][
            'provider']
        calls.append(provider)
        if provider == 'serverchan':
            raise RuntimeError('secret-value')
        return [(provider, True)]

    monkeypatch.setattr(test_actions, 'send_notification', sender)

    result = test_actions.run_test(_request(tmp_path, 'notify', config=config))

    assert calls == ['serverchan', 'bark']
    assert result.status == 'partial'
    assert [item['status'] for item in result.channels] == [
        'failure', 'success']
    assert 'secret-value' not in repr(result)


def test_capture_saves_preview_in_session(monkeypatch, tmp_path):
    """只截指定目标并把预览写入会话目录，返回 16 位标识而非路径。"""
    captured = Mock(return_value=CaptureResult(
        b'jpeg-data', 'window', '测试窗口', 1, 1))
    monkeypatch.setattr(test_actions, 'capture', captured)

    result = test_actions.run_test(_request(
        tmp_path, 'capture', {'source': 'window', 'target': '测试窗口'}))

    assert captured.call_args.args == ('window', '测试窗口')
    assert captured.call_args.kwargs == {
        'image_format': 'jpeg', 'purpose': 'cli'}
    assert result.status == 'success'
    assert PREVIEW_ID.fullmatch(result.preview_id or '')
    path = tmp_path / 'session' / f'{result.preview_id}.jpg'
    assert path.read_bytes() == b'jpeg-data'
    assert result.upload_url is None
    assert result.channels == []


def test_capture_png_fallback_uses_png_suffix(monkeypatch, tmp_path):
    """ADB 以 PNG 回退时，预览文件扩展名与实际截图格式一致。"""
    png = b'\x89PNG\r\n\x1a\nsynthetic'
    captured = Mock(return_value=CaptureResult(
        png, 'adb', 'device-1', 1, 1, image_format='png'))
    monkeypatch.setattr(test_actions, 'capture', captured)

    result = test_actions.run_test(_request(
        tmp_path, 'capture', {'source': 'adb', 'target': 'device-1'}))

    assert result.status == 'success'
    assert (tmp_path / 'session' / f'{result.preview_id}.png').read_bytes() == png
    assert not (tmp_path / 'session' / f'{result.preview_id}.jpg').exists()
    assert captured.call_args.args == ('adb', 'device-1')


@pytest.mark.parametrize('parameters', [
    {},
    {'source': 'window'},
    {'source': 'window', 'target': ''},
    {'source': 'window', 'target': '   '},
    {'source': 'screen', 'target': '演示窗口'},
    {'source': 'window', 'target': 3},
])
def test_capture_invalid_parameters_fail_safely(
        monkeypatch, tmp_path, parameters):
    """缺来源或目标、来源非法时安全失败且零调用零写入。"""
    captured = Mock()
    monkeypatch.setattr(test_actions, 'capture', captured)

    result = test_actions.run_test(_request(tmp_path, 'capture', parameters))

    assert result.status == 'failure'
    assert result.problem == '截图来源或目标无效'
    captured.assert_not_called()
    assert list((tmp_path / 'session').iterdir()) == []


@pytest.mark.parametrize('session_dir', ['relative-session', 'not-a-directory'])
def test_capture_rejects_invalid_session_dir(
        monkeypatch, tmp_path, session_dir):
    """相对或非目录的会话目录零调用零写入。"""
    captured = Mock(side_effect=_forbidden)
    (tmp_path / 'not-a-directory').write_bytes(b'text')
    monkeypatch.setattr(test_actions, 'capture', captured)
    request = _request(
        tmp_path, 'capture', {'source': 'window', 'target': '演示窗口'},
        session_dir=session_dir)

    result = test_actions.run_test(request)

    assert result.status == 'failure'
    assert result.preview_id is None
    captured.assert_not_called()
    assert list((tmp_path / 'session').iterdir()) == []


def test_capture_error_does_not_leak_original(monkeypatch, tmp_path):
    """截图失败只显示可信分类，不回传原始异常。"""
    def failing(*_args, **_kwargs):
        raise CaptureError('window_not_found', 'secret-value')

    monkeypatch.setattr(test_actions, 'capture', failing)

    result = test_actions.run_test(_request(
        tmp_path, 'capture', {'source': 'window', 'target': '演示窗口'}))

    assert result.status == 'failure'
    assert result.problem == '截图失败：未找到匹配的窗口'
    assert 'secret-value' not in repr(result)
    assert result.preview_id is None


def test_capture_unknown_exception_uses_generic_text(monkeypatch, tmp_path):
    """未知异常使用固定通用文案，不回传异常原文。"""
    def failing(*_args, **_kwargs):
        raise RuntimeError('secret-value')

    monkeypatch.setattr(test_actions, 'capture', failing)

    result = test_actions.run_test(_request(
        tmp_path, 'capture', {'source': 'window', 'target': '演示窗口'}))

    assert result.status == 'failure'
    assert result.problem == '测试执行失败'
    assert 'secret-value' not in repr(result)


def test_capture_does_not_upload_notify_or_rewrite_yaml(
        monkeypatch, tmp_path):
    """截图不执行上传、通知或其他业务入口，也不写入业务 YAML。"""
    import modules.monitor as monitor
    import modules.screenshot.pipeline as pipeline
    import modules.screenshot.retention as retention
    import modules.utils as utils

    yaml_path = tmp_path / 'config.yaml'
    original = b'push:\n  templates: untouched\n'
    yaml_path.write_bytes(original)
    config = _config()
    before = copy.deepcopy(config)
    monkeypatch.setattr(test_actions, 'capture', Mock(return_value=CaptureResult(
        b'image', 'window', '演示窗口', 1, 1)))
    for module, name in (
            (test_actions, 'upload_with_fallback'),
            (test_actions, 'send_notification'),
            (retention, 'cleanup_retention'), (monitor, 'monitor_processes'),
            (utils, 'run_external_action'), (pipeline, 'capture')):
        monkeypatch.setattr(module, name, _forbidden)

    result = test_actions.run_test(_request(
        tmp_path, 'capture', {'source': 'window', 'target': '演示窗口'},
        config=config))

    assert result.status == 'success'
    assert yaml_path.read_bytes() == original
    assert config == before


def test_upload_only_selected_host(monkeypatch, tmp_path):
    """上传只读取指定文件且只传选中图床。"""
    image = tmp_path / '照片.jpg'
    image.write_bytes(b'image-data')
    host = {'provider': 'wmimg', 'token': SECRET}
    uploaded = Mock(return_value=UploadResult(
        True, 'wmimg', 'https://images.example/photo.jpg', (), ()))
    monkeypatch.setattr(test_actions, 'upload_with_fallback', uploaded)

    result = test_actions.run_test(_request(tmp_path, 'upload', {
        'image_path': str(image), 'host': host, 'host_item_id': 'host-1'}))

    assert uploaded.call_args.args == (b'image-data', '照片.jpg', [host])
    assert result.status == 'success'
    assert result.upload_url == 'https://images.example/photo.jpg'
    assert 'synthetic:credential' not in repr(result)


@pytest.mark.parametrize('host', [None, 'broken', {'token': SECRET},
                                  {'provider': ''}])
def test_upload_invalid_host_uses_selected_host_text(
        monkeypatch, tmp_path, host):
    """图床缺失或结构非法时提示重新选择图床，而不是图片无效。"""
    image = tmp_path / 'image.png'
    image.write_bytes(b'img')
    uploaded = Mock()
    monkeypatch.setattr(test_actions, 'upload_with_fallback', uploaded)
    parameters = {'image_path': str(image)}
    if host is not None:
        parameters['host'] = host

    result = test_actions.run_test(_request(tmp_path, 'upload', parameters))

    assert result.status == 'failure'
    assert result.problem == '所选图床配置无效'
    assert result.solution == '请重新选择图床'
    assert result.upload_url is None
    uploaded.assert_not_called()


@pytest.mark.parametrize('suffix', ['.gif', '.webp', '.txt', ''])
def test_upload_rejects_non_image_extension(
        monkeypatch, tmp_path, suffix):
    """只接受 PNG、JPG、JPEG 扩展名的本地图片。"""
    image = tmp_path / f'image{suffix}'
    image.write_bytes(b'img')
    uploaded = Mock()
    monkeypatch.setattr(test_actions, 'upload_with_fallback', uploaded)

    result = test_actions.run_test(_request(tmp_path, 'upload', {
        'image_path': str(image), 'host': {'provider': 'wmimg'}}))

    assert result.status == 'failure'
    assert result.problem == '测试图片无效'
    assert result.upload_url is None
    uploaded.assert_not_called()


def test_upload_failed_result_does_not_expose_url(monkeypatch, tmp_path):
    """上传失败不返回 URL，也不泄露诊断原文。"""
    image = tmp_path / 'image.jpg'
    image.write_bytes(b'data')
    monkeypatch.setattr(test_actions, 'upload_with_fallback', Mock(
        return_value=UploadResult(False, None, 'secret-value', (), ())))

    result = test_actions.run_test(_request(tmp_path, 'upload', {
        'image_path': str(image),
        'host': {'provider': 'wmimg', 'token': SECRET}}))

    assert result.status == 'failure'
    assert result.upload_url is None
    assert 'secret-value' not in repr(result)


@pytest.mark.parametrize('encoding', [1, 2])
def test_upload_url_with_credential_is_rejected(
        monkeypatch, tmp_path, encoding):
    """回调地址含凭证或其编码形式时按失败处理。"""
    image = tmp_path / 'image.png'
    image.write_bytes(b'img')
    encoded = SECRET
    for _ in range(encoding):
        encoded = quote(encoded)
    url = f'https://images.example/file?token={encoded}'
    monkeypatch.setattr(test_actions, 'upload_with_fallback', Mock(
        return_value=UploadResult(True, 'wmimg', url, (), ())))

    result = test_actions.run_test(_request(tmp_path, 'upload', {
        'image_path': str(image),
        'host': {'provider': 'wmimg', 'token': SECRET}}))

    assert result.status == 'failure'
    assert result.problem == '图床回调地址无效'
    assert result.upload_url is None
    assert encoded not in repr(result)


@pytest.mark.parametrize('encoding', [0, 1, 2])
def test_upload_url_with_resolved_environment_credential_is_rejected(
        monkeypatch, tmp_path, encoding):
    """环境变量解析后的真实凭证及编码形式不进入上传结果。"""
    image = tmp_path / 'image.png'
    image.write_bytes(b'img')
    token = 'review-secret:123'
    monkeypatch.setenv('RPM_REVIEW_TOKEN', token)
    encoded = token
    for _ in range(encoding):
        encoded = quote(encoded)
    url = f'https://images.example/file?token={encoded}'
    seen = []

    def uploader(_data, _name, hosts, *, context):
        """在关闭上下文前确认上传层得到冻结的凭证。"""
        seen.append(context.resolve_credential(0, hosts[0]))
        return UploadResult(True, 'wmimg', url, (), ())

    monkeypatch.setattr(test_actions, 'upload_with_fallback', uploader)

    result = test_actions.run_test(_request(tmp_path, 'upload', {
        'image_path': str(image),
        'host': {'provider': 'wmimg', 'token': '${RPM_REVIEW_TOKEN}'}}))

    assert result.status == 'failure'
    assert result.problem == '图床回调地址无效'
    assert result.upload_url is None
    assert encoded not in repr(result)
    assert seen == [token]


def test_upload_url_checks_credential_used_before_environment_changes(
        monkeypatch, tmp_path):
    """上传期间环境变量变化不应泄漏实际用于上传的旧凭证。"""
    image = tmp_path / 'image.png'
    image.write_bytes(b'img')
    monkeypatch.setenv('RPM_REVIEW_TOKEN', 'original-secret')

    def uploader(_data, _name, hosts, *, context):
        """模拟凭证被上传层读取后环境变量变化。"""
        assert hosts[0]['token'] == '${RPM_REVIEW_TOKEN}'
        assert context.resolve_credential(0, hosts[0]) == 'original-secret'
        monkeypatch.setenv('RPM_REVIEW_TOKEN', 'replacement-secret')
        return UploadResult(True, 'wmimg',
                            'https://images.example/?token=original-secret',
                            (), ())

    monkeypatch.setattr(test_actions, 'upload_with_fallback', uploader)
    result = test_actions.run_test(_request(tmp_path, 'upload', {
        'image_path': str(image),
        'host': {'provider': 'wmimg', 'token': '${RPM_REVIEW_TOKEN}'}}))

    assert result.status == 'failure'
    assert result.problem == '图床回调地址无效'
    assert result.upload_url is None


def test_upload_preserves_literal_environment_reference_in_resolved_token(
        monkeypatch, tmp_path):
    """凭证内容中的字面环境引用不能被上传层再次解析。"""
    image = tmp_path / 'image.png'
    image.write_bytes(b'img')
    monkeypatch.setenv('RPM_REVIEW_TOKEN', 'key-${INNER}')
    monkeypatch.delenv('INNER', raising=False)
    used = []

    def uploader(_data, _name, hosts, *, context):
        """只取上传层实际获得的冻结凭证。"""
        used.append(context.resolve_credential(0, hosts[0]))
        return UploadResult(True, 'wmimg',
                            'https://images.example/photo.png', (), ())

    monkeypatch.setattr(test_actions, 'upload_with_fallback', uploader)
    result = test_actions.run_test(_request(tmp_path, 'upload', {
        'image_path': str(image),
        'host': {'provider': 'wmimg', 'token': '${RPM_REVIEW_TOKEN}'}}))

    assert used == ['key-${INNER}']
    assert result.status == 'success'


def test_upload_ignores_unused_environment_field(monkeypatch, tmp_path):
    """图床不会解析的扩展字段不能阻止真实上传。"""
    image = tmp_path / 'image.png'
    image.write_bytes(b'img')
    uploaded = Mock(return_value=UploadResult(
        True, 'catbox', 'https://images.example/photo.png', (), ()))
    monkeypatch.setattr(test_actions, 'upload_with_fallback', uploaded)
    monkeypatch.delenv('RPM_MISSING_UNUSED', raising=False)

    result = test_actions.run_test(_request(tmp_path, 'upload', {
        'image_path': str(image),
        'host': {'provider': 'catbox',
                 'key': '${RPM_MISSING_UNUSED}'}}))

    assert result.status == 'success'
    uploaded.assert_called_once()


@pytest.mark.parametrize('image_path', ['relative.jpg', 'missing.jpg'])
def test_upload_rejects_relative_or_missing_image(
        monkeypatch, tmp_path, image_path):
    """相对路径或缺失图片在上传前拒绝。"""
    uploaded = Mock()
    monkeypatch.setattr(test_actions, 'upload_with_fallback', uploaded)
    candidate = (
        image_path if not image_path.startswith('missing')
        else str(tmp_path / image_path))

    result = test_actions.run_test(_request(tmp_path, 'upload', {
        'image_path': candidate, 'host': {'provider': 'wmimg'}}))

    assert result.status == 'failure'
    assert result.upload_url is None
    uploaded.assert_not_called()


def test_notify_accepts_legacy_channel_without_provider(monkeypatch, tmp_path):
    """旧式无 provider 通道仍经解析器发送并报告实际渠道。"""
    config = _config(channels=[{'serverchan': 'synthetic-key'}])
    sent = []

    def sender(snapshot, _key, **_kwargs):
        """记录真实解析出的单通道并返回成功。"""
        channel = snapshot['push']['push_channel_settings']['channels'][0]
        sent.append(copy.deepcopy(channel))
        return [('serverchan', True)]

    monkeypatch.setattr(test_actions, 'send_notification', sender)

    result = test_actions.run_test(_request(tmp_path, 'notify', config=config))

    assert result.status == 'success'
    assert sent[0]['provider'] == 'serverchan'
    assert 'synthetic-key' in sent[0].values()
    assert result.channels == [{
        'index': 0, 'provider': 'serverchan', 'status': 'success',
        'reason': ''}]
    assert 'synthetic-key' not in repr(result)


def test_notify_uses_fixed_message_for_disabled_invalid_template(
        monkeypatch, tmp_path):
    """用户模板关闭且含非法变量时仍逐通道发送固定测试消息。"""
    config = _config(channels=[
        {'provider': 'bark', 'key': 'first-key'},
        {'provider': 'serverchan', 'sckey': 'second-key'},
    ], template={
        'enable': False, 'capture_screenshot': True,
        'title': '{broken}', 'content': '<b>用户HTML</b> {unknown}'})
    before = copy.deepcopy(config)
    sent = []

    def sender(snapshot, _key, **_kwargs):
        """记录固定测试模板并返回成功。"""
        template = snapshot['push']['templates']['on_end']
        sent.append((template['title'], template['content']))
        return [('ok', True)]

    monkeypatch.setattr(test_actions, 'send_notification', sender)

    result = test_actions.run_test(_request(tmp_path, 'notify', config=config))

    assert result.status == 'success'
    assert sent == [('2RPM推送测试', '这是一个测试，当你收到时表明一切正常。')] * 2
    assert config == before
    assert '<b>用户HTML</b>' not in repr(result)


def test_upload_does_not_run_other_actions_or_rewrite_yaml(
        monkeypatch, tmp_path):
    """上传不截图、不通知、不清理、不监视、不执行外部动作，也不改 YAML。"""
    import modules.monitor as monitor
    import modules.screenshot.pipeline as pipeline
    import modules.screenshot.retention as retention
    import modules.utils as utils

    yaml_path = tmp_path / 'config.yaml'
    original = b'push:\n  templates: untouched\n'
    yaml_path.write_bytes(original)
    image = tmp_path / 'photo.png'
    image.write_bytes(b'image-data')
    config = _config()
    before = copy.deepcopy(config)
    monkeypatch.setattr(test_actions, 'upload_with_fallback', Mock(
        return_value=UploadResult(
            True, 'wmimg', 'https://images.example/photo.png', (), ())))
    for module, name in (
            (test_actions, 'capture'), (test_actions, 'send_notification'),
            (retention, 'cleanup_retention'), (monitor, 'monitor_processes'),
            (utils, 'run_external_action'), (pipeline, 'capture')):
        monkeypatch.setattr(module, name, _forbidden)

    result = test_actions.run_test(_request(tmp_path, 'upload', {
        'image_path': str(image), 'host': {'provider': 'wmimg'}}, config=config))

    assert result.status == 'success'
    assert result.upload_url == 'https://images.example/photo.png'
    assert yaml_path.read_bytes() == original
    assert config == before


def test_upload_real_registry_calls_only_selected_host(
        monkeypatch, tmp_path):
    """真实注册表分发只调用所选图床，失败也不尝试其他图床。"""
    import modules.image_host.registry as registry

    image = tmp_path / 'image.jpg'
    image.write_bytes(b'image-data')
    first = Mock(side_effect=AssertionError('意外回退到未选图床'))
    selected = Mock(return_value='https://images.example/selected.jpg')
    monkeypatch.setitem(registry.UPLOADERS, 'wmimg', first)
    monkeypatch.setitem(registry.UPLOADERS, 'catbox', selected)

    result = test_actions.run_test(_request(tmp_path, 'upload', {
        'image_path': str(image), 'host': {'provider': 'catbox'}}))

    assert result.status == 'success'
    assert result.upload_url == 'https://images.example/selected.jpg'
    selected.assert_called_once()
    first.assert_not_called()


def test_upload_rejects_image_host_error(monkeypatch, tmp_path):
    """图床适配器抛出可信分类时不返回任何地址。"""
    import modules.image_host.registry as registry

    image = tmp_path / 'image.jpg'
    image.write_bytes(b'image-data')

    def fail(_bytes, _name, _token, _options, **_kwargs):
        raise ImageHostError('upload_failed', '')

    monkeypatch.setitem(registry.UPLOADERS, 'wmimg', fail)

    result = test_actions.run_test(_request(tmp_path, 'upload', {
        'image_path': str(image), 'host': {'provider': 'wmimg'}}))

    assert result.status == 'failure'
    assert result.upload_url is None


def test_result_keeps_request_identity(tmp_path):
    """结果原样带回协议版本、请求标识、文档与修订。"""
    request = _request(tmp_path, 'capture', {})

    result = test_actions.run_test(request)

    assert (result.protocol_version, result.request_id, result.document,
            result.revision) == (
                PROTOCOL_VERSION, REQUEST_ID, DOCUMENT, 3)


def test_unknown_kind_fails_without_exception_text(tmp_path):
    """未知测试类型安全失败。"""
    request = dataclasses.replace(_request(tmp_path, 'capture', {}),
                                  kind='unknown')

    result = test_actions.run_test(request)

    assert result.status == 'failure'
    assert result.problem == '未知测试动作'
    assert result.preview_id is None
    assert result.upload_url is None
    assert result.channels == []


def test_worker_default_runner_uses_test_actions(monkeypatch):
    """worker 默认 runner 把协议请求交给 test_actions 并输出协议字段。"""
    request = Request(
        PROTOCOL_VERSION, 'test-' + 'c' * 16, DocumentKey('d' * 32, 4), 7,
        {'push': {}}, r'C:\configs', r'C:\previews', 'capture', {})
    parsed = worker_protocol.parse_request(
        worker_protocol.build_request(request))
    fixed = Result(
        PROTOCOL_VERSION, request.request_id, request.document,
        request.revision, 'failure', '截图来源或目标无效', '',
        None, None, [{'index': 0, 'provider': 'bark', 'status': 'success',
                      'reason': ''}])
    calls = []

    def fake_run(candidate):
        """记录转交的业务请求并返回固定结果。"""
        calls.append(candidate)
        return fixed

    monkeypatch.setattr(test_actions, 'run_test', fake_run)

    outcome = worker._default_runner(parsed)

    assert len(calls) == 1
    assert calls[0].document == request.document
    assert calls[0].kind == 'capture'
    assert calls[0].parameters == {}
    assert calls[0].session_dir == r'C:\previews'
    assert outcome['status'] == 'failure'
    assert outcome['problem'] == '截图来源或目标无效'
    assert outcome['preview_id'] is None
    assert outcome['channels'] == fixed.channels
    assert '测试业务尚未接入' not in repr(outcome)
