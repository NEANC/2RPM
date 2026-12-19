#!/usr/bin/env python3
# -_- coding: utf-8 -_-
"""原生宿主边界测试：启动分流、固定渲染器、原生装饰与统一关闭事务。"""

import json
import sys
import threading
import types

import pytest

from modules.config_document import new_document
from modules.webgui import entry
from modules.webgui import host as host_module
from modules.webgui.bridge import Bridge
from modules.webgui.contracts import document_key_to_dict
from modules.webgui.dispatcher import Dispatcher
from modules.webgui.host import WEBVIEW2_DOWNLOAD_URL
from modules.webgui.host import Host

DOCUMENT = {'document_id': 'a' * 32, 'generation': 1}


@pytest.fixture(autouse=True)
def fake_system(monkeypatch):
    """以可调用的 Action 替身隔离 UI 线程委托创建。"""
    module = types.ModuleType('System')
    module.Action = lambda callback: callback
    monkeypatch.setitem(sys.modules, 'System', module)
    return module


class FakeEvent:
    """记录事件处理器的可调用替身。"""

    def __init__(self):
        self.handlers = []

    def __iadd__(self, handler):
        self.handlers.append(handler)
        return self


class FakeNavigationStarting:
    """记录或拒绝导航事件订阅的原生事件替身。"""

    def __init__(self, failure=None):
        self.failure = failure
        self.handlers = []

    def __iadd__(self, handler):
        if self.failure is not None:
            raise self.failure
        self.handlers.append(handler)
        return self


class FakeNative:
    """暴露 pywebview 6.2.1 原生控件结构的窗口替身。"""

    def __init__(self, failure=None, invoke_failure=None):
        core = types.SimpleNamespace(
            NavigationStarting=FakeNavigationStarting(failure),
            Source='http://127.0.0.1:1234/')
        self.webview = types.SimpleNamespace(
            CoreWebView2=core,
            CoreWebView2InitializationCompleted=FakeEvent())
        self.Handle = types.SimpleNamespace(ToInt32=lambda: 0)
        self.invoked = 0
        self.invoke_failure = invoke_failure

    def Invoke(self, action):
        self.invoked += 1
        if self.invoke_failure is not None:
            raise self.invoke_failure
        action()


_DEFAULT_NATIVE = object()


class FakeWindow:
    """记录销毁次数与事件接线的窗口替身。"""

    def __init__(self, native=_DEFAULT_NATIVE):
        self.events = types.SimpleNamespace(
            closing=FakeEvent(), loaded=FakeEvent(), before_load=FakeEvent(),
            before_show=FakeEvent(), _pywebviewready=threading.Event())
        self.events._pywebviewready.set()
        self.native = FakeNative() if native is _DEFAULT_NATIVE else native
        self.destroyed = 0
        self._js_api = None

    def destroy(self):
        self.destroyed += 1

    def evaluate_js(self, script):
        self.scripts.append(script)


class FakeWebview:
    """记录建窗与启动参数、可注入启动失败的 pywebview 替身。"""

    def __init__(self, failure=None, renderer='edgechromium',
                 native=_DEFAULT_NATIVE):
        self.window = FakeWindow(native)
        self.renderer = renderer
        self.create_calls = []
        self.start_calls = []
        self.failure = failure

    def create_window(self, *args, **kwargs):
        self.create_calls.append((args, kwargs))
        self.window._js_api = kwargs.get('js_api')
        return self.window

    def start(self, **kwargs):
        self.start_calls.append(kwargs)
        if self.failure is not None:
            raise self.failure


class FakeBridge:
    """以固定回复驱动关闭事务的桥接替身。"""

    def __init__(self, code='confirmation_required'):
        self.code = code
        self.commands = []
        self.transaction = None

    def poll(self, after_version=0):
        return {
            'state_version': 1,
            'state': {
                'document': dict(DOCUMENT),
                'acknowledged_seq': 0,
                'transaction': self.transaction,
            },
        }

    def dispatch(self, command):
        self.commands.append(command)
        self.transaction = {
            'id': 'transaction-1',
            'kind': 'close',
            'phase': 'awaiting_choice',
        }
        return {
            'request_id': command['request_id'],
            'status': 'ok',
            'code': self.code,
            'state': self.poll()['state'],
        }


class FakeSession:
    """只提供宿主所需的偏好与退出标记。"""

    def __init__(self, theme='system'):
        self.exit_requested = False
        self.preferences = types.SimpleNamespace(theme=theme)
        self.effective_theme = theme


class FakeResources:
    """记录静态服务启动与停止的替身。"""

    def __init__(self, index='http://127.0.0.1:1234/'):
        self.started = 0
        self.stopped = 0
        self.index = index
        self.opened = []

    def start(self):
        self.started += 1

    def index_url(self):
        return self.index

    def stop(self):
        self.stopped += 1

    def open_external(self, url):
        self.opened.append(url)
        return url.startswith(('http://', 'https://'))


class FakeDispatcher:
    """供真实 Bridge 使用的只读调度器替身。"""

    def __init__(self):
        self.submitted = []
        self.polled = []
        self.state = {
            'document': dict(DOCUMENT),
            'acknowledged_seq': 0,
            'transaction': None,
        }

    def dispatch(self, command):
        self.submitted.append(command)
        return {
            'request_id': command['request_id'],
            'status': 'ok',
            'code': 'accepted',
            'state': self.state,
        }

    def poll(self, after_version):
        self.polled.append(after_version)
        return {'state_version': 1, 'state': self.state}


def _host(webview, **kwargs):
    """按测试默认值构建宿主，避免触碰真实 WebView2 探测。"""
    kwargs.setdefault('webview2_probe', lambda: True)
    return Host(
        FakeSession(), FakeResources(), webview_module=webview, **kwargs)


@pytest.mark.parametrize('outcome', ['failure', 'timeout', 'initialized', 'loaded'])
def test_startup_lifecycle(monkeypatch, outcome):
    """初始化失败和加载超时须退出，完整加载后不得误超时。"""
    monkeypatch.setattr(host_module, 'STARTUP_TIMEOUT', 0.03, raising=False)
    fake = FakeWebview()
    messages = []
    closed = threading.Event()
    host = _host(
        fake, watcher_interval=0.001,
        message_box=lambda text, *_: messages.append(text))
    bridge = FakeBridge()

    def destroy():
        """模拟事件循环因窗口关闭而退出。"""
        assert host._on_closing() is True
        fake.window.destroyed += 1
        closed.set()

    def start(**kwargs):
        """按原生事件顺序发送结果，不向 start 抛出异步异常。"""
        for callback in fake.window.events.before_show.handlers:
            callback()
        if outcome != 'timeout':
            args = types.SimpleNamespace(
                IsSuccess=outcome != 'failure',
                InitializationException=RuntimeError('sandbox denied'))
            for callback in (
                    fake.window.native.webview
                    .CoreWebView2InitializationCompleted.handlers):
                callback(None, args)
        if outcome == 'loaded':
            for callback in fake.window.events.before_load.handlers:
                callback()
            for callback in fake.window.events.loaded.handlers:
                callback()
            assert not closed.wait(0.1)
        else:
            assert closed.wait(1), '启动失败后仍未关闭白屏窗口'

    fake.window.destroy = destroy
    fake.start = start
    result = host.run(bridge)

    assert result is (outcome == 'loaded')
    assert host._resources.stopped == 1
    assert host._window is None
    if outcome == 'loaded':
        assert messages == []
        assert fake.window._js_api is bridge
        assert fake.window.destroyed == 0
    else:
        assert len(messages) == 1
        assert 'WebView2' in messages[0]
        assert ('sandbox denied' if outcome == 'failure' else '超时') in messages[0]
        assert fake.window.destroyed == 1
        assert fake.window._js_api is None


@pytest.mark.parametrize('injection_fails', [False, True])
def test_loaded_requires_successful_injection(monkeypatch, injection_fails):
    from webview import util
    from webview.event import Event

    fake = FakeWebview()
    window = fake.window
    host = _host(fake)
    host._window = window
    window._expose_lock = threading.Lock()
    window._functions = {}
    window.events.before_load = Event(window, should_lock=True)
    window.events.loaded = Event(window, should_lock=True)
    window.events._pywebviewready.clear()
    window.events.loaded += host._on_loaded
    window.scripts = []

    def run_js(script):
        if injection_fails and script == 'finish':
            raise RuntimeError('injection failed')

    window.run_js = run_js
    monkeypatch.setattr(util, 'load_js_files', lambda *_: ('api', 'finish'))
    monkeypatch.setattr(
        util, 'Thread', lambda target: types.SimpleNamespace(start=target))

    util.inject_pywebview('edgechromium', window)
    host.request_close()
    host._check_exit(window)

    assert window.events.loaded.is_set()
    assert host._startup_ready.is_set() is (not injection_fails)
    assert bool(window.scripts) is (not injection_fails)
    assert host._close_requested.is_set() is injection_fails


def _guard_webview_imports(monkeypatch):
    """记录任何 webview 导入尝试，供 worker 分流断言。"""
    sys.modules.pop('webview', None)
    attempts = []
    real_import = __import__

    def guarded(name, *args, **kwargs):
        if name == 'webview' or name.startswith('webview.'):
            attempts.append(name)
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr('builtins.__import__', guarded)
    return attempts


def test_worker_mode_before_gui_import(monkeypatch):
    attempts = _guard_webview_imports(monkeypatch)
    worker_calls = []

    def worker_runner(argv):
        worker_calls.append(list(argv))
        return 7

    code = entry.main(
        ['--internal-worker', '--request-id', '7'],
        environ={}, worker_runner=worker_runner)

    assert code == 7
    assert worker_calls == [['--internal-worker', '--request-id', '7']]
    assert 'webview' not in sys.modules
    assert attempts == []


def test_worker_mode_environment_marker(monkeypatch):
    attempts = _guard_webview_imports(monkeypatch)
    worker_calls = []

    def worker_runner(argv):
        worker_calls.append(list(argv))
        return 5

    code = entry.main(
        [], environ={'2RPM_WEBGUI_WORKER': '1'},
        worker_runner=worker_runner)

    assert code == 5
    assert worker_calls == [[]]
    assert 'webview' not in sys.modules
    assert attempts == []


def test_worker_mode_not_ready_without_worker_module(monkeypatch, capsys):
    monkeypatch.setitem(sys.modules, 'modules.webgui.worker', None)

    code = entry.main(['--internal-worker'], environ={})

    assert code != 0
    assert '尚未就绪' in capsys.readouterr().err


def test_missing_stderr_does_not_break_worker_hint(monkeypatch):
    monkeypatch.setitem(sys.modules, 'modules.webgui.worker', None)
    monkeypatch.setattr(sys, 'stderr', None)

    code = entry.main(['--internal-worker'], environ={})

    assert code != 0


def test_missing_stderr_does_not_break_usage_error(monkeypatch):
    monkeypatch.setattr(sys, 'stderr', None)

    assert entry.main(['--unknown'], environ={}) == 2


def test_unhandled_error_uses_native_reporter():
    reports = []

    def worker_runner(argv):
        raise RuntimeError('secret detail')

    code = entry.main(
        ['--internal-worker'], environ={},
        worker_runner=worker_runner, fatal_reporter=reports.append)

    assert code != 0
    assert len(reports) == 1
    assert 'secret detail' not in reports[0]


def test_preview_directory_failure_uses_native_reporter(monkeypatch):
    reports = []

    def failing_resources():
        raise OSError('preview directory denied')

    monkeypatch.setattr(entry, '_build_resources', failing_resources)

    code = entry.main(
        [], environ={}, fatal_reporter=reports.append)

    assert code != 0
    assert len(reports) == 1
    assert 'preview directory denied' not in reports[0]


def test_invalid_arguments_do_not_echo_input(capsys):
    code = entry.main(['--unknown', 'secret-token'], environ={})

    captured = capsys.readouterr()
    assert code != 0
    assert 'secret-token' not in captured.err
    assert 'secret-token' not in captured.out


def test_internal_stream_probe_reports_live_streams(tmp_path):
    report = tmp_path / '流 状态.json'

    code = entry.main(['--internal-stream-probe', str(report)], environ={})

    assert code == 0
    assert json.loads(report.read_text(encoding='utf-8')) == {
        'stdout': True, 'stderr': True, 'frozen': False}


def test_internal_stream_probe_reports_missing_streams(
        monkeypatch, tmp_path):
    monkeypatch.setattr(sys, 'stdout', None)
    monkeypatch.setattr(sys, 'stderr', None)
    report = tmp_path / '流 状态.json'

    code = entry.main(['--internal-stream-probe', str(report)], environ={})

    assert code == 0
    payload = json.loads(report.read_text(encoding='utf-8'))
    assert payload['stdout'] is False
    assert payload['stderr'] is False
    assert 'webview' not in sys.modules


def test_missing_webview2_native_message():
    fake = FakeWebview()
    messages = []
    opened = []
    host = _host(
        fake, webview2_probe=lambda: False,
        message_box=lambda text, caption, style: messages.append(
            (text, caption, style)) or 2,
        open_url=opened.append)

    assert host.run(FakeBridge()) is False

    assert len(messages) == 1
    assert 'WebView2' in messages[0][0]
    assert fake.create_calls == []
    assert fake.start_calls == []
    assert opened == []

    messages.clear()
    host = _host(
        fake, webview2_probe=lambda: False,
        message_box=lambda text, caption, style: messages.append(
            (text, caption, style)) or 1,
        open_url=opened.append)

    host.run(FakeBridge())

    assert messages
    assert opened == [WEBVIEW2_DOWNLOAD_URL]


def test_webview2_start_failure_shows_native_message():
    fake = FakeWebview(failure=RuntimeError('WebView2 runtime not found'))
    messages = []
    host = _host(
        fake,
        message_box=lambda text, caption, style: messages.append(text) or 2)

    host.run(FakeBridge())

    assert len(messages) == 1
    assert 'WebView2' in messages[0]
    assert len(fake.start_calls) == 1


def test_fixed_edgechromium():
    fake = FakeWebview()
    host = _host(fake)

    host.run(FakeBridge())

    assert len(fake.start_calls) == 1
    assert fake.start_calls[0]['gui'] == 'edgechromium'


def test_webview2_threshold_matches_pywebview():
    assert host_module._is_supported_webview2(394801, ['100.0.1.0']) is False
    assert host_module._is_supported_webview2(394802, ['85.0.1.0']) is False
    assert host_module._is_supported_webview2(394802, ['']) is False
    assert host_module._is_supported_webview2(
        394802, ['86.0.622.0']) is True
    assert host_module._is_supported_webview2(
        394802, ['120.0.0.0', '0']) is True


def test_non_edgechromium_renderer_prompts_and_destroys():
    fake = FakeWebview(renderer='mshtml')
    messages = []
    bridge = FakeBridge('confirmation_required')
    host = _host(
        fake, message_box=lambda text, caption, style: messages.append(text))

    host.run(bridge)
    fake.window.events.loaded.handlers[0](fake.window)

    assert len(messages) == 1
    assert 'EdgeChromium' in messages[0]
    assert fake.window.destroyed == 1
    assert host._window is None
    assert host._navigation_guarded is False
    core = fake.window.native.webview.CoreWebView2
    assert core.NavigationStarting.handlers == []
    assert bridge.commands == []
    assert host._on_closing() is True


def test_edgechromium_renderer_attaches_navigation_guard():
    fake = FakeWebview()
    messages = []
    host = _host(
        fake, message_box=lambda text, caption, style: messages.append(text))

    host.run(FakeBridge())
    fake.window.events.loaded.handlers[0](fake.window)

    assert messages == []
    assert fake.window.destroyed == 0
    assert host._navigation_guarded is True
    core = fake.window.native.webview.CoreWebView2
    assert len(core.NavigationStarting.handlers) == 1


def test_bridge_is_not_exposed_before_navigation_guard():
    """桥接只能在完成原生导航校验后对本地页开放。"""
    fake = FakeWebview()
    host = _host(fake)
    bridge = FakeBridge()

    host.run(bridge)
    assert fake.create_calls[0][1]['js_api'] is None
    assert fake.window._js_api is None
    fake.window.events.before_load.handlers[0](fake.window)
    assert fake.window._js_api is bridge


def test_remote_initial_navigation_never_exposes_bridge():
    """首次重定向到非本地来源时即使触发注入也不开放桥接。"""
    fake = FakeWebview()
    host = _host(fake, message_box=lambda *args: None)
    host.run(FakeBridge())
    fake.window.native.webview.CoreWebView2.Source = 'https://example.com/'

    fake.window.events.before_load.handlers[0](fake.window)

    assert fake.window._js_api is None
    assert fake.window.destroyed == 1


def test_navigation_guard_fails_closed_without_native():
    fake = FakeWebview(native=None)
    messages = []
    host = _host(
        fake, message_box=lambda text, caption, style: messages.append(text))

    host.run(FakeBridge())
    fake.window.events.loaded.handlers[0](fake.window)

    assert len(messages) == 1
    assert fake.window.destroyed == 1
    assert host._window is None
    assert host._navigation_guarded is False
    assert host._on_closing() is True


def test_navigation_guard_fails_closed_on_subscribe_error():
    fake = FakeWebview(
        native=FakeNative(failure=RuntimeError('subscribe failed')))
    messages = []
    host = _host(
        fake, message_box=lambda text, caption, style: messages.append(text))

    host.run(FakeBridge())
    fake.window.events.loaded.handlers[0](fake.window)

    assert len(messages) == 1
    assert fake.window.destroyed == 1
    assert host._window is None
    assert host._navigation_guarded is False
    assert host._on_closing() is True


def test_loaded_guard_runs_on_ui_thread():
    fake = FakeWebview()
    messages = []
    host = _host(
        fake, message_box=lambda text, caption, style: messages.append(text))

    host.run(FakeBridge())
    fake.window.events.loaded.handlers[0](fake.window)

    assert fake.window.native.invoked == 1
    assert host._navigation_guarded is True
    assert messages == []
    assert fake.window.destroyed == 0


def test_loaded_guard_fails_closed_when_marshal_fails():
    fake = FakeWebview(
        native=FakeNative(invoke_failure=RuntimeError('no invoke')))
    messages = []
    host = _host(
        fake, message_box=lambda text, caption, style: messages.append(text))

    host.run(FakeBridge())
    fake.window.events.loaded.handlers[0](fake.window)

    assert len(messages) == 1
    assert fake.window.destroyed == 1
    assert host._window is None
    assert host._on_closing() is True


def test_version_helper_uses_module_version_without_metadata(monkeypatch):
    def missing(name):
        raise RuntimeError('metadata missing')

    monkeypatch.setattr(host_module.importlib.metadata, 'version', missing)

    assert (host_module._installed_webview_version()
            == host_module.EXPECTED_WEBVIEW_VERSION)


def test_pywebview_version_mismatch_prompts(monkeypatch):
    monkeypatch.setattr(
        host_module, '_installed_webview_version', lambda: '6.1.0')
    fake = FakeWebview()
    messages = []
    opened = []
    host = _host(
        fake,
        message_box=lambda text, caption, style: messages.append(text),
        open_url=opened.append)

    host.run(FakeBridge())

    assert len(messages) == 1
    assert '版本' in messages[0]
    assert 'WebView2' not in messages[0]
    assert fake.create_calls == []
    assert fake.start_calls == []
    assert opened == []


def test_native_window_decorations():
    fake = FakeWebview()
    dispatcher = FakeDispatcher()
    bridge = Bridge(dispatcher)
    host = _host(fake)
    host.run(bridge)

    args, kwargs = fake.create_calls[0]
    assert args[0] == '2RPM 配置'
    assert kwargs['frameless'] is False
    assert kwargs['resizable'] is True
    assert kwargs['confirm_close'] is False
    assert kwargs['js_api'] is None
    assert kwargs['url'].startswith('http://127.0.0.1:')

    public = {
        name for name in dir(bridge)
        if not name.startswith('_') and callable(getattr(bridge, name))
    }
    assert public == {'dispatch', 'poll', 'preview', 'choose_image'}
    for name in ('minimize', 'maximize', 'close', 'destroy', 'resize',
                 'reload', 'open_external'):
        assert not hasattr(bridge, name)


def test_close_before_startup_waits_until_ready():
    """启动前保留关闭请求，就绪后仅派发一次关闭事务通知。"""
    fake = FakeWebview()
    fake.window.scripts = []
    host = _host(fake)
    host._window = fake.window

    assert host._on_closing() is False
    for _ in range(2):
        assert host._check_exit(fake.window) is False
        assert fake.window.scripts == []
        assert host._close_requested.is_set()
        assert fake.window.destroyed == 0

    host._on_loaded(fake.window)
    assert host._startup_ready.is_set()
    assert host._check_exit(fake.window) is False
    assert host._check_exit(fake.window) is False
    assert fake.window.scripts == [
        "window.dispatchEvent(new Event('2rpm-close-requested'))"]
    assert not host._close_requested.is_set()
    assert fake.window.destroyed == 0


@pytest.mark.parametrize('outcome', ['timeout', 'failure'])
def test_pending_close_does_not_interrupt_startup_watch(monkeypatch, outcome):
    """关闭请求不得进入 JS 等待，后续启动超时和失败仍须处理。"""
    fake = FakeWebview()
    fake.window.scripts = []
    messages = []
    host = _host(fake, message_box=lambda text, *_: messages.append(text))
    host._window = fake.window
    ticks = iter([0.0, 0.0, 30.0])
    monkeypatch.setattr(host_module.time, 'monotonic', lambda: next(ticks))
    polls = []

    def wait(interval):
        """推进两次监视轮询，在第二次发布异步失败。"""
        polls.append(interval)
        if len(polls) == 2 and outcome == 'failure':
            host._startup_error = 'WebView2 初始化失败：sandbox denied'
        return len(polls) > 2

    host._watcher_stop = types.SimpleNamespace(wait=wait)
    assert host._on_closing() is False
    host._watch_exit()

    assert fake.window.scripts == []
    assert fake.window.destroyed == 1
    assert host._window is None
    assert host._on_closing() is True
    assert len(messages) == 1
    assert ('超时' if outcome == 'timeout' else 'sandbox denied') in messages[0]


def test_confirmed_exit_before_startup_destroys_without_js():
    """已完成退出确认时不依赖前端就绪即可销毁窗口。"""
    fake = FakeWebview()
    fake.window.scripts = []
    host = _host(fake)
    host._session.exit_requested = True

    assert host._check_exit(fake.window) is True
    assert fake.window.destroyed == 1
    assert fake.window.scripts == []


def test_all_close_paths_share_transaction():
    fake = FakeWebview()
    session = FakeSession()
    bridge = FakeBridge('confirmation_required')
    host = Host(
        session, FakeResources(), webview_module=fake,
        webview2_probe=lambda: True)
    host.run(bridge)
    host._window = fake.window
    host._on_loaded(fake.window)
    fake.window.scripts = []

    handler = fake.window.events.closing.handlers[0]
    assert len(fake.window.events.closing.handlers) == 1
    assert handler() is False
    assert handler() is False
    assert handler() is False

    assert bridge.commands == []
    assert fake.window.scripts == []
    assert host._check_exit(fake.window) is False
    assert len(fake.window.scripts) == 1
    assert '2rpm-close-requested' in fake.window.scripts[0]
    assert host._check_exit(fake.window) is False
    assert len(fake.window.scripts) == 1
    assert fake.window.destroyed == 0

    session.exit_requested = True
    assert host._check_exit(fake.window) is True
    assert fake.window.destroyed == 1


def test_completed_close_allows_window_close():
    fake = FakeWebview()
    session = FakeSession()
    bridge = FakeBridge('completed')
    host = Host(
        session, FakeResources(), webview_module=fake,
        webview2_probe=lambda: True)
    host.run(bridge)

    handler = fake.window.events.closing.handlers[0]

    assert handler() is False
    assert bridge.commands == []
    assert fake.window.destroyed == 0
    session.exit_requested = True
    assert handler() is True


def test_close_notification_failure_keeps_window_and_can_retry():
    fake = FakeWebview()
    host = _host(fake)
    host._window = fake.window
    host._on_loaded(fake.window)
    host._bridge = FakeBridge('completed')
    attempts = []

    def unavailable(script):
        attempts.append(script)
        raise RuntimeError('frontend not ready')

    fake.window.evaluate_js = unavailable
    for _ in range(2):
        assert host._on_closing() is False
        assert host._check_exit(fake.window) is False
    assert len(attempts) == 2
    assert fake.window.destroyed == 0
    assert host._bridge.commands == []


def test_top_level_navigation_stays_local():
    fake = FakeWebview()
    resources = FakeResources()
    host = Host(
        FakeSession(), resources, webview_module=fake,
        webview2_probe=lambda: True)
    host.run(FakeBridge())

    assert host._is_internal_url('http://127.0.0.1:1234/index.html')
    assert not host._is_internal_url('https://example.com/page')

    class Args:
        Uri = 'https://example.com/page'
        Cancel = False

    args = Args()
    host._on_navigation_starting(None, args)
    assert args.Cancel is True
    assert resources.opened == ['https://example.com/page']

    class LocalArgs:
        Uri = 'http://127.0.0.1:1234/app.js'
        Cancel = False

    local = LocalArgs()
    host._on_navigation_starting(None, local)
    assert local.Cancel is False


def test_window_size_fits_work_area():
    fake = FakeWebview()
    host = _host(fake, work_area=(1920, 1040))

    host.run(FakeBridge())

    width = fake.create_calls[0][1]['width']
    height = fake.create_calls[0][1]['height']
    assert width >= 900
    assert height >= 680
    assert width <= 1920
    assert height <= 1040

    host = _host(fake, work_area=(800, 600))
    host.run(FakeBridge())
    width = fake.create_calls[1][1]['width']
    height = fake.create_calls[1][1]['height']
    assert width <= 800
    assert height <= 600


def _production_session(tmp_path, monkeypatch):
    """按生产注入路径创建真实图形会话，程序目录固定为临时目录。"""
    monkeypatch.setattr(entry, 'get_program_directory', lambda: str(tmp_path))
    preview = tmp_path / 'preview'
    preview.mkdir()
    resources = types.SimpleNamespace(preview_root=preview)
    return entry._create_session(new_document(), resources)


def _drive_action(session, name, payload=None):
    """用真实调度器提交动作命令并返回回复。"""
    dispatcher = Dispatcher(session)
    try:
        return dispatcher.submit({
            'type': 'action',
            'request_id': f'{name}-1',
            'document': document_key_to_dict(session.document_key),
            'acknowledged_seq': 0,
            'name': name,
            'payload': dict(payload or {}),
        })
    finally:
        dispatcher.close()


class _FailingUser32:
    """模拟 EnumWindows 系统失败的用户32替身。"""

    def EnumWindows(self, callback, lparam):
        """返回失败标志，迫使窗口枚举抛出 OSError。"""
        return 0


class _ControlledUser32:
    """按预设窗口表驱动 EnumWindows 的 user32 替身。

    每个窗口以 (hwnd, 可见标志, 标题) 描述，替身据此响应可见性、
    标题长度与标题读取，让生产枚举回调对可见/隐藏/空标题可控。
    """

    def __init__(self, windows):
        self.windows = windows
        self._entries = {hwnd: entry for entry in windows
                         for hwnd in entry[:1]}

    def IsWindowVisible(self, hwnd):
        """按预设表返回窗口可见标志。"""
        return self._entries[hwnd][1]

    def GetWindowTextLengthW(self, hwnd):
        """按预设表返回窗口标题长度。"""
        return len(self._entries[hwnd][2])

    def GetWindowTextW(self, hwnd, buffer, size):
        """把预设标题写入回调分配的缓冲区并返回长度。"""
        title = self._entries[hwnd][2]
        buffer.value = title
        return len(title)

    def EnumWindows(self, callback, lparam):
        """按预设窗口表逐项驱动枚举回调。"""
        for entry in self.windows:
            if not callback(entry[0], lparam):
                return 0
        return 1


def test_entry_injects_production_window_lister(tmp_path, monkeypatch):
    """生产会话注入真实窗口枚举，不再固定返回 windows_unavailable。"""
    session = _production_session(tmp_path, monkeypatch)

    assert session._window_lister is not None
    titles = session._window_lister()
    assert isinstance(titles, list)
    assert all(type(title) is str and title.strip() for title in titles)


def test_entry_list_windows_action_reaches_production(tmp_path, monkeypatch):
    """生产会话提交 list_windows 返回 windows_listed 而非 windows_unavailable。"""
    session = _production_session(tmp_path, monkeypatch)

    reply = _drive_action(session, 'list_windows')

    assert reply.status == 'ok', reply.code
    assert reply.code == 'windows_listed'
    assert isinstance(reply.state.page_data['windows'], list)


def test_entry_open_external_reaches_system_browser(tmp_path, monkeypatch):
    """生产会话的外链动作交给系统浏览器。"""
    opened = []
    monkeypatch.setattr(entry, '_open_url', opened.append, raising=False)
    session = _production_session(tmp_path, monkeypatch)

    reply = _drive_action(
        session, 'open_external', {'url': 'https://example.com/guide'})

    assert reply.code == 'opened'
    assert opened == ['https://example.com/guide']


def test_entry_list_windows_deduplicates_via_production_session(
        tmp_path, monkeypatch):
    """可控 Win32 替身下生产会话只保留可见非空标题并去重。"""
    fake = _ControlledUser32([
        (1, True, '资源管理器'),
        (2, False, '隐藏窗口'),
        (3, True, ''),
        (4, True, '  '),
        (5, True, '资源管理器'),
    ])
    monkeypatch.setattr(entry, '_window_user32', lambda: fake)
    session = _production_session(tmp_path, monkeypatch)

    reply = _drive_action(session, 'list_windows')

    assert reply.status == 'ok', reply.code
    assert reply.code == 'windows_listed'
    assert reply.state.page_data['windows'] == ['资源管理器']


def test_entry_window_lister_system_failure_raises(tmp_path, monkeypatch):
    """Win32 枚举失败时抛异常，由会话映射为 windows_unavailable。"""
    monkeypatch.setattr(
        entry, '_window_user32', lambda: _FailingUser32())

    with pytest.raises(OSError):
        entry._list_window_titles()


def test_entry_window_lister_filters_hidden_and_blank_titles(monkeypatch):
    """可控 Win32 替身下枚举只保留可见且非空白标题。"""
    fake = _ControlledUser32([
        (1, True, '资源管理器'),
        (2, False, '隐藏窗口'),
        (3, True, ''),
        (4, True, '  '),
        (5, True, '记事本'),
    ])
    monkeypatch.setattr(entry, '_window_user32', lambda: fake)

    assert entry._list_window_titles() == ['资源管理器', '记事本']


def test_entry_list_windows_enum_failure_maps_to_windows_unavailable(
        tmp_path, monkeypatch):
    """生产会话提交 list_windows 把枚举异常映射为 windows_unavailable。"""
    monkeypatch.setattr(entry, '_window_user32', lambda: _FailingUser32())
    session = _production_session(tmp_path, monkeypatch)

    reply = _drive_action(session, 'list_windows')

    assert reply.status == 'error'
    assert reply.code == 'windows_unavailable'
    assert reply.state.page_data['windows'] == []


def test_entry_injects_production_directory_opener(tmp_path, monkeypatch):
    """生产会话注入目录打开器，不再固定返回 open_failed。"""
    session = _production_session(tmp_path, monkeypatch)

    assert session._directory_opener is not None


def test_entry_open_directory_opens_existing_dir(tmp_path, monkeypatch):
    """生产目录打开器只打开已存在目录，不新建也不拒绝。"""
    directory = tmp_path / 'logs'
    directory.mkdir()
    opened = []
    monkeypatch.setattr(
        entry.os, 'startfile', lambda value: opened.append(value))

    entry._open_directory(directory)

    assert opened == [str(directory)]


def test_entry_open_directory_missing_raises_without_creating(tmp_path):
    """生产目录打开器对缺失目录抛 OSError，且不创建目录。"""
    missing = tmp_path / 'logs-missing'
    assert not missing.exists()

    with pytest.raises(OSError):
        entry._open_directory(missing)

    assert not missing.exists()


def test_entry_open_log_dir_action_reaches_production(tmp_path, monkeypatch):
    """生产会话提交 open_log_dir 对已存在目录返回 opened 而非 open_failed。"""
    logs = tmp_path / 'logs'
    logs.mkdir()
    opened = []
    monkeypatch.setattr(
        entry.os, 'startfile', lambda value: opened.append(value))
    session = _production_session(tmp_path, monkeypatch)

    reply = _drive_action(session, 'open_log_dir')

    assert reply.status == 'ok', reply.code
    assert reply.code == 'opened'
    assert opened == [str(logs)]


def test_entry_open_log_dir_missing_does_not_create(tmp_path, monkeypatch):
    """生产会话对缺失日志目录返回 log_dir_missing 且不创建目录。"""
    logs = tmp_path / 'logs'
    assert not logs.exists()
    session = _production_session(tmp_path, monkeypatch)

    reply = _drive_action(session, 'open_log_dir')

    assert reply.status == 'error'
    assert reply.code == 'log_dir_missing'
    assert not logs.exists()
    assert any(item['code'] == 'log_dir_missing'
               for item in reply.state.diagnostics)


def test_entry_open_log_dir_failure_maps_to_open_failed(tmp_path, monkeypatch):
    """生产会话把目录打开异常映射为 open_failed。"""
    logs = tmp_path / 'logs'
    logs.mkdir()

    def failing_startfile(_value):
        raise OSError('startfile denied')

    monkeypatch.setattr(entry.os, 'startfile', failing_startfile)
    session = _production_session(tmp_path, monkeypatch)

    reply = _drive_action(session, 'open_log_dir')

    assert reply.status == 'error'
    assert reply.code == 'open_failed'
    assert any(item['code'] == 'open_failed'
               for item in reply.state.diagnostics)


_VERIFY_ARGUMENTS = [
    '--self-update-verify',
    '--expected-sha256', 'a' * 64,
    '--expected-version', 'v4.0.0',
]


def _install_verify_stubs(monkeypatch, *, artifact_code=0, frontend_ok=True,
                          helper_ok=True):
    """替换验证边界并记录 GUI 启动，供零副作用断言。

    Args:
        monkeypatch: pytest 的猴子补丁对象。
        artifact_code: 摘要与版本校验返回码。
        frontend_ok: 打包前端入口是否可读。
        helper_ok: 打包安装 Helper 是否可读。

    Returns:
        list: 记录 ``_run_gui`` 配置路径的列表。
    """
    monkeypatch.setattr(
        entry, 'verify_artifact', lambda *args, **kwargs: artifact_code)
    monkeypatch.setattr(
        entry, '_frontend_entry_readable', lambda: frontend_ok)
    monkeypatch.setattr(
        entry, '_update_helper_readable', lambda: helper_ok)
    gui_calls = []
    monkeypatch.setattr(
        entry, '_run_gui', lambda config: gui_calls.append(config) or 0)
    return gui_calls


def test_update_verify_success_skips_gui(monkeypatch):
    """验证通过返回 0，且不启动图形宿主。"""
    gui_calls = _install_verify_stubs(monkeypatch)

    assert entry.main(_VERIFY_ARGUMENTS, environ={}) == 0
    assert gui_calls == []


@pytest.mark.parametrize('artifact_code', [2, 3])
def test_update_verify_mismatch_codes(monkeypatch, artifact_code):
    """摘要不符与版本不符原样返回 2/3，且不启动图形宿主。"""
    gui_calls = _install_verify_stubs(
        monkeypatch, artifact_code=artifact_code)

    assert entry.main(_VERIFY_ARGUMENTS, environ={}) == artifact_code
    assert gui_calls == []


def test_update_verify_missing_frontend_returns_four(monkeypatch):
    """摘要与版本通过但前端入口不可读时返回 4。"""
    gui_calls = _install_verify_stubs(monkeypatch, frontend_ok=False)

    assert entry.main(_VERIFY_ARGUMENTS, environ={}) == 4
    assert gui_calls == []


def test_update_verify_missing_helper_returns_four(monkeypatch):
    """摘要与版本通过但打包 Helper 不可读时返回 4。"""
    gui_calls = _install_verify_stubs(monkeypatch, helper_ok=False)

    assert entry.main(_VERIFY_ARGUMENTS, environ={}) == 4
    assert gui_calls == []


def test_update_helper_readable_generates_in_memory():
    """Helper 在内存中生成并通过 BOM 与 CRLF 检查，不依赖资源文件。"""
    assert entry._update_helper_readable() is True


def test_update_helper_generation_failure_returns_four(monkeypatch):
    """Helper 生成抛错时验证返回 4，且不启动图形宿主。"""
    monkeypatch.setattr(
        entry, 'verify_artifact', lambda *args, **kwargs: 0)
    monkeypatch.setattr(entry, '_frontend_entry_readable', lambda: True)

    def explode():
        raise RuntimeError('generator boom')

    monkeypatch.setattr(entry, 'generate_install_helper_ps1', explode)
    gui_calls = []
    monkeypatch.setattr(
        entry, '_run_gui', lambda config: gui_calls.append(config) or 0)

    assert entry.main(_VERIFY_ARGUMENTS, environ={}) == 4
    assert gui_calls == []


def test_update_verify_invalid_arguments_return_one(monkeypatch):
    """验证参数不合法返回 1，且不启动图形宿主。"""
    gui_calls = _install_verify_stubs(monkeypatch)

    assert entry.main(['--self-update-verify'], environ={}) == 1
    assert gui_calls == []


def _collect_native_reports(monkeypatch):
    """替换原生提示并返回 (消息, 是否错误) 记录列表。"""
    reports = []
    monkeypatch.setattr(
        entry, '_native_report',
        lambda message, error=False: reports.append((message, error)),
        raising=False)
    return reports


@pytest.mark.parametrize('status', ('active', 'recoverable', 'blocked'))
def test_entry_blocks_startup_for_pending_install(monkeypatch, status):
    """非 clear 的遗留事务阻止创建会话并返回稳定退出码 5。"""
    reports = _collect_native_reports(monkeypatch)
    monkeypatch.setattr(
        entry.update_install, 'inspect_installation',
        lambda root: {
            'status': status,
            'transaction_id': 'a' * 32,
            'message': f'提示-{status}',
        })
    gui_calls = []
    monkeypatch.setattr(
        entry, '_run_gui', lambda config: gui_calls.append(config) or 0)

    code = entry.main([], environ={})

    assert code == 5
    assert gui_calls == []
    assert reports == [(f'提示-{status}', status == 'blocked')]


def test_entry_runs_gui_when_install_clear(monkeypatch):
    """安装目录无遗留事务时正常进入图形宿主。"""
    monkeypatch.setattr(
        entry.update_install, 'inspect_installation',
        lambda root: {
            'status': 'clear', 'transaction_id': None, 'message': ''})
    gui_calls = []
    monkeypatch.setattr(
        entry, '_run_gui', lambda config: gui_calls.append(config) or 0)

    assert entry.main([], environ={}) == 0
    assert gui_calls == [None]


def test_entry_recover_transaction_runs_without_session(
        monkeypatch, tmp_path):
    """恢复入口只调用独立 Helper，不创建普通会话。"""
    reports = _collect_native_reports(monkeypatch)
    transaction_id = 'a' * 32
    monkeypatch.setattr(entry, '_install_root', lambda: tmp_path)
    monkeypatch.setattr(
        entry.update_install, 'inspect_installation',
        lambda root: {
            'status': 'recoverable',
            'transaction_id': transaction_id,
            'message': '',
        })
    started = []
    process = object()

    def request_recovery(root, requested):
        started.append((root, requested))
        return process

    monkeypatch.setattr(
        entry.update_install, 'request_recovery', request_recovery)
    waited = []
    monkeypatch.setattr(
        entry.update_install, 'wait_for_terminal',
        lambda root, requested, **kwargs: waited.append(
            (root, requested, kwargs)) or 'rolled_back')
    gui_calls = []
    monkeypatch.setattr(
        entry, '_run_gui', lambda config: gui_calls.append(config) or 0)
    sessions = []
    monkeypatch.setattr(
        entry, '_create_session',
        lambda *args, **kwargs: sessions.append((args, kwargs)))

    code = entry.main(
        ['--recover-transaction', transaction_id], environ={})

    assert code == 0
    assert started == [(tmp_path, transaction_id)]
    assert waited and waited[0][0] == tmp_path
    assert waited[0][1] == transaction_id
    assert waited[0][2]['process'] is process
    assert sessions == []
    assert gui_calls == []
    assert reports == [('安装恢复已完成。', False)]


@pytest.mark.parametrize('argv', [
    ['--recover-transaction'],
    ['--recover-transaction', 'xyz'],
    ['--recover-transaction', 'a' * 31],
    ['--recover-transaction', 'g' * 32],
    ['--recover-transaction', 'a' * 32, 'extra'],
    ['-c', 'config.yaml', '--recover-transaction', 'a' * 32],
], ids=['missing-value', 'short', 'too-short', 'non-hex', 'extra',
        'mixed-with-config'])
def test_entry_recover_transaction_rejects_invalid_arguments(
        monkeypatch, argv):
    """恢复参数只接受恰好一个合法 32 位十六进制标识。"""
    called = []
    monkeypatch.setattr(
        entry.update_install, 'request_recovery',
        lambda *args: called.append(args))

    assert entry.main(argv, environ={}) == 2
    assert called == []


def test_entry_recover_transaction_blocked_refuses_helper(
        monkeypatch, tmp_path):
    """blocked 事务拒绝启动恢复 Helper 并提示人工处理。"""
    reports = _collect_native_reports(monkeypatch)
    transaction_id = 'b' * 32
    monkeypatch.setattr(entry, '_install_root', lambda: tmp_path)
    monkeypatch.setattr(
        entry.update_install, 'inspect_installation',
        lambda root: {
            'status': 'blocked',
            'transaction_id': transaction_id,
            'message': '请保留 .2rpm-update 并人工处理。',
        })
    called = []
    monkeypatch.setattr(
        entry.update_install, 'request_recovery',
        lambda *args: called.append(args))

    code = entry.main(
        ['--recover-transaction', transaction_id], environ={})

    assert code != 0
    assert called == []
    assert reports == [('请保留 .2rpm-update 并人工处理。', True)]


def test_entry_recover_transaction_reports_start_failure(
        monkeypatch, tmp_path):
    """恢复 Helper 启动失败时给出原生失败提示且不创建会话。"""
    reports = _collect_native_reports(monkeypatch)
    transaction_id = 'a' * 32
    monkeypatch.setattr(entry, '_install_root', lambda: tmp_path)
    monkeypatch.setattr(
        entry.update_install, 'inspect_installation',
        lambda root: {
            'status': 'recoverable',
            'transaction_id': transaction_id,
            'message': '',
        })

    def explode(root, requested):
        raise entry.update_install.UpdateInstallError('无法启动恢复 Helper')

    monkeypatch.setattr(entry.update_install, 'request_recovery', explode)
    gui_calls = []
    monkeypatch.setattr(
        entry, '_run_gui', lambda config: gui_calls.append(config) or 0)
    sessions = []
    monkeypatch.setattr(
        entry, '_create_session',
        lambda *args, **kwargs: sessions.append((args, kwargs)))

    code = entry.main(
        ['--recover-transaction', transaction_id], environ={})

    assert code == 1
    assert gui_calls == []
    assert sessions == []
    assert reports == [
        ('无法启动安装恢复，请保留 .2rpm-update 并人工处理。', True)]


def test_invalid_config_without_console_reports_native_error(monkeypatch, tmp_path):
    """窗口版读取失败时提供可见提示，隐藏实际路径。"""
    from modules.webgui import entry

    reports = []
    monkeypatch.setattr(entry.sys, 'stderr', None)
    monkeypatch.setattr(entry, '_native_fatal', reports.append)
    assert entry._run_gui(str(tmp_path / 'private.yaml')) == 1
    assert reports == ['无法读取配置文件，请检查路径与内容。']
