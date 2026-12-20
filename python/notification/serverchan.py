"""Server酱三个入口共用一个协议，历史通道名只决定密钥字段。"""
import json
import re

from .catalog import NotificationError


def resolve_url(sendkey):
    """只修剪两端空白，保留 UID 原文和密钥大小写。"""
    key = sendkey.strip()
    if not key:
        raise NotificationError("Server酱推送密钥不能为空")
    if key.startswith("scx-"):
        match = re.fullmatch(r"scx-([1-9][0-9]{0,19})-[^\r\n\u2028\u2029]+", key)
        if not match:
            raise NotificationError("Server酱 Max 密钥格式无效")
        return f"https://{match[1]}.max.ft07.com/{key}.send"
    if key.startswith("sctp"):
        match = re.match(r"sctp([0-9]+)t", key)
        if not match:
            raise NotificationError("Server酱³ 密钥格式无效")
        return f"https://{match[1]}.push.ft07.com/send/{key}.send"
    return f"https://sctapi.ftqq.com/{key}.send"


def options_for_send(options):
    """仅传递明确填写的官方参数，兼容 YAML 中的整数通道号。"""
    result = {}
    for name in ("tags", "short", "channel", "openid"):
        value = options.get(name)
        if value in ("", None):
            continue
        if name == "channel" and type(value) is int and 0 <= value < 2 ** 64:
            value = str(value)
        if not isinstance(value, str):
            raise NotificationError(f"Server酱参数 {name} 必须是字符串")
        result[name] = value
    noip = options.get("noip")
    if noip == "1" or type(noip) is int and noip == 1:
        result["noip"] = 1
    elif noip not in ("", None):
        raise NotificationError("Server酱参数 noip 只能填 1 或留空")
    return result


def sc_send(sendkey, title, desp="", options=None):
    """发送一次 UTF-8 JSON，完整回执仅在进程内使用。"""
    from .transport import check_code, request

    body = {"title": title, "desp": desp, **options_for_send(options or {})}
    response = request("post", resolve_url(sendkey), check_http=False,
                       headers={"Content-Type": "application/json;charset=utf-8"},
                       data=json.dumps(body, ensure_ascii=False).encode())
    http = "" if 200 <= response.status_code < 300 else f"HTTP {response.status_code}"
    try:
        receipt = response.json()
    except ValueError:
        raise NotificationError(http or "Server酱未返回有效发送结果") from None
    try:
        check_code("Server酱", receipt.get("code") if isinstance(receipt, dict) else None)
        data = receipt.get("data")
        if isinstance(data, dict) and "errno" in data:
            check_code("Server酱", data["errno"])
    except NotificationError as error:
        if http:
            raise NotificationError(f"{http}，{error}") from None
        raise
    if http:
        raise NotificationError(http)
    return receipt
