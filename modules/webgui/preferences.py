#!/usr/bin/env python3
# -_- coding: utf-8 -_-
"""GUI 偏好存储：保存主题、自动保存与预发布开关，不触碰业务 YAML。"""

import configparser
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path


THEME_SYSTEM = 'system'
THEME_LIGHT = 'light'
THEME_DARK = 'dark'
THEMES = (THEME_SYSTEM, THEME_LIGHT, THEME_DARK)

DEFAULT_AUTO_SAVE = True
DEFAULT_ALLOW_PRERELEASE = False

AUTO_SAVE_ENABLED_NOTICE = '开启后将自动保存当前及后续修改'
NOT_PERSISTED_NOTICE = '未持久化'

_SECTION_APPEARANCE = 'appearance'
_SECTION_EDITING = 'editing'
_SECTION_UPDATES = 'updates'
_KEY_THEME = 'theme'
_KEY_AUTO_SAVE = 'auto_save'
_KEY_ALLOW_PRERELEASE = 'allow_prerelease'


@dataclass(frozen=True)
class Preferences:
    """GUI 级偏好；主题为 system 时跟随系统，其余为用户手选。"""

    theme: str = THEME_SYSTEM
    auto_save: bool = DEFAULT_AUTO_SAVE
    allow_prerelease: bool = DEFAULT_ALLOW_PRERELEASE


def system_app_theme():
    """读取当前 Windows 应用配色，缺少个性化设置时沿用深色默认值。"""
    import winreg

    path = r'Software\Microsoft\Windows\CurrentVersion\Themes\Personalize'
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as key:
            light, _ = winreg.QueryValueEx(key, 'AppsUseLightTheme')
    except OSError:
        return THEME_DARK
    return THEME_LIGHT if light == 1 else THEME_DARK


def default_preferences_path():
    """返回默认偏好文件路径。

    Returns:
        Path: ``%LOCALAPPDATA%\\2RPM\\gui.ini``；环境变量缺失时退回用户目录。
    """
    local = os.environ.get('LOCALAPPDATA')
    base = Path(local) if local else Path.home() / 'AppData' / 'Local'
    return base / '2RPM' / 'gui.ini'


def load_preferences(path):
    """读取偏好文件；缺失、不可读或取值非法时返回默认偏好。

    旧版本留下的材质等外观字段在读取时忽略，不参与结果。

    Args:
        path: 偏好文件路径。

    Returns:
        Preferences: 加载后的偏好；失败时为默认偏好。
    """
    path = Path(path)
    try:
        text = path.read_text(encoding='utf-8-sig')
    except (OSError, UnicodeDecodeError):
        return Preferences()
    parser = configparser.ConfigParser(interpolation=None)
    try:
        parser.read_string(text)
    except configparser.Error:
        return Preferences()
    theme = parser.get(_SECTION_APPEARANCE, _KEY_THEME, fallback='').strip().lower()
    if theme not in THEMES:
        theme = THEME_SYSTEM
    try:
        auto_save = parser.getboolean(
            _SECTION_EDITING, _KEY_AUTO_SAVE, fallback=DEFAULT_AUTO_SAVE)
    except ValueError:
        auto_save = DEFAULT_AUTO_SAVE
    try:
        allow_prerelease = parser.getboolean(
            _SECTION_UPDATES, _KEY_ALLOW_PRERELEASE,
            fallback=DEFAULT_ALLOW_PRERELEASE)
    except ValueError:
        allow_prerelease = DEFAULT_ALLOW_PRERELEASE
    return Preferences(
        theme=theme, auto_save=auto_save,
        allow_prerelease=allow_prerelease)


def save_preferences(path, preferences):
    """原子写入偏好文件，只保留主题、自动保存与预发布开关。

    Args:
        path: 偏好文件路径，父目录会按需创建。
        preferences: 待保存的偏好。

    Raises:
        OSError: 目录创建、临时写入或原子替换失败。
    """
    path = Path(path)
    contents = _render(preferences)
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = None
    temporary = None
    try:
        descriptor, temporary = tempfile.mkstemp(
            dir=path.parent, prefix=f'.{path.name}.', suffix='.tmp')
        with os.fdopen(descriptor, 'w', encoding='utf-8', newline='\n') as stream:
            descriptor = None
            stream.write(contents)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        temporary = None
    finally:
        if descriptor is not None:
            os.close(descriptor)
        if temporary is not None:
            try:
                os.unlink(temporary)
            except OSError:
                pass


def _render(preferences):
    """把偏好渲染为 INI 文本，只写受支持的两组键。

    Args:
        preferences: 待渲染的偏好。

    Returns:
        str: INI 文本。
    """
    parser = configparser.ConfigParser(interpolation=None)
    parser[_SECTION_APPEARANCE] = {_KEY_THEME: preferences.theme}
    parser[_SECTION_EDITING] = {
        _KEY_AUTO_SAVE: 'true' if preferences.auto_save else 'false'}
    parser[_SECTION_UPDATES] = {
        _KEY_ALLOW_PRERELEASE:
            'true' if preferences.allow_prerelease else 'false'}
    buffer = []
    for section in parser.sections():
        buffer.append(f'[{section}]')
        for key, value in parser[section].items():
            buffer.append(f'{key} = {value}')
        buffer.append('')
    return '\n'.join(buffer)
