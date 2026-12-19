import pytest

from modules.config_document import new_document
from modules.webgui.contracts import ActionCommand
from modules.webgui.preferences import AUTO_SAVE_ENABLED_NOTICE
from modules.webgui.preferences import NOT_PERSISTED_NOTICE
from modules.webgui.preferences import Preferences
from modules.webgui.preferences import load_preferences
from modules.webgui.preferences import save_preferences
from modules.webgui.session import Session


class Clock:
    """测试用虚拟时钟，单位为毫秒。"""

    def __init__(self):
        self._now = 0

    def now_ms(self):
        return self._now

    def advance(self, milliseconds):
        self._now += milliseconds


def _action(session, name, payload=None):
    state = session.state_view()
    return session.apply_action(ActionCommand(
        f'{name}-1', state.document, state.acknowledged_seq, name,
        dict(payload or {})))


def _notices(state):
    return [item for item in state.diagnostics
            if item.get('kind') == 'notice']


def test_missing_preferences_follow_system(tmp_path):
    preferences = load_preferences(tmp_path / 'gui.ini')

    assert preferences == Preferences(theme='system', auto_save=True)


@pytest.mark.parametrize('theme', ['light', 'dark'])
def test_system_theme_is_resolved_once_and_manual_choice_wins(
        tmp_path, monkeypatch, theme):
    """初次启动读取系统主题，之后用户偏好跨会话优先。"""
    monkeypatch.setattr('modules.webgui.session.system_app_theme', lambda: theme)
    path = tmp_path / 'gui.ini'
    session = Session(new_document(), preferences_path=path)
    assert session.state_view().page_data['preferences']['theme'] == theme
    assert not path.exists()
    manual = 'dark' if theme == 'light' else 'light'
    _action(session, 'set_preferences', {'theme': manual})
    restarted = Session(new_document(), preferences_path=path)
    assert restarted.effective_theme == manual


def test_bad_preferences_encoding_uses_defaults(tmp_path):
    """损坏的偏好不应阻止打开配置窗口。"""
    path = tmp_path / 'gui.ini'
    path.write_bytes(bytes([255, 254, 253]))
    assert load_preferences(path) == Preferences()


def test_manual_theme_survives_restart(tmp_path):
    path = tmp_path / 'nested' / 'gui.ini'

    save_preferences(path, Preferences(theme='dark', auto_save=False))

    assert load_preferences(path) == Preferences(theme='dark', auto_save=False)
    text = path.read_text(encoding='utf-8')
    assert '[appearance]' in text
    assert 'theme = dark' in text
    assert '[editing]' in text
    assert 'auto_save = false' in text


def test_legacy_material_ignored_and_not_written_back(tmp_path):
    path = tmp_path / 'gui.ini'
    path.write_text(
        '[appearance]\ntheme = light\nmaterial = mica\n', encoding='utf-8')

    preferences = load_preferences(path)
    assert preferences.theme == 'light'

    save_preferences(path, preferences)
    text = path.read_text(encoding='utf-8')
    assert 'material' not in text
    assert 'mica' not in text


def test_invalid_values_fall_back_to_defaults(tmp_path):
    path = tmp_path / 'gui.ini'
    path.write_text(
        '[appearance]\ntheme = neon\n[editing]\nauto_save = maybe\n',
        encoding='utf-8')

    assert load_preferences(path) == Preferences(theme='system', auto_save=True)


def test_unreadable_preferences_fall_back(tmp_path):
    path = tmp_path / 'gui.ini'
    path.mkdir()

    assert load_preferences(path) == Preferences()


def test_auto_save_notice_text():
    assert AUTO_SAVE_ENABLED_NOTICE == '开启后将自动保存当前及后续修改'
    assert NOT_PERSISTED_NOTICE == '未持久化'


def test_session_loads_persisted_preferences(tmp_path):
    path = tmp_path / 'gui.ini'
    save_preferences(path, Preferences(theme='dark', auto_save=False))

    session = Session(
        new_document(), clock=Clock(), preferences_path=path)

    assert session.preferences == Preferences(theme='dark', auto_save=False)


def test_set_preferences_persists_choice(tmp_path):
    path = tmp_path / 'gui.ini'
    session = Session(
        new_document(), clock=Clock(), preferences_path=path)

    reply = _action(
        session, 'set_preferences', {'theme': 'dark', 'auto_save': False})

    assert reply.status == 'ok'
    assert reply.code == 'accepted'
    assert session.preferences == Preferences(theme='dark', auto_save=False)
    assert load_preferences(path) == Preferences(theme='dark', auto_save=False)


def test_invalid_preferences_rejected_without_change(h):
    reply = h.action('set_preferences', theme='neon')

    assert reply.status == 'error'
    assert reply.code == 'invalid_preferences'
    assert h.session.preferences == Preferences(theme='system', auto_save=True)

    bad_auto = h.action('set_preferences', auto_save=1)
    assert bad_auto.code == 'invalid_preferences'
    assert h.session.preferences.auto_save is True


def test_preferences_write_failure_keeps_memory_choice(h, monkeypatch):
    yaml_before = h.path.read_bytes()

    def explode(_path, _preferences):
        raise OSError('无法写入偏好')

    monkeypatch.setattr('modules.webgui.session.save_preferences', explode)

    reply = h.action('set_preferences', auto_save=False)

    assert reply.status == 'ok'
    assert reply.code == 'not_persisted'
    assert h.session.preferences.auto_save is False
    notices = _notices(h.state)
    assert [item['code'] for item in notices] == ['not_persisted']
    assert notices[0]['message'] == NOT_PERSISTED_NOTICE
    assert h.path.read_bytes() == yaml_before
    assert not (h.path.parent / 'gui.ini').exists()


def test_notices_coexist_without_overwrite(h, monkeypatch):
    h.action('set_preferences', auto_save=False)
    h.edit('log.max_log_files', '16')

    def explode(_path, _preferences):
        raise OSError('无法写入偏好')

    monkeypatch.setattr('modules.webgui.session.save_preferences', explode)

    reply = h.action('set_preferences', auto_save=True)

    assert reply.code == 'not_persisted'
    codes = {item['code'] for item in _notices(h.state)}
    assert codes == {'auto_save_enabled', 'not_persisted'}


def test_allow_prerelease_roundtrip(tmp_path):
    path = tmp_path / 'gui.ini'

    save_preferences(
        path, Preferences(theme='dark', auto_save=True, allow_prerelease=True))

    assert load_preferences(path) == Preferences(
        theme='dark', auto_save=True, allow_prerelease=True)
    text = path.read_text(encoding='utf-8')
    assert '[updates]' in text
    assert 'allow_prerelease = true' in text


def test_missing_allow_prerelease_defaults_false(tmp_path):
    path = tmp_path / 'gui.ini'
    path.write_text('[appearance]\ntheme = light\n', encoding='utf-8')

    preferences = load_preferences(path)

    assert preferences.theme == 'light'
    assert preferences.allow_prerelease is False


def test_invalid_allow_prerelease_falls_back(tmp_path):
    path = tmp_path / 'gui.ini'
    path.write_text('[updates]\nallow_prerelease = maybe\n', encoding='utf-8')

    assert load_preferences(path).allow_prerelease is False


def test_legacy_preferences_without_updates_section(tmp_path):
    path = tmp_path / 'gui.ini'
    path.write_text(
        '[appearance]\ntheme = dark\n[editing]\nauto_save = false\n',
        encoding='utf-8')

    preferences = load_preferences(path)

    assert preferences == Preferences(
        theme='dark', auto_save=False, allow_prerelease=False)


def test_session_set_allow_prerelease_persists(tmp_path):
    path = tmp_path / 'gui.ini'
    session = Session(
        new_document(), clock=Clock(), preferences_path=path)

    reply = _action(session, 'set_preferences', {'allow_prerelease': True})

    assert reply.status == 'ok'
    assert reply.code == 'accepted'
    assert session.preferences.allow_prerelease is True
    assert load_preferences(path).allow_prerelease is True
    assert session.state_view().update['phase'] == 'idle'
    assert session.state_view().update['generation'] == 1

    bad = _action(session, 'set_preferences', {'allow_prerelease': 1})

    assert bad.status == 'error'
    assert bad.code == 'invalid_preferences'
    assert session.preferences.allow_prerelease is True


def test_reenable_prompts_and_reschedules(h):
    h.action('set_preferences', auto_save=False)
    h.edit('log.max_log_files', '16')
    h.advance(2000)
    assert h.writes == 0

    reply = h.action('set_preferences', auto_save=True)

    assert reply.code == 'accepted'
    notices = [item for item in reply.state.diagnostics
               if item.get('kind') == 'notice']
    assert [item['code'] for item in notices] == ['auto_save_enabled']
    assert notices[0]['message'] == AUTO_SAVE_ENABLED_NOTICE
    h.advance(500)
    h.wait_save()
    assert h.writes == 1
