#!/usr/bin/env python3
# -_- coding: utf-8 -_-
"""最小 CLI 控制组探针：报告独立控制台后保持存活，直至被回收。"""

import argparse
import ctypes
import json
import sys
import time
from pathlib import Path

DEFAULT_HOLD_SECONDS = 5.0
_SLEEP_SECONDS = 0.05


def _has_console():
    """判断当前进程是否附加到控制台。

    Returns:
        bool: 存在控制台窗口时为 True。
    """
    kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel32.GetConsoleWindow.restype = ctypes.c_void_p
    return bool(kernel32.GetConsoleWindow())


def _write_report(path, payload):
    """把控制组观测结果写入 UTF-8 JSON 文件。

    Args:
        path: 报告路径。
        payload: 可 JSON 序列化的观测结果。
    """
    Path(path).write_text(
        json.dumps(payload, ensure_ascii=False), encoding='utf-8')


def main(argv):
    """写出控制台观测后保持存活。

    Args:
        argv: 不含程序名的参数列表。

    Returns:
        int: 进程返回码。
    """
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument('--hold', type=float, default=DEFAULT_HOLD_SECONDS)
    parser.add_argument('--report', default=None)
    options = parser.parse_args(argv)
    payload = {
        'console': _has_console(),
        'stdin_none': sys.stdin is None,
        'pid': __import__('os').getpid(),
    }
    if options.report:
        _write_report(options.report, payload)
    deadline = time.monotonic() + max(options.hold, 0.0)
    while time.monotonic() < deadline:
        time.sleep(_SLEEP_SECONDS)
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
