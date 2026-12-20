"""每次调用创建独立的 OnePush 适配器，不修改库的全局配置。"""
import smtplib
import ssl
from urllib.parse import quote_plus

from onepush import get_notifier

from .catalog import ALIASES, NotificationError
from .rendering import build_smtp_message
from .serverchan import sc_send
from .transport import TIMEOUT, UnknownDelivery, check_receipt, request


def _smtp(title, content, params):
    """沿用旧版邮件格式，用带证书校验和超时的标准库连接发送。"""
    port = params.get("port", 0)
    secure = params.get("ssl", port == 465)
    login = params["user"]
    message = params.get("msg")
    if message is None:
        message = build_smtp_message(params, title, content)
    sender = params.get("From") or login
    recipients = (params.get("To") or login).replace(";", ",").split(",")
    recipients = [addr.strip() for addr in recipients if addr.strip()]
    if any("\r" in addr or "\n" in addr for addr in [sender, *recipients]):
        raise NotificationError("邮件地址无效")
    connect = smtplib.SMTP_SSL if secure else smtplib.SMTP
    options = {"context": ssl.create_default_context()} if secure else {}
    with connect(params["host"], port, timeout=TIMEOUT, **options) as server:
        if not secure and params.get("starttls"):
            server.starttls(context=ssl.create_default_context())
        server.login(login, params["password"])
        if isinstance(message, str):
            refused = server.sendmail(sender, recipients, message.encode("utf-8"))
        else:
            refused = server.send_message(message, from_addr=sender, to_addrs=recipients)
        if refused:
            raise UnknownDelivery("部分收件人拒收，已停止重发")


def _custom(title, content, params):
    """保留自定义请求的四种方法、原始数据及旧版表单模式。"""
    method = params.get("method", "post").lower()
    if method not in ("get", "post", "put", "delete"):
        raise NotificationError("不支持的自定义请求方法")
    data = params.get("data", {"title": title, "content": content})
    key = "json" if params.get("datatype", "json").lower() == "json" else "data"
    if isinstance(data, str):
        key = "data"
    if method == "get":
        key = "params"
    return request(method, params["url"], params.get("proxies"), **{key: data})


def _onepush(provider, title, content, params):
    """在实例上适配历史地址及参数，复用库的消息格式和签名。"""
    notifier = get_notifier(provider)

    def transport(method, url, proxies=None, **kwargs):
        """企业微信早期认证也走同一传输，失败时禁止继续发消息。"""
        if provider == "wechatworkbot" and kwargs["json"]["msgtype"] == "text":
            # OnePush 1.10 的纯文本分支漏填了正文。
            kwargs["json"]["text"]["content"] = notifier.process_message(title, content)
        response = request(method, url, proxies or params.get("proxies"), **kwargs)
        if provider == "wechatworkapp" and method.lower() == "get":
            if not check_receipt(provider, response).get("access_token"):
                raise NotificationError("企业微信认证响应缺少访问令牌")
        return response

    notifier.request = transport
    params = params.copy()
    if provider == "dingtalk":
        token = params["token"].strip()
        url = token if "://" in token else notifier.base_url.format(quote_plus(token))
        secret = params.pop("secret", None)
        if secret:
            stamp, sign = notifier.encrypt(secret)
            url += ("&" if "?" in url else "?") + f"timestamp={stamp}&sign={sign}"
        notifier.base_url = "{}"
        params["token"] = url
    elif provider == "telegram":
        # 库会将额外参数写入消息体，地址和令牌只传给 URL 构造函数。
        api = (params.pop("api_url", None) or "api.telegram.org").rstrip("/")
        if "://" in api:
            notifier.base_url = "{}/bot{}/sendMessage"
        notifier._prepare_url(token=params.pop("token"), api_url=api)
        proxies = params.pop("proxies", None)
        data = notifier._prepare_data(title=title, content=content, **params)
        return request("post", notifier.url, proxies, json=data)
    elif provider == "wechatworkapp" and params.get("base_url"):
        params.setdefault("custom_url", params["base_url"])
    elif provider == "wechatworkbot":
        if "://" in params["key"]:
            notifier.base_url = "{}"
        params.setdefault("markdown", 1)
    elif provider == "pushdeer" and params.get("base_url"):
        params.setdefault("url", params["base_url"].rstrip("/") + "/message/push")
    elif provider == "lark":
        params.setdefault("keyword", "")
        params.setdefault("sign", "")
    elif provider == "gotify":
        params["url"] = params["url"].rstrip("/")
    elif provider == "gocqhttp":
        params["endpoint"] = params["endpoint"].rstrip("/")
    elif provider == "bark" and params.get("base_url"):
        params["base_url"] = params["base_url"].rstrip("/")
    return notifier.notify(title=title, content=content, **params)


def deliver(provider, title, content, params):
    """执行一次发送，不让第三方异常中的凭据或服务端正文穿透。"""
    try:
        if provider == "smtp":
            return _smtp(title, content, params)
        if provider in ("serverchan", "serverchanturbo"):
            sc_send(params[ALIASES[provider][0]], title, content, params)
            return
        if provider == "custom":
            response = _custom(title, content, params)
        else:
            response = _onepush(provider, title, content, params)
        check_receipt(provider, response)
    except NotificationError:
        raise
    except (TimeoutError, smtplib.SMTPServerDisconnected):
        raise UnknownDelivery("连接中断或超时，送达状态未知") from None
    except Exception:
        raise NotificationError("推送通道调用失败，请检查配置") from None
