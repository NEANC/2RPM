"""全部输入均由临时目录、历史默认值或虚构数据生成，不接触个人配置。"""
import ast
from io import StringIO
from pathlib import Path
import subprocess

import pytest
from ruamel.yaml import YAML

from migrator import migrate, MigrationError

REPO = Path(__file__).resolve().parents[2]
TAGS = ("v3.20.2 v3.20.3 v3.20.4 v3.21.0 v3.23.0 v3.23.5 v3.23.6 "
        "v4.0.0-Alpha v4.0.0-Beta v4.0.0-Beta.1 v4.0.0-Beta.2 v4.0.0-Beta.3 "
        "v4.0.0-RC.1 v4.0.0-RC.2").split()


def convert(folder, text):
    """保证同目录另存，源文件与其他文件原样保留。"""
    source = folder / "我的 任务.YmL"
    source.write_bytes(text.encode("utf-8-sig"))
    before = source.read_bytes()
    dest, notes = migrate(source)
    assert source.read_bytes() == before
    assert dest == folder / "我的 任务.v5.yaml"
    assert not list(folder.glob(".*.yaml"))
    return YAML(typ="safe", pure=True).load(dest), "\n".join(notes)


def test_v3_full(tmp_path):
    """无单位毫秒、小数秒、日志、推送和外部动作都要迁移。"""
    data, notes = convert(tmp_path, r"""
monitor_settings:
  process_name: MyApp.EXE
  timeout_warning_interval: '1500'
  monitor_loop_interval_ms: 450
wait_process_settings:
  max_wait_time: 1.25m
  wait_process_check_interval: 12.5
push_settings:
  push_templates:
    process_end_notification:
      enable: true
      title: 中文
      content: |
        结束 {process_name}
        主机 {host_name}
    process_timeout_warning: {enable: false}
    process_wait_timeout_warning: {content: '{process_wait_time}'}
    external_program_execution_notification: {enable: true}
  push_channel_settings:
    push_channel:
      - {provider: serverchan, sckey: 'SCT-x'}
      - {provider: qmsg, key: '01234', qq: '123'}
  push_error_retry: {retry_interval: '125', max_retry_count: 4}
external_program_settings:
  timeout_count_threshold: 9
  external_program_path: .\end.bat
  another_external_program_path: D:\timeout.cmd
  external_program_on_wait_timeout_path: .\wait.py
log_settings:
  log_directory: my logs
  max_log_files: 11
  log_retention_days: 20
  enable_log_file: false
  log_level: DEBUG
  log_filename: custom
""")
    assert data["monitor"]["target"] == "MyApp.EXE"
    assert data["monitor"]["mode"] == "watch"
    assert data["monitor"]["common"] == dict(timeout_interval="1.5s", loop_interval="0.45s",
        timeout_threshold=9, max_wait="1.25m", check_interval="0.0125s")
    assert data["external"] == dict(on_end=r".\end.bat", on_timeout=r"D:\timeout.cmd", on_wait_timeout=r".\wait.py")
    assert data["log"] == dict(log_directory="my logs", max_log_files=11, retention_days=20)
    assert "log_level" in notes and "enable_log_file" in notes and "log_filename" in notes
    push = data["push"]
    assert push["retry"] == dict(interval="0.125s", max_count=4)
    assert set(push["templates"]) == {"on_end", "on_timeout", "on_external", "on_wait_timeout"}
    assert push["templates"]["on_end"]["content"] == "结束 {process_name}\n主机 {host_name}\n"
    assert push["push_channel_settings"]["channels"][1]["key"] == "01234"


@pytest.mark.parametrize("choice,expected", [
    ("ServerChan", [{"provider": "serverchan", "sckey": "SCT-active"}]),
    ("OnePush", [{"provider": "qmsg", "key": "other"}]),
])
def test_v3_early(tmp_path, choice, expected):
    """早期 v3 只迁移选择的通道，另一份密钥不进入副本。"""
    data, _ = convert(tmp_path, f"""
monitor_settings: {{process_name: A.exe}}
push_settings:
  push_channel_settings:
    choose: {choice}
    serverchan_key: SCT-active
    push_channel: qmsg
    push_channel_key: other
""")
    assert data["push"]["push_channel_settings"]["channels"] == expected


def test_v3_task(tmp_path):
    """计划任务使用完整路径，不能回退成默认进程。"""
    data, _ = convert(tmp_path, r"""
monitor_settings: {monitor_mode: task_scheduler, process_name: ignored.exe}
task_monitor_settings: {task_name: '\分组\任务', lookback_minutes: 43}
push_settings:
  push_channel_settings:
    push_channel: '{serverchan, SCT-a}; {qmsg, test}'
""")
    assert data["monitor"]["mode"] == "watch"
    assert data["monitor"]["target"] == r"\分组\任务"
    assert data["monitor"]["watch"]["lookback_minutes"] == 43
    assert "qmsg" in data["push"]["push_channel_settings"]["channels"]


def test_v4_flat(tmp_path):
    """旧 v4 的裸时间是秒，启动路径与参数相对于原目录解析。"""
    (tmp_path / "永不执行.cmd").write_text("@echo yes > ran.txt\n")
    data, _ = convert(tmp_path, r"""
monitor: {monitor_mode: launch, process_name: ignored.exe, timeout_interval: 1.5, loop_interval: '0.2s'}
launch: {type: program, path: '永不执行.cmd', args: '--one two', cwd: '.'}
task: {task_name: '\忽略', lookback_minutes: 8}
wait: {max_wait: 50, check_interval: -0.25}
external: {timeout_threshold: 8, on_timeout: '.\after.py'}
push:
  retry: {interval: 1.5, max_count: 3}
""")
    assert not (tmp_path / "ran.txt").exists()
    assert data["monitor"]["mode"] == "launch"
    assert data["monitor"]["target"] == r".\永不执行.cmd"
    assert data["monitor"]["launch"] == dict(args="--one two", cwd=".")
    assert data["monitor"]["common"] == dict(timeout_interval=1.5, loop_interval="0.2s",
        max_wait=50, check_interval=-0.25, timeout_threshold=8)
    assert data["push"]["retry"]["interval"] == 1.5
    assert data["external"] == dict(on_timeout=r".\after.py")
    assert not (set(data) & {"task", "launch", "wait"})


@pytest.mark.parametrize("mode,expected", [("psutil", "app.exe"), ("task_scheduler", r"\Watch"), ("launch", r"\Run")])
def test_v4_nested(tmp_path, mode, expected):
    """嵌套的三套目标按当前模式取值。"""
    data, _ = convert(tmp_path, r"""
monitor:
  mode: MODE
  common: {timeout_threshold: 5}
  psutil: {process_name: app.exe}
  task_scheduler: {task_name: '\Watch', lookback_minutes: 15}
  launch: {type: task, task_name: '\Run', path: C:\missing.exe}
""".replace("MODE", mode))
    assert data["monitor"]["target"] == expected
    assert data["monitor"]["mode"] == ("launch" if mode == "launch" else "watch")
    assert data["monitor"]["common"]["timeout_threshold"] == 5


def test_v4_current(tmp_path):
    """兼容格式保留注释、换行、截图开关和模板原文。"""
    text = "# 自定义\r\nmonitor: {mode: watch, target: app.exe}\r\npush:\r\n  screenshot: {retention: {enabled: null, max_days: 5}}\r\n"
    data, _ = convert(tmp_path, text)
    assert (tmp_path / "我的 任务.v5.yaml").read_bytes().decode("utf-8-sig") == text
    assert data["push"]["screenshot"]["retention"]["enabled"] is None


def test_v4_literals(tmp_path):
    """按 v4 规则保留版本标记、反引号和变量名，不读取或写入环境变量值。"""
    data, _ = convert(tmp_path, """
monitor: {target: sample.exe}
push:
  screenshot:
    targets:
      - {provider: window, target: App@{version}, out: shot}
    image_host:
      - {provider: catbox, token: BACKTICKa;b,#{}BACKTICK}
""".replace("BACKTICK", chr(96)))
    screen = data["push"]["screenshot"]
    assert screen["targets"][0]["target"] == "App@{version}"
    assert screen["image_host"][0]["token"] == "a;b,#{}"


@pytest.mark.parametrize("text,part", [
    ("monitor_settings: {monitor_mode: psutil}", "process_name"),
    ("monitor: {target: A.exe, target: other.exe}", "重复"),
    ("monitor: {target: A.exe}\nmonitor_settings: {process_name: b.exe}", "混"),
    ("monitor: {monitor_mode: psutil, process_name: A.exe, target: other.exe}", "混"),
    ("monitor: {mode: launch, target: '.\\missing.exe'}", "目标"),
    ("monitor: {mode: invalid, target: example.exe}", "mode"),
    ("monitor: {target: A.exe}\npush: {push_channel_settings: {channels: [{provider: line, key: PRIVATE}]}}", "通道"),
    ("monitor: {target: A.exe}\npush: {templates: {on_end: {content: '{PRIVATE}'}}}", "on_end"),
    ("monitor_settings: {monitor_mode: task_scheduler}\ntask_monitor_settings: {task_name: 无目录}", "完整"),
    ("monitor: {target: !!python/object:PRIVATE {}}", "YAML"),
    ("monitor: {target: A.exe}\nprivate: [PRIVATE", "YAML"),
    ("log: {}", "识别"),
])
def test_fail_closed(tmp_path, text, part):
    """无效输入与 v5 拒绝的设置不能留下副本或泄露原文。"""
    source = tmp_path / "错误.yaml"
    source.write_bytes(text.encode())
    with pytest.raises(MigrationError) as info:
        migrate(source)
    assert part in str(info.value)
    assert "PRIVATE" not in str(info.value)
    assert list(tmp_path.iterdir()) == [source]
    assert source.read_bytes() == text.encode()


def test_existing(tmp_path):
    """重复运行不得覆盖原件或已修改的副本。"""
    source = tmp_path / "config.YAML"
    source.write_text("monitor: {target: a.exe}")
    dest, _ = migrate(source)
    dest.write_bytes(b"keep")
    with pytest.raises(MigrationError, match="已存在"):
        migrate(source)
    assert dest.read_bytes() == b"keep"
    assert source.read_text() == "monitor: {target: a.exe}"


@pytest.mark.parametrize("tag", TAGS)
def test_published_defaults(tmp_path, tag):
    """静态提取历次发布的默认配置，逐份交给正式版只读检查。"""
    code = subprocess.check_output(["git", "-C", REPO, "show", tag + ":modules/config.py"]).decode("utf-8-sig")
    node = next(n for n in ast.parse(code).body if isinstance(n, ast.Assign)
                and getattr(n.targets[0], "id", "") == "DEFAULT_VALUES")
    defaults = ast.literal_eval(node.value)
    buf = StringIO()
    YAML().dump(defaults, buf)
    data, notices = convert(tmp_path, buf.getvalue())
    assert data["monitor"]["target"] == "notepad.exe"
    assert data["monitor"]["mode"] == "watch"
    assert data["monitor"]["common"]["timeout_threshold"] == 3
    assert data["push"]["templates"]["on_end"]["content"].startswith("主机")
    assert data["external"].get("on_end", "") == ""
    assert "示例" in notices
    if tag.startswith("v3.2") and tag < "v3.23.5":
        assert not data["push"]["push_channel_settings"]["channels"]
    else:
        assert len(data["push"]["push_channel_settings"]["channels"]) == 5


def test_v3_both_times(tmp_path):
    """与 v3 官方迁移逻辑一样，旧 _ms 值覆盖后来补写的同名缺省值。"""
    data, notes = convert(tmp_path, """
monitor_settings: {process_name: sample.exe, monitor_loop_interval: 1s, monitor_loop_interval_ms: 225}
push_settings:
  push_error_retry: {retry_interval_ms: 700, retry_interval: 3s}
""")
    assert data["monitor"]["common"]["loop_interval"] == "0.225s"
    assert data["push"]["retry"]["interval"] == "0.7s"
    assert "monitor_loop_interval_ms" in notes and "retry_interval_ms" in notes


def test_v4_examples_keep_comments(tmp_path):
    """新布局清空示例外部动作后，保留用户注释和自定义路径。"""
    data, notes = convert(tmp_path, r"""# 我的备注
monitor: {target: demo.exe}
external:
  on_end: C:\path\to\your\script.bat
  on_timeout: D:\apps\after.py  # 只在超时执行
""")
    assert data["external"] == {"on_end": "", "on_timeout": r"D:\apps\after.py"}
    out = (tmp_path / "我的 任务.v5.yaml").read_text(encoding="utf-8")
    assert "# 我的备注" in out and "# 只在超时执行" in out
    assert "示例" in notes


@pytest.mark.parametrize("settings", [
    "channels: [{provider: qmsg, key: PRIVATE}]",
    "choose: ServerChan, push_channel: {provider: qmsg, key: PRIVATE}",
    "choose: OnePush, push_channel: [qmsg, PRIVATE], push_channel_key: PRIVATE",
])
def test_v3_ambiguous_channels(tmp_path, settings):
    """新旧通道格式混用时，不能静默把通知变成空列表。"""
    field = "monitor_settings: {process_name: demo.exe}\npush_settings:\n  push_channel_settings: {"
    with pytest.raises(MigrationError, match="通道") as info:
        convert(tmp_path, field + settings + "}\n")
    assert "PRIVATE" not in str(info.value)
    assert len(list(tmp_path.iterdir())) == 1


def test_v3_positional_order(tmp_path):
    """不按字母顺序重排历史位置参数，也不丢失备用通道。"""
    data, _ = convert(tmp_path, """
monitor_settings: {process_name: demo.exe}
push_settings:
  push_channel_settings:
    push_channel:
      - {telegram, zzz, aaa}
      - {provider: qmsg, key: second}
""")
    rows = data["push"]["push_channel_settings"]["channels"]
    assert list(rows[0]) == ["telegram", "zzz", "aaa"]
    assert rows[1] == {"provider": "qmsg", "key": "second"}


def test_no_race_overwrite(tmp_path, monkeypatch):
    """模拟校验中途其他程序保存同名配置，仍然保住该文件。"""
    import migrator
    src = tmp_path / "existing.yml"
    src.write_bytes(b"monitor: {target: sample.exe}")
    dst = tmp_path / "existing.v5.yaml"
    monkeypatch.setattr(migrator, "check", lambda _: dst.write_bytes(b"newly-created"))
    with pytest.raises(MigrationError, match="已存在"):
        migrate(src)
    assert dst.read_bytes() == b"newly-created"
    assert set(tmp_path.iterdir()) == {src, dst}


def test_no_checker_no_output(tmp_path, monkeypatch):
    """校验器不可用时不得悄悄保存未经校验的结果。"""
    import migrator
    monkeypatch.setattr(migrator, "CHECKER", tmp_path / "missing.exe")
    with pytest.raises(MigrationError, match="校验程序"):
        convert(tmp_path, "monitor: {target: demo.exe}")
    assert len(list(tmp_path.iterdir())) == 1


@pytest.mark.parametrize("monitor", ["{target: demo.exe}", "{monitor_mode: psutil, process_name: demo.exe}"])
def test_v4_empty_channels(tmp_path, monitor):
    """v4 以空映射表示未配置通道，v5 要求空列表。"""
    data, _ = convert(tmp_path, "monitor: " + monitor + "\npush:\n  push_channel_settings:\n    channels: {}\n")
    assert data["push"]["push_channel_settings"]["channels"] == []
