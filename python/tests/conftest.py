"""阻断单元测试中的真实网络和系统账号读取。"""
import socket

import pytest
import requests


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    """模拟响应只能来自测试自己提供的传输层。"""
    def blocked(*args, **kwargs):
        """越过模拟边界时让测试立即失败。"""
        pytest.fail("不允许网络请求或读取用户账号")

    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket, "create_connection", blocked)
    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", blocked)
    monkeypatch.setattr(requests.sessions, "get_netrc_auth", blocked)
