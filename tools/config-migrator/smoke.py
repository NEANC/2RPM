"""在独立目录用合成配置验证成品，只操作本次启动的进程窗口。"""
import ctypes
from pathlib import Path
from subprocess import Popen, CREATE_NO_WINDOW, TimeoutExpired
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep

import psutil
import win32con
import win32gui
import win32process
from ruamel.yaml import YAML

EXE = Path(sys.argv[1] if len(sys.argv) > 1 else "dist/2RPM-旧版配置迁移器.exe").absolute()
TITLE = "2RPM 旧版配置迁移器"


def windows(pid):
    """只检索本次 PyInstaller 引导程序创建的窗口。"""
    children = {p.pid for p in psutil.Process(pid).children(recursive=True)}
    result = {}

    def visit(hwnd, _):
        """按所属进程过滤，排除隐藏辅助窗口。"""
        if win32process.GetWindowThreadProcessId(hwnd)[1] in children | {pid} and win32gui.IsWindowVisible(hwnd):
            result[win32gui.GetWindowText(hwnd)] = hwnd
        return True

    win32gui.EnumWindows(visit, 0)
    return result


def preview(hwnd):
    """只捕获测试程序的结果窗口，用于检查中文提示和排版。"""
    import win32ui
    from PIL import Image
    left, top, right, bottom = win32gui.GetWindowRect(hwnd)
    width, height = right-left, bottom-top
    hdc = win32gui.GetWindowDC(hwnd)
    source = win32ui.CreateDCFromHandle(hdc)
    target = source.CreateCompatibleDC()
    bitmap = win32ui.CreateBitmap()
    bitmap.CreateCompatibleBitmap(source, width, height)
    target.SelectObject(bitmap)
    try:
        assert ctypes.windll.user32.PrintWindow(hwnd, target.GetSafeHdc(), 2)
        im = Image.frombuffer("RGB", (width, height), bitmap.GetBitmapBits(True), "raw", "BGRX", 0, 1)
        im.save("smoke-window.png")
    finally:
        target.DeleteDC()
        source.DeleteDC()
        win32gui.ReleaseDC(hwnd, hdc)
        win32gui.DeleteObject(bitmap.GetHandle())


def launch(folder, inputs, ready, capture=False):
    """等待选取或结果窗口，完成后向该窗口发送关闭消息。"""
    p = Popen([EXE, *inputs], cwd=folder, creationflags=CREATE_NO_WINDOW)
    start = monotonic()
    try:
        while p.poll() is None and monotonic()-start < 35:
            views = windows(p.pid)
            expected = TITLE if inputs else "选择 2RPM v3 / v4 配置文件（可多选）"
            if expected in views and ready():
                sleep(0.7)
                if capture:
                    preview(views[expected])
                print(f"{expected} OK, {monotonic()-start:.2f}s")
                win32gui.PostMessage(views[expected], win32con.WM_CLOSE, 0, 0)
                assert p.wait(timeout=10) == 0
                return
            if any("Failed" in s or "Error" in s or "Unhandled" in s for s in views):
                raise AssertionError(list(views))
            sleep(.1)
        raise AssertionError((p.poll(), list(views), sorted(f.name for f in folder.iterdir())))
    finally:
        if p.poll() is None:
            for handle in windows(p.pid).values():
                win32gui.PostMessage(handle, win32con.WM_CLOSE, 0, 0)
            try:
                p.wait(5)
            except TimeoutExpired:
                p.terminate()


def smoke(folder):
    """校验覆盖保护、混合结果、错误脱敏、相对路径和只读行为。"""
    files = {
        "一 进程.YmL": "monitor_settings: {process_name: Demo.exe, monitor_loop_interval: 275}\n",
        "二 启动.YAML": r"monitor: {monitor_mode: launch}" + "\n" + r"launch: {type: program, path: '.\运行.cmd'}",
        "三 已有.yaml": "monitor: {target: a.exe}",
        "三 已有.v5.yaml": "原有副本应保持不变",
        "四 错误.yaml": "monitor: {target: a.exe}\npush: {templates: {on_end: {content: '{PRIVATE}'}}}",
        "五 计划任务.yaml": "monitor_settings: {monitor_mode: task_scheduler}\ntask_monitor_settings: {task_name: '\\测试\\任务'}\n",
        "运行.cmd": r'@echo STOP > "%~dp0executed.txt"',
    }
    for name, data in files.items():
        (folder / name).write_bytes(data.encode("utf-8"))
    inputs = [folder / n for n in files if "v5." not in n and not n.endswith(".cmd")]
    results = [inputs[n].with_suffix(".v5.yaml") for n in (0, 1, 4)]
    launch(folder, inputs, lambda: results[-1].exists(), capture=True)
    print([r.name for r in results if r.exists()])
    assert set(folder.iterdir()) == {folder / n for n in files} | set(results)
    assert all((folder / n).read_bytes() == v.encode("utf-8") for n, v in files.items())
    a, b, c = (YAML(typ="safe", pure=True).load(path)["monitor"] for path in results)
    assert a["common"]["loop_interval"] == "0.275s"
    assert b["mode"] == "launch" and b["target"] == r".\运行.cmd"
    assert c["mode"] == "watch" and c["target"] == r"\测试\任务"
    print("批量另存、中文路径、错误拦截、未执行目标、旧文件保护均通过")
    launch(folder, [], lambda: True)


def releases(folder):
    """用单文件成品批量转换所有历史发行版的默认配置，再单独复验每份副本。"""
    import ast
    import subprocess
    from test_migrator import REPO, TAGS
    from migrator import CHECKER
    docs = {}
    for tag in TAGS:
        code = subprocess.check_output(["git", "-C", REPO, "show", tag + ":modules/config.py"]).decode("utf-8-sig")
        defaults = ast.literal_eval(next(n.value for n in ast.parse(code).body if isinstance(n, ast.Assign)
                                         and getattr(n.targets[0], "id", "") == "DEFAULT_VALUES"))
        path = folder / (tag + ".yaml")
        yaml = YAML()
        yaml.indent(mapping=2, sequence=4, offset=2)
        yaml.dump(defaults, path)
        docs[path] = path.read_bytes()
    empty = folder / "空通道.yaml"
    docs[empty] = b"monitor: {target: demo.exe}\npush: {push_channel_settings: {channels: {}}}\n"
    dual = folder / "毫秒优先.yml"
    docs[dual] = b"monitor_settings: {process_name: demo.exe, monitor_loop_interval: 1s, monitor_loop_interval_ms: 350}"
    for file in (empty, dual):
        file.write_bytes(docs[file])
    launch(folder, list(docs), lambda: dual.with_suffix(".v5.yaml").exists())
    for file, original in docs.items():
        assert file.read_bytes() == original
        dest = file.with_suffix(".v5.yaml")
        assert dest.exists(), file.name
        cfg = YAML(typ="safe", pure=True).load(dest)
        if file == empty:
            assert cfg["push"]["push_channel_settings"]["channels"] == []
        elif file == dual:
            assert cfg["monitor"]["common"]["loop_interval"] == "0.35s"
        else:
            assert cfg["monitor"]["target"] == "notepad.exe"
            assert cfg["external"]["on_end"] == ""
            assert cfg["push"]["templates"]["on_end"]["title"] == "进程结束通报"
        result = subprocess.run([CHECKER, "--check", "-c", dest], capture_output=True, creationflags=CREATE_NO_WINDOW)
        assert result.returncode == 0 and "配置校验通过" in result.stdout.decode(), file.name
    assert len(list(folder.iterdir())) == 2 * len(docs)
    print(f"正式版二次校验通过 {len(docs)} 份，含 {len(TAGS)} 个历史版本，未修改原件。")


if __name__ == "__main__":
    ctypes.windll.shcore.SetProcessDpiAwareness(1)
    with TemporaryDirectory(prefix="验证 副本 ", dir=Path(__file__).parent) as temp:
        smoke(Path(temp))
    with TemporaryDirectory(prefix="发布样例 ", dir=Path(__file__).parent) as temp:
        releases(Path(temp))
