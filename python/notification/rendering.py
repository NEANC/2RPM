"""共享通知预览和按通道格式化的截图渲染，复用旧版受控图片适配规则。"""
import re
import socket
from datetime import datetime
from html import escape
from string import Formatter

from .catalog import NotificationError, normalize

_FORMAT = Formatter()
_MARKDOWN = {"dingtalk", "pushplus", "wechatworkapp", "ntfy"}


def _parts(text):
    """仅解析命名字段，禁止 Python 属性链、索引和自动编号。"""
    if not isinstance(text, str):
        raise NotificationError("通知模板必须是文本")
    try:
        for literal, name, spec, conversion in _FORMAT.parse(text):
            if name is not None and not re.fullmatch(r"[A-Za-z0-9_]+", name):
                raise NotificationError("通知模板中的变量或花括号无效")
            if conversion not in (None, "s", "r", "a"):
                raise NotificationError("通知模板转换符无效")
            yield literal, name, spec, conversion
    except ValueError:
        raise NotificationError("通知模板中的花括号未配对") from None


def _fields(text, nested=False):
    """从正文和宽度规格收集引用，不访问变量的值。"""
    for _, name, spec, _ in _parts(text):
        if name is None:
            continue
        if spec:
            if nested:
                raise NotificationError("通知模板格式嵌套过深")
            yield from _fields(spec, True)
        yield name


def references(template):
    """渲染前检查语法，使无效模板不会触发截图。"""
    return [name for key in ("title", "content")
            for name in _fields(template.get(key, ""))]


def _text(value, mode):
    """HTML 中始终转义普通文字和变量。"""
    return escape(value).replace("\n", "<br>\n") if mode == "html" else value


def _image(name, value, mode):
    """只转换采集模块返回的完整图片节点，失败提示按普通文字处理。"""
    prefix = f"![{name}]("
    if not (value.startswith(prefix) and value.endswith(")")):
        return _text(value, mode)
    url = value[len(prefix):-1]
    if mode == "url":
        return url
    if mode == "plain":
        return f"{name}: {url}"
    if mode == "html":
        return f'<img src="{escape(url)}" alt="{escape(name)}">'
    return value


class Message:
    """冻结同一事件的时间、变量及截图，各通道和重试共用。"""

    def __init__(self, request):
        """保留已有普通变量，只有独立截图批次可以提供图片。"""
        template = request["template"]
        self.raw = (template.get("title", ""), template.get("content", ""))
        self.values = dict(request.get("variables", {}))
        self.targets = request.get("targets", [])
        self.shots = {}
        now = datetime.now()
        self.values.setdefault("host_name", socket.gethostname())
        self.values.setdefault("current_time", now.strftime("%Y/%m/%d %H:%M:%S"))
        self.values.setdefault("short_current_time", now.strftime("%H:%M:%S"))
        capture = template.get("capture_screenshot", True)
        if capture:
            self.shots = {k: v for k, v in request.get("screenshots", {}).items()
                          if k not in self.values}
            self.values.update(self.shots)
        for name in references(template):
            if name in self.targets or name == "screenshot" or re.fullmatch(r"screenshot_[0-9]+", name):
                if not capture:
                    self.values[name] = ""
                self.values.setdefault(name, "截图失败：未配置该截图目标")
            if name not in self.values:
                raise NotificationError(f"通知模板缺少变量：{name}")
        self.has_shots = any(name in self.shots and not spec and conversion in (None, "s")
                             for text in self.raw for _, name, spec, conversion in _parts(text))
        self.title, self.content = self.render("markdown")

    def _shot(self, name, mode):
        """按目标原始顺序替换聚合和单目标截图。"""
        if name == "screenshot":
            items = [_image(k, self.shots[k], mode) for k in self.targets if self.shots.get(k)]
            if items:
                return ("<br>\n" if mode == "html" else "\n").join(items)
        return _image(name, self.shots[name], mode)

    def _expand(self, text, mode):
        """仅允许受限字段格式化，限制异常宽度和精度引发的内存分配。"""
        parts = []
        for literal, name, spec, conversion in _parts(text):
            parts.append(_text(literal, mode))
            if name is None:
                continue
            if name in self.shots and not spec and conversion in (None, "s"):
                parts.append(self._shot(name, mode))
                continue
            value = _FORMAT.convert_field(self.values[name], conversion)
            if spec:
                spec = self._expand(spec, "plain")
                if any(len(n) > 5 or int(n) > 65535 for n in re.findall(r"\d+", spec)):
                    raise NotificationError("通知模板格式宽度超限")
            try:
                parts.append(_text(format(value, spec), mode))
            except (ValueError, TypeError, OverflowError):
                raise NotificationError("通知模板格式与变量类型不匹配") from None
        return "".join(parts)

    def render(self, mode):
        """同一模板分别生成目标通道的标题和正文。"""
        return tuple(self._expand(text, mode) for text in self.raw)


def preview(request):
    """预览不触发截图、上传或通知。"""
    message = Message(request)
    return [message.title, message.content]


def build_smtp_message(params, title, plain, html=None):
    """正文使用纯文本，含图时附加 HTML 版本，拒绝换行注入邮件头。"""
    from email.message import EmailMessage

    msg = EmailMessage()
    headers = {"Subject": params.get("subject") or title,
               "From": params.get("From") or params.get("user"),
               "To": params.get("To") or params.get("user")}
    for key, value in headers.items():
        if not isinstance(value, str) or "\r" in value or "\n" in value:
            raise NotificationError(f"邮件头 {key} 无效")
        msg[key] = value
    msg.set_content(plain)
    if html is not None:
        msg.add_alternative(html, subtype="html")
    return msg


def prepare_channel(channel, message):
    """保留旧版消息类型，不把一个通道的格式选项写入其他通道。"""
    provider = channel["provider"]
    params = normalize(channel)
    title, content = message.title, message.content
    if not message.has_shots:
        return title, content, params
    if provider == "smtp" and params.get("msg") is None:
        title, content = message.render("plain")
        params["msg"] = build_smtp_message(params, title, content, message.render("html")[1])
    elif provider == "discord":
        title, content = message.render("url")
    elif provider == "wechatworkapp" and params.get("media_id") is not None:
        pass
    elif provider in _MARKDOWN:
        params["markdown"] = True
    elif provider == "wechatworkbot":
        params["markdown"] = 2 if params.get("markdown") == 2 else 1
    elif provider == "pushdeer":
        params["type"] = "markdown"
    elif provider == "telegram":
        params.pop("text", None)
        if params.get("parse_mode") != "MarkdownV2":
            params["parse_mode"] = "Markdown"
    elif provider == "bark" and not params.get("ciphertext"):
        params.pop("body", None)
        params["markdown"] = content
    return title, content, params
