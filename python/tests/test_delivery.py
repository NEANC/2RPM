"""复用旧版通道验收样本，经过真实适配器后在网络边界取出请求。"""
import json
import smtplib
import ssl
from unittest.mock import MagicMock
from urllib.parse import parse_qs, urlsplit

import pytest
import requests

from notification import NotificationError, validate
from notification.delivery import deliver
from notification.rendering import Message, prepare_channel
from notification.transport import UnknownDelivery, check_receipt

URL = "https://cdn.example/a%28b%29.png?sig=x%2Fy&k=z"
IMAGE = f"![shot]({URL})"
MAIL_LOGIN_VALUE = 'synthetic marker 6002'
SMTP_CHANNEL = {
    'provider': 'smtp',
    'msg': None,
    'subject': 'T',
    'From': 'sender@example.test',
    'To': 'recipient@example.test',
    'user': 'user@example.test',
    'host': 'smtp.example.test',
    'password': MAIL_LOGIN_VALUE,
}

PROVIDER_CASES = (
    ('dingtalk', {'provider': 'dingtalk', 'token': 'DINGTALK'}),
    ('pushplus', {'provider': 'pushplus', 'token': 'PUSHPLUS'}),
    ('wechatworkapp', {'provider': 'wechatworkapp', 'corpid': 'CORP',
                       'corpsecret': 'synthetic corp value', 'agentid': '1'}),
    ('wechatworkapp-mpnews', {'provider': 'wechatworkapp', 'corpid': 'CORP',
                              'corpsecret': 'synthetic corp value', 'agentid': '1',
                              'media_id': ''}),
    ('wechatworkbot-1', {'provider': 'wechatworkbot', 'key': 'KEY',
                         'markdown': 1}),
    ('wechatworkbot-2', {'provider': 'wechatworkbot', 'key': 'KEY',
                         'markdown': 2}),
    ('pushdeer', {'provider': 'pushdeer', 'pushkey': 'PUSHKEY',
                  'type': 'text'}),
    ('telegram', {'provider': 'telegram', 'token': 'TOKEN', 'userid': '42'}),
    ('ntfy', {'provider': 'ntfy', 'url': 'https://ntfy.invalid',
              'topic': 'topic'}),
    ('bark', {'provider': 'bark', 'key': 'DEVICE_KEY', 'body': 'old',
              'markdown': True}),
    ('discord', {'provider': 'discord', 'webhook': 'https://discord.invalid/h',
                 'username': 'bot',
                 'avatar_url': 'https://example.invalid/a.png',
                 'color': '16478873'}),
    ('smtp', SMTP_CHANNEL),
    ('gotify', {'provider': 'gotify', 'url': 'https://gotify.invalid',
                'token': 'TOKEN'}),
    ('serverchan', {'provider': 'serverchan', 'sckey': 'SKEY'}),
    ('serverchanturbo', {'provider': 'serverchanturbo', 'sctkey': 'SCTKEY',
                         'channel': 1, 'openid': 'openid'}),
    ('gocqhttp', {'provider': 'gocqhttp', 'endpoint': 'http://gocq.invalid',
                  'token': 'TOKEN', 'message_type': 'private', 'user_id': 1,
                  'group_id': 2, 'auto_escape': False}),
    ('custom', {'provider': 'custom', 'url': 'https://custom.invalid',
                'method': 'post', 'datatype': 'json', 'data': {'p': 'x'}}),
    ('qmsg', {'provider': 'qmsg', 'key': 'KEY', 'qq': '123'}),
    ('lark', {'provider': 'lark', 'webhook': 'https://lark.invalid',
              'keyword': 'KW', 'sign': ''}),
    ('wpush', {'provider': 'wpush', 'apikey': 'APIKEY'}),
)


@pytest.fixture
def calls(monkeypatch):
    """在 requests 和 SMTP 发送处收集请求，企业微信使用合成认证响应。"""
    captured = []

    def capture(session, method, url, **kw):
        """记录超时、证书及重定向设置，返回合成业务回执。"""
        assert not session.trust_env and kw["timeout"] > 0
        assert kw.get("verify", True) and not kw.get("allow_redirects", True)
        captured.append((method.lower(), url, kw))
        response = requests.Response()
        response.status_code = 200
        response._content = b'{"errcode":0,"code":0,"access_token":"mock-access"}'
        return response

    server = MagicMock()
    server.__enter__.return_value = server
    server.send_message.return_value = {}
    monkeypatch.setattr(smtplib, "SMTP", lambda *a, **kw: server)
    monkeypatch.setattr(smtplib, "SMTP_SSL", lambda *a, **kw: server)
    monkeypatch.setattr(requests.Session, "request", capture)
    return captured, server


def send(channel, image=True):
    """以同一份受控截图走完整的渲染、适配、请求和回执判定流程。"""
    validate([channel])
    message = Message({"template": {"title": "T", "content": "{shot}" if image else "Body"},
                       "targets": ["shot"], "screenshots": {"shot": IMAGE}})
    deliver(channel["provider"], *prepare_channel(channel, message))


@pytest.mark.parametrize("case,channel", PROVIDER_CASES)
def test_payloads(case, channel, calls):
    """所有通道只发送一次，验证请求内容及地址。"""
    http, smtp = calls
    send(channel)
    if case == "smtp":
        smtp.send_message.assert_called_once()
        mail = smtp.send_message.call_args.args[0]
        assert mail["Subject"] == "T" and URL in mail.get_body("plain").get_content()
        assert "<img " in mail.get_body("html").get_content() and not http
        return
    assert len(http) == (2 if case.startswith("wechatworkapp") else 1)
    method, url, kwargs = http[-1]
    if case.startswith("serverchan"):
        assert method == "post" and url.startswith("https://sctapi.ftqq.com/")
        assert kwargs["headers"]["Content-Type"] == "application/json;charset=utf-8"
        expected = {"title": "T", "desp": IMAGE}
        if case == "serverchanturbo":
            expected.update(channel="1", openid="openid")
        assert json.loads(kwargs["data"]) == expected
        return
    data = kwargs.get("json") or kwargs.get("data") or kwargs.get("params")
    if case == "dingtalk":
        assert url == "https://oapi.dingtalk.com/robot/send?access_token=DINGTALK"
        assert data == {"msgtype": "markdown", "markdown": {"title": "T", "text": IMAGE}}
    elif case == "pushplus":
        assert data["template"] == "markdown"
    elif case.startswith("wechatworkapp"):
        assert "access_token=mock-access" in url
        assert data["msgtype"] == ("mpnews" if case.endswith("mpnews") else "markdown")
    elif case.startswith("wechatworkbot"):
        assert data["msgtype"] == ("markdown_v2" if case.endswith("2") else "markdown")
    elif case == "pushdeer":
        assert data["type"] == "markdown" and data["desp"] == IMAGE
    elif case == "telegram":
        assert data["text"] == "T\n\n" + IMAGE and data["parse_mode"] == "Markdown"
        assert data["disable_web_page_preview"] and "token" not in data
    elif case == "ntfy":
        assert data["markdown"] is True and data["topic"] == "topic"
    elif case == "bark":
        assert data["body"] == data["markdown"] == IMAGE
    elif case == "discord":
        embed = data["embeds"][0]
        assert embed["description"] == URL and embed["title"] == "T"
        assert embed["color"] == channel["color"] and data["username"] == "bot"
        assert data["avatar_url"] == channel["avatar_url"]
    elif case == "gotify":
        assert data["message"] == IMAGE
    elif case == "gocqhttp":
        assert method == "get" and data["message"] == "T\n\n" + IMAGE
    elif case == "custom":
        assert kwargs["json"] == {"p": "x"}
    elif case == "qmsg":
        assert data["msg"] == "T\n\n" + IMAGE and data["qq"] == "123"
    elif case == "lark":
        assert data["content"]["text"] == IMAGE + "\nKW"
    elif case == "wpush":
        assert data["channel"] == "wechat" and data["content"] == IMAGE
    else:
        pytest.fail(case)


def test_signed_hooks_and_custom_endpoints(calls):
    """保留裸令牌、加签、HTTP 回环和私有服务地址。"""
    http, _ = calls
    for token in ("a+b&c=1", "http://127.0.0.1:8080/hook", "https://example.invalid/hook?access_token=test"):
        send({"provider": "dingtalk", "webhook": token, "secret": "demo"})
        parsed = urlsplit(http[-1][1])
        query = parse_qs(parsed.query)
        assert "timestamp" in query and "sign" in query
        if token.startswith("http"):
            assert parsed.path == "/hook"
            if token.startswith("https"):
                assert query["access_token"] == ["test"]
        else:
            assert query["access_token"] == [token]
    base = "http://127.0.0.1:8080"
    send({"provider": "telegram", "token": "t", "chat_id": -2, "api_url": base + "/"})
    assert http[-1][1] == base + "/bott/sendMessage" and http[-1][2]["json"]["chat_id"] == -2
    send({"provider": "pushdeer", "pushkey": "demo", "base_url": base})
    assert http[-1][1] == base + "/message/push"
    send({"provider": "wechatworkbot", "key": base}, False)
    assert http[-1][1] == base and "Body" in str(http[-1][2]["json"])
    send({"provider": "wechatworkbot", "key": base, "markdown": 0}, False)
    assert http[-1][2]["json"]["text"]["content"] == "T\n\nBody"
    send({"provider": "wechatworkapp", "corpid": "a", "corpsecret": "b", "agentid": 7, "base_url": base})
    assert http[-2][1] == base + "/cgi-bin/gettoken"
    send({"provider": "lark", "webhook": base, "sign": "demo"}, False)
    assert "sign" in http[-1][2]["json"]
    send({"provider": "telegram", "token": "demo", "chat_id": 2, "proxies": {"https": base}})
    assert http[-1][2]["proxies"] == {"https": base}


@pytest.mark.parametrize("method", ["POST", "GET", "PUT", "DELETE"])
def test_custom(method, calls):
    """自定义请求未提供载荷时发送当前通知。"""
    send({"provider": "custom", "url": "https://example.invalid", "method": method})
    actual, _, kw = calls[0][0]
    assert actual == method.lower()
    assert kw["params" if method == "GET" else "json"] == {"title": "T", "content": IMAGE}


def test_custom_form_payload_keeps_legacy_data_mode(calls):
    """自定义请求保留历史表单载荷模式。"""
    send({"provider": "custom", "url": "http://localhost/hook", "datatype": "form",
          "data": {"legacy": "value"}})
    assert calls[0][0][2]["data"] == {"legacy": "value"}


def test_bark_ciphertext(calls):
    """Bark 预制密文和库内加密都不能附加明文。"""
    for extra in ({"ciphertext": "sealed"}, {"cipherkey": "x" * 16, "ciphermethod": "cbc"}):
        send({"provider": "bark", "key": "demo", **extra})
        data = calls[0][-1][2]["json"]
        assert data["ciphertext"] and IMAGE not in str(data)


@pytest.mark.parametrize("provider,body", [
    ("dingtalk", {}), ("dingtalk", {"errcode": False}), ("dingtalk", {"errcode": "1"}),
    ("wpush", {"code": 200}), ("custom", {"errcode": 1}), ("custom", {"code": 401}),
    ("custom", {"success": False}), ("telegram", {"ok": False}), ("gocqhttp", {"retcode": 1}),
    ("gocqhttp", {"status": "failed"}), ("wechatworkapp", {"errcode": 4001}),
])
def test_business_failures(provider, body):
    """失败结果只可展示数字，不能抄录服务端正文。"""
    response = requests.Response()
    response.status_code = 200
    response._content = json.dumps({**body, "message": "sensitive-marker"}).encode()
    with pytest.raises(NotificationError) as err:
        check_receipt(provider, response)
    assert "sensitive-marker" not in str(err.value)


@pytest.mark.parametrize("failure,expected", [
    (requests.exceptions.SSLError, NotificationError),
    (requests.exceptions.ReadTimeout, UnknownDelivery),
    (requests.exceptions.Timeout, UnknownDelivery),
])
def test_transport_does_not_resend_or_leak(monkeypatch, failure, expected, caplog):
    """证书失败和超时必须留在请求边界内，不能自动二次请求。"""
    post = MagicMock(side_effect=failure("sensitive-marker"))
    monkeypatch.setattr(requests.Session, "request", post)
    with pytest.raises(expected) as caught:
        send({"provider": "dingtalk", "token": "sensitive-marker"})
    post.assert_called_once()
    assert "sensitive-marker" not in str(caught.value) + caplog.text


@pytest.mark.parametrize("options,secure", [
    ({"port": 465}, True),
    ({"port": 465, "ssl": None}, True),
    ({"port": 465, "ssl": False}, False),
    ({"port": 587, "ssl": None}, False),
    ({"port": 587, "ssl": True}, True),
])
def test_smtp_ssl_uses_port_only_when_unset(options, secure, calls, monkeypatch):
    """省略或留空时按端口推断，显式布尔值优先。"""
    _, server = calls
    tls = MagicMock(return_value=server)
    monkeypatch.setattr(smtplib, "SMTP_SSL", tls)
    send({**SMTP_CHANNEL, **options})
    assert tls.called is secure
    server.send_message.assert_called_once()


@pytest.mark.parametrize("value", ["false", "true", "", 0, 1, [], {}])
def test_smtp_rejects_non_boolean_ssl(value):
    """非布尔配置在投递之前拒绝，不回显账号信息。"""
    with pytest.raises(NotificationError, match="ssl") as error:
        validate([{**SMTP_CHANNEL, "ssl": value}])
    assert MAIL_LOGIN_VALUE not in str(error.value)


def test_smtp_starttls_and_refused_recipient(calls):
    """必须验证证书，部分收件人拒收时不能汇报全部送达。"""
    _, smtp = calls
    smtp.send_message.return_value = {"person": (550, b"private")}
    with pytest.raises(NotificationError):
        send({**SMTP_CHANNEL, "starttls": True})
    context = smtp.starttls.call_args.kwargs["context"]
    assert context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED
