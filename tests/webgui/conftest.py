import hashlib
import io
import itertools
import platform
import sys
import threading
import time
import types
from pathlib import Path

import pytest
from webview import FileDialog

from modules.config import _make_write_yaml
from modules.config import get_default_config
from modules.config_document import new_document
from modules.config_document import read_document
from modules.version import VERSION
from modules.webgui.build_identity import BuildIdentity
from modules.webgui.contracts import PROTOCOL_VERSION
from modules.webgui.contracts import DocumentKey
from modules.webgui.contracts import document_key_to_dict
from modules.webgui.dispatcher import Dispatcher
from modules.webgui.host import WindowDialogs
from modules.webgui.launcher import LaunchResult
from modules.webgui.session import Session
from modules.webgui.test_service import TestResult
from modules.webgui.transactions import DialogCompleted


# 摘要读取对瞬时占用的重试参数：Windows 上目标文件被原子替换时，
# 读取方也可能短暂抛 PermissionError(WinError 5)，重试后通常可成功
_DIGEST_READ_RETRIES = 3
_DIGEST_READ_RETRY_DELAY_S = 0.02

# 写入计数与摘要同步共享的互斥锁：实际替换、成功记录与摘要同步处在
# 同一原子边界内，保存线程与主线程不再交错看到“文件已更新但计数未加”
# 或“计数先于替换完成”的中间态
_WRITE_COUNTER_LOCK = threading.RLock()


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


class GatedWindow(ProgrammableWindow):
    """在对话框打开后阻塞，直到测试放行；每次打开都重置门闩。

    用于制造挂起期间编辑或跨事件归属场景；放行后返回预设选择。
    """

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

        Raises:
            AssertionError: 门闩超时未放行，不得静默冒充用户取消。
        """
        self.calls.append({'type': dialog_type, **kwargs})
        self.opened.clear()
        self.gate.clear()
        self.opened.set()
        if not self.gate.wait(5.0):
            raise AssertionError('门闩超时未放行，不得静默冒充用户取消')
        if self.selection is None:
            return None
        return (self.selection,)


class ManualClock:
    """可手动推进的毫秒时钟，供依赖时间的用例显式控制。"""

    def __init__(self):
        self._now_ms = 0

    def now_ms(self):
        return self._now_ms

    def advance(self, milliseconds):
        if type(milliseconds) is not int or milliseconds < 0:
            raise ValueError('推进量必须为非负整数')
        self._now_ms += milliseconds


class FakeSelector:
    """原生选择器的可编程替身，记录打开请求并按队列返回预设选择。"""

    def __init__(self):
        self.requests = []
        self._responses = []

    def queue(self, value):
        self._responses.append(value)

    def request(self, purpose, field=None):
        """记录一次原生选择器打开请求，不阻塞消费者线程。

        Args:
            purpose: 选择器用途，例如 save_as、open 或 new。
            field: 可选字段选择上下文；选择结果由 field_pick 手动投递。
        """
        self.requests.append(purpose)

    def choose(self, purpose):
        self.requests.append(purpose)
        return self._responses.pop(0) if self._responses else None


class FakeOpener:
    """目录或 URL 打开器的可编程替身，只记录调用并在需要时模拟失败。"""

    def __init__(self):
        self.calls = []
        self.fail = False

    def __call__(self, value):
        """记录一次打开请求；fail 为 True 时模拟系统打开失败。

        Args:
            value: 目录路径或 URL 字符串。

        Raises:
            OSError: fail 为 True 时模拟打开失败。
        """
        if self.fail:
            raise OSError('打开失败')
        self.calls.append(str(value))


class FakeWindowLister:
    """可见窗口标题列举替身，按预设标题返回并在需要时模拟枚举失败。"""

    def __init__(self):
        self.titles = []
        self.fail = False

    def __call__(self):
        """返回预设标题列表；fail 为 True 时模拟枚举异常。

        Returns:
            list[str]: 预设的窗口标题。

        Raises:
            OSError: fail 为 True 时模拟枚举失败。
        """
        if self.fail:
            raise OSError('窗口枚举失败')
        return list(self.titles)


class FakeWorker:
    """测试 worker 替身，只记录启动与回收请求，不创建真实进程。"""

    def __init__(self):
        self.spawned = []
        self.cancelled = []
        self.closed = 0
        self.raise_on_start = False

    def start(self, request):
        """记录一次测试启动请求；按需模拟启动失败。

        Args:
            request: 测试服务固定的请求快照。

        Raises:
            RuntimeError: raise_on_start 为 True 时模拟创建失败。
        """
        if self.raise_on_start:
            raise RuntimeError('测试 worker 启动失败')
        self.spawned.append(request)

    def cancel(self, request_id):
        """记录一次取消请求，不等待真实回收。

        Args:
            request_id: 需要取消的测试请求标识。
        """
        self.cancelled.append(request_id)

    def close(self):
        """记录一次资源清理调用。"""
        self.closed += 1


class FakeCli:
    """独立 CLI 启动替身，记录命令、路径与环境并返回可配置结果。"""

    def __init__(self):
        self.spawned = []
        self.result = LaunchResult(True, 'launched', '已创建 CLI 进程')

    def __call__(self, command, config_path, *, environment=None):
        """记录一次 CLI 创建请求。

        Args:
            command: 已解析的 CLI 命令元组。
            config_path: 传给 CLI 的配置路径。
            environment: 传给进程的环境变量；None 表示沿用当前环境。

        Returns:
            LaunchResult: 预设的启动结果。
        """
        self.spawned.append((tuple(command), Path(config_path), environment))
        return self.result


class FakeIdentityProvider:
    """GUI 构建身份提供者替身，可在用例中切换为缺失身份。"""

    def __init__(self, identity):
        self.identity = identity
        self.calls = 0

    def __call__(self):
        """返回当前预设身份并记录调用次数。

        Returns:
            BuildIdentity | None: 预设的构建身份。
        """
        self.calls += 1
        return self.identity


class FakeResolver:
    """CLI 精确配对替身，记录参数并在需要时模拟配对失败。"""

    def __init__(self):
        self.calls = []
        self.command = (str(Path('C:/Program Files/2RPM/2RPM.exe')),)
        self.error = None

    def __call__(self, executable, frozen, project_dir, identity,
                 *, resource_reader=None):
        """记录一次 CLI 解析请求。

        Args:
            executable: 当前解释器或冻结入口。
            frozen: 是否处于冻结模式。
            project_dir: 程序目录。
            identity: GUI 构建身份。
            resource_reader: 身份资源读取器。

        Returns:
            tuple[str, ...]: 预设的 CLI 命令。

        Raises:
            Exception: error 非空时抛出预设异常。
        """
        self.calls.append({
            'executable': executable,
            'frozen': frozen,
            'project_dir': project_dir,
            'identity': identity,
            'resource_reader': resource_reader,
        })
        if self.error is not None:
            raise self.error
        return tuple(self.command)


class Harness:
    """包装真实会话与调度器的测试驱动，辅助方法均走桥接命令。"""

    def __init__(self, path, session, dispatcher, clock, writes, dialogs,
                 worker=None, total_writes=None, open_directory=None,
                 open_url=None, windows=None, cli=None, resolver=None,
                 identity=None):
        self.path = path
        self.session = session
        self.dispatcher = dispatcher
        self.clock = clock
        self.dialogs = dialogs
        self.selector = dialogs
        self.dialog_window = None
        self._field_events = []
        self.worker = worker if worker is not None else FakeWorker()
        self.open_directory = (
            open_directory if open_directory is not None else FakeOpener())
        self.open_url = open_url if open_url is not None else FakeOpener()
        self.windows = (
            windows if windows is not None else FakeWindowLister())
        self.cli = cli if cli is not None else FakeCli()
        self.resolver = resolver if resolver is not None else FakeResolver()
        self.identity = (
            identity if identity is not None else FakeIdentityProvider(
                BuildIdentity(
                    VERSION, 'source', platform.machine(), 'source')))
        self._writes = writes
        self._total_writes = (
            total_writes if total_writes is not None else writes)
        self._digest = self._digest_of()
        self._request_ids = itertools.count(1)

    def _digest_of(self):
        """读取目标文件的当前摘要，文件尚不存在时返回 None。

        目标文件被原子替换（os.replace）瞬间，读取方在 Windows 上
        可能短暂抛 PermissionError，重试数次以容忍瞬时占用。

        Returns:
            str | None: 目标文件 SHA-256；缺失时为 None。
        """
        for attempt in range(_DIGEST_READ_RETRIES):
            try:
                return hashlib.sha256(
                    self.path.read_bytes()).hexdigest()
            except FileNotFoundError:
                return None
            except PermissionError:
                if attempt == _DIGEST_READ_RETRIES - 1:
                    raise
                time.sleep(_DIGEST_READ_RETRY_DELAY_S)
        return None

    @property
    def state(self):
        return self.dispatcher.snapshot()

    @property
    def draft_tree(self):
        return self.session._draft.tree

    @property
    def writes(self):
        self._sync()
        return len(self._writes)

    @property
    def spawned(self):
        """返回 CLI 与测试 worker 的启动记录，供零副作用断言。"""
        return self.cli.spawned + self.worker.spawned

    @property
    def total_writes(self):
        """返回全部 YAML 写入次数，覆盖另存为到其他路径的情况。"""
        self._sync()
        return len(self._total_writes)

    @property
    def transaction(self):
        """返回当前事务快照；没有活动事务时为 None。"""
        return self.state.transaction

    def remove_item(self, list_path, item_id):
        """模拟列表结构删除稳定项，供列表编辑接线前的准备复验用例。

        Args:
            list_path: 列表真实路径。
            item_id: 要移除的稳定行身份。
        """
        key = '.'.join(list_path)
        rows = dict(self.session._rows)
        rows[key] = tuple(value for value in rows[key] if value != item_id)
        self.session._rows = rows
        self.session.touch()

    def _sync(self, atomic_before=None):
        # 与写入计数共享同一把锁：读取摘要、比较与补偿都发生在原子
        # 边界内，看不到保存线程“替换已完成但计数未加”的中间态
        with _WRITE_COUNTER_LOCK:
            digest = self._digest_of()
            if digest == self._digest:
                return
            self._digest = digest
            if digest is None:
                return
            if atomic_before is not None and len(self._writes) == atomic_before:
                self._writes.append('<content>')

    def _call(self, function, *args):
        # 先记录已捕获的写入数，再同步摘要：保存线程可能恰好在两者之间
        # 完成原子替换，若顺序相反会把这次真实写入误计为 <content>
        atomic_before = len(self._writes)
        self._sync()
        result = function(*args)
        self._sync(atomic_before)
        return result

    def _request_id(self, prefix):
        return f'{prefix}-{next(self._request_ids)}'

    def _document(self, document):
        if document is None:
            return self.state.document
        if isinstance(document, DocumentKey):
            return document
        return DocumentKey(document['document_id'], document['generation'])

    def _command(self, kind, document, request_id, **payload):
        command = {
            'type': kind,
            'request_id': request_id or self._request_id(kind),
            'document': document_key_to_dict(self._document(document)),
        }
        command.update(payload)
        return command

    def edit(self, field, raw, seq=None, item_id=None,
             document=None, request_id=None):
        path = tuple(field.split('.')) if isinstance(field, str) else tuple(field)
        if seq is None:
            seq = self.state.acknowledged_seq + 1
        command = self._command(
            'edit', document, request_id, edit_seq=seq,
            field={'path': list(path), 'item_id': item_id}, raw=raw)
        return self._call(self.dispatcher.submit, command)

    def action(self, name, ack=None, payload=None,
               document=None, request_id=None, **values):
        if ack is None:
            ack = self.state.acknowledged_seq
        body = dict(payload or {})
        body.update(values)
        if name == 'select_test' and 'transaction_id' not in body:
            test = self.state.test
            if test is not None:
                body['transaction_id'] = test.get('transaction_id')
        command = self._command(
            'action', document, request_id, acknowledged_seq=ack,
            name=name, payload=body)
        return self._call(self.dispatcher.submit, command)

    def answer(self, choice, transaction_id=None, document=None,
               request_id=None, revision=None):
        transaction = self.state.transaction
        test = self.state.test
        launch = self.state.launch
        if transaction_id is None:
            if transaction:
                transaction_id = transaction['id']
            elif test and test.get('transaction_id'):
                transaction_id = test['transaction_id']
            elif launch and launch.get('transaction_id'):
                transaction_id = launch['transaction_id']
            else:
                transaction_id = 'transaction-1'
        if revision is None:
            revision = self.state.revision
        command = self._command(
            'confirm', document, request_id, transaction_id=transaction_id,
            revision=revision, choice=choice)
        return self._call(self.dispatcher.submit, command)

    def dialogue(self, selection):
        """投递宿主对话框结果事件，驱动事务进入下一阶段。

        Args:
            selection: 选择器返回的路径字符串；取消时为 None。

        Returns:
            Reply: 事务处理后的回复；没有活动事务时抛断言。
        """
        transaction = self.state.transaction
        assert transaction is not None, '没有待完成的对话框事务'
        event = DialogCompleted(
            transaction['id'], self.state.document, self.state.revision,
            selection)
        return self.dispatcher.post(event)

    def pick(self, path):
        """以选定路径完成当前对话框事务。"""
        return self.dialogue(str(path))

    def cancel_picker(self):
        """以取消操作完成当前对话框事务。"""
        return self.dialogue(None)

    def test_dialogue(self, selection):
        """投递测试准备阶段的路径选择结果。

        Args:
            selection: 选择器返回的路径字符串；取消时为 None。

        Returns:
            Reply: 测试准备推进结果。
        """
        test = self.state.test
        assert test is not None and test.get('transaction_id'), (
            '没有待完成的测试路径选择')
        event = DialogCompleted(
            test['transaction_id'], self.state.document, self.state.revision,
            selection)
        reply = self.dispatcher.post(event)
        self._sync()
        return reply

    def test_pick(self, path):
        """以选定路径完成测试准备的首次保存。"""
        return self.test_dialogue(str(path))

    def test_cancel_picker(self):
        """取消测试准备的路径选择。"""
        return self.test_dialogue(None)

    def field_pick(self, selection):
        """放行生产选择器的字段对话框并等待完成事件投递。

        select_path 动作已打开生产 WindowDialogs 的字段对话框并阻塞在
        窗口门闩，这里预设结果并放行；完成事件由生产选择器生成，
        身份取自会话挂起时固定的配对，不取编辑后的动态当前值。
        调用方必须用 dialog_harness 并把窗口替换为带门闩的替身。

        Args:
            selection: 选择器返回的路径字符串；取消时为 None。

        Returns:
            Reply: 字段选择写入、取消或拒绝结果。
        """
        dialogs = self.session._dialogs
        assert isinstance(dialogs, WindowDialogs), (
            '字段选择事件必须由生产选择器生成')
        window = self.dialog_window
        gate = getattr(window, 'gate', None)
        assert gate is not None, '字段选择挂起需要带门闩的窗口替身'
        window.selection = selection
        returned = []
        original = dialogs._poster

        def record(event):
            self._field_events.append(event)
            result = original(event)
            returned.append(result)
            return result

        dialogs._poster = record
        try:
            gate.set()
            _wait_until(lambda: len(returned) == 1)
        finally:
            dialogs._poster = original
        self._sync()
        return returned[0]

    def set_test(self, value):
        """植入测试状态，用于验证切换互斥点而无需真实 worker。"""
        self.session._test = value

    def start_test(self, kind='capture', parameters=None):
        """完成准备与参数选择，返回测试启动回复。

        Args:
            kind: 测试类型。
            parameters: 传给 select_test 的参数；默认空字典。

        Returns:
            Reply: select_test 的回复。
        """
        prepared = self.action('prepare_test', kind=kind)
        assert prepared.code == 'test_parameters_required', prepared.code
        return self.action('select_test', parameters=dict(parameters or {}))

    def reap(self, status='success', **fields):
        """以给定状态完成回收，驱动测试服务提交终态并释放名额。

        Args:
            status: 终态；success/failure/partial/cancelled。
            **fields: problem、solution、preview_id、upload_url、channels。

        Returns:
            StateView: 回收后的状态快照。
        """
        request = self.session.test_service.request
        assert request is not None, '没有活动的测试请求'
        result = TestResult(
            PROTOCOL_VERSION, request.request_id, request.document,
            request.revision, status, fields.get('problem', ''),
            fields.get('solution', ''), fields.get('preview_id'),
            fields.get('upload_url'), list(fields.get('channels', [])))
        self.dispatcher.post(result)
        self._sync()
        return self.state

    def submit(self, command):
        return self._call(self.dispatcher.submit, command)

    def dispatch(self, command):
        return self._call(self.dispatcher.dispatch, command)

    def advance(self, milliseconds):
        self.dispatcher.advance(milliseconds)

    def wait_save(self, timeout=5.0):
        """等待在途保存线程结束，并让完成事件经调度器生效。

        Args:
            timeout: 等待秒数。

        Returns:
            StateView: 保存结果生效后的状态快照。
        """
        self.session.persistence.wait_for_save(timeout)
        self._sync()
        return self.state

    def external_write(self, text):
        self.path.write_text(text, encoding='utf-8')
        self._digest = hashlib.sha256(self.path.read_bytes()).hexdigest()


def _install_write_counter(monkeypatch, path, writes, total):
    """统计配置文件写入：目标路径计数与全部 YAML 写入计数。

    实际替换、成功记录与 Harness._sync 的摘要同步共享同一把锁：成功
    才记录，一次保存（含瞬时占用重试）恰好计为一次；主线程看不到
    “文件已更新但计数未加”或“计数先于替换完成”的中间态，无需预记
    计数与失败回退。

    Args:
        monkeypatch: pytest 的猴子补丁对象。
        path: 用于既有断言的原始配置路径。
        writes: 仅记录写入原始配置路径的列表。
        total: 记录所有 YAML 目标路径写入的列表。
    """

    import modules.config_document as document_module

    real_replace = document_module.os.replace
    real_rename = document_module.os.rename

    def counting(real):
        def wrapper(source, destination, *args, **kwargs):
            # 原子边界内先完成真实替换再成功记录：替换返回与计数之间
            # 无窗口，主线程同步摘要时不会因计数未变而虚增 <content>
            with _WRITE_COUNTER_LOCK:
                result = real(source, destination, *args, **kwargs)
                if Path(destination).suffix.lower() in ('.yaml', '.yml'):
                    recorded = str(destination)
                    total.append(recorded)
                    if Path(destination) == path:
                        writes.append(recorded)
            return result
        return wrapper

    monkeypatch.setattr(document_module.os, 'replace', counting(real_replace))
    monkeypatch.setattr(document_module.os, 'rename', counting(real_rename))


def _write_default_config(path):
    stream = io.StringIO()
    _make_write_yaml().dump(
        get_default_config(for_file_creation=True), stream)
    path.write_text(stream.getvalue(), encoding='utf-8')


def _make_harness(tmp_path, monkeypatch, document, path):
    """按给定初始文档装配会话、调度器与测试驱动。

    Args:
        tmp_path: 临时目录。
        monkeypatch: pytest 的猴子补丁对象。
        document: 会话初始文档。
        path: 目标配置文件路径；可以尚不存在。

    Returns:
        Harness: 可驱动真实调度器的测试驱动。
    """
    writes = []
    total_writes = []
    _install_write_counter(monkeypatch, path, writes, total_writes)
    clock = ManualClock()
    dialogs = FakeSelector()
    worker = FakeWorker()
    open_directory = FakeOpener()
    open_url = FakeOpener()
    windows = FakeWindowLister()
    cli = FakeCli()
    resolver = FakeResolver()
    identity = FakeIdentityProvider(
        BuildIdentity(VERSION, 'source', platform.machine(), 'source'))
    session = Session(
        document, clock=clock, preferences_path=tmp_path / 'gui.ini',
        dialogs=dialogs, program_dir=tmp_path, test_worker=worker,
        session_dir=tmp_path, directory_opener=open_directory,
        url_opener=open_url, window_lister=windows,
        launch_identity=identity, cli_resolver=resolver, cli_launcher=cli)
    dispatcher = Dispatcher(session)
    return Harness(
        path, session, dispatcher, clock, writes, dialogs, worker,
        total_writes, open_directory, open_url, windows, cli, resolver,
        identity)


@pytest.fixture(autouse=True)
def fake_system(monkeypatch):
    """以可调用的 Action 替身隔离 UI 线程委托创建。"""
    module = types.ModuleType('System')
    module.Action = lambda callback: callback
    monkeypatch.setitem(sys.modules, 'System', module)
    return module


@pytest.fixture
def dialog_harness(h, monkeypatch, tmp_path):
    """把真实会话的替身选择器替换为生产原生选择器。

    与测试会话工厂不同的是这里注入 WindowDialogs，让打开、另存、
    字段与测试前保存都走原生对话框投递路径。
    """
    _replace_dialogs(h, ProgrammableWindow())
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


@pytest.fixture
def h(tmp_path, monkeypatch):
    path = tmp_path / 'config.yaml'
    _write_default_config(path)
    harness = _make_harness(tmp_path, monkeypatch, read_document(path), path)
    try:
        yield harness
    finally:
        harness.session.persistence.wait_for_save()
        harness.dispatcher.close()


@pytest.fixture
def h_new(tmp_path, monkeypatch):
    """返回无路径新配置的测试驱动，用于首次保存与路径选择场景。"""
    path = tmp_path / 'config.yaml'
    harness = _make_harness(tmp_path, monkeypatch, new_document(), path)
    try:
        yield harness
    finally:
        harness.session.persistence.wait_for_save()
        harness.dispatcher.close()


@pytest.fixture
def make_harness(tmp_path, monkeypatch):
    """返回可按指定路径与文档装配测试驱动的工厂。

    Yields:
        callable: 接受配置路径与可选初始文档，返回 Harness。
    """
    created = []

    def factory(path, document=None):
        path = Path(path)
        if document is None:
            document = read_document(path)
        harness = _make_harness(tmp_path, monkeypatch, document, path)
        created.append(harness)
        return harness

    try:
        yield factory
    finally:
        for harness in created:
            harness.session.persistence.wait_for_save()
            harness.dispatcher.close()


@pytest.fixture
def write_counter():
    """直接共享本目录的写入探针和同步锁，避免同名 conftest 导入冲突。"""
    return types.SimpleNamespace(
        install=_install_write_counter, lock=_WRITE_COUNTER_LOCK)
