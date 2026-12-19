#!/usr/bin/env python3
# -_- coding: utf-8 -_-
"""GUI 启动入口：先处理本地标准流探针，再分流内部 worker，最后启动原生宿主。"""

import ctypes
import importlib
import json
import os
import re
import secrets
import shutil
import sys
import tempfile
import webbrowser
from ctypes import wintypes
from pathlib import Path

from modules.cli_update_verify import EXIT_OK
from modules.cli_update_verify import VERIFY_FLAG
from modules.cli_update_verify import parse_verify_args
from modules.cli_update_verify import verify_artifact
from modules.config_document import ConfigReadError
from modules.config_document import new_document
from modules.config_document import normalize_config_path
from modules.config_document import read_document
from modules.utils import get_program_directory
from modules.webgui import runtime
from modules.webgui.bridge import Bridge
from modules.webgui.dispatcher import Dispatcher
from modules.webgui.resources import Resources
from modules.webgui.self_updater import install as update_install
from modules.webgui.self_updater.ps1_fragments import generate_install_helper_ps1
from modules.webgui.self_updater.ps1_fragments import render_install_helper
from modules.webgui.session import Session

WORKER_MODE_ARG = '--internal-worker'
WORKER_MODE_ENV = '2RPM_WEBGUI_WORKER'
STREAM_PROBE_ARG = '--internal-stream-probe'
RECOVER_ARG = '--recover-transaction'
RECOVERY_WAIT_SECONDS = 300.0

CONFIG_FLAGS = frozenset({'-c', '--config'})
CONFIG_PREFIX = '--config='

_FATAL_TEXT = '界面启动失败，请检查系统环境后重试。'
_RECOVER_ID_PATTERN = re.compile(r'[0-9a-f]{32}')

_EXIT_USAGE = 2
_EXIT_FAILED = 1
_EXIT_WORKER_PENDING = 3
_EXIT_RESOURCE_UNREADABLE = 4
_EXIT_UPDATE_PENDING = 5

# EnumWindows 回调原型：接收窗口句柄与用户数据，返回是否继续枚举。
_ENUM_PROC_TYPE = ctypes.WINFUNCTYPE(
    wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)


class _ArgumentError(ValueError):
    """表示命令行参数不合法；消息不含用户输入。"""


def _write_stderr(text):
    """在存在标准错误流时输出诊断，兼容 pythonw 的无控制台环境。

    Args:
        text: 已脱敏的诊断文本。
    """
    stream = sys.stderr
    if stream is None:
        return
    try:
        stream.write(text)
    except (OSError, ValueError):
        return


def _native_fatal(message):
    """用原生 MessageBoxW 显示安全错误，失败时退回可用诊断输出。

    Args:
        message: 不含异常内容的安全提示。
    """
    try:
        from modules.webgui.host import native_message_box
        native_message_box(message, '2RPM 配置', 0x00000010)
        return
    except Exception:
        pass
    _write_stderr(f'{message}\n')


def _native_report(message, error=False):
    """用原生 MessageBoxW 报告更新门禁或恢复结果。

    Args:
        message: 不含异常内容的安全提示。
        error: 是否使用错误图标。
    """
    try:
        from modules.webgui.host import native_message_box
        native_message_box(message, '2RPM 更新', 0x10 if error else 0x40)
        return
    except Exception:
        pass
    if error:
        _write_stderr(f'{message}\n')


def _install_root():
    """返回与图形会话一致的安装根目录。

    Returns:
        Path: 冻结时取当前 EXE 目录，源码取程序目录。
    """
    if runtime.is_frozen():
        return Path(sys.executable).parent
    return Path(get_program_directory())


def _recover_target(arguments):
    """解析内部恢复参数；未出现时返回 None。

    Args:
        arguments: 不含程序名的参数列表。

    Returns:
        str | None: 需要恢复的事务标识；未请求恢复时为 None。

    Raises:
        _ArgumentError: 出现恢复参数但不是恰好一个合法标识。
    """
    if RECOVER_ARG not in arguments:
        return None
    if (len(arguments) != 2
            or arguments[0] != RECOVER_ARG
            or _RECOVER_ID_PATTERN.fullmatch(arguments[1]) is None):
        raise _ArgumentError('参数无效：恢复参数格式不正确')
    return arguments[1]


def _recover_installation(transaction_id):
    """在独立 Helper 中恢复可恢复事务，绝不进入普通图形会话。

    Args:
        transaction_id: 32 位十六进制事务标识。

    Returns:
        int: 恢复完成返回 0；不可恢复、启动失败或未达终态返回 1。
    """
    root = _install_root()
    report = update_install.inspect_installation(root)
    if (report.get('status') != 'recoverable'
            or report.get('transaction_id') != transaction_id):
        _native_report(
            report.get('message') or '安装事务当前不可恢复，请保留证据并人工处理。',
            error=True)
        return _EXIT_FAILED
    try:
        process = update_install.request_recovery(root, transaction_id)
    except update_install.UpdateInstallError:
        _native_report('无法启动安装恢复，请保留 .2rpm-update 并人工处理。',
                       error=True)
        return _EXIT_FAILED
    terminal = update_install.wait_for_terminal(
        root, transaction_id, process=process,
        timeout=RECOVERY_WAIT_SECONDS)
    if terminal in ('rolled_back', 'committed', 'cancelled'):
        _native_report('安装恢复已完成。', error=False)
        return 0
    _native_report('安装恢复未完成，请保留 .2rpm-update 并人工处理。',
                   error=True)
    return _EXIT_FAILED


def _startup_install_gate():
    """普通启动前只读扫描遗留安装事务。

    Returns:
        int | None: 非 clear 时返回稳定退出码 5，否则返回 None。
    """
    report = update_install.inspect_installation(_install_root())
    if report.get('status') == 'clear':
        return None
    _native_report(
        report.get('message') or '检测到未完成的安装，请稍后重试。',
        error=report.get('status') == 'blocked')
    return _EXIT_UPDATE_PENDING


def _stream_probe_target(argv):
    """查找本地标准流探针的输出路径；未启用时返回 None。

    Args:
        argv: 不含程序名的参数列表。

    Returns:
        str | None: 探针要写入的 JSON 路径。
    """
    for index, token in enumerate(argv):
        if token != STREAM_PROBE_ARG:
            continue
        if index + 1 < len(argv) and argv[index + 1]:
            return argv[index + 1]
        return None
    return None


def _stream_probe_payload():
    """采集标准流可用性与冻结状态，供本地诊断通道复核。

    Returns:
        dict: 各流是否可用（True 表示非 None）与是否运行在冻结包内。
    """
    return {
        'stdout': sys.stdout is not None,
        'stderr': sys.stderr is not None,
        'frozen': runtime.is_frozen(),
    }


def _write_stream_probe(target):
    """把标准流状态写入本地 JSON 文件，不依赖任何输出流。

    Args:
        target: 输出文件路径。

    Returns:
        int: 写入成功为 0，失败为非零。
    """
    try:
        Path(target).write_text(
            json.dumps(_stream_probe_payload(), ensure_ascii=False),
            encoding='utf-8')
    except OSError:
        return _EXIT_FAILED
    return 0


def _frontend_entry_readable():
    """检查打包前端入口在冻结与源码布局下均可读。

    Returns:
        bool: 入口文件存在且可读取时为 True。
    """
    entry_path = runtime.bundle_root() / 'frontend' / 'dist' / 'index.html'
    try:
        if not entry_path.is_file():
            return False
        with entry_path.open('rb'):
            return True
    except OSError:
        return False


def _update_helper_readable():
    """在内存中生成安装 Helper 并检查编码约定，不写盘也不启动进程。

    Returns:
        bool: 生成成功且字节以 UTF-8 BOM 开头、仅含 CRLF 换行时为 True。
    """
    try:
        if not generate_install_helper_ps1():
            return False
        content = render_install_helper()
    except Exception:
        return False
    return (
        isinstance(content, bytes)
        and content.startswith(b'\xef\xbb\xbf')
        and b'\r\n' in content
        and b'\n' not in content.replace(b'\r\n', b'')
    )


def _verify_update(arguments):
    """处理 GUI 内部自更新只读验证；未请求时返回 None。

    Args:
        arguments: 不含程序名的参数列表。

    Returns:
        int | None: 验证退出码；未请求验证时为 None。
    """
    if VERIFY_FLAG not in arguments:
        return None
    try:
        expected_sha256, expected_version = parse_verify_args(arguments)
    except ValueError:
        return _EXIT_FAILED
    code = verify_artifact(sys.executable, expected_sha256, expected_version)
    if code != EXIT_OK:
        return code
    if not _frontend_entry_readable():
        return _EXIT_RESOURCE_UNREADABLE
    if not _update_helper_readable():
        return _EXIT_RESOURCE_UNREADABLE
    return EXIT_OK


def _worker_mode(argv, environ):
    """判断是否应进入内部 worker 分流。

    Args:
        argv: 不含程序名的参数列表。
        environ: 环境变量映射。

    Returns:
        bool: 含内部模式参数或环境标记时为 True。
    """
    if WORKER_MODE_ARG in argv:
        return True
    value = environ.get(WORKER_MODE_ENV, '')
    return value != '' and value not in ('0', 'false', 'False')


def _parse_arguments(argv):
    """只接受 GUI 的 -c/--config，不自动创建配置文件。

    Args:
        argv: 不含程序名的参数列表。

    Returns:
        str | None: 用户指定的配置路径。

    Raises:
        _ArgumentError: 出现未知参数、重复配置或缺少取值。
    """
    config = None
    index = 0
    while index < len(argv):
        token = argv[index]
        if token in CONFIG_FLAGS:
            if index + 1 >= len(argv) or not argv[index + 1]:
                raise _ArgumentError('参数无效：-c/--config 需要一个配置路径')
            if config is not None:
                raise _ArgumentError('参数无效：配置文件只能指定一次')
            config = argv[index + 1]
            index += 2
            continue
        if token.startswith(CONFIG_PREFIX):
            value = token[len(CONFIG_PREFIX):]
            if not value:
                raise _ArgumentError('参数无效：-c/--config 需要一个配置路径')
            if config is not None:
                raise _ArgumentError('参数无效：配置文件只能指定一次')
            config = value
            index += 1
            continue
        raise _ArgumentError('参数无效：仅支持 -c/--config')
    return config


def _worker_entry(argv, worker_runner):
    """把内部模式参数交给 worker 入口，绝不导入 WebView。

    Args:
        argv: 不含程序名的参数列表。
        worker_runner: 测试注入的 worker 入口。

    Returns:
        int: worker 返回码；实现缺失或参数无效时返回非零。
    """
    if worker_runner is not None:
        return worker_runner(list(argv))
    try:
        worker = importlib.import_module('modules.webgui.worker')
    except ModuleNotFoundError:
        _write_stderr('内部 worker 模式尚未就绪\n')
        return _EXIT_WORKER_PENDING
    main = getattr(worker, 'main', None)
    if main is None:
        _write_stderr('内部 worker 模式尚未就绪\n')
        return _EXIT_WORKER_PENDING
    try:
        request_handle, result_handle = worker.parse_handles(list(argv))
    except ValueError:
        _write_stderr('内部 worker 参数无效\n')
        return _EXIT_USAGE
    return int(main(request_handle, result_handle))


def _open_document(config_path):
    """按用户参数读取配置；不自动创建缺失文件。

    Args:
        config_path: 用户指定的配置路径；None 表示新建空草稿。

    Returns:
        ConfigDocument: 读取或新建的文档。

    Raises:
        ConfigReadError: 指定文件不存在或无法读取。
    """
    if config_path is None:
        return new_document()
    program_dir = Path(get_program_directory())
    path = normalize_config_path(Path(config_path), program_dir=program_dir)
    if not path.is_file():
        raise ConfigReadError('配置文件不存在')
    return read_document(path)


def _preview_root():
    """创建本次运行专用的测试预览目录。

    Returns:
        Path: 位于临时目录下、不可与其他会话混用的预览目录。
    """
    base = Path(tempfile.gettempdir()) / '2RPM' / 'webgui-previews'
    base.mkdir(parents=True, exist_ok=True)
    session = base / secrets.token_hex(8)
    session.mkdir()
    return session


def _build_resources():
    """按生产约束构造资源边界，预览登记只能落在会话目录内。

    Returns:
        Resources: 绑定本次运行预览目录的资源对象。
    """
    return Resources(preview_root=_preview_root())


def _window_user32():
    """返回配置窗口枚举原型的 user32 句柄。

    Returns:
        ctypes.WinDLL: 配置了 EnumWindows/IsWindowVisible/GetWindowTextW
        原型的 user32。
    """
    user32 = ctypes.windll.user32
    user32.EnumWindows.argtypes = [_ENUM_PROC_TYPE, wintypes.LPARAM]
    user32.EnumWindows.restype = wintypes.BOOL
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextLengthW.restype = ctypes.c_int
    user32.GetWindowTextW.argtypes = [
        wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowTextW.restype = ctypes.c_int
    return user32


def _list_window_titles():
    """枚举顶层可见窗口的非空标题，作为生产窗口列表来源。

    Returns:
        list[str]: 可见窗口标题列表；系统枚举失败时抛出 OSError。

    Raises:
        OSError: EnumWindows 返回失败标志时抛出，由会话映射为
        windows_unavailable。
    """
    titles = []
    user32 = _window_user32()

    def _collect(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buffer = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buffer, length + 1)
        title = buffer.value
        if title and title.strip():
            titles.append(title)
        return True

    callback = _ENUM_PROC_TYPE(_collect)
    if not user32.EnumWindows(callback, 0):
        raise OSError('EnumWindows failed')
    return titles


def _open_directory(directory):
    """只打开已存在的目录，不创建目录也不读取内容。

    Args:
        directory: 目录路径。

    Returns:
        None

    Raises:
        OSError: 目录不存在或系统打开失败时抛出，由会话映射为
        open_failed。
    """
    path = Path(directory)
    if not path.is_dir():
        raise OSError('目录不存在')
    os.startfile(str(path))


def _open_url(url):
    """把已校验的外部链接交给系统默认浏览器。"""
    if not webbrowser.open(url):
        raise OSError('无法打开浏览器')


def _create_session(document, resources, test_worker=None, dialogs=None):
    """用与资源登记相同的会话目录创建图形会话。

    Args:
        document: 初始配置文档。
        resources: 已绑定预览根目录的资源对象。
        test_worker: 真实 worker 传输；测试可注入替身。
        dialogs: 生产原生选择器；缺失时文件与字段选择不可用。

    Returns:
        Session: 测试服务与预览登记共用同一会话目录。
    """
    return Session(
        document, program_dir=get_program_directory(),
        session_dir=resources.preview_root, test_worker=test_worker,
        dialogs=dialogs, directory_opener=_open_directory,
        url_opener=_open_url,
        window_lister=_list_window_titles)


def _run_gui(config_path):
    """组装会话、调度器、桥接与宿主，并在退出后回收 worker 与调度器。

    Args:
        config_path: 用户指定的配置路径。

    Returns:
        int: 进程返回码。
    """
    from modules.webgui.host import Host
    from modules.webgui.host import WindowDialogs
    from modules.webgui.worker_transport import WorkerTransport

    try:
        document = _open_document(config_path)
    except ConfigReadError:
        message = '无法读取配置文件，请检查路径与内容。'
        if sys.stderr is None:
            _native_fatal(message)
        else:
            _write_stderr(f'{message}\n')
        return _EXIT_FAILED
    resources = _build_resources()
    transport = WorkerTransport()
    dialogs = WindowDialogs()
    try:
        session = _create_session(document, resources, transport, dialogs)
        dispatcher = Dispatcher(session)
        transport.on_reaped = dispatcher.post
        dialogs.bind(session, dispatcher.post)
        bridge = Bridge(dispatcher, resources)
        try:
            started = Host(session, resources).run(bridge)
        finally:
            transport.close()
            dispatcher.close()
    finally:
        shutil.rmtree(resources.preview_root, ignore_errors=True)
    return 0 if started is not False else _EXIT_FAILED


def main(argv=None, *, environ=None, worker_runner=None, fatal_reporter=None):
    """GUI 主入口：先处理自更新只读验证，再分流 worker，最后启动窗口。

    Args:
        argv: 不含程序名的参数列表；None 时读取 sys.argv。
        environ: 环境变量映射；None 时读取 os.environ。
        worker_runner: 测试注入的 worker 入口。
        fatal_reporter: 测试注入的顶层异常提示入口。

    Returns:
        int: 进程返回码。
    """
    try:
        return _main(
            argv, environ=environ, worker_runner=worker_runner)
    except Exception:
        if fatal_reporter is not None:
            try:
                fatal_reporter(_FATAL_TEXT)
            except Exception:
                _write_stderr(f'{_FATAL_TEXT}\n')
        else:
            _native_fatal(_FATAL_TEXT)
        return _EXIT_FAILED


def _main(argv, *, environ, worker_runner):
    """执行启动分流；未处理异常由 main 统一转为原生提示。"""
    arguments = list(sys.argv[1:] if argv is None else argv)
    environment = os.environ if environ is None else environ
    verify_code = _verify_update(arguments)
    if verify_code is not None:
        return verify_code
    try:
        recover_id = _recover_target(arguments)
    except _ArgumentError as error:
        _write_stderr(f'{error}\n')
        return _EXIT_USAGE
    if recover_id is not None:
        return _recover_installation(recover_id)
    probe_target = _stream_probe_target(arguments)
    if probe_target is not None:
        return _write_stream_probe(probe_target)
    if _worker_mode(arguments, environment):
        return _worker_entry(arguments, worker_runner)
    try:
        config_path = _parse_arguments(arguments)
    except _ArgumentError as error:
        _write_stderr(f'{error}\n')
        return _EXIT_USAGE
    pending_code = _startup_install_gate()
    if pending_code is not None:
        return pending_code
    return _run_gui(config_path)
