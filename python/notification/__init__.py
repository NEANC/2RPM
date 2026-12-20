"""2RPM 进程内的通知模块。"""
import sys

from .catalog import NotificationError, catalog, validate
from .rendering import preview, references


def probe(value):
    """供嵌入环境验证解释器身份、隔离属性和参数转换。"""
    return {
        "interpreter": id(sys.modules),
        "isolated": sys.flags.isolated,
        "bytecode": not sys.dont_write_bytecode,
        "echo": value,
    }
