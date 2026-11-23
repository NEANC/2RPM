#!/usr/bin/env python3
# -_- coding: utf-8 -_-
"""受限静态资源、测试预览登记与外部链接校验。"""

import base64
import mimetypes
import re
import secrets
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote
from urllib.parse import urlsplit

from modules.utils import get_program_directory

_PREVIEW_ID = re.compile(r'^[0-9a-f]{16}$')

_IMAGE_TYPES = {
    '.bmp': 'image/bmp',
    '.gif': 'image/gif',
    '.jpeg': 'image/jpeg',
    '.jpg': 'image/jpeg',
    '.png': 'image/png',
    '.webp': 'image/webp',
}

_EXTERNAL_SCHEMES = frozenset({'http', 'https'})


def default_dist_root():
    """返回静态前端目录：打包后位于解包目录，源码运行时位于程序目录。

    Returns:
        Path: ``frontend/dist`` 的绝对路径。
    """
    bundle = getattr(sys, '_MEIPASS', None)
    base = Path(bundle) if bundle else Path(get_program_directory())
    return base / 'frontend' / 'dist'


def _not_found(handler):
    """返回不泄露磁盘信息的 404 响应。

    Args:
        handler: 当前请求处理器。
    """
    body = b'Not Found'
    handler.send_response(404)
    handler.send_header('Content-Type', 'text/plain; charset=utf-8')
    handler.send_header('Content-Length', str(len(body)))
    handler.send_header('Cache-Control', 'no-store')
    handler.end_headers()
    if handler.command != 'HEAD':
        handler.wfile.write(body)


def _resolve_asset(root, request_path):
    """把请求路径限制在静态根目录内。

    Args:
        root: 已解析的静态根目录。
        request_path: 原始请求目标。

    Returns:
        Path | None: 根目录内的普通文件；越界或缺失时为 None。
    """
    try:
        decoded = unquote(urlsplit(request_path).path, errors='strict')
    except UnicodeDecodeError:
        return None
    if '\x00' in decoded or '\\' in decoded:
        return None
    relative = decoded.lstrip('/') or 'index.html'
    try:
        candidate = (root / relative).resolve()
    except OSError:
        return None
    try:
        candidate.relative_to(root)
    except ValueError:
        return None
    if not candidate.is_file():
        return None
    return candidate


class _DistHandler(BaseHTTPRequestHandler):
    """只读服务静态根目录中的文件，不列目录、不泄露路径。"""

    server_version = '2RPM'
    sys_version = ''

    def do_GET(self):
        self._serve()

    def do_HEAD(self):
        self._serve()

    def _serve(self):
        candidate = _resolve_asset(Path(self.server.dist_root), self.path)
        if candidate is None:
            _not_found(self)
            return
        try:
            info = candidate.stat()
        except OSError:
            _not_found(self)
            return
        content_type = (
            mimetypes.guess_type(str(candidate))[0]
            or 'application/octet-stream')
        if content_type.startswith('text/') or content_type in (
                'application/javascript', 'application/json'):
            content_type = f'{content_type}; charset=utf-8'
        etag = f'"{info.st_size:x}-{info.st_mtime_ns:x}"'
        if self.headers.get('If-None-Match') == etag:
            self.send_response(304)
            self.send_header('Cache-Control', 'no-cache')
            self.send_header('ETag', etag)
            self.end_headers()
            return
        if self.command == 'HEAD':
            self._send_asset_headers(content_type, info.st_size, etag)
            return
        try:
            data = candidate.read_bytes()
        except OSError:
            _not_found(self)
            return
        self._send_asset_headers(content_type, len(data), etag)
        self.wfile.write(data)

    def _send_asset_headers(self, content_type, length, etag):
        """发送可重新验证的静态资源响应头。

        Args:
            content_type: 响应 MIME。
            length: 正文字节数。
            etag: 基于大小与修改时间的强 ETag。
        """
        self.send_response(200)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(length))
        self.send_header('Cache-Control', 'no-cache')
        self.send_header('ETag', etag)
        self.end_headers()

    def log_message(self, format, *args):
        """保持控制台安静，不记录请求细节。"""


class _LoopbackServer(ThreadingHTTPServer):
    """只在 loopback 上提供静态文件的线程化服务器。"""

    daemon_threads = True
    allow_reuse_address = False


class Resources:
    """宿主资源边界：dist 静态入口、预览登记与外部链接白名单。"""

    def __init__(self, root=None, *, preview_root, opener=None):
        if preview_root is None:
            raise ValueError('必须提供测试预览目录')
        self._root = Path(root) if root is not None else default_dist_root()
        self._preview_root = Path(preview_root)
        self._opener = opener if opener is not None else webbrowser.open
        self._server = None
        self._thread = None
        self._base_url = None
        self._previews = {}
        self._document = None

    @property
    def root(self):
        """返回静态入口根目录。"""
        return self._root

    @property
    def preview_root(self):
        """返回测试预览登记目录。"""
        return self._preview_root

    @property
    def server_address(self):
        """返回实际监听的 loopback 地址；未启动时为 None。"""
        if self._server is None:
            return None
        address, port = self._server.server_address[:2]
        return address, int(port)

    def start(self):
        """启动 loopback 静态服务；重复调用返回同一地址。

        Returns:
            str: 以斜杠结尾的本地服务地址。

        Raises:
            FileNotFoundError: 静态根目录不存在。
        """
        if self._server is not None:
            return self._base_url
        root = self._root.resolve()
        if not root.is_dir():
            raise FileNotFoundError('前端资源目录不存在')
        server = _LoopbackServer(('127.0.0.1', 0), _DistHandler)
        server.dist_root = root
        thread = threading.Thread(
            target=server.serve_forever, name='webgui-static', daemon=True)
        thread.start()
        self._server = server
        self._thread = thread
        self._base_url = f'http://127.0.0.1:{server.server_address[1]}/'
        return self._base_url

    def stop(self):
        """停止静态服务；未启动或重复调用无副作用。"""
        server = self._server
        if server is None:
            return
        self._server = None
        self._base_url = None
        server.shutdown()
        server.server_close()
        thread = self._thread
        self._thread = None
        if thread is not None:
            thread.join(timeout=5.0)

    def index_url(self):
        """返回静态入口地址；服务未启动时抛出运行时错误。

        Returns:
            str: 根地址，服务器以 index.html 响应。
        """
        if self._base_url is None:
            raise RuntimeError('静态资源服务未启动')
        return self._base_url

    def register_preview(self, path):
        """登记后端生成的测试图像，返回不可猜的预览 ID。

        Args:
            path: 后端写入的图片路径。

        Returns:
            str | None: 预览 ID；类型、范围或文件不合法时为 None。
        """
        # 仅宿主与测试服务登记；前端只能经 Bridge.preview 按已登记 ID 获取。
        try:
            candidate = Path(path).resolve()
        except (OSError, TypeError):
            return None
        mime = _IMAGE_TYPES.get(candidate.suffix.lower())
        if mime is None or not candidate.is_file():
            return None
        root = self._preview_root.resolve()
        if candidate != root and root not in candidate.parents:
            return None
        preview_id = self._new_preview_id()
        self._previews[preview_id] = candidate
        return preview_id

    def _new_preview_id(self):
        """生成当前登记表内唯一的预览 ID。

        Returns:
            str: 十六位十六进制 ID。
        """
        while True:
            candidate = secrets.token_hex(8)
            if candidate not in self._previews:
                return candidate

    def register_preview_id(self, preview_id):
        """按后端生成的预览标识登记会话目录内的已知图片。

        Args:
            preview_id: 十六位小写十六进制标识。

        Returns:
            str | None: 登记成功的同一标识；非法、越界或缺失时为 None。
        """
        if type(preview_id) is not str or not _PREVIEW_ID.match(preview_id):
            return None
        if preview_id in self._previews:
            return preview_id
        root = self._preview_root.resolve()
        for suffix in _IMAGE_TYPES:
            try:
                candidate = (root / f'{preview_id}{suffix}').resolve()
            except OSError:
                continue
            if candidate.parent != root or not candidate.is_file():
                continue
            self._previews[preview_id] = candidate
            return preview_id
        return None

    def preview(self, preview_id):
        """把已登记图像转为 data URL，未登记或越界一律拒绝。

        Args:
            preview_id: 登记时返回的预览 ID。

        Returns:
            str | None: 带 MIME 的 data URL；拒绝时为 None。
        """
        if type(preview_id) is not str or not _PREVIEW_ID.match(preview_id):
            return None
        path = self._previews.get(preview_id)
        if path is None:
            return None
        mime = _IMAGE_TYPES.get(path.suffix.lower())
        if mime is None:
            return None
        try:
            data = path.read_bytes()
        except OSError:
            return None
        encoded = base64.b64encode(data).decode('ascii')
        return f'data:{mime};base64,{encoded}'

    def clear_previews(self):
        """清空全部预览登记，文档切换后旧资源不可再取。"""
        self._previews.clear()

    def observe_document(self, document):
        """在文档身份变化时清空预览登记。

        Args:
            document: 状态快照中的文档身份字典。
        """
        if not isinstance(document, dict):
            return
        key = {
            'document_id': document.get('document_id'),
            'generation': document.get('generation'),
        }
        if key == self._document:
            return
        self._document = key
        self.clear_previews()

    def open_external(self, url):
        """只把 http/https 地址交给系统浏览器打开。

        Args:
            url: 待打开的外部地址。

        Returns:
            bool: 已交给系统浏览器时为 True。
        """
        if type(url) is not str:
            return False
        if any(ord(char) < 0x20 or ord(char) == 0x7f for char in url):
            return False
        parts = urlsplit(url)
        if parts.scheme not in _EXTERNAL_SCHEMES or not parts.netloc:
            return False
        try:
            self._opener(url)
        except Exception:
            return False
        return True
