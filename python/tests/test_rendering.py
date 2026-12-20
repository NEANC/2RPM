"""保证 CLI 和 GUI 使用同一个受限模板语法以及旧版通道格式。"""
import pytest

from notification import NotificationError, preview, references
from notification.rendering import Message, prepare_channel

URL = "https://example.invalid/shot.png?x=1&y=2"
IMAGE = f"![shot]({URL})"


def request(body="{screenshot}"):
    """同时构造一张受控截图与一个普通变量。"""
    return {"template": {"title": "T", "content": body}, "targets": ["shot"],
            "screenshots": {"shot": IMAGE, "screenshot": IMAGE},
            "variables": {"name": "测", "pid": 7, "width": 3}}


def test_template_and_references():
    """保留嵌套宽度、花括号转义、转换和数字格式。"""
    data = request("{{shot}} {name:星>{width}} {pid:05d} {name!r} {shot}")
    assert set(references(data["template"])) == {"name", "width", "pid", "shot"}
    assert preview(data) == ["T", "{shot} 星星测 00007 '测' " + IMAGE]
    data["template"]["capture_screenshot"] = False
    assert IMAGE not in preview(data)[1]


@pytest.mark.parametrize("text", ["{", "}", "{}", "{name.x}", "{name[0]}", "{name!z}",
                                 "{pid:>{width.x}}", "{pid:9999999999d}", "{missing}"])
def test_invalid_templates(text):
    """禁止属性访问、索引、未声明参数和异常宽度。"""
    with pytest.raises(NotificationError):
        preview(request(text))


def test_html_is_limited_to_real_screenshots():
    """邮件只为本次采集的截图生成图片标签，变量及正文独立转义。"""
    data = request("<test>\n{name}\n{shot}")
    data["variables"]["name"] = '<img src="untrusted">'
    subject, plain, params = prepare_channel({"provider": "smtp", "user": "a@example.invalid"}, Message(data))
    assert subject == "T" and URL in plain
    html = params["msg"].get_body("html").get_content()
    assert html.count("<img ") == 1 and "&lt;img" in html and "&amp;y" in html
    assert "&lt;test&gt;" in html
    with pytest.raises(NotificationError):
        prepare_channel({"provider": "smtp", "user": "a\nBcc: b"}, Message(data))


def test_multiple_screenshots_and_explicit_modes():
    """按目标顺序发图，单目标不重复展开，关闭截图保留显式模式。"""
    data = request()
    data["targets"] = ["second", "shot"]
    data["screenshots"]["second"] = "截图失败"
    data["screenshots"]["screenshot"] = "截图失败\n" + IMAGE
    message = Message(data)
    assert prepare_channel({"provider": "discord"}, message)[1] == "截图失败\n" + URL
    ding = {"provider": "dingtalk", "token": "demo", "markdown": False}
    assert prepare_channel(ding, message)[2]["markdown"] is True
    data["template"]["capture_screenshot"] = False
    assert prepare_channel(ding, Message(data)) == ("T", "", {"token": "demo", "markdown": False})


def test_never_treat_preview_text_as_captured_image():
    """普通预览只显示示例变量，不能注入邮件 HTML。"""
    data = request()
    data.pop("screenshots")
    data["variables"]["screenshot"] = IMAGE
    assert preview(data)[1] == IMAGE
    assert prepare_channel({"provider": "smtp"}, Message(data))[2] == {}
