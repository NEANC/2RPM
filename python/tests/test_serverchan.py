"""仅用本地合成数据验证三种入口、可选参数和分层回执。"""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
import requests

from notification import NotificationError, validate
from notification.serverchan import resolve_url, sc_send


def test_loopback_markdown_request(monkeypatch):
    """在真实回环套接字上核对路径、请求头及字节，不接触外部服务。"""
    captured = []

    class Receiver(BaseHTTPRequestHandler):
        """仅处理本次测试的单个合成请求。"""

        def do_POST(self):
            """接收字节并返回明确的成功回执。"""
            body = self.rfile.read(int(self.headers["Content-Length"]))
            captured.append((self.path, self.headers["Content-Type"], json.loads(body)))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"code":0,"data":{"errno":0}}')

    with HTTPServer(("127.0.0.1", 0), Receiver) as server:
        server.timeout = 5
        worker = threading.Thread(target=server.handle_request)
        worker.start()
        url = f"http://127.0.0.1:{server.server_port}/test.send"
        monkeypatch.setattr("notification.serverchan.resolve_url", lambda key: url)
        message = "本地回环\n\n![测试](https://example.invalid/test.png)"
        sc_send("SCT-demo", "测试", message, {"unknown": "private"})
        worker.join()
    assert captured == [("/test.send", "application/json;charset=utf-8", {"title": "测试", "desp": message})]


@pytest.mark.parametrize("key,url", [
    ("  scx-42-MiX-aB \n", "https://42.max.ft07.com/scx-42-MiX-aB.send"),
    ("scx-99999999999999999999-T", "https://99999999999999999999.max.ft07.com/scx-99999999999999999999-T.send"),
    ("sctp007tAbCt", "https://007.push.ft07.com/send/sctp007tAbCt.send"),
    (" SCTp1tMixed ", "https://sctapi.ftqq.com/SCTp1tMixed.send"),
    ("SCT-demo", "https://sctapi.ftqq.com/SCT-demo.send"),
])
def test_routes(key, url):
    """不得改动大小写、UID 或密钥中的连字符。"""
    assert resolve_url(key) == url


@pytest.mark.parametrize("key", ["", "scx-0-private", "scx-01-private", "scx-2-",
    "scx-123456789012345678901-private", "scx-4-private\nx", "sctp-private", "sctp2private"])
def test_invalid_sendkeys(key):
    """无效前缀禁止回退到其他站点。"""
    for provider in ("serverchan", "serverchanturbo"):
        with pytest.raises(NotificationError) as err:
            validate([{"provider": provider, "key": key}])
        assert "private" not in str(err.value)


@pytest.mark.parametrize("option", [{"noip": 2}, {"noip": True}, {"noip": 1.0},
                                   {"tags": ["tag"]}, {"channel": {}}, {"channel": -1}])
def test_rejects_invalid_options(option):
    """校验和发送必须使用同一套可选参数规则。"""
    with pytest.raises(NotificationError):
        validate([{"provider": "serverchan", "sckey": "SCT-demo", **option}])


def test_utf8_and_receipt(monkeypatch):
    """中文无损，图文直接放入 desp，默认省略摘要及空值。"""
    message = "正文\n\n![图片](https://example.invalid/shot.png)"
    receipt = {"code": "0", "message": "成功", "data": {"errno": "0", "pushid": "id"}}
    bodies = []

    def post(session, method, url, **kwargs):
        """模拟 HTTP 流，保留原始字节用于断言。"""
        assert method == "post" and url == "https://42.max.ft07.com/scx-42-Test.send"
        assert kwargs["headers"]["Content-Type"] == "application/json;charset=utf-8"
        assert "完成".encode() in kwargs["data"]
        bodies.append(json.loads(kwargs["data"]))
        response = requests.Response()
        response.status_code = 200
        response._content = json.dumps(receipt).encode()
        return response

    monkeypatch.setattr(requests.Session, "request", post)
    options = {"noip": "1", "channel": 9, "tags": "甲|乙", "short": "摘要", "openid": "a,b|c",
               "title": "不可覆盖", "desp": "不可覆盖", "unknown": "private"}
    assert sc_send("scx-42-Test", "完成", message, options) == receipt
    sc_send("scx-42-Test", "完成", options={"noip": "", "short": "", "channel": None})
    assert bodies == [
        {"title": "完成", "desp": message, "noip": 1, "channel": "9", "tags": "甲|乙",
         "short": "摘要", "openid": "a,b|c"},
        {"title": "完成", "desp": ""},
    ]


@pytest.mark.parametrize("status,body,expected", [
    (400, b'{"code":40001,"message":"private"}', "HTTP 400，Server酱返回错误码 40001"),
    (400, b'{"code":0,"data":{"errno":12,"error":"private"}}', "HTTP 400，Server酱返回错误码 12"),
    (400, b'{"code":0}', "HTTP 400"), (502, b"private", "HTTP 502"),
    (200, b"private", "Server酱未返回有效发送结果"),
    (200, b'{}', "Server酱未返回有效回执"), (200, b'{"code":200}', "Server酱返回错误码 200"),
    (200, b'{"code":0,"data":{"errno":12}}', "Server酱返回错误码 12"),
])
def test_rejected_receipts(monkeypatch, status, body, expected):
    """HTTP 与内外层业务错误码都必须保留，禁止记录原文。"""
    response = requests.Response()
    response.status_code = status
    response._content = body
    monkeypatch.setattr(requests.Session, "request", lambda *a, **kw: response)
    with pytest.raises(NotificationError) as caught:
        sc_send("SCT-demo", "T")
    assert str(caught.value) == expected
