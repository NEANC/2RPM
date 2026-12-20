"""统一网络超时、证书验证和业务回执，只向宿主返回安全诊断。"""
import re

import requests
from urllib3.exceptions import MaxRetryError, NewConnectionError

from .catalog import NotificationError

TIMEOUT = 15


class UnknownDelivery(NotificationError):
    """请求可能已送达，这次事件不能向同一通道重发。"""


def request(method, url, proxies=None, *, check_http=True, **kwargs):
    """替代 OnePush 默认传输，避免 TLS 降级、读取 netrc 或转发凭据。"""
    try:
        with requests.Session() as session:
            session.trust_env = False
            kwargs["allow_redirects"] = False
            response = session.request(method, url, proxies=proxies, timeout=TIMEOUT, **kwargs)
    except requests.exceptions.Timeout:
        raise UnknownDelivery("请求超时，送达状态未知") from None
    except requests.exceptions.SSLError:
        raise NotificationError("TLS 证书或握手验证失败") from None
    except requests.ConnectionError as error:
        # 只有明确未建立连接时才安全重试，服务端可能在处理 POST 后断开。
        if any(isinstance(arg, MaxRetryError) and isinstance(arg.reason, NewConnectionError)
               for arg in error.args):
            raise NotificationError("无法建立网络连接") from None
        raise UnknownDelivery("连接中断或超时，送达状态未知") from None
    except (requests.exceptions.ChunkedEncodingError, requests.exceptions.ContentDecodingError):
        raise UnknownDelivery("无法完整读取回执，送达状态未知") from None
    except requests.exceptions.RequestException:
        raise NotificationError("网络请求失败") from None
    if response.status_code in (408, 504):
        raise UnknownDelivery(f"HTTP {response.status_code} 超时，送达状态未知")
    if check_http and not 200 <= response.status_code < 300:
        raise NotificationError(f"HTTP {response.status_code}")
    return response


def check_code(service, code, accepted=(0,)):
    """只允许数字回执，排除布尔值和服务端原文。"""
    if isinstance(code, str) and re.fullmatch(r"-?[0-9]{1,19}", code):
        code = int(code)
    if type(code) is not int:
        raise NotificationError(f"{service}未返回有效回执")
    if code not in accepted:
        raise NotificationError(f"{service}返回错误码 {code}")


def check_receipt(provider, response):
    """兼容无正文的 HTTP 成功响应，并检查平台明确返回的错误。"""
    try:
        body = response.json()
    except ValueError:
        body = None
    if not isinstance(body, dict):
        body = {}
    if provider == "dingtalk":
        check_code("钉钉", body.get("errcode"))
    if provider == "wpush":
        check_code("WPush", body.get("code"))
    for key in ("errcode", "code", "retcode", "StatusCode"):
        if key in body:
            check_code("服务端拒绝请求，", body[key], (0, 200) if key == "code" else (0,))
    if body.get("success") is False or body.get("ok") is False or str(body.get("status")).lower() == "failed":
        raise NotificationError("服务端拒绝请求")
    return body
