#!/usr/bin/env python3
# -_- coding: utf-8 -_-
"""真实 worker 探针：只验证协议与生命周期，不执行任何业务。"""

import sys
import time
from pathlib import Path

if not getattr(sys, 'frozen', False):
    ROOT = Path(__file__).resolve().parents[3]
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))

from modules.webgui import worker
from modules.webgui import worker_protocol

_HEARTBEAT_SECONDS = 0.05
_DELAY_SECONDS = 0.5
_LINGER_SECONDS = 0.6

_ARGUMENTS = {
    worker_protocol.REQUEST_HANDLE_ARG: 'request_handle',
    worker_protocol.RESULT_HANDLE_ARG: 'result_handle',
    '--probe-mode': 'mode',
    '--probe-heartbeat': 'heartbeat',
}


def _parse_arguments(argv):
    """解析探针参数；未知参数或缺少句柄时以 2 退出。

    Args:
        argv: 不含程序名的参数列表。

    Returns:
        dict: mode、heartbeat、request_handle 与 result_handle。
    """
    options = {
        'mode': 'echo', 'heartbeat': None,
        'request_handle': None, 'result_handle': None,
    }
    index = 0
    while index < len(argv):
        token = argv[index]
        if token == worker_protocol.INTERNAL_WORKER_ARG:
            index += 1
            continue
        name = _ARGUMENTS.get(token)
        if name is None or index + 1 >= len(argv):
            raise SystemExit(2)
        options[name] = argv[index + 1]
        index += 2
    if options['request_handle'] is None or options['result_handle'] is None:
        raise SystemExit(2)
    options['request_handle'] = int(options['request_handle'])
    options['result_handle'] = int(options['result_handle'])
    return options


def _beat(path, count):
    """把心跳序号写入文件，供父进程观察子进程仍存活。

    Args:
        path: 心跳文件路径；None 时只计数不落盘。
        count: 当前心跳序号。
    """
    if path is None:
        return
    Path(path).write_text(str(count), encoding='utf-8')


def _hold_and_beat(path):
    """保持存活并持续递增心跳，直到父进程终止本进程。

    Args:
        path: 心跳文件路径。
    """
    count = 0
    while True:
        count += 1
        _beat(path, count)
        time.sleep(_HEARTBEAT_SECONDS)


def _stream_channels():
    """返回探针自身标准流的真实空值标志。

    Returns:
        list[dict]: stdout 与 stderr 是否为 None 的记录。
    """
    return [
        {'stream': 'stdout', 'is_none': sys.stdout is None},
        {'stream': 'stderr', 'is_none': sys.stderr is None},
    ]


def _write_success(stream, request):
    """写出唯一成功结果并附上标准流真实标志。

    Args:
        stream: 结果句柄上的二进制流。
        request: 已校验的请求。
    """
    worker_protocol.write_message(
        stream.write,
        worker_protocol.build_result(
            request, 'success', channels=_stream_channels()))


def main(argv):
    """按探针模式读出请求并写出结果，或保持不读直到被终止。

    Args:
        argv: 不含程序名的参数列表。

    Returns:
        int: 进程返回码。
    """
    options = _parse_arguments(argv)
    mode = options['mode']
    heartbeat = options['heartbeat']
    if mode == 'delay':
        time.sleep(_DELAY_SECONDS)
    if mode == 'nonreading':
        request_stream = worker.open_handle(options['request_handle'], 'rb')
        result_stream = worker.open_handle(options['result_handle'], 'wb')
        assert request_stream is not None and result_stream is not None
        _hold_and_beat(heartbeat)
    request_stream = worker.open_handle(options['request_handle'], 'rb')
    if mode == 'empty':
        return 0
    if mode == 'nonzero':
        return 3
    payload = worker_protocol.read_message(request_stream.read)
    request = worker_protocol.parse_request(payload)
    result_stream = worker.open_handle(options['result_handle'], 'wb')
    if mode == 'eof-linger':
        result_stream.close()
        time.sleep(_LINGER_SECONDS)
        return 0
    if mode == 'invalid-json':
        result_stream.write((6).to_bytes(4, 'big') + b'{oops}')
        result_stream.close()
        return 0
    if mode == 'truncated':
        result_stream.write((100).to_bytes(4, 'big') + b'abc')
        result_stream.close()
        return 0
    if mode == 'extra':
        _write_success(result_stream, request)
        _write_success(result_stream, request)
        result_stream.close()
        return 0
    if mode == 'linger':
        _write_success(result_stream, request)
        time.sleep(_LINGER_SECONDS)
        result_stream.close()
        return 0
    if mode == 'fail':
        worker_protocol.write_message(
            result_stream.write,
            worker_protocol.build_result(
                request, 'failure', problem='探针报告失败',
                solution='请重新测试', channels=_stream_channels()))
        result_stream.close()
        return 0
    _write_success(result_stream, request)
    result_stream.close()
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
