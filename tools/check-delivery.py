"""仅由 test-packages.ps1 在新解压的沙盒中调用，服务只绑定本机。"""
import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit


class Receiver(BaseHTTPRequestHandler):
    """模拟一个成功通道和一个首发被拒的钉钉机器人。"""

    def do_POST(self):
        """记录原始请求，使用业务错误码触发重试。"""
        url = urlsplit(self.path)
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        records = self.server.received[url.path]
        records.append((parse_qs(url.query), body))
        code = 310000 if url.path == "/robot" and len(records) == 1 else 0
        self.send_response_only(200)
        self.end_headers()
        self.wfile.write(json.dumps({"errcode": code, "errmsg": "private-response"}).encode())


def check(root, server):
    """从根入口监视短进程，再让发布包内的 GUI 测试进程发送一次固定正文。"""
    assert (root / ".portable").exists() and root.name.startswith("便携 测试 ")
    url = f"http://127.0.0.1:{server.server_port}"
    channels = [
        {"provider": "custom", "url": f"{url}/ok"},
        {"provider": "dingtalk", "token": f"{url}/robot?access_token=private-token",
         "secret": "private-sign", "markdown": True},
    ]
    target = Path(os.environ["SystemRoot"]) / "System32" / "whoami.exe"
    config = {
        "monitor": {"mode": "launch", "target": str(target), "common": {"loop_interval": "0.05s"}},
        "push": {"push_channel_settings": {"channels": channels},
                 "templates": {"on_end": {"title": "进程退出", "content": "{process_name} 已结束"}},
                 "retry": {"max_count": 2, "interval": "0s"}},
    }
    settings = root / "回环 验证.yaml"
    with settings.open("x", encoding="utf-8") as stream:
        json.dump(config, stream, ensure_ascii=False)
    options = dict(capture_output=True, check=True, timeout=30, creationflags=subprocess.CREATE_NO_WINDOW)
    server.received = {"/robot": [], "/ok": []}
    cli = subprocess.run([root / "2RPM.exe", settings.name], **options)
    log, = (root / "logs").glob("2RPM_*.log")
    output = cli.stdout + cli.stderr + log.read_bytes()
    assert "通知发送成功".encode() in output and b"private-" not in output
    assert server.received["/ok"] == [({}, {"title": "进程退出", "content": "whoami.exe 已结束"})]
    assert len(server.received["/robot"]) == 2
    for query, body in server.received["/robot"]:
        assert all(query.get(key) for key in ("timestamp", "sign", "access_token"))
        assert body["markdown"] == {"title": "进程退出", "text": "whoami.exe 已结束"}

    server.received = {"/robot": [], "/ok": []}
    channels[0]["data"] = "private-payload"
    request = json.dumps({"kind": "notify", "channels": channels}).encode()
    worker = subprocess.run([root / "current/2RPM-GUI.exe", "--internal-worker"], input=request, **options)
    reply = json.loads(worker.stdout)
    assert b"private-" not in worker.stdout + worker.stderr and reply["status"] == "partial"
    assert [item["status"] for item in reply["channels"]] == ["success", "failure"]
    assert "310000" in reply["channels"][1]["reason"]
    for records in server.received.values():
        assert len(records) == 1 and "2RPM 通知测试" in json.dumps(records[0][1], ensure_ascii=False)


if __name__ == "__main__":
    with HTTPServer(("127.0.0.1", 0), Receiver) as listener:
        threading.Thread(target=listener.serve_forever, daemon=True).start()
        try:
            check(Path(sys.argv[1]), listener)
        finally:
            listener.shutdown()
    print("CLI and GUI packaged notification checks passed")
