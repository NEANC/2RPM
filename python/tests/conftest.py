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

    connect = socket.socket.connect

    def loopback_only(sock, address):
        """允许本机合成服务，所有外部连接立即失败。"""
        if address[0] != "127.0.0.1":
            blocked()
        return connect(sock, address)

    resolve = socket.getaddrinfo

    def local_only(host, *args, **kwargs):
        """避免未模拟的服务名称产生外部 DNS 查询。"""
        if host != "127.0.0.1":
            blocked()
        return resolve(host, *args, **kwargs)

    monkeypatch.setattr(socket.socket, "connect", loopback_only)
    monkeypatch.setattr(socket, "getaddrinfo", local_only)
    monkeypatch.setattr(requests.sessions, "get_netrc_auth", blocked)
