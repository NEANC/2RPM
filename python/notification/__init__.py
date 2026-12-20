"""2RPM 进程内的通知模块。"""
import sys

from .catalog import NotificationError, catalog, interval, validate
from .rendering import preview, references


def send(request):
    """只有真正需要发送时才导入网络和加密依赖。"""
    from .batch import send as deliver_batch
    return deliver_batch(request)


def send_test(channels):
    """只接收已确认的测试通道，不执行用户事件或截图。"""
    if not channels:
        raise NotificationError("请先添加推送通道")
    # 旧通道允许自定义原始载荷或附件，测试时只发送确认框约定的固定内容。
    overrides = {
        "custom": ("data",), "smtp": ("msg", "subject"),
        "bark": ("body", "markdown", "ciphertext", "image", "copy", "subtitle"),
        "telegram": ("text",), "ntfy": ("attach", "actions"),
        "wechatworkapp": ("media_id",), "wechatworkbot": ("markdown",),
        "serverchan": ("short",), "serverchanturbo": ("short",),
    }
    prepared = [{k: v for k, v in row.items() if k not in overrides.get(row["provider"], ())}
                for row in channels]
    return send({"channels": prepared, "retry": {"max_count": 1},
                 "template": {"title": "2RPM 通知测试", "content": "这是一条来自 2RPM 的测试消息。",
                              "capture_screenshot": False}})


def probe(value):
    """供嵌入环境验证解释器身份、隔离属性和参数转换。"""
    return {
        "interpreter": id(sys.modules),
        "isolated": sys.flags.isolated,
        "bytecode": not sys.dont_write_bytecode,
        "echo": value,
    }
