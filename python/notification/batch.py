"""同一事件冻结一次消息，按配置顺序返回独立的通道结果。"""
import time
from concurrent.futures import ThreadPoolExecutor

from .catalog import NotificationError, interval, validate
from .delivery import deliver
from .rendering import Message, prepare_channel
from .transport import UnknownDelivery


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
    delay = interval(retry.get("interval", 3))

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
