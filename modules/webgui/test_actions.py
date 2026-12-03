#!/usr/bin/env python3
# -_- coding: utf-8 -_-
"""隔离 worker 的三种单次测试动作。"""

import re
import secrets
from collections.abc import Mapping
from copy import deepcopy
from pathlib import Path
from urllib.parse import unquote

from modules.image_host.core import ImageHostError
from modules.image_host.core import resolve_token
from modules.image_host.core import validate_image_url
from modules.image_host.context import UploadContext
from modules.image_host.registry import upload_with_fallback
from modules.notification import _CHANNEL_AUTH_FIELDS
from modules.notification import send_notification
from modules.screenshot.models import CaptureError
from modules.screenshot.models import capture_failure_message
from modules.screenshot.retention import FORMAT_SUFFIX
from modules.screenshot.service import capture
from modules.utils import parse_push_channels
from modules.webgui.test_service import TestRequest
from modules.webgui.test_service import TestResult


TEST_TEMPLATE_KEY = 'on_end'
TEST_TITLE = '2RPM推送测试'
TEST_CONTENT = '这是一个测试，当你收到时表明一切正常。'

NOT_CONFIGURED_PROBLEM = '请先添加推送通道'
CAPTURE_INVALID_PROBLEM = '截图来源或目标无效'
CAPTURE_INVALID_SOLUTION = '请选择截图来源并填写目标'
UPLOAD_INVALID_PROBLEM = '测试图片无效'
UPLOAD_INVALID_SOLUTION = '请重新选择本地图片'
UPLOAD_HOST_PROBLEM = '所选图床配置无效'
UPLOAD_HOST_SOLUTION = '请重新选择图床'
UPLOAD_FAILED_PROBLEM = '图床上传失败'
UPLOAD_FAILED_SOLUTION = '请检查所选图床配置'
UPLOAD_URL_PROBLEM = '图床回调地址无效'
UPLOAD_URL_SOLUTION = '请检查所选图床配置'
NOTIFY_FAILED_PROBLEM = '通知发送失败'
NOTIFY_PARTIAL_PROBLEM = '部分通道发送失败'
NOTIFY_SOLUTION = '请检查推送通道配置与网络'
GENERIC_PROBLEM = '测试执行失败'
GENERIC_SOLUTION = '请重试；若问题持续，请重启界面后再试'
UNKNOWN_PROBLEM = '未知测试动作'
UNKNOWN_SOLUTION = '请重新选择测试类型'
CHANNEL_INVALID_REASON = '通道配置无效'
CHANNEL_FAILED_REASON = '发送失败'
UNKNOWN_PROVIDER = 'unknown'

_PROVIDER = re.compile(r'[A-Za-z0-9_-]+')
_SOURCES = ('window', 'adb')
_IMAGE_SUFFIXES = frozenset({'.png', '.jpg', '.jpeg'})


def _auth_name(name):
    """按通知发送侧规则归一化字段名，用于判定凭证字段。

    Args:
        name: 图床参数字段名。

    Returns:
        str: 去掉下划线与连字符的小写名称。
    """
    return name.lower().replace('_', '').replace('-', '')


def _result(request, status, *, problem='', solution='', preview_id=None,
            upload_url=None, channels=None):
    """构造与请求三元身份一致的测试结果。

    Args:
        request: 测试请求。
        status: success、failure 或 partial。
        problem: 已脱敏的问题描述。
        solution: 已脱敏的处理建议。
        preview_id: 已写入会话目录的预览标识。
        upload_url: 已验证的上传地址。
        channels: 通道结果列表。

    Returns:
        TestResult: 固定身份的终态结果。
    """
    return TestResult(
        request.protocol_version, request.request_id, request.document,
        request.revision, status, problem, solution, preview_id, upload_url,
        list(channels or []))


def _failure(request, problem, solution=''):
    """构造安全失败结果，不附加原始异常。

    Args:
        request: 测试请求。
        problem: 已脱敏的问题描述。
        solution: 已脱敏的处理建议。

    Returns:
        TestResult: failure 终态。
    """
    return _result(request, 'failure', problem=problem, solution=solution)


def prepare_notification_snapshot(config: dict,
                                  template_key: str = TEST_TEMPLATE_KEY) -> dict:
    """复制配置并强制固定测试模板，杜绝事件截图和用户模板影响。

    Args:
        config: 配置快照。
        template_key: 固定测试使用的事件键。

    Returns:
        dict: 关闭截图并写入固定标题正文的独立配置副本。

    Raises:
        ValueError: 配置不是映射。
    """
    if not isinstance(config, Mapping):
        raise ValueError('配置结构无效')
    snapshot = deepcopy(config)
    push = snapshot.get('push')
    if not isinstance(push, dict):
        push = {}
        snapshot['push'] = push
    templates = push.get('templates')
    if not isinstance(templates, dict):
        templates = {}
        push['templates'] = templates
    templates[template_key] = {
        'enable': True,
        'capture_screenshot': False,
        'title': TEST_TITLE,
        'content': TEST_CONTENT,
    }
    return snapshot


def summarize_notification(results: list[tuple[str, bool]]) -> str:
    """将空结果与通道结果转换为发送终态。

    Args:
        results: 每通道的 (provider, 是否成功) 列表。

    Returns:
        str: failure、success 或 partial。
    """
    if not results or not any(ok for _, ok in results):
        return 'failure'
    if all(ok for _, ok in results):
        return 'success'
    return 'partial'


def _capture_preview(request):
    """截取用户在测试弹窗显式输入的单个目标并写入会话目录。

    会话目录必须已存在；缺失或非目录时在调用截图前安全失败。

    Args:
        request: 测试请求。

    Returns:
        TestResult: 含预览标识或安全失败的结果。
    """
    parameters = request.parameters
    source = parameters.get('source')
    target = parameters.get('target')
    if (source not in _SOURCES or type(target) is not str
            or not target.strip()):
        return _failure(
            request, CAPTURE_INVALID_PROBLEM, CAPTURE_INVALID_SOLUTION)
    session = Path(request.session_dir)
    if not session.is_absolute() or not session.is_dir():
        return _failure(request, GENERIC_PROBLEM, GENERIC_SOLUTION)
    try:
        image = capture(source, target, image_format='jpeg', purpose='cli')
    except CaptureError as error:
        return _failure(request, capture_failure_message(error))
    suffix = FORMAT_SUFFIX.get(image.image_format)
    if suffix is None:
        return _failure(request, GENERIC_PROBLEM, GENERIC_SOLUTION)
    preview_id = secrets.token_hex(8)
    path = session / f'{preview_id}{suffix}'
    try:
        path.write_bytes(image.image_bytes)
    except OSError:
        return _failure(request, GENERIC_PROBLEM, GENERIC_SOLUTION)
    return _result(request, 'success', preview_id=preview_id)


def _credential_values(host):
    """取得上传图床实际使用的非空凭证值。

    Args:
        host: 选中的图床映射。

    Returns:
        list[str]: 需要避免出现在结果地址中的凭证值。
    """
    value = host.get('token')
    token = resolve_token(value)
    return [token] if token else []


def _contains_credential(url, values):
    """反复解码地址并判断是否包含任一凭证值。

    Args:
        url: 已验证的回调地址。
        values: 需要排除的凭证值。

    Returns:
        bool: 原文或任一解码层级包含凭证时为 True。
    """
    decoded = url
    while True:
        if any(value in decoded for value in values):
            return True
        next_decoded = unquote(decoded)
        if next_decoded == decoded:
            return False
        decoded = next_decoded


def _upload_image(request):
    """只把指定本地文件上传到用户选中的图床。

    Args:
        request: 测试请求。

    Returns:
        TestResult: 含真实地址或安全失败的结果。
    """
    parameters = request.parameters
    image_value = parameters.get('image_path')
    if type(image_value) is not str or not image_value:
        return _failure(request, UPLOAD_INVALID_PROBLEM, UPLOAD_INVALID_SOLUTION)
    image_path = Path(image_value)
    if (not image_path.is_absolute() or not image_path.is_file()
            or image_path.suffix.lower() not in _IMAGE_SUFFIXES):
        return _failure(request, UPLOAD_INVALID_PROBLEM, UPLOAD_INVALID_SOLUTION)
    host = parameters.get('host')
    if not isinstance(host, Mapping):
        return _failure(request, UPLOAD_HOST_PROBLEM, UPLOAD_HOST_SOLUTION)
    provider = host.get('provider')
    if type(provider) is not str or not provider:
        return _failure(request, UPLOAD_HOST_PROBLEM, UPLOAD_HOST_SOLUTION)
    try:
        image_bytes = image_path.read_bytes()
    except OSError:
        return _failure(request, UPLOAD_INVALID_PROBLEM, UPLOAD_INVALID_SOLUTION)
    try:
        credentials = _credential_values(host)
    except ImageHostError:
        return _failure(request, UPLOAD_HOST_PROBLEM, UPLOAD_HOST_SOLUTION)
    token = host.get('token')
    if type(token) is str and token.startswith('${'):
        context = UploadContext(resolved_tokens={0: credentials[0]})
        try:
            result = upload_with_fallback(
                image_bytes, image_path.name, [host], context=context)
        finally:
            context.close()
    else:
        result = upload_with_fallback(image_bytes, image_path.name, [host])
    if not result.success or not result.url:
        return _failure(request, UPLOAD_FAILED_PROBLEM, UPLOAD_FAILED_SOLUTION)
    try:
        url = validate_image_url(result.url)
    except ImageHostError:
        return _failure(request, UPLOAD_URL_PROBLEM, UPLOAD_URL_SOLUTION)
    if _contains_credential(url, credentials):
        return _failure(request, UPLOAD_URL_PROBLEM, UPLOAD_URL_SOLUTION)
    return _result(request, 'success', upload_url=url)


def _channel_list(config):
    """读取推送通道列表，缺失或结构非法时返回 None。

    Args:
        config: 配置快照。

    Returns:
        list | None: 非空通道列表。
    """
    if not isinstance(config, Mapping):
        return None
    push = config.get('push')
    if not isinstance(push, Mapping):
        return None
    settings = push.get('push_channel_settings')
    if not isinstance(settings, Mapping):
        return None
    channels = settings.get('channels')
    if not isinstance(channels, list) or not channels:
        return None
    return channels


def _channel_record(index, provider, ok, reason=''):
    """构造固定形状的通道结果记录。

    Args:
        index: 原配置中的通道序号。
        provider: 安全的通道名。
        ok: 该通道是否成功。
        reason: 失败原因；成功时为空。

    Returns:
        dict: index、provider、status 与 reason。
    """
    return {
        'index': index,
        'provider': provider,
        'status': 'success' if ok else 'failure',
        'reason': reason,
    }


def _notify(request):
    """逐个发送解析后的通道并收集有序安全结果。

    Args:
        request: 测试请求。

    Returns:
        TestResult: 汇总状态与通道记录；不显示凭证、地址或异常原文。
    """
    channels = _channel_list(request.config)
    if channels is None:
        return _failure(request, NOT_CONFIGURED_PROBLEM)
    records = []
    for index, channel in enumerate(channels):
        parsed = (
            parse_push_channels(channel)
            if isinstance(channel, (dict, str)) else [])
        if not parsed:
            records.append(_channel_record(
                index, UNKNOWN_PROVIDER, False, CHANNEL_INVALID_REASON))
        for item in parsed:
            provider = item.get('provider')
            if type(provider) is not str or not _PROVIDER.fullmatch(provider):
                records.append(_channel_record(
                    index, UNKNOWN_PROVIDER, False, CHANNEL_INVALID_REASON))
                continue
            snapshot = prepare_notification_snapshot(request.config)
            snapshot['push']['push_channel_settings']['channels'] = [item]
            try:
                sent = send_notification(snapshot, TEST_TEMPLATE_KEY)
                ok = bool(sent) and all(success for _, success in sent)
            except Exception:
                ok = False
            records.append(_channel_record(
                index, provider, ok, '' if ok else CHANNEL_FAILED_REASON))
    status = summarize_notification(
        [(item['provider'], item['status'] == 'success') for item in records])
    if status == 'failure':
        problem = NOTIFY_FAILED_PROBLEM
    elif status == 'partial':
        problem = NOTIFY_PARTIAL_PROBLEM
    else:
        problem = ''
    return _result(
        request, status, problem=problem,
        solution='' if status == 'success' else NOTIFY_SOLUTION,
        channels=records)


def run_test(request: TestRequest) -> TestResult:
    """执行单次测试并只回传经筛选的真实结果。

    Args:
        request: 测试服务固定的请求快照。

    Returns:
        TestResult: 与请求身份一致的安全终态。
    """
    try:
        if request.kind == 'capture':
            return _capture_preview(request)
        if request.kind == 'upload':
            return _upload_image(request)
        if request.kind == 'notify':
            return _notify(request)
    except Exception:
        return _failure(request, GENERIC_PROBLEM, GENERIC_SOLUTION)
    return _failure(request, UNKNOWN_PROBLEM, UNKNOWN_SOLUTION)
