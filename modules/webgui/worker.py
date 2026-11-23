#!/usr/bin/env python3
# -_- coding: utf-8 -_-
"""内部 worker 入口：从专用句柄读请求并写出唯一结果，不导入 WebView。"""

import ctypes
import msvcrt
import os
import sys
from ctypes import wintypes

from modules.webgui import worker_protocol

_HANDLE_FLAG_INHERIT = 0x1

INTERNAL_MODE_PROBLEM = '测试业务尚未接入'
INTERNAL_MODE_SOLUTION = '请稍后重试'
INTERNAL_ERROR_PROBLEM = '测试进程内部错误'
INTERNAL_ERROR_SOLUTION = '请重试；若问题持续，请重启界面后再试'

_KERNEL32 = ctypes.WinDLL('kernel32', use_last_error=True)
_KERNEL32.SetHandleInformation.argtypes = [
    wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD]
_KERNEL32.SetHandleInformation.restype = wintypes.BOOL


def open_handle(handle, mode):
    """把继承到的原始句柄包装为无缓冲二进制流。

    Args:
        handle: 子进程继承的 OS 句柄值。
        mode: 'rb' 或 'wb'。

    Returns:
        io.FileIO: 关闭流即关闭句柄。
    """
    flags = (
        os.O_RDONLY | os.O_BINARY if mode == 'rb'
        else os.O_WRONLY | os.O_BINARY)
    return os.fdopen(msvcrt.open_osfhandle(handle, flags), mode, buffering=0)


def parse_handles(argv):
    """按协议解析内部模式与两个句柄号，不接受其他参数。

    Args:
        argv: 不含程序名的参数列表。

    Returns:
        tuple[int, int]: 请求句柄号与结果句柄号。

    Raises:
        ValueError: 缺少句柄、句柄号非整数或出现未知参数。
    """
    request_handle = None
    result_handle = None
    index = 0
    while index < len(argv):
        token = argv[index]
        if token == worker_protocol.INTERNAL_WORKER_ARG:
            index += 1
            continue
        if token not in (
                worker_protocol.REQUEST_HANDLE_ARG,
                worker_protocol.RESULT_HANDLE_ARG):
            raise ValueError('worker 参数无效')
        if index + 1 >= len(argv):
            raise ValueError('worker 参数无效')
        try:
            value = int(argv[index + 1])
        except ValueError as error:
            raise ValueError('worker 参数无效') from error
        if value <= 0:
            raise ValueError('worker 参数无效')
        if token == worker_protocol.REQUEST_HANDLE_ARG:
            request_handle = value
        else:
            result_handle = value
        index += 2
    if request_handle is None or result_handle is None:
        raise ValueError('worker 参数无效')
    return request_handle, result_handle


def _default_runner(request):
    """返回尚未接入业务时的安全失败结果。

    Args:
        request: 已校验的请求。

    Returns:
        dict: 失败结果载荷。
    """
    return worker_protocol.build_result(
        request, 'failure',
        problem=INTERNAL_MODE_PROBLEM, solution=INTERNAL_MODE_SOLUTION)


def _close_stream(stream):
    if stream is None:
        return
    try:
        stream.close()
    except OSError:
        pass


def main(request_handle, result_handle, *, runner=None):
    """从专用句柄读取唯一请求并写出唯一结果。

    Args:
        request_handle: 请求管道读端句柄号。
        result_handle: 结果管道写端句柄号。
        runner: 测试注入的请求处理器；默认返回业务未接入的失败结果。

    Returns:
        int: 0 表示写出结果，非 0 表示协议或 I/O 失败。
    """
    if type(request_handle) is not int or type(result_handle) is not int:
        return 1
    if not _KERNEL32.SetHandleInformation(
            request_handle, _HANDLE_FLAG_INHERIT, 0):
        return 1
    if not _KERNEL32.SetHandleInformation(
            result_handle, _HANDLE_FLAG_INHERIT, 0):
        return 1
    request_stream = None
    result_stream = None
    try:
        request_stream = open_handle(request_handle, 'rb')
        result_stream = open_handle(result_handle, 'wb')
        payload = worker_protocol.read_message(request_stream.read)
        if payload is None:
            return 1
        request = worker_protocol.parse_request(payload)
        handler = runner if runner is not None else _default_runner
        try:
            result = handler(request)
        except Exception:
            result = worker_protocol.build_result(
                request, 'failure', problem=INTERNAL_ERROR_PROBLEM,
                solution=INTERNAL_ERROR_SOLUTION)
        worker_protocol.write_message(result_stream.write, result)
        return 0
    except (OSError, worker_protocol.ProtocolError):
        return 1
    finally:
        _close_stream(request_stream)
        _close_stream(result_stream)


def run(argv, *, runner=None):
    """按 argv 解析句柄并执行 worker，供入口与探针复用。

    Args:
        argv: 不含程序名的参数列表。
        runner: 测试注入的请求处理器。

    Returns:
        int: 进程返回码。
    """
    request_handle, result_handle = parse_handles(argv)
    return main(request_handle, result_handle, runner=runner)


if __name__ == '__main__':
    sys.exit(run(sys.argv[1:]))
