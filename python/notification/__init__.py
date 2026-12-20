"""2RPM 进程内的通知模块。"""
import sys

from .catalog import NotificationError, catalog, validate
from .rendering import preview, references


def send(request):
    """只有真正需要发送时才导入网络和加密依赖。"""
    from .batch import send as deliver_batch
    return deliver_batch(request)


def send_test(channels):
    """只接收已确认的测试通道，不执行用户事件或截图。"""
    return send({"channels": channels, "retry": {"max_count": 1},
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
