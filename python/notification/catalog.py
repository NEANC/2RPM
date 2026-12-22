"""统一 CLI、GUI 和发送端的通道字段与历史别名。"""
import re
from urllib.parse import urlsplit


class NotificationError(Exception):
    """只携带可直接展示给用户的固定诊断或数字回执。"""


_UNITS = {"s": 1, "sec": 1, "seconds": 1, "m": 60, "min": 60, "minutes": 60,
          "h": 3600, "hr": 3600, "hours": 3600, "d": 86400, "days": 86400}


def interval(value):
    """校验和发送统一按秒解析，兼容旧版小数、负号及组合单位。"""
    text = str(value).strip().lower().lstrip("-").strip()
    number = r"(?:[0-9]+(?:[.][0-9]*)?|[.][0-9]+)"
    if re.fullmatch(number, text):
        text += "s"
    total = 0
    offset = 0
    segment = re.compile(rf"({number})([a-z]+)")
    while part := segment.match(text, offset):
        amount, unit = part.groups()
        if unit not in _UNITS:
            break
        total += float(amount) * _UNITS[unit]
        offset = part.end()
    # time.sleep 使用有符号 64 位纳秒。
    if not offset or offset != len(text) or total * 1e9 >= 2 ** 63:
        raise NotificationError("/push/retry/interval 推送重试间隔无效")
    return total


def field(name, label, required=True, secret=False):
    """返回 Vue 通道编辑器使用的字段格式。"""
    return dict(name=name, label=label, required=required, secret=secret)


def server_fields(key):
    """两个配置名均由 SendKey 选择服务，保留原有密钥字段。"""
    return [
        field(key, "推送密钥", secret=True),
        field("short", "摘要（留空直接展示正文）", False),
        field("tags", "标签（SC3 / Max）", False),
        field("noip", "隐藏调用 IP（Turbo，填 1 或留空）", False),
        field("channel", "推送通道（Turbo）", False),
        field("openid", "抄送 OpenID（Turbo）", False, True),
    ]


PROVIDERS = {
    "bark": ("Bark", [field("token", "访问令牌", secret=True)]),
    "discord": ("Discord", [field("webhook", "Webhook 地址", secret=True)]),
    "telegram": ("Telegram", [field("token", "机器人令牌", secret=True), field("chat_id", "会话 ID")]),
    "serverchan": ("Server酱", server_fields("sckey")),
    "serverchanturbo": ("Server酱 Turbo", server_fields("sctkey")),
    "wechatworkbot": ("企业微信机器人", [field("key", "Webhook 密钥或地址", secret=True)]),
    "pushplus": ("PushPlus", [field("token", "令牌", secret=True)]),
    "qmsg": ("Qmsg", [field("key", "推送密钥", secret=True)]),
    "dingtalk": ("钉钉", [field("webhook", "Webhook 地址或令牌", secret=True),
                         field("secret", "签名密钥", False, True)]),
    "lark": ("飞书", [field("webhook", "Webhook 地址", secret=True),
                      field("sign", "签名密钥", False, True)]),
    "custom": ("自定义请求", [field("url", "请求地址", secret=True)]),
    "pushdeer": ("PushDeer", [field("pushkey", "推送密钥", secret=True)]),
    "gotify": ("Gotify", [field("url", "服务地址"), field("token", "令牌", secret=True)]),
    "ntfy": ("ntfy", [field("topic", "主题")]),
    "wechatworkapp": ("企业微信应用", [field("corpid", "企业 ID"),
                                      field("corpsecret", "应用密钥", secret=True),
                                      field("agentid", "应用 ID")]),
    "gocqhttp": ("go-cqhttp", [field("endpoint", "服务地址")]),
    "wpush": ("WPush", [field("apikey", "API 密钥", secret=True)]),
    "smtp": ("SMTP 邮件", [field("host", "服务器"), field("port", "端口", False),
                          field("ssl", "启用 SSL", False), field("user", "用户"),
                          field("password", "密码", secret=True)]),
}

# 优先使用用户在当前表单里编辑的值，不能在清空后误用旧凭据。
ALIASES = {
    "bark": ("device_key", ("token", "key", "device_key")),
    "dingtalk": ("token", ("webhook", "token")),
    "telegram": ("userid", ("chat_id", "userid")),
    "serverchan": ("sckey", ("sckey", "key")),
    "serverchanturbo": ("sctkey", ("sctkey", "key")),
    "pushdeer": ("pushkey", ("pushkey", "key")),
}


def catalog(_request=None):
    """仅提供用户可编辑的字段，不加载发送依赖。"""
    entries = []
    for name, (label, fields) in PROVIDERS.items():
        entry = dict(provider=name, label=label, fields=fields)
        if name in ALIASES:
            _, aliases = ALIASES[name]
            entry["aliases"] = {aliases[0]: list(aliases[1:])}
        entries.append(entry)
    return entries


def normalize(channel):
    """将通道的表单名和历史别名映射到发送参数，剔除保留字段。"""
    provider = channel["provider"]
    params = {k: v for k, v in channel.items() if k not in ("provider", "title", "content")}
    if provider in ALIASES:
        target, aliases = ALIASES[provider]
        value = next((params[k] for k in aliases if k in params), None)
        for name in aliases:
            params.pop(name, None)
        params[target] = value
    if provider == "ntfy":
        params.setdefault("url", "https://ntfy.sh")
    if provider == "smtp":
        if params.get("port") in (None, ""):
            params.pop("port", None)
        if params.get("ssl") is None:
            params.pop("ssl", None)
    return params


def custom_options(params):
    """校验并归一化自定义请求选项，供离线检查和发送共用。"""
    method = params.get("method", "post")
    datatype = params.get("datatype", "json")
    url = params.get("url")
    if not isinstance(method, str) or method.lower() not in ("get", "post", "put", "delete"):
        raise NotificationError("自定义请求方法无效")
    if not isinstance(datatype, str) or not datatype.strip():
        raise NotificationError("自定义请求数据类型无效")
    if not isinstance(url, str) or not url or url != url.strip():
        raise NotificationError("自定义请求地址无效")
    if any(char in url for char in "\r\n\t"):
        raise NotificationError("自定义请求地址无效")
    try:
        parsed = urlsplit(url)
        valid_url = (parsed.scheme.lower() in ("http", "https") and bool(parsed.hostname)
                     and not any(char.isspace() for char in parsed.netloc))
        parsed.port
    except ValueError:
        valid_url = False
    if not valid_url:
        raise NotificationError("自定义请求地址无效")
    return method.lower(), datatype.lower(), url


def validate(channels):
    """只校验配置，不获取令牌或访问推送服务。"""
    if not isinstance(channels, list):
        raise NotificationError("推送通道必须是数组")
    for index, channel in enumerate(channels, 1):
        if not isinstance(channel, dict) or not isinstance(channel.get("provider"), str):
            raise NotificationError(f"第 {index} 个推送通道缺少 provider")
        provider = channel["provider"]
        if provider not in PROVIDERS:
            raise NotificationError(f"第 {index} 个推送通道暂不支持")
        params = normalize(channel)
        for item in PROVIDERS[provider][1]:
            if not item["required"]:
                continue
            name = item["name"]
            target, aliases = ALIASES.get(provider, (name, ()))
            value = params.get(target if name in aliases else name)
            if name in ("chat_id", "agentid") and type(value) is int:
                continue
            if not isinstance(value, str) or not value.strip():
                raise NotificationError(f"第 {index} 个推送通道 {provider} 缺少必填参数 {name}")
        if provider in ("serverchan", "serverchanturbo"):
            from .serverchan import options_for_send, resolve_url

            resolve_url(params[ALIASES[provider][0]])
            options_for_send(params)
        if provider == "custom":
            custom_options(params)
        if provider == "smtp" and "ssl" in params and not isinstance(params["ssl"], bool):
            raise NotificationError(f"第 {index} 个推送通道 SMTP 的 ssl 必须为布尔值或空值")
        if provider == "smtp" and "port" in params:
            port = params["port"]
            if type(port) is not int or not 1 <= port <= 65535:
                raise NotificationError("SMTP 端口无效")
