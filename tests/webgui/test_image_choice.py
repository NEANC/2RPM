import threading

import pytest

from modules.webgui.bridge import Bridge
from modules.webgui.contracts import document_key_to_dict


def _context(h):
    """提取上传准备的固定身份。"""
    state = h.state
    return {
        'transaction_id': state.test['transaction_id'],
        'document': document_key_to_dict(state.document),
        'revision': state.revision,
    }


def test_unbound_image_choice_has_no_side_effect(h):
    """无准备上下文不得打开选择器或登记。"""
    opened = []
    bridge = Bridge(h.dispatcher, image_chooser=lambda: opened.append(1))
    assert bridge.choose_image() is None
    assert opened == []


@pytest.mark.parametrize('change', ['cancel', 'replace', 'edit', 'lock'])
def test_image_choice_rechecks_after_dialog(h, change):
    """等待选择期间状态变化必须零登记，且不阻塞消费者。"""
    h.action('prepare_test', kind='upload')
    context = _context(h)
    image = str(h.path.parent / 'picked.png')
    opened = threading.Event()
    release = threading.Event()
    results = []

    def choose():
        """保持选择器挂起直到状态变化完成。"""
        opened.set()
        assert release.wait(5)
        return image

    bridge = Bridge(h.dispatcher, image_chooser=choose)
    thread = threading.Thread(target=lambda: results.append(
        bridge.choose_image(context)))
    thread.start()
    try:
        assert opened.wait(2)
        if change == 'edit':
            h.edit('log.max_log_files', '16')
        else:
            h.action('cancel_test', transaction_id=context['transaction_id'])
            if change == 'replace':
                h.action('prepare_test', kind='upload')
            elif change == 'lock':
                h.action('open')
        h.dispatcher.snapshot()
    finally:
        release.set()
        thread.join(5)
    assert results == [None]
    assert not h.session.test_image_registered(image)


def test_image_choice_registers_on_consumer(h, monkeypatch):
    """有效选择仅由消费者登记。"""
    h.action('prepare_test', kind='upload')
    image = str(h.path.parent / 'picked.png')
    threads = []
    register = h.session.register_test_image

    def record(path):
        """记录登记线程并执行真实登记。"""
        threads.append(threading.current_thread().name)
        return register(path)

    monkeypatch.setattr(h.session, 'register_test_image', record)
    bridge = Bridge(h.dispatcher, image_chooser=lambda: image)
    assert bridge.choose_image(_context(h)) == image
    assert h.session.test_image_registered(image)
    assert threads == ['webgui-dispatch']


@pytest.mark.parametrize('invalid', ['transaction', 'document', 'revision', 'kind', 'phase', 'lock'])
def test_invalid_image_context_never_opens(h, invalid):
    """错误上下文或保护期在选择前拒绝。"""
    h.action('prepare_test', kind='upload' if invalid != 'kind' else 'capture')
    context = _context(h)
    if invalid == 'transaction':
        context['transaction_id'] = 'expired'
    elif invalid == 'document':
        context['document']['generation'] += 1
    elif invalid == 'revision':
        context['revision'] += 1
    elif invalid in ('phase', 'lock'):
        h.action('cancel_test', transaction_id=context['transaction_id'])
        if invalid == 'lock':
            h.action('open')
    opened = []
    bridge = Bridge(h.dispatcher, image_chooser=lambda: opened.append(1))
    assert bridge.choose_image(context) is None
    assert opened == []
