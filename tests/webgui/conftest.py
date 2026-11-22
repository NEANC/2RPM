import hashlib
import io
import itertools
from pathlib import Path

import pytest

from modules.config import _make_write_yaml
from modules.config import get_default_config
from modules.config_document import read_document
from modules.webgui.contracts import DocumentKey
from modules.webgui.contracts import document_key_to_dict
from modules.webgui.dispatcher import Dispatcher
from modules.webgui.session import Session
from modules.webgui.transactions import DialogCompleted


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

    def request(self, purpose):
        """记录一次原生选择器打开请求，不阻塞消费者线程。

        Args:
            purpose: 选择器用途，例如 save_as、open 或 new。
        """
        self.requests.append(purpose)

    def choose(self, purpose):
        self.requests.append(purpose)
        return self._responses.pop(0) if self._responses else None


class FakeWorker:
    """测试 worker 替身，只记录请求，不启动真实进程。"""

    def __init__(self):
        self.requests = []

    def submit(self, request):
        self.requests.append(request)


class FakeCli:
    """打包 CLI 启动替身，只记录启动参数。"""

    def __init__(self):
        self.spawned = []

    def __call__(self, *args, **kwargs):
        self.spawned.append((args, kwargs))


class Harness:
    """包装真实会话与调度器的测试驱动，辅助方法均走桥接命令。"""

    def __init__(self, path, session, dispatcher, clock, writes, dialogs):
        self.path = path
        self.session = session
        self.dispatcher = dispatcher
        self.clock = clock
        self.dialogs = dialogs
        self.worker = FakeWorker()
        self.cli = FakeCli()
        self._writes = writes
        self._digest = hashlib.sha256(path.read_bytes()).hexdigest()
        self._request_ids = itertools.count(1)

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
        return self.cli.spawned

    @property
    def transaction(self):
        """返回当前事务快照；没有活动事务时为 None。"""
        return self.state.transaction

    def _sync(self, atomic_before=None):
        digest = hashlib.sha256(self.path.read_bytes()).hexdigest()
        if digest == self._digest:
            return
        self._digest = digest
        if atomic_before is not None and len(self._writes) == atomic_before:
            self._writes.append('<content>')

    def _call(self, function, *args):
        self._sync()
        atomic_before = len(self._writes)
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
        command = self._command(
            'action', document, request_id, acknowledged_seq=ack,
            name=name, payload=body)
        return self._call(self.dispatcher.submit, command)

    def answer(self, choice, transaction_id=None, document=None,
               request_id=None, revision=None):
        transaction = self.state.transaction
        if transaction_id is None:
            transaction_id = transaction['id'] if transaction else 'transaction-1'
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

    def set_test(self, value):
        """植入测试状态，用于验证切换互斥点而无需真实 worker。"""
        self.session._test = value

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


def _install_write_counter(monkeypatch, path, writes):
    """统计安装到目标配置路径的替换与重命名，作为应用写盘次数。"""

    import modules.config_document as document_module

    real_replace = document_module.os.replace
    real_rename = document_module.os.rename

    def counting(real):
        def wrapper(source, destination, *args, **kwargs):
            if Path(destination) == path:
                writes.append(str(destination))
            return real(source, destination, *args, **kwargs)
        return wrapper

    monkeypatch.setattr(document_module.os, 'replace', counting(real_replace))
    monkeypatch.setattr(document_module.os, 'rename', counting(real_rename))


def _write_default_config(path):
    stream = io.StringIO()
    _make_write_yaml().dump(
        get_default_config(for_file_creation=True), stream)
    path.write_text(stream.getvalue(), encoding='utf-8')


@pytest.fixture
def h(tmp_path, monkeypatch):
    path = tmp_path / 'config.yaml'
    preferences_path = tmp_path / 'gui.ini'
    _write_default_config(path)
    writes = []
    _install_write_counter(monkeypatch, path, writes)
    clock = ManualClock()
    dialogs = FakeSelector()
    session = Session(
        read_document(path), clock=clock, preferences_path=preferences_path,
        dialogs=dialogs, program_dir=tmp_path)
    dispatcher = Dispatcher(session)
    harness = Harness(path, session, dispatcher, clock, writes, dialogs)
    try:
        yield harness
    finally:
        session.persistence.wait_for_save()
        dispatcher.close()
