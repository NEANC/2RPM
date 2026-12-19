#!/usr/bin/env python3
# -_- coding: utf-8 -_-
"""pywebview 原生宿主：固定 EdgeChromium、系统装饰与统一关闭事务。"""

import ctypes
import importlib
import importlib.metadata
import threading
import time
import webbrowser
from ctypes import wintypes

from modules.webgui.contracts import DocumentKey
from modules.webgui.transactions import DialogCompleted

TITLE = '2RPM 配置'
GUI = 'edgechromium'
STARTUP_TIMEOUT = 30.0

CONTENT_WIDTH = 900
CONTENT_HEIGHT = 680
STATUS_BAR_HEIGHT = 32
MIN_WIDTH = 480
MIN_HEIGHT = 360

WEBVIEW2_DOWNLOAD_URL = (
    'https://developer.microsoft.com/microsoft-edge/webview2/')
WEBVIEW2_CLIENT_GUID = '{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}'
WEBVIEW2_CLIENT_KEYS = (
    WEBVIEW2_CLIENT_GUID,
    '{2CD8A007-E189-409D-A2C8-9AF4EF3C72AA}',
    '{0D50BFEC-CD6A-4F9A-964C-C7416E3ACB10}',
    '{65C35B14-6C1D-4122-AC46-7148CC9D6497}',
)
NET_FRAMEWORK_KEY = r'SOFTWARE\Microsoft\NET Framework Setup\NDP\v4\Full'
NET_FRAMEWORK_RELEASE_MIN = 394802
WEBVIEW2_MIN_BUILD = '86.0.622.0'
EXPECTED_WEBVIEW_VERSION = '6.2.1'

MB_OK = 0x00000000
MB_OKCANCEL = 0x00000001
MB_ICONERROR = 0x00000010
MB_ICONWARNING = 0x00000030
IDOK = 1

_WS_OVERLAPPEDWINDOW = 0x00CF0000
_SPI_GETWORKAREA = 0x0030

_DARK_BACKGROUND = '#181C23'
_LIGHT_BACKGROUND = '#F2F5F9'

_WEBVIEW2_TEXT = (
    '未检测到 Microsoft Edge WebView2 运行时。\n\n'
    '请安装 WebView2 后重新打开 2RPM 配置界面。\n\n'
    '点击“确定”打开官方下载页面，点击“取消”退出。'
)

_RENDERER_TEXT = (
    '当前系统未能启用 EdgeChromium 渲染器，界面已停止启动。\n\n'
    '请安装或修复 Microsoft Edge WebView2 运行时后重试。'
)

_NAVIGATION_TEXT = (
    '无法建立本地导航保护，界面已停止启动。\n\n'
    '请检查系统环境后重试。'
)

_VERSION_TEXT = (
    '当前 pywebview 版本与锁定版本 6.2.1 不一致，界面已停止启动。\n\n'
    '请使用锁定的依赖重新安装后重试。'
)


def _installed_webview_version():
    """读取已安装的 pywebview 版本，兼容冻结包缺少发行元数据。

    Returns:
        str: 版本字符串；无法读取时为空字符串。
    """
    try:
        from webview._version import __version__
        if __version__:
            return __version__
    except Exception:
        pass
    try:
        return importlib.metadata.version('pywebview')
    except Exception:
        return ''


def _is_new_version(current_version, new_version):
    """按 pywebview 6.2.1 的逐段比较语义判断版本是否达到门槛。

    Args:
        current_version: 最低版本字符串，例如 ``86.0.622.0``。
        new_version: 待检查版本字符串。

    Returns:
        bool: 待检查版本不低于最低版本时为 True。
    """
    new_range = str(new_version).split('.')
    current_range = str(current_version).split('.')
    for index, _ in enumerate(new_range):
        if len(current_range) > index:
            try:
                return int(new_range[index]) >= int(current_range[index])
            except ValueError:
                return False
    return False


def _is_supported_webview2(net_release, builds):
    """按 pywebview 的 .NET 与 WebView2 门槛判断 Chromium 可用性。

    Args:
        net_release: .NET Framework 4.x 的 Release 值。
        builds: 各安装通道读到的 WebView2 版本字符串。

    Returns:
        bool: .NET ≥4.6.2 且任一 WebView2 ≥86 时为 True。
    """
    try:
        release = int(net_release)
    except (TypeError, ValueError):
        return False
    if release < NET_FRAMEWORK_RELEASE_MIN:
        return False
    return any(
        _is_new_version(WEBVIEW2_MIN_BUILD, build) for build in builds)


def _registry_builds(winreg):
    """读取全部 WebView2 安装通道的版本号。

    Args:
        winreg: Windows 注册表模块。

    Returns:
        list[str]: 读到的版本字符串。
    """
    builds = []
    locations = (
        (winreg.HKEY_CURRENT_USER, r'SOFTWARE\Microsoft\EdgeUpdate\Clients'),
        (winreg.HKEY_LOCAL_MACHINE, r'SOFTWARE\Microsoft\EdgeUpdate\Clients'),
        (winreg.HKEY_LOCAL_MACHINE,
         r'SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients'),
    )
    for key in WEBVIEW2_CLIENT_KEYS:
        for hive, prefix in locations:
            try:
                with winreg.OpenKey(hive, rf'{prefix}\{key}') as handle:
                    version, _ = winreg.QueryValueEx(handle, 'pv')
            except OSError:
                continue
            builds.append(str(version))
    return builds


def webview2_installed(webview_module=None):
    """检查系统是否满足 EdgeChromium 启动条件。

    判定与 pywebview 的 Chromium 判定一致：先看显式运行时路径，再要求
    .NET Framework ≥4.6.2 且 WebView2 ≥86，避免自检通过后静默回退。

    Args:
        webview_module: 已导入的 pywebview 模块，用于读取运行时路径设置。

    Returns:
        bool: 满足 EdgeChromium 启动条件时为 True。
    """
    settings = (
        getattr(webview_module, 'settings', None)
        if webview_module else None)
    try:
        if settings is not None and settings.get('WEBVIEW2_RUNTIME_PATH'):
            return True
    except Exception:
        pass
    try:
        import winreg
    except ImportError:
        return False
    try:
        net_key = winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE, NET_FRAMEWORK_KEY)
        with net_key:
            release, _ = winreg.QueryValueEx(net_key, 'Release')
    except OSError:
        return False
    return _is_supported_webview2(release, _registry_builds(winreg))


def _user32():
    """返回配置了常用原型的 user32，失败时抛出 OSError。

    Returns:
        ctypes.WinDLL: user32 句柄。
    """
    user32 = ctypes.windll.user32
    user32.AdjustWindowRectEx.argtypes = [
        ctypes.POINTER(wintypes.RECT), wintypes.DWORD, wintypes.BOOL,
        wintypes.DWORD]
    user32.AdjustWindowRectEx.restype = wintypes.BOOL
    user32.SystemParametersInfoW.argtypes = [
        wintypes.UINT, wintypes.UINT, ctypes.c_void_p, wintypes.UINT]
    user32.SystemParametersInfoW.restype = wintypes.BOOL
    return user32


def native_message_box(text, caption, style):
    """用系统 MessageBoxW 显示不依赖 WebView 的原生提示。

    Args:
        text: 提示正文。
        caption: 标题。
        style: MessageBox 按钮与图标组合。

    Returns:
        int: 用户选择的按钮 ID。
    """
    user32 = ctypes.windll.user32
    user32.MessageBoxW.argtypes = [
        wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.UINT]
    user32.MessageBoxW.restype = ctypes.c_int
    return user32.MessageBoxW(None, text, caption, style)


def _system_work_area():
    """返回主显示器可用工作区尺寸。

    Returns:
        tuple[int, int] | None: 宽高；查询失败时为 None。
    """
    try:
        rect = wintypes.RECT()
        if not _user32().SystemParametersInfoW(
                _SPI_GETWORKAREA, 0, ctypes.byref(rect), 0):
            return None
        return rect.right - rect.left, rect.bottom - rect.top
    except Exception:
        return None


def _frame_size(client_width, client_height):
    """按可缩放系统外框计算目标外框尺寸。

    pywebview 的 width/height 写入 WinForms 的 Form.Size，即外框尺寸。

    Args:
        client_width: 期望客户区宽度。
        client_height: 期望客户区高度。

    Returns:
        tuple[int, int]: 含标题栏与边框的外框尺寸。
    """
    rect = wintypes.RECT(0, 0, client_width, client_height)
    try:
        if not _user32().AdjustWindowRectEx(
                ctypes.byref(rect), _WS_OVERLAPPEDWINDOW, False, 0):
            raise OSError('AdjustWindowRectEx failed')
        return rect.right - rect.left, rect.bottom - rect.top
    except Exception:
        return client_width + 16, client_height + 39


_YAML_DIALOG_FILTERS = (
    '配置文件 (*.yaml;*.yml)',
    '所有文件 (*.*)',
)


def _dialog_spec(webview_module, purpose):
    """按用途返回对话框类型与文件过滤器。

    Args:
        webview_module: pywebview 模块对象，提供 FileDialog 枚举。
        purpose: 选择器用途。

    Returns:
        tuple: (对话框类型, 文件过滤器元组)。
    """
    file_dialog = webview_module.FileDialog
    if purpose == 'open':
        return file_dialog.OPEN, _YAML_DIALOG_FILTERS
    if purpose == 'save_as':
        return file_dialog.SAVE, _YAML_DIALOG_FILTERS
    if purpose == 'new':
        return file_dialog.SAVE, _YAML_DIALOG_FILTERS
    if purpose == 'file':
        return file_dialog.OPEN, ()
    if purpose == 'directory':
        return file_dialog.FOLDER, ()
    return file_dialog.OPEN, ()


def _single_selection(value):
    """把 pywebview 6.2.1 的路径元组解包为单路径字符串。

    Args:
        value: create_file_dialog 的返回值。

    Returns:
        object | None: 单元素序列的首个元素；空序列或 None 时返回 None。
    """
    if isinstance(value, (tuple, list)):
        if not value:
            return None
        return value[0]
    return value


def _marshal_to_ui(window, callback):
    """通过 WinForms Invoke 把回调调度到窗口 UI 线程。

    Args:
        window: 原生窗口对象。
        callback: 在 UI 线程执行的回调。

    Raises:
        RuntimeError: 原生窗口或 Invoke 不可用。
    """
    native = getattr(window, 'native', None)
    invoke = getattr(native, 'Invoke', None)
    if invoke is None:
        raise RuntimeError('缺少原生 UI 调度入口')
    from System import Action
    invoke(Action(callback))


class WindowDialogs:
    """生产原生选择器：打开系统对话框并把结果投递回调度器。

    从会话只读快照取得当前事务或测试准备身份，身份与所选路径都由
    原生对话框产生，网页不能指定任意路径。对话框在独立线程打开，
    避免阻塞消费者线程；完成后把 DialogCompleted 投递到调度器。
    """

    def __init__(self, webview_module=None):
        self._webview_module = webview_module
        self._session = None
        self._poster = None

    def bind(self, session, poster):
        """绑定会话与事件投递入口，供入口完成组装后接线。

        Args:
            session: 会话对象。
            poster: 把 DialogCompleted 投递回调度器的可调用对象。
        """
        self._session = session
        self._poster = poster

    def request(self, purpose, field=None):
        """打开原生选择器并异步投递完成事件。

        Args:
            purpose: 选择器用途，例如 save_as、open 或 new。
            field: 可选字段选择上下文；非 None 时从会话挂起
                读取字段选择身份并区分失败与取消。
        """
        identity = self._dialog_identity(field)
        if identity is None or self._poster is None:
            return
        transaction_id, document, revision = identity
        threading.Thread(
            target=self._open_and_post,
            args=(purpose, transaction_id, document, revision, field),
            name='webgui-dialog', daemon=True).start()

    def choose(self, purpose):
        """同步打开原生选择器并返回所选路径。

        Args:
            purpose: 选择器用途，例如 file 或 directory。

        Returns:
            object | None: 所选路径；取消或不可用时为 None。
        """
        try:
            selection, _failed = self._open_with_status(purpose)
            return selection
        except Exception:
            return None

    def _open_and_post(self, purpose, transaction_id, document, revision,
                       field=None):
        """在对话框线程打开选择器并投递完成事件。

        Args:
            purpose: 选择器用途。
            transaction_id: 事务或测试准备标识。
            document: 文档身份。
            revision: 修订号。
            field: 可选字段选择上下文。
        """
        try:
            selection, failed = self._open_with_status(purpose)
        except Exception:
            selection, failed = None, True
        self._poster(DialogCompleted(
            transaction_id, document, revision, selection, failed=failed))

    def _dialog_identity(self, field):
        """读取当前对话框应归属的事务或字段选择身份。

        文件与测试事务的身份、修订都取自状态快照的固定配对，
        不混合当前动态身份，保证事件在消费时能正确比对。

        Args:
            field: 字段选择上下文；None 表示文件或测试事务。

        Returns:
            tuple | None: (transaction_id, document, revision)；
            字段选择无挂起、且既无事务也无等待路径的测试准备时为 None。
        """
        session = self._session
        if session is None:
            return None
        if field is not None:
            return session.field_pick_identity()
        state = session.state_view()
        transaction = state.transaction
        if transaction is not None:
            document = self._snapshot_document(transaction.get('document'))
            if document is None:
                return None
            return (transaction['id'], document,
                    transaction['revision'])
        test = state.test
        if (test is not None and test.get('phase') == 'awaiting_path'
                and test.get('transaction_id')):
            document = self._snapshot_document(test.get('document'))
            if document is None:
                return None
            return (test['transaction_id'], document,
                    test['revision'])
        return None

    def _snapshot_document(self, document):
        """把状态快照里的文档身份字典还原为文档身份对象。

        Args:
            document: 状态快照中的 document 字段。

        Returns:
            DocumentKey | None: 文档身份；快照缺身份时为空。
        """
        if document is None:
            return None
        return DocumentKey(document['document_id'], document['generation'])

    def _open_with_status(self, purpose):
        """在 UI 线程打开原生选择器并返回路径与可用状态。

        Args:
            purpose: 选择器用途。

        Returns:
            tuple: (所选单路径, 是否失败)；没有窗口或调度失败时失败为 True。
        """
        window = self._current_window()
        if window is None:
            return None, True
        dialog_type, file_types = _dialog_spec(self._webview(), purpose)
        outcome = {}

        def show():
            outcome['value'] = window.create_file_dialog(
                dialog_type, file_types=file_types)

        try:
            _marshal_to_ui(window, show)
        except Exception:
            return None, True
        return _single_selection(outcome.get('value')), False

    def _current_window(self):
        """返回当前唯一窗口；没有窗口或读取失败时为 None。

        Returns:
            object | None: pywebview 窗口对象。
        """
        try:
            windows = self._webview().windows
        except Exception:
            return None
        if not windows:
            return None
        return windows[0]

    def _webview(self):
        """返回注入的 pywebview 模块，缺失时惰性导入真实模块。

        Returns:
            module: pywebview 模块对象。
        """
        if self._webview_module is None:
            import webview
            self._webview_module = webview
        return self._webview_module


class Host:
    """固定 EdgeChromium 的原生窗口壳，关闭流程统一交给会话事务。"""

    def __init__(self, session, resources, *, webview_module=None,
                 webview2_probe=None, message_box=None, open_url=None,
                 work_area=None, watcher_interval=0.1):
        self._session = session
        self._resources = resources
        self._webview_module = webview_module
        self._webview2_probe = webview2_probe
        self._message_box = (
            message_box if message_box is not None else native_message_box)
        self._open_url = (
            open_url if open_url is not None else webbrowser.open)
        self._work_area = work_area
        self._watcher_interval = watcher_interval
        self._bridge = None
        self._window = None
        self._title_theme = None
        self._watcher_stop = None
        self._navigation_guarded = False
        self._force_closing = False
        self._close_requested = threading.Event()
        self._startup_ready = threading.Event()
        self._startup_error = None

    def run(self, bridge):
        """启动原生窗口并运行 GUI 事件循环。

        Args:
            bridge: 唯一暴露给网页的受限桥接。
        """
        self._bridge = bridge
        self._navigation_guarded = False
        self._force_closing = False
        self._close_requested.clear()
        self._startup_ready.clear()
        self._startup_error = None
        try:
            webview = (
                self._webview_module
                or importlib.import_module('webview'))
        except Exception:
            self._report_failure(None)
            return False
        self._webview_module = webview
        if _installed_webview_version() != EXPECTED_WEBVIEW_VERSION:
            self._show_version_mismatch()
            return False
        if not self._webview2_available():
            self._show_webview2_guide()
            return False
        try:
            self._resources.start()
            width, height = self._window_size()
            window = webview.create_window(
                TITLE,
                url=self._resources.index_url(),
                js_api=None,
                width=width,
                height=height,
                min_size=(min(MIN_WIDTH, width), min(MIN_HEIGHT, height)),
                resizable=True,
                frameless=False,
                confirm_close=False,
                background_color=self._background_color(),
            )
        except Exception as error:
            self._resources.stop()
            self._report_failure(error)
            return False
        self._window = window
        window.events.closing += self._on_closing
        window.events.before_show += self._on_before_show
        window.events.before_load += self._on_before_load
        window.events.loaded += self._on_loaded
        self._watcher_stop = threading.Event()
        watcher = threading.Thread(
            target=self._watch_exit, name='webgui-exit', daemon=True)
        watcher.start()
        try:
            webview.start(
                gui=GUI, debug=False, http_server=False, private_mode=True)
        except Exception as error:
            self._report_failure(error)
            return False
        finally:
            self._watcher_stop.set()
            watcher.join(timeout=1.0)
            self._window = None
            self._resources.stop()
        return not self._force_closing

    def request_close(self):
        """让系统关闭入口进入同一 close 事务。

        Returns:
            bool: 允许关闭窗口时为 True；需保留窗口时为 False。
        """
        if self._is_exiting():
            return True
        self._close_requested.set()
        return False

    def _on_closing(self):
        """系统关闭按钮、WM_CLOSE 与 Alt+F4 共用的取消判定。

        Returns:
            bool: False 取消系统关闭，True 放行销毁窗口。
        """
        if self._force_closing:
            return True
        return self.request_close()

    def _on_before_show(self):
        """在原生 UI 线程订阅 WebView2 初始化结果。"""
        try:
            self._window.native.webview.CoreWebView2InitializationCompleted += (
                self._on_webview_initialized)
        except Exception as error:
            self._startup_error = f'WebView2 初始化监控失败：{error}'

    def _on_webview_initialized(self, sender, args):
        """把异步失败交给后台监视线程，避免在原生回调中销毁控件。"""
        if not args.IsSuccess:
            self._startup_error = (
                f'WebView2 初始化失败：{args.InitializationException}\n\n'
                '请检查沙盒权限或修复 WebView2 运行时后重试。')

    def _on_before_load(self, window=None):
        """在 pywebview 注入桥接之前校验原生当前地址与导航守卫。"""
        target = window if window is not None else self._window
        if target is None:
            return
        try:
            if not self._renderer_is_edgechromium():
                self._abort_startup(target, _RENDERER_TEXT)
                return
            core = target.native.webview.CoreWebView2
            if not self._is_internal_url(str(core.Source)):
                self._abort_startup(target, _NAVIGATION_TEXT)
                return
            if not self._guard_navigation(target):
                self._abort_startup(target, _NAVIGATION_TEXT)
                return
            target._js_api = self._bridge
        except Exception:
            self._abort_startup(target, _NAVIGATION_TEXT)

    def _on_loaded(self, window=None):
        """把渲染器与导航校验调度到 UI 线程执行。

        pywebview 的 loaded 回调运行在后台线程；直接访问 WinForms 控件或
        CoreWebView2 事件会跨线程操作 COM。这里统一经 native.Invoke 回到
        UI 线程，调度失败仍按 fail-closed 处理。

        Args:
            window: pywebview 传入的窗口对象；缺失时使用当前窗口。
        """
        target = window if window is not None else self._window
        if target is None:
            return
        outcome = {'ok': False, 'reason': 'navigation'}

        def verify():
            if not self._renderer_is_edgechromium():
                outcome['reason'] = 'renderer'
                return
            if not self._guard_navigation(target):
                return
            self._apply_title_theme(target)
            outcome['ok'] = True

        try:
            self._marshal_to_ui(target, verify)
        except Exception:
            outcome['reason'] = 'navigation'
        if outcome['ok']:
            if target.events._pywebviewready.is_set():
                self._startup_ready.set()
            return
        if outcome['reason'] == 'renderer':
            self._abort_startup(target, _RENDERER_TEXT)
            return
        self._abort_startup(target, _NAVIGATION_TEXT)

    def _marshal_to_ui(self, window, callback):
        """通过 WinForms Invoke 把回调调度到窗口 UI 线程。

        Args:
            window: 原生窗口对象。
            callback: 在 UI 线程执行的回调。

        Raises:
            RuntimeError: 原生窗口或 Invoke 不可用。
        """
        native = getattr(window, 'native', None)
        invoke = getattr(native, 'Invoke', None)
        if invoke is None:
            raise RuntimeError('缺少原生 UI 调度入口')
        from System import Action
        invoke(Action(callback))

    def _renderer_is_edgechromium(self):
        """确认 pywebview 实际选择的是 EdgeChromium 渲染器。

        pywebview 在 Windows 上会因 WebView2 不可用而静默选择 MSHTML，
        仅传 ``gui='edgechromium'`` 不能保证渲染器。

        Returns:
            bool: 实际渲染器为 edgechromium 时为 True。
        """
        return getattr(
            self._webview_module, 'renderer', None) == GUI

    def _abort_startup(self, window, text):
        """显示原生提示并销毁窗口，避免以降级状态继续运行。

        Args:
            window: 原生窗口对象。
            text: 原生提示正文。
        """
        if self._force_closing:
            return
        self._force_closing = True
        self._message_box(text, TITLE, MB_OK | MB_ICONERROR)
        try:
            window.destroy()
        except Exception:
            pass
        self._window = None

    def _guard_navigation(self, window):
        """订阅 WebView2 导航事件；无法建立时返回 False。

        pywebview 6.2.1 没有公开可取消的导航事件；这里通过锁定版本的
        原生控件附加处理器。订阅失败必须失败关闭，避免远程页面带着
        桥接导航。

        Args:
            window: 原生窗口对象。

        Returns:
            bool: 成功建立本地导航守卫时为 True。
        """
        if self._navigation_guarded:
            return True
        try:
            core = window.native.webview.CoreWebView2
            core.NavigationStarting += self._on_navigation_starting
        except Exception:
            return False
        self._navigation_guarded = True
        return True

    def _on_navigation_starting(self, sender, args):
        """取消离开本地入口的顶层导航，http/https 外链交给系统浏览器。

        Args:
            sender: .NET 事件源。
            args: 含 Uri 与 Cancel 的导航事件参数。
        """
        try:
            uri = str(args.Uri)
        except Exception:
            return
        if self._is_internal_url(uri):
            return
        try:
            args.Cancel = True
        except Exception:
            return
        open_external = getattr(self._resources, 'open_external', None)
        if open_external is not None:
            open_external(uri)

    def _is_internal_url(self, url):
        """判断地址是否仍位于本窗口的静态资源前缀内。

        Args:
            url: 待检查地址。

        Returns:
            bool: 位于本地静态入口内时为 True。
        """
        try:
            base = self._resources.index_url()
        except Exception:
            return False
        return isinstance(url, str) and url.startswith(base)

    def _watch_exit(self):
        """在事务确认完成后销毁窗口，避免网页拥有窗口控制能力。"""
        deadline = time.monotonic() + STARTUP_TIMEOUT
        while not self._watcher_stop.wait(self._watcher_interval):
            window = self._window
            if window is None:
                return
            if not self._startup_ready.is_set():
                error = self._startup_error
                if error is None and time.monotonic() >= deadline:
                    error = 'WebView2 界面启动超时，请检查沙盒权限或系统环境后重试。'
                if error is not None:
                    self._abort_startup(window, error)
                    return
            elif self._title_theme != self._current_theme():
                try:
                    self._marshal_to_ui(window, lambda: self._apply_title_theme(window))
                except Exception:
                    # 关闭期间句柄可能已经释放，继续处理退出请求。
                    self._title_theme = self._current_theme()
            if self._check_exit(window):
                return

    def _check_exit(self, window):
        """检查会话是否已请求退出，是则销毁窗口。

        Args:
            window: 原生窗口对象。

        Returns:
            bool: 已请求退出时为 True。
        """
        if not self._is_exiting():
            if self._startup_ready.is_set() and self._close_requested.is_set():
                self._close_requested.clear()
                try:
                    window.evaluate_js(
                        "window.dispatchEvent(new Event('2rpm-close-requested'))")
                except Exception:
                    pass
            return False
        try:
            window.destroy()
        except Exception:
            return True
        return True

    def _is_exiting(self):
        """返回会话是否已完成全部退出确认。

        Returns:
            bool: 已请求宿主退出时为 True。
        """
        return bool(getattr(self._session, 'exit_requested', False))

    def _webview2_available(self):
        """执行可注入的 WebView2 探测。

        Returns:
            bool: 已安装时为 True。
        """
        probe = self._webview2_probe
        if probe is None:
            probe = lambda: webview2_installed(self._webview_module)
        try:
            return bool(probe())
        except Exception:
            return False

    def _show_webview2_guide(self):
        """显示原生安装指引，只在用户确认后打开官方页面。"""
        if self._message_box(
                _WEBVIEW2_TEXT, TITLE, MB_OKCANCEL | MB_ICONWARNING) != IDOK:
            return
        try:
            self._open_url(WEBVIEW2_DOWNLOAD_URL)
        except Exception:
            return

    def _show_version_mismatch(self):
        """提示 pywebview 版本与锁不一致，不误报 WebView2 缺失。"""
        self._message_box(_VERSION_TEXT, TITLE, MB_OK | MB_ICONERROR)

    def _report_failure(self, error):
        """把启动失败转为安全原生提示，不展示异常栈。

        Args:
            error: 启动阶段异常；资源导入失败时为 None。
        """
        message = str(error).lower() if error is not None else ''
        if message and ('webview2' in message or 'edgechromium' in message):
            self._show_webview2_guide()
            return
        self._message_box(
            '界面初始化失败，请检查系统环境后重试。',
            TITLE, MB_OK | MB_ICONERROR)

    def _window_size(self):
        """计算适配当前工作区的外框尺寸。

        Returns:
            tuple[int, int]: 传给 pywebview 的外框宽高。
        """
        width, height = _frame_size(
            CONTENT_WIDTH, CONTENT_HEIGHT + STATUS_BAR_HEIGHT)
        work = self._work_area
        if work is None:
            work = _system_work_area()
        if work is not None:
            width = min(width, work[0])
            height = min(height, work[1])
        return max(width, 1), max(height, 1)

    def _current_theme(self):
        """读取与页面一致的会话主题。"""
        return self._session.effective_theme

    def _background_color(self):
        """按偏好返回窗口加载前的背景色。

        Returns:
            str: 十六进制颜色。
        """
        theme = self._current_theme()
        if theme == 'dark':
            return _DARK_BACKGROUND
        return _LIGHT_BACKGROUND

    def _apply_title_theme(self, window):
        """尽力匹配标题栏明暗；没有原生句柄或调用失败时静默保留。

        Args:
            window: 原生窗口对象。
        """
        theme = self._current_theme()
        self._title_theme = theme
        if theme not in ('dark', 'light'):
            return
        try:
            hwnd = int(window.native.Handle.ToInt32())
        except Exception:
            return
        try:
            dark = ctypes.c_int(1 if theme == 'dark' else 0)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(
                hwnd, 20, ctypes.byref(dark), ctypes.sizeof(dark))
        except Exception:
            return
