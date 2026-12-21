"""在复制后的 Rust 测试宿主内执行，不能从系统 Python 补齐缺少的模块。"""
import smtplib
import ssl
import sys
from pathlib import Path

import certifi
import notification
import onepush
import requests
import socks
from Crypto.Cipher import AES

home = Path(notification.__file__).resolve().parents[1]
assert sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode
assert sys.version_info[:2] == (3, 12)
assert all(Path(p).resolve().is_relative_to(home) for p in sys.path), sys.path
# 便携宿主紧邻运行库，Cargo 的测试程序可能位于 deps 或按构建标识划分的 out 目录。
exe = Path(sys.executable).resolve()
root = home.parent
test_id = exe.stem.removeprefix("rpm_notification-")
assert home.name == "python" and exe.parent in {
    root,
    root / "deps",
    root / "build" / "rpm-notification" / test_id / "out",
}, (exe, home)
assert len(onepush.all_providers()) == 18
for provider in onepush.all_providers():
    assert onepush.get_notifier(provider).params
assert Path(certifi.where()).resolve().is_relative_to(home)
assert ssl.create_default_context(cafile=certifi.where()).get_ca_certs()
assert smtplib.SMTP_SSL and requests.Session and socks.socksocket
assert AES.new(bytes(16), AES.MODE_CBC, bytes(16)).encrypt(bytes(16))
