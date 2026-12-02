#!/usr/bin/env python3
# -_- coding: utf-8 -_-
"""生产原生选择器测试：打开、另存、字段选择、测试前保存与取消。

WindowDialogs 是生产 Session 注入的原生选择器：从会话状态读取事务
身份打开系统对话框，完成后把 DialogCompleted 投递回调度器。本文件
同时覆盖网页不能通过选择器机制指定任意路径的边界。
"""

import itertools
import sys
import threading
import time
import types
from pathlib import Path

import pytest
from webview import FileDialog

from modules.config_document import new_document
from modules.webgui import host as host_module
from modules.webgui.contracts import DocumentKey
from modules.webgui.contracts import document_key_to_dict
from modules.webgui.dispatcher import Dispatcher
from modules.webgui.host import WindowDialogs
from modules.webgui.session import Session


def _wait_until(predicate, timeout=5.0):
    """轮询等待对话框异步投递完成。

    Args:
        predicate: 返回是否已满足条件的可调用对象。
        timeout: 最长等待秒数。

    Raises:
        AssertionError: 超时仍未满足条件。
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError('等待对话框完成超时')


def _notice_codes(state):
    """返回状态诊断里的通知码列表。

    Args:
        state: 状态快照。

    Returns:
        list[str]: 通知码列表。
    """
    return [item['code'] for item in state.diagnostics
            if item.get('kind') == 'notice']


@pytest.fixture(autouse=True)
def fake_system(monkeypatch):
    """以可调用的 Action 替身隔离 UI 线程委托创建。"""
    module = types.ModuleType('System')
    module.Action = lambda callback: callback
    monkeypatch.setitem(sys.modules, 'System', module)
    return module


class ProgrammableWindow:
    """记录对话框打开请求并按预设返回选择的窗口替身。"""

    def __init__(self):
        self.calls = []
        self.selection = None
        self.native = types.SimpleNamespace(Invoke=self._invoke)

    def create_file_dialog(self, dialog_type, **kwargs):
        """记录一次对话框打开请求并按 pywebview 6.2.1 返回路径元组。

        Args:
            dialog_type: pywebview 文件对话框类型。
            **kwargs: 目录、过滤与默认文件名等参数。

        Returns:
            tuple | None: 单元素路径元组；取消时为 None。
        """
        self.calls.append({'type': dialog_type, **kwargs})
        if self.selection is None:
            return None
        return (self.selection,)

    def _invoke(self, action):
        action()


class StubSession:
    """按用例返回固定状态快照的会话替身。"""

    def __init__(self, transaction=None, test=None):
        self._transaction = transaction
        self._test = test
        self.document = DocumentKey('a' * 32, 1)
        self.revision = 3

    def state_view(self):
        """返回固定的事务、测试与文档身份快照。

        Returns:
            SimpleNamespace: 只读状态快照。
        """
        return types.SimpleNamespace(
            transaction=self._transaction,
            test=self._test,
            document=self.document,
            revision=self.revision)


class RecordingPoster:
    """记录投递事件的调度器替身。"""

    def __init__(self):
        self.events = []

    def __call__(self, event):
        self.events.append(event)


def _transaction_state(phase='awaiting_path', kind='open'):
    """构造事务阶段的状态字典。

    Args:
        phase: 事务阶段。
        kind: 事务类型。

    Returns:
        dict: 事务状态。
    """
    return {
        'id': 't1',
        'kind': kind,
        'document': {'document_id': 'a' * 32, 'generation': 1},
        'revision': 3,
        'phase': phase,
        'choice': None,
        'expected_fingerprint': None,
        'options': ('cancel',),
        'path': None,
    }


def _test_state(phase='awaiting_path'):
    """构造测试准备阶段的状态字典。

    Args:
        phase: 准备阶段。

    Returns:
        dict: 测试状态。
    """
    return {
        'active': False,
        'stage': 'preparing',
        'kind': 'capture',
        'document': {'document_id': 'a' * 32, 'generation': 1},
        'revision': 3,
        'transaction_id': 't9',
        'phase': phase,
        'options': ('cancel',),
        'request_id': None,
        'result': None,
        'visible': False,
    }


def _make_dialogs(session, window=None):
    """按给定会话与窗口构造已绑定的生产选择器。

    Args:
        session: 会话或会话替身。
        window: 可编程窗口；None 时表示没有窗口。

    Returns:
        tuple[WindowDialogs, RecordingPoster]: 选择器与记录投递器。
    """
    webview = types.SimpleNamespace(
        FileDialog=FileDialog, windows=[] if window is None else [window])
    dialogs = WindowDialogs(webview_module=webview)
    poster = RecordingPoster()
    dialogs.bind(session, poster)
    return dialogs, poster


class MinimalWorker:
    """只记录启动与取消请求的测试 worker 替身。"""

    def __init__(self):
        self.spawned = []
        self.cancelled = []

    def start(self, request):
        """记录一次测试启动请求。

        Args:
            request: 测试服务固定的请求快照。
        """
        self.spawned.append(request)

    def cancel(self, request_id):
        """记录一次取消请求，不等待真实回收。

        Args:
            request_id: 需要取消的测试请求标识。
        """
        self.cancelled.append(request_id)

    def close(self):
        """无资源的替身无需清理。"""
        return None


class NoPathHarness:
    """包装无路径草稿会话与调度器的精简测试驱动。"""

    def __init__(self, session, dispatcher, dialogs, worker):
        self.session = session
        self.dispatcher = dispatcher
        self.selector = dialogs
        self.dialogs = dialogs
        self.worker = worker
        self._request_ids = itertools.count(1)

    @property
    def state(self):
        """返回当前状态快照。"""
        return self.dispatcher.snapshot()

    def action(self, name, **payload):
        """提交一条动作命令并返回回复。

        Args:
            name: 动作名。
            **payload: 动作负载。

        Returns:
            Reply: 命令回复。
        """
        command = {
            'type': 'action',
            'request_id': f'a-{next(self._request_ids)}',
            'document': document_key_to_dict(self.state.document),
            'acknowledged_seq': self.state.acknowledged_seq,
            'name': name,
            'payload': dict(payload),
        }
        return self.dispatcher.submit(command)


def _make_no_path_harness(tmp_path, window):
    """构造无路径草稿会话，直接以生产选择器注入并绑定调度器。

    Args:
        tmp_path: 临时目录。
        window: 可编程窗口替身。

    Returns:
        NoPathHarness: 无路径草稿的测试驱动。
    """
    worker = MinimalWorker()
    dialogs = WindowDialogs(webview_module=types.SimpleNamespace(
        FileDialog=FileDialog, windows=[window]))
    session = Session(
        new_document(), preferences_path=tmp_path / 'gui.ini',
        dialogs=dialogs, program_dir=tmp_path, test_worker=worker,
        session_dir=tmp_path)
    dispatcher = Dispatcher(session)
    dialogs.bind(session, dispatcher.post)
    return NoPathHarness(session, dispatcher, dialogs, worker)


def test_request_open_posts_completed_with_transaction_identity():
    session = StubSession(transaction=_transaction_state())
    window = ProgrammableWindow()
    window.selection = str(Path('C:/work/config.yaml'))
    dialogs, poster = _make_dialogs(session, window)

    dialogs.request('open')
    _wait_until(lambda: len(poster.events) == 1)

    assert window.calls[0]['type'] == FileDialog.OPEN
    assert window.calls[0]['file_types'] == host_module._YAML_DIALOG_FILTERS
    event = poster.events[0]
    assert event.transaction_id == 't1'
    assert event.document == session.document
    assert event.revision == 3
    assert event.selection == str(Path('C:/work/config.yaml'))


def test_yaml_dialog_filters_match_pywebview_format():
    """过滤器必须是 pywebview 6.2.1 的描述字符串序列，能被其解析。"""
    from webview.util import parse_file_type

    assert all(isinstance(item, str) for item in host_module._YAML_DIALOG_FILTERS)
    for item in host_module._YAML_DIALOG_FILTERS:
        description, pattern = parse_file_type(item)
        assert description.strip()
        assert pattern


def test_request_save_as_uses_save_dialog():
    session = StubSession(
        transaction=_transaction_state(kind='save_as'))
    window = ProgrammableWindow()
    window.selection = str(Path('C:/work/save.yaml'))
    dialogs, poster = _make_dialogs(session, window)

    dialogs.request('save_as')
    _wait_until(lambda: len(poster.events) == 1)

    assert window.calls[0]['type'] == FileDialog.SAVE
    assert poster.events[0].selection == str(Path('C:/work/save.yaml'))


def test_request_new_uses_save_dialog():
    session = StubSession(transaction=_transaction_state(kind='new'))
    window = ProgrammableWindow()
    window.selection = str(Path('C:/work/new.yaml'))
    dialogs, poster = _make_dialogs(session, window)

    dialogs.request('new')
    _wait_until(lambda: len(poster.events) == 1)

    assert window.calls[0]['type'] == FileDialog.SAVE


def test_request_cancel_posts_none_selection():
    session = StubSession(transaction=_transaction_state())
    window = ProgrammableWindow()
    window.selection = None
    dialogs, poster = _make_dialogs(session, window)

    dialogs.request('open')
    _wait_until(lambda: len(poster.events) == 1)

    assert poster.events[0].selection is None


def test_request_reads_test_preparation_identity():
    session = StubSession(test=_test_state())
    window = ProgrammableWindow()
    window.selection = str(Path('C:/work/test.yaml'))
    dialogs, poster = _make_dialogs(session, window)

    dialogs.request('save_as')
    _wait_until(lambda: len(poster.events) == 1)

    event = poster.events[0]
    assert event.transaction_id == 't9'
    assert event.document == session.document
    assert event.revision == 3


def test_request_without_active_identity_does_not_post():
    session = StubSession()
    window = ProgrammableWindow()
    dialogs, poster = _make_dialogs(session, window)

    dialogs.request('open')

    assert poster.events == []
    assert window.calls == []


def test_request_without_window_posts_failure():
    """没有窗口时文件对话框必须投递失败标记，不能冒充用户取消。"""
    session = StubSession(transaction=_transaction_state())
    dialogs, poster = _make_dialogs(session, None)

    dialogs.request('open')
    _wait_until(lambda: len(poster.events) == 1)

    event = poster.events[0]
    assert event.selection is None
    assert event.failed is True


def test_request_without_window_posts_failure_for_test_dialog():
    """测试准备的前保存对话框同样区分失败与取消。"""
    session = StubSession(test=_test_state())
    dialogs, poster = _make_dialogs(session, None)

    dialogs.request('save_as')
    _wait_until(lambda: len(poster.events) == 1)

    event = poster.events[0]
    assert event.selection is None
    assert event.failed is True


def test_request_posts_transaction_snapshot_identity_not_current():
    """事务对话框事件携带固定快照身份，不随当前动态身份漂移。"""
    transaction = _transaction_state()
    transaction['document'] = {'document_id': 'b' * 32, 'generation': 5}
    session = StubSession(transaction=transaction)
    window = ProgrammableWindow()
    window.selection = str(Path('C:/work/config.yaml'))
    dialogs, poster = _make_dialogs(session, window)

    dialogs.request('open')
    _wait_until(lambda: len(poster.events) == 1)

    event = poster.events[0]
    assert event.document == DocumentKey('b' * 32, 5)
    assert event.document != session.document


def test_request_posts_test_snapshot_identity_not_current():
    """测试准备对话框事件携带固定快照身份，不随当前动态身份漂移。"""
    test = _test_state()
    test['document'] = {'document_id': 'b' * 32, 'generation': 5}
    session = StubSession(test=test)
    window = ProgrammableWindow()
    window.selection = str(Path('C:/work/config.yaml'))
    dialogs, poster = _make_dialogs(session, window)

    dialogs.request('save_as')
    _wait_until(lambda: len(poster.events) == 1)

    event = poster.events[0]
    assert event.document == DocumentKey('b' * 32, 5)
    assert event.document != session.document


def test_choose_file_returns_selection():
    session = StubSession(transaction=_transaction_state())
    window = ProgrammableWindow()
    window.selection = str(Path('C:/work/script.exe'))
    dialogs, _ = _make_dialogs(session, window)

    selection = dialogs.choose('file')

    assert window.calls[0]['type'] == FileDialog.OPEN
    assert selection == str(Path('C:/work/script.exe'))


def test_choose_directory_uses_folder_dialog():
    session = StubSession(transaction=_transaction_state())
    window = ProgrammableWindow()
    window.selection = str(Path('C:/work/logs'))
    dialogs, _ = _make_dialogs(session, window)

    selection = dialogs.choose('directory')

    assert window.calls[0]['type'] == FileDialog.FOLDER
    assert selection == str(Path('C:/work/logs'))


def test_choose_cancel_returns_none():
    session = StubSession(transaction=_transaction_state())
    window = ProgrammableWindow()
    window.selection = None
    dialogs, _ = _make_dialogs(session, window)

    assert dialogs.choose('file') is None


@pytest.fixture
def dialog_harness(h, monkeypatch, tmp_path):
    """把真实会话的替身选择器替换为生产原生选择器。

    与测试会话工厂不同的是这里注入 WindowDialogs，让打开、另存、
    字段与测试前保存都走原生对话框投递路径。
    """
    window = ProgrammableWindow()
    dialogs = WindowDialogs(webview_module=types.SimpleNamespace(
        FileDialog=FileDialog, windows=[window]))
    dialogs.bind(h.session, h.dispatcher.post)
    h.session._dialogs = dialogs
    h.session._transactions._dialogs = dialogs
    h.session._test_service._dialogs = dialogs
    h.selector = dialogs
    h.dialogs = dialogs
    h.dialog_window = window
    return h


def _replace_dialogs(h, window):
    """把会话内的替身选择器替换为给定的生产选择器。

    Args:
        h: 测试驱动。
        window: 可编程窗口替身。
    """
    dialogs = WindowDialogs(webview_module=types.SimpleNamespace(
        FileDialog=FileDialog, windows=[window]))
    dialogs.bind(h.session, h.dispatcher.post)
    h.session._dialogs = dialogs
    h.session._transactions._dialogs = dialogs
    h.session._test_service._dialogs = dialogs
    h.selector = dialogs
    h.dialogs = dialogs
    h.dialog_window = window
    return dialogs


def test_open_with_dialog_selection_completes(dialog_harness, tmp_path):
    h = dialog_harness
    original = h.state.document
    target = tmp_path / 'other.yaml'
    target.write_text(h.path.read_text(encoding='utf-8'), encoding='utf-8')
    h.dialog_window.selection = str(target)

    reply = h.action('open')

    assert reply.code == 'path_required'
    _wait_until(lambda: h.transaction is None)
    assert h.state.path == str(target)
    assert h.state.document != original


def test_open_with_dialog_cancel_keeps_document(dialog_harness):
    h = dialog_harness
    original = h.state.document
    h.dialog_window.selection = None

    reply = h.action('open')

    assert reply.code == 'path_required'
    _wait_until(lambda: h.transaction is None)
    assert h.state.document == original
    assert h.state.path == str(h.path)


def test_save_as_with_dialog_selection_writes_target(dialog_harness, tmp_path):
    h = dialog_harness
    target = tmp_path / 'copy.yaml'
    h.dialog_window.selection = str(target)

    reply = h.action('save_as')

    assert reply.code == 'path_required'
    _wait_until(lambda: h.transaction is None)
    assert target.exists()
    assert h.state.dirty is False


def test_save_as_with_dialog_cancel_keeps_draft(dialog_harness):
    h = dialog_harness
    h.action('set_preferences', auto_save=False)
    h.edit('log.max_log_files', '16')
    original = h.path.read_bytes()
    h.dialog_window.selection = None

    h.action('save_as')
    _wait_until(lambda: h.transaction is None)

    assert h.state.path == str(h.path)
    assert h.path.read_bytes() == original
    assert h.edit('log.max_log_files', '17').status == 'ok'


def test_field_choose_writes_text_field(dialog_harness, tmp_path):
    h = dialog_harness
    selection = str(tmp_path / 'task.exe')
    h.dialog_window.selection = selection

    reply = h.action('select_path', purpose='file',
                     field={'path': ['monitor', 'target'], 'item_id': None})

    assert reply.status == 'ok'
    assert reply.code == 'path_required'
    _wait_until(lambda: h.state.raw['monitor.target'] == selection)
    assert h.session._path_pick is None


def test_field_choose_cancel_keeps_field(dialog_harness):
    h = dialog_harness
    h.dialog_window.selection = None

    reply = h.action('select_path', purpose='file',
                     field={'path': ['monitor', 'target'], 'item_id': None})

    assert reply.status == 'ok'
    assert reply.code == 'path_required'
    _wait_until(lambda: h.session._path_pick is None)
    assert h.state.raw['monitor.target'] == 'notepad.exe'


def test_field_choose_failure_reports_unavailable(dialog_harness):
    h = dialog_harness
    _replace_dialogs(h, None)

    reply = h.action('select_path', purpose='file',
                     field={'path': ['monitor', 'target'], 'item_id': None})

    assert reply.status == 'ok'
    assert reply.code == 'path_required'
    _wait_until(lambda: any(
        item['code'] == 'path_unavailable'
        for item in h.state.diagnostics))
    assert h.state.raw['monitor.target'] == 'notepad.exe'


def test_field_choose_rejects_hidden_field_without_dialog(dialog_harness):
    h = dialog_harness
    h.dialog_window.selection = str(Path('C:/work/secret.yaml'))

    reply = h.action('select_path', purpose='file',
                     field={'path': ['monitor', 'launch', 'cwd'],
                            'item_id': None})

    assert reply.code == 'invalid_field'
    assert h.dialog_window.calls == []


def test_test_prepare_save_dialog_proceeds(tmp_path):
    window = ProgrammableWindow()
    target = tmp_path / 'test-base.yaml'
    window.selection = str(target)
    h = _make_no_path_harness(tmp_path, window)
    h.action('set_preferences', auto_save=True)

    reply = h.action('prepare_test', kind='capture')

    assert reply.code in ('test_saving', 'path_required')
    _wait_until(lambda: h.state.test is not None
                and h.state.test.get('phase') == 'awaiting_parameters')
    assert target.exists()
    assert window.calls[0]['type'] == FileDialog.SAVE
    started = h.action('select_test', parameters={})
    assert started.status == 'ok'
    assert h.state.test['active'] is True


def test_test_prepare_save_dialog_cancel_aborts(tmp_path):
    window = ProgrammableWindow()
    window.selection = None
    h = _make_no_path_harness(tmp_path, window)
    h.action('set_preferences', auto_save=True)

    h.action('prepare_test', kind='capture')
    _wait_until(lambda: h.state.test is None)

    assert h.state.test is None
    assert h.worker.spawned == []


class GatedWindow(ProgrammableWindow):
    """在对话框打开后阻塞，直到测试放行，用于制造挂起期间编辑。"""

    def __init__(self, selection):
        super().__init__()
        self.selection = selection
        self.opened = threading.Event()
        self.gate = threading.Event()

    def create_file_dialog(self, dialog_type, **kwargs):
        """记录打开请求并阻塞到放行后返回预设选择。

        Args:
            dialog_type: pywebview 文件对话框类型。
            **kwargs: 目录、过滤与默认文件名等参数。

        Returns:
            tuple | None: 单元素路径元组；放行时取消则为 None。
        """
        self.calls.append({'type': dialog_type, **kwargs})
        self.opened.set()
        if not self.gate.wait(5.0):
            raise AssertionError('门闩超时未放行，不得静默冒充用户取消')
        if self.selection is None:
            return None
        return (self.selection,)


def test_gated_window_timeout_raises_instead_of_returning_none(monkeypatch):
    """门闩超时不得静默冒充用户取消，必须报错暴露测试挂起。"""
    window = GatedWindow('C:/work/demo.yaml')
    monkeypatch.setattr(window.gate, 'wait', lambda timeout: False)

    with pytest.raises(AssertionError):
        window.create_file_dialog(FileDialog.SAVE)


def test_test_prepare_edit_while_awaiting_path_releases_quota(tmp_path):
    """准备阶段 awaiting_path 挂起期间编辑后，过期回调释放准备名额。

    保存对话框打开等待路径时发生编辑会推进修订号，对话框完成事件
    携带打开时的固定身份到达后应判定为过期并中止准备，否则准备
    名额一直不释放，测试服务停留在 awaiting_path 无法恢复。过期
    回调必须返回拒绝回复、记录 test_stale 提示并允许重新准备。
    """
    window = GatedWindow(str(tmp_path / 'test-base.yaml'))
    h = _make_no_path_harness(tmp_path, window)
    h.action('set_preferences', auto_save=True)

    reply = h.action('prepare_test', kind='capture')

    assert reply.code == 'path_required'
    assert window.opened.wait(5.0)
    _wait_until(lambda: h.state.test is not None
                and h.state.test.get('phase') == 'awaiting_path')

    edit_reply = h.dispatcher.submit({
        'type': 'edit',
        'request_id': 'edit-1',
        'document': document_key_to_dict(h.state.document),
        'edit_seq': h.state.acknowledged_seq + 1,
        'field': {'path': ['log', 'max_log_files'], 'item_id': None},
        'raw': '16',
    })
    assert edit_reply.status == 'ok', edit_reply.code

    returned = []
    original_poster = h.dialogs._poster

    def record(event):
        result = original_poster(event)
        returned.append(result)
        return result

    h.dialogs._poster = record
    window.gate.set()

    _wait_until(lambda: len(returned) == 1)
    _wait_until(lambda: h.state.test is None)

    assert h.state.test is None
    stale = returned[0]
    assert stale.status == 'error', stale.code
    assert stale.code == 'stale_revision'
    assert 'test_stale' in _notice_codes(h.state)

    re_prepared = h.action('prepare_test', kind='capture')
    assert re_prepared.status == 'ok', re_prepared.code
    assert re_prepared.code == 'path_required'
