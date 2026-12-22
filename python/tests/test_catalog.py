"""新旧通道参数在同一处归一化，避免界面和命令行使用不同字段。"""
import json
from pathlib import Path

import onepush
import pytest

from notification import NotificationError, catalog, validate
from notification.catalog import normalize


def test_frontend_fixture_matches_embedded_catalog():
    """防止 Vue 测试绕过实际通道字段、历史别名或敏感标记。"""
    fixture = Path(__file__).parents[2] / "frontend/tests/channel-catalog.json"
    assert json.loads(fixture.read_text(encoding="utf-8")) == catalog()


def test_all_providers():
    """所有通道有默认表单，必填字段与校验保持一致。"""
    entries = catalog()
    assert len(entries) == 18
    assert {item["provider"] for item in entries} == set(onepush.all_providers())
    for item in entries:
        channel = {"provider": item["provider"]}
        with pytest.raises(NotificationError):
            validate([channel])
        channel.update({f["name"]: "demo" for f in item["fields"] if f["required"]})
        if item["provider"] == "custom":
            channel["url"] = "https://example.invalid/hook"
        assert validate([channel]) is None
    assert validate([]) is None


@pytest.mark.parametrize("provider,key,value,actual", [
    ("dingtalk", "webhook", "hook", "token"),
    ("dingtalk", "token", "old", "token"),
    ("bark", "token", "token", "device_key"),
    ("bark", "key", "key", "device_key"),
    ("telegram", "chat_id", -10, "userid"),
    ("telegram", "userid", 11, "userid"),
    ("serverchan", "key", "SCT-example", "sckey"),
    ("serverchanturbo", "key", "SCT-example", "sctkey"),
    ("pushdeer", "key", "id", "pushkey"),
])
def test_accepts_legacy_and_gui_names(provider, key, value, actual):
    """别名只在运行副本中转换，不改写旧配置。"""
    channel = {"provider": provider, key: value}
    if provider == "telegram":
        channel["token"] = "T"
    validate([channel])
    assert normalize(channel)[actual] == value
    assert channel[key] == value


@pytest.mark.parametrize("bad", [None, {}, [None], [{}], [{"provider":"unknown"}],
    [{"provider":"telegram","token":"demo","chat_id":True}],
    [{"provider":"dingtalk","webhook":"  "}],
    [{"provider":"smtp","host":"mail","user":"a","password":"demo","port":99999}]])
def test_rejects_incomplete_or_mistyped_inputs(bad):
    """参数错误不能输出任何凭据或整个对象。"""
    with pytest.raises(NotificationError) as result:
        validate(bad)
    assert "demo" not in str(result.value)


@pytest.mark.parametrize("option", [
    {"method": None}, {"method": "PATCH"}, {"datatype": None},
    {"url": "not a url"}, {"url": "https://"}, {"url": "ftp://example.invalid/hook"},
    {"url": "http://bad host/hook"}, {"url": "http://localhost/private-marker\n"},
    {"url": "http://localhost:99999/hook"},
])
def test_rejects_invalid_custom_options_without_exposing_values(option):
    """自定义请求配置在离线校验时拒绝无效选项且不回显敏感值。"""
    channel = {"provider": "custom", "url": "https://example.invalid/hook", **option}
    with pytest.raises(NotificationError) as result:
        validate([channel])
    assert "example.invalid" not in str(result.value)
    assert "PATCH" not in str(result.value)
    assert "private-marker" not in str(result.value)


def test_custom_accepts_spaces_in_url_path():
    """兼容合法自定义地址路径中的空格。"""
    assert validate([{"provider": "custom", "url": "http://localhost/a b"}]) is None
