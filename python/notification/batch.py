"""同一事件冻结一次消息，按配置顺序返回独立的通道结果。"""
import re
import time
from concurrent.futures import ThreadPoolExecutor

from .catalog import NotificationError, validate
from .delivery import deliver
from .rendering import Message, prepare_channel
from .transport import UnknownDelivery

_UNITS = {"s": 1, "sec": 1, "seconds": 1, "m": 60, "min": 60, "minutes": 60,
          "h": 3600, "hr": 3600, "hours": 3600, "d": 86400, "days": 86400}


def interval(value):
    """按旧版组合时间单位解析重试间隔，缺省三秒。"""
    text = value.strip() if isinstance(value, str) else ""
    if not re.fullmatch(r"(?:[0-9]{1,20}[a-z]+)+", text):
        return 3
    total = 0
    for amount, unit in re.findall(r"([0-9]+)([a-z]+)", text):
        if unit not in _UNITS:
            return 3
        total += int(amount) * _UNITS[unit]
    return total if total < 2 ** 64 else 3


def send(request):
    """测试与正常事件共用批量入口，失败仅影响当前适配器。"""
    channels = request["channels"]
    if not channels or request["template"].get("enable") is False:
        return {"status": "success", "channels": []}
    validate(channels)
    message = Message(request)
    retry = request.get("retry") or {}
    count = retry.get("max_count")
    attempts = max(1, count) if type(count) is int and count >= 0 else 3
    delay = interval(retry.get("interval"))

    def send_one(channel):
        """每个通道仅渲染一次，对明确失败按间隔重试。"""
        provider = channel["provider"]
        try:
            payload = prepare_channel(channel, message)
            for attempt in range(attempts):
                try:
                    deliver(provider, *payload)
                    return dict(provider=provider, status="success", reason="")
                except UnknownDelivery as error:
                    return dict(provider=provider, status="unknown", reason=str(error))
                except NotificationError:
                    if attempt + 1 == attempts:
                        raise
                    time.sleep(delay)
        except NotificationError as error:
            return dict(provider=provider, status="failure", reason=str(error))
        except Exception:
            return dict(provider=provider, status="failure", reason="通知通道处理失败")

    with ThreadPoolExecutor(max_workers=min(len(channels), 8)) as workers:
        rows = list(workers.map(send_one, channels))
    sent = sum(row["status"] == "success" for row in rows)
    status = "success" if sent == len(rows) else "partial" if sent else "failure"
    if all(row["status"] == "unknown" for row in rows):
        status = "unknown"
    return {"status": status, "channels": rows}
