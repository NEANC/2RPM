"""批次并行、一次性测试和重试边界。"""
import threading
from collections import Counter
from unittest.mock import MagicMock

import pytest
import requests
from urllib3.exceptions import ReadTimeoutError

from notification import NotificationError, send, send_test
from notification import batch
from notification.transport import UnknownDelivery


def event():
    """同一适配器的两份不同配置也应按通道独立处理。"""
    return {"channels": [{"provider": "dingtalk", "token": key} for key in ("ok", "fail", "slow")],
            "retry": {"max_count": 3, "interval": "0s"},
            "template": {"title": "{current_time}", "content": "{screenshot}"},
            "targets": ["one"], "screenshots": {"screenshot": "![one](mock)", "one": "![one](mock)"}}


@pytest.mark.parametrize("value,seconds", [("1h30m5s", 5405), ("2days1hr5min", 176700),
    (" 3minutes10seconds ", 190), ("0s", 0), ("5", 5), (2, 2), ("0.25s", 0.25), ("-1.5M", 90)])
def test_intervals(value, seconds):
    """重试间隔兼容旧配置的纯秒数、小数、负值和组合单位。"""
    assert batch.interval(value) == seconds


@pytest.mark.parametrize("value", [None, True, "5q", "1h5", "nan", "invalid", "1s2q", "99999999999days"])
def test_invalid_interval_stops_before_network(monkeypatch, value):
    """错误的重试配置应在第一个通道发送前被拒绝。"""
    deliver = MagicMock()
    monkeypatch.setattr(batch, "deliver", deliver)
    data = event()
    data["retry"]["interval"] = value
    with pytest.raises(NotificationError, match="retry/interval"):
        send(data)
    deliver.assert_not_called()


def test_independent_retries_and_order(monkeypatch):
    """同一批次同时开始，失败通道独立重试，超时不再发送。"""
    ready = threading.Barrier(3, timeout=3)
    calls = Counter()
    messages = set()

    def deliver(provider, title, content, params):
        """在网络边界模拟同批成功、业务失败及状态未知。"""
        key = params["token"]
        calls[key] += 1
        messages.add((title, content))
        if calls[key] == 1:
            ready.wait()
        if key == "fail":
            raise NotificationError("钉钉返回错误码 12")
        if key == "slow":
            raise UnknownDelivery("请求超时，送达状态未知")

    monkeypatch.setattr(batch, "deliver", deliver)
    result = send(event())
    assert calls == {"ok": 1, "fail": 3, "slow": 1}
    assert len(messages) == 1 and messages.pop()[1] == "![one](mock)"
    assert result["status"] == "partial"
    assert [row["status"] for row in result["channels"]] == ["success", "failure", "unknown"]
    assert "12" in result["channels"][1]["reason"] and "token" not in str(result)


def test_gui_sends_fixed_message_once(monkeypatch):
    """测试只用固定标题与正文，每通道一次，不采集、不重试。"""
    deliver = MagicMock(side_effect=NotificationError("失败"))
    monkeypatch.setattr(batch, "deliver", deliver)
    result = send_test(event()["channels"])
    assert result["status"] == "failure" and deliver.call_count == 3
    for call in deliver.call_args_list:
        assert call.args[1:3] == ("2RPM 通知测试", "这是一条来自 2RPM 的测试消息。")


def test_retry_recovery(monkeypatch):
    """首次明确失败，第二次成功后不再重发。"""
    data = event()
    data["channels"] = data["channels"][:1]
    deliver = MagicMock(side_effect=[NotificationError("失败"), None])
    monkeypatch.setattr(batch, "deliver", deliver)
    assert send(data)["status"] == "success"
    assert deliver.call_count == 2


def test_gui_test_cannot_replace_body(monkeypatch):
    """历史配置的原始自定义载荷及邮件不得覆盖确认过的测试正文。"""
    deliver = MagicMock(side_effect=UnknownDelivery("超时"))
    monkeypatch.setattr(batch, "deliver", deliver)
    result = send_test([
        {"provider": "custom", "url": "http://localhost", "data": "private-body"},
        {"provider": "smtp", "host": "localhost", "user": "u", "password": "p", "msg": "private-body"},
        {"provider": "bark", "key": "demo", "body": "private-body", "ciphertext": "private-body"},
    ])
    assert "private-body" not in str(deliver.call_args_list)
    assert result["status"] == "unknown"


def test_wrapped_read_timeout(monkeypatch):
    """requests 读取响应体超时有时会被包装为 ConnectionError。"""
    data = event()
    data["channels"] = data["channels"][:1]
    failure = requests.ConnectionError(ReadTimeoutError(None, "/private", "late"))
    post = MagicMock(side_effect=failure)
    monkeypatch.setattr(requests.Session, "request", post)
    result = send(data)
    post.assert_called_once()
    assert result["channels"][0]["status"] == "unknown" and "private" not in str(result)


@pytest.mark.parametrize("status", [408, 504])
def test_http_timeout_is_ambiguous(monkeypatch, status):
    """代理或服务端超时不能证明消息尚未送达。"""
    response = requests.Response()
    response.status_code = status
    post = MagicMock(return_value=response)
    monkeypatch.setattr(requests.Session, "request", post)
    data = event()
    data["channels"] = [{"provider": "serverchan", "key": "SCT-demo"}]
    result = send(data)
    post.assert_called_once()
    assert result["channels"][0]["status"] == "unknown"


def test_skip_and_validate_before_delivery(monkeypatch):
    """空通道和关闭状态跳过渲染，配置错误不能产生部分发送。"""
    deliver = MagicMock()
    monkeypatch.setattr(batch, "deliver", deliver)
    assert send({"channels": [], "template": {"content": "{missing}"}})["channels"] == []
    data = event()
    data["template"] = {"enable": False, "content": "{missing}"}
    assert not send(data)["channels"]
    with pytest.raises(NotificationError):
        send_test(data["channels"] + [{"provider": "invalid"}])
    deliver.assert_not_called()
