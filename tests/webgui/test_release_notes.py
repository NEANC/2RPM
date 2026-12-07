#!/usr/bin/env python3
# -_- coding: utf-8 -_-
"""发布辅助脚本的离线单元测试：基线选择、GUI 检测、分类日志。"""

import pytest

from tools import release_notes


def _release(tag, commit, published_at, *, draft=False):
    """构造一条 GitHub 发布候选。

    Args:
        tag: 发布 tag。
        commit: tag 指向的完整提交。
        published_at: 发布时间文本。
        draft: 是否为草稿发布。

    Returns:
        dict: 与接口一致的候选发布。
    """
    return {
        'tag': tag,
        'commit': commit,
        'published_at': published_at,
        'draft': draft,
    }


def _api_release(tag, published_at, *, draft=False):
    """构造一条 GitHub API 原始发布对象。

    Args:
        tag: 发布 tag。
        published_at: 发布时间文本。
        draft: 是否为草稿发布。

    Returns:
        dict: 与 API 字段一致的发布对象。
    """
    return {
        'tag_name': tag,
        'published_at': published_at,
        'draft': draft,
    }


def _commit(sha, message, paths):
    """构造一条待渲染的提交。

    Args:
        sha: 完整提交 SHA。
        message: 提交信息，含正文。
        paths: 该提交触及的路径。

    Returns:
        dict: 与接口一致的提交。
    """
    return {'sha': sha, 'message': message, 'paths': paths}


def _items(text):
    """返回日志中的条目行。

    Args:
        text: 渲染后的日志文本。

    Returns:
        list[str]: 以 ``- `` 开头的条目行。
    """
    return [line for line in text.splitlines() if line.startswith('- ')]


def test_previous_release_tag_selects_latest_reachable():
    candidates = [
        _release('v1.0.0', 'a' * 40, '2026-01-01T00:00:00Z'),
        _release('v2.0.0', 'b' * 40, '2026-02-01T00:00:00Z'),
    ]

    selected = release_notes.previous_release_tag(
        candidates, current_tag='v3.0.0', target_sha='c' * 40,
        reachable={'a' * 40, 'b' * 40})

    assert selected == 'v2.0.0'


def test_previous_release_tag_ignores_unreachable_and_draft():
    candidates = [
        _release('v2.0.0', 'b' * 40, '2026-02-01T00:00:00Z', draft=True),
        _release('v3.0.0', 'c' * 40, '2026-03-01T00:00:00Z'),
        _release('v1.0.0', 'a' * 40, '2026-01-01T00:00:00Z'),
    ]

    selected = release_notes.previous_release_tag(
        candidates, current_tag='v4.0.0', target_sha='d' * 40,
        reachable={'a' * 40})

    assert selected == 'v1.0.0'


def test_previous_release_tag_excludes_current_tag():
    candidates = [
        _release('v2.0.0', 'b' * 40, '2026-02-01T00:00:00Z'),
        _release('v1.0.0', 'a' * 40, '2026-01-01T00:00:00Z'),
    ]

    selected = release_notes.previous_release_tag(
        candidates, current_tag='v2.0.0', target_sha='c' * 40,
        reachable={'a' * 40, 'b' * 40})

    assert selected == 'v1.0.0'


def test_previous_release_tag_returns_none_for_empty_candidates():
    assert release_notes.previous_release_tag(
        [], current_tag='v1.0.0', target_sha='a' * 40,
        reachable={'a' * 40}) is None


def test_previous_release_tag_returns_none_when_all_unreachable():
    candidates = [
        _release('v1.0.0', 'a' * 40, '2026-01-01T00:00:00Z'),
    ]

    assert release_notes.previous_release_tag(
        candidates, current_tag='v2.0.0', target_sha='b' * 40,
        reachable={'b' * 40}) is None


def test_previous_release_tag_tie_breaks_by_tag_desc():
    candidates = [
        _release('v1.2.0', 'a' * 40, '2026-01-01T00:00:00Z'),
        _release('v1.3.0', 'b' * 40, '2026-01-01T00:00:00Z'),
    ]

    selected = release_notes.previous_release_tag(
        candidates, current_tag='v2.0.0', target_sha='c' * 40,
        reachable={'a' * 40, 'b' * 40})

    assert selected == 'v1.3.0'


@pytest.mark.parametrize('path', (
    'modules/webgui/host.py',
    'frontend/dist/index.html',
    '2RPM_gui.py',
))
def test_gui_paths_changed_matches_gui_scope(path):
    assert release_notes.gui_paths_changed([path]) is True


@pytest.mark.parametrize('path', (
    'modules/webgui2/app.py',
    'modules/core.py',
    '2RPM.py',
    'README.md',
))
def test_gui_paths_changed_ignores_non_gui_scope(path):
    assert release_notes.gui_paths_changed([path]) is False


def test_gui_paths_changed_returns_false_for_empty():
    assert release_notes.gui_paths_changed([]) is False


def test_classify_commit_gui_only():
    assert release_notes.classify_commit([
        'modules/webgui/host.py',
        'frontend/dist/index.html',
        '2RPM_gui.py',
    ]) == 'gui'


def test_classify_commit_cli_only():
    assert release_notes.classify_commit([
        '2RPM.py',
        '2RPM.spec',
        'modules/core.py',
    ]) == 'cli'


def test_classify_commit_misc_for_other_paths():
    assert release_notes.classify_commit(['README.md']) == 'misc'


@pytest.mark.parametrize('paths', (
    ['2RPM_gui.py', '2RPM.py'],
    ['modules/webgui/host.py', 'modules/core.py'],
    ['frontend/app.js', '.github/workflows/build.yml'],
))
def test_classify_commit_misc_for_mixed(paths):
    assert release_notes.classify_commit(paths) == 'misc'


def test_classify_mixed_commit_is_misc_once():
    commit = _commit(
        'a' * 40, 'feat(gui): 同时改动两端', ['2RPM_gui.py', '2RPM.py'])

    text = release_notes.render_changelog(
        [commit], tag='v4.0.0', version='v4.0.0', prerelease=False,
        first_release=False, comparison_base='v3.9.0', repository='o/r')

    assert release_notes.classify_commit(commit['paths']) == 'misc'
    assert text.count('- aaaaaaa ') == 1
    assert '### 杂项' in text
    assert '### GUI' not in text
    assert '### CLI' not in text


def _many_commits(count, paths=('frontend/app.js',)):
    """生成按新到旧排列的定长提交列表。

    Args:
        count: 提交数量。
        paths: 每条提交触及的路径。

    Returns:
        list[dict]: 提交列表。
    """
    return [
        _commit(f'{index:040x}', f'feat: 改动 {index}', list(paths))
        for index in range(count, 0, -1)
    ]


def test_changelog_first_release_lists_eight_and_no_link():
    commits = _many_commits(12)

    text = release_notes.render_changelog(
        commits, tag='v4.0.0', version='v4.0.0', prerelease=False,
        first_release=True, comparison_base=None, repository='o/r')

    assert len(_items(text)) == 8
    assert 'Full Changelog' not in text


def test_changelog_prerelease_lists_eight_at_limit_without_link():
    commits = _many_commits(8)

    text = release_notes.render_changelog(
        commits, tag='v4.0.0-rc.1', version='v4.0.0-rc.1', prerelease=True,
        first_release=False, comparison_base='v3.0.0', repository='o/r')

    assert len(_items(text)) == 8
    assert 'Full Changelog' not in text


def test_changelog_prerelease_appends_link_when_over_limit():
    commits = _many_commits(9)

    text = release_notes.render_changelog(
        commits, tag='v4.0.0-rc.1', version='v4.0.0-rc.1', prerelease=True,
        first_release=False, comparison_base='v3.0.0', repository='o/r')

    assert len(_items(text)) == 8
    assert (
        '**Full Changelog**: https://github.com/o/r/compare/v3.0.0...'
        'v4.0.0-rc.1') in text


def test_changelog_stable_lists_fifteen_and_always_links():
    commits = _many_commits(20)

    text = release_notes.render_changelog(
        commits, tag='v4.0.0', version='v4.0.0', prerelease=False,
        first_release=False, comparison_base='v3.0.0', repository='o/r')

    assert len(_items(text)) == 15
    assert (
        '**Full Changelog**: https://github.com/o/r/compare/v3.0.0...v4.0.0'
        in text)


def test_changelog_stable_links_even_with_few_commits():
    commits = _many_commits(3)

    text = release_notes.render_changelog(
        commits, tag='v4.0.0', version='v4.0.0', prerelease=False,
        first_release=False, comparison_base='v3.9.0', repository='o/r')

    assert 'Full Changelog' in text


def test_changelog_filters_revert_pair_by_full_sha():
    original = _commit('a' * 40, 'feat: 将被回退', ['2RPM.py'])
    revert = _commit(
        'c' * 40,
        'Revert "feat: 将被回退"\n\nThis reverts commit ' + 'a' * 40 + '.',
        ['2RPM.py'])
    lookalike = _commit('a' * 39 + 'b', 'feat: 相似前缀', ['2RPM.py'])
    kept = _commit('b' * 40, 'feat: 保留', ['2RPM.py'])

    text = release_notes.render_changelog(
        [revert, original, lookalike, kept], tag='v4.0.0', version='v4.0.0',
        prerelease=False, first_release=False, comparison_base='v3.0.0',
        repository='o/r')

    assert '将被回退' not in text
    assert 'Revert' not in text
    assert '相似前缀' in text
    assert '保留' in text


def test_changelog_omits_empty_groups():
    commits = _many_commits(2, paths=('frontend/app.js',))

    text = release_notes.render_changelog(
        commits, tag='v4.0.0', version='v4.0.0', prerelease=False,
        first_release=False, comparison_base='v3.0.0', repository='o/r')

    assert '### GUI' in text
    assert '### CLI' not in text
    assert '### 杂项' not in text


def test_changelog_orders_groups_gui_cli_misc():
    commits = [
        _commit('1' * 40, 'feat(gui): a', ['frontend/app.js']),
        _commit('2' * 40, 'feat(cli): b', ['2RPM.py']),
        _commit('3' * 40, 'docs: c', ['README.md']),
    ]

    text = release_notes.render_changelog(
        commits, tag='v4.0.0', version='v4.0.0', prerelease=False,
        first_release=False, comparison_base='v3.0.0', repository='o/r')

    assert text.index('### GUI') < text.index('### CLI') < text.index('### 杂项')


def test_candidate_releases_parses_lazily_until_first_reachable(monkeypatch):
    """验证倒序解析到首个可达 tag 即停止，跳过更新但不可达的候选。

    场景：
    - v2.0.0（较新）解析成功但提交不在 reachable 中，应跳过；
    - v1.0.0（较旧）解析成功且可达，应被选中并停止；
    - v0.9.0（最旧）tag 在本地缺失（rev-parse 抛错），不得被解析。
    """
    calls = []

    def fake_git(*args):
        if args[0] != 'rev-parse':
            raise AssertionError(f'意外的 Git 调用：{args}')
        tag = args[1].split('^')[0]
        calls.append(tag)
        if tag == 'v2.0.0':
            return 'b' * 40 + '\n'
        if tag == 'v1.0.0':
            return 'a' * 40 + '\n'
        raise release_notes.ReleaseError('缺少 tag')

    monkeypatch.setattr(release_notes, '_git', fake_git)

    releases = [
        _api_release('v1.0.0', '2026-01-01T00:00:00Z'),
        _api_release('v2.0.0', '2026-02-01T00:00:00Z'),
        _api_release('v0.9.0', '2025-12-01T00:00:00Z'),
    ]

    candidates = release_notes._candidate_releases(
        releases, current_tag='v3.0.0', stable_only=False,
        reachable={'a' * 40})

    assert candidates == [{
        'tag': 'v1.0.0',
        'commit': 'a' * 40,
        'published_at': '2026-01-01T00:00:00Z',
        'draft': False,
    }]
    assert calls == ['v2.0.0', 'v1.0.0']


def test_detect_gui_raises_on_api_failure(monkeypatch):
    def failing(_repository):
        raise release_notes.ReleaseError('API 失败')

    monkeypatch.setattr(release_notes, 'fetch_releases', failing)

    with pytest.raises(release_notes.ReleaseError):
        release_notes.detect_gui('v2.0.0', 'a' * 40, repository='o/r')


def test_detect_gui_first_release_returns_true(monkeypatch):
    monkeypatch.setattr(release_notes, 'fetch_releases', lambda _repository: [])
    monkeypatch.setattr(
        release_notes, '_git', lambda *_args: 'b' * 40 + '\n')

    changed = release_notes.detect_gui('v1.0.0', 'b' * 40, repository='o/r')

    assert changed is True


def test_detect_gui_reports_gui_change(monkeypatch):
    previous = _api_release('v1.0.0', '2026-01-01T00:00:00Z')
    monkeypatch.setattr(
        release_notes, 'fetch_releases', lambda _repository: [previous])
    monkeypatch.setattr(
        release_notes, '_git', lambda *_args: 'a' * 40 + '\n')
    monkeypatch.setattr(
        release_notes, '_git_paths',
        lambda _base, _target: ['frontend/app.js'])

    assert release_notes.detect_gui(
        'v2.0.0', 'a' * 40, repository='o/r') is True


def test_detect_gui_ignores_cli_only_change(monkeypatch):
    previous = _api_release('v1.0.0', '2026-01-01T00:00:00Z')
    monkeypatch.setattr(
        release_notes, 'fetch_releases', lambda _repository: [previous])
    monkeypatch.setattr(
        release_notes, '_git', lambda *_args: 'a' * 40 + '\n')
    monkeypatch.setattr(
        release_notes, '_git_paths',
        lambda _base, _target: ['2RPM.py', 'modules/core.py'])

    assert release_notes.detect_gui(
        'v2.0.0', 'a' * 40, repository='o/r') is False
