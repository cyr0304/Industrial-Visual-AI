"""交付包自带的本机静态服务，仅公开查看器资源。"""

import argparse
import functools
import json
import mimetypes
import shutil
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

CSP = "default-src 'self'; img-src 'self' data: blob:; connect-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'"
TYPES = {".glb": "model/gltf-binary", ".js": "text/javascript; charset=utf-8",
         ".json": "application/json; charset=utf-8", ".html": "text/html; charset=utf-8",
         ".css": "text/css; charset=utf-8", ".log": "text/plain; charset=utf-8", ".md": "text/plain; charset=utf-8"}


class LocalHandler(BaseHTTPRequestHandler):
    def end_headers(self):
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def json_response(self, status, value):
        self.bytes_response(status, json.dumps(value, ensure_ascii=False).encode(), TYPES[".json"])

    def bytes_response(self, status, data, mime):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def local_host(self):
        return self.headers.get("Host") == f"127.0.0.1:{self.server.server_port}"

    def local_path(self):
        path = unquote(urlsplit(self.path).path, errors="strict")
        if any(part in {".", ".."} for part in path.split("/")) or any(c in path for c in ("\\", ":", "\0")):
            raise ValueError("路径无效。")
        return path

    def file_response(self, root, relative):
        file = (root / relative).resolve()
        if not file.is_relative_to(root.resolve()) or not file.is_file():
            return self.json_response(404, {"message": "未找到本地文件。"})
        mime = TYPES.get(file.suffix) or mimetypes.guess_type(file.name)[0] or "application/octet-stream"
        with file.open("rb") as stream:
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(file.stat().st_size))
            self.end_headers()
            if self.command != "HEAD":
                shutil.copyfileobj(stream, self.wfile)


class ViewerHandler(LocalHandler):
    def __init__(self, *args, root):
        self.root = root
        super().__init__(*args)

    def do_GET(self):
        if not self.local_host():
            return self.json_response(403, {"message": "请通过本机回环地址访问。"})
        try:
            path = self.local_path()
        except ValueError:
            return self.json_response(404, {"message": "未找到本地文件。"})
        if path in ("/", "/index.html", "/products.json") or path.startswith(("/assets/", "/cad/")):
            return self.file_response(self.root, "index.html" if path == "/" else path[1:])
        return self.json_response(404, {"message": "未找到本地文件。"})

    do_HEAD = do_GET


def listen(root, port=0):
    return ThreadingHTTPServer(("127.0.0.1", port), functools.partial(ViewerHandler, root=root))


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description="启动独立工业 CAD 查看器。")
    cli.add_argument("--port", type=int, default=5334, help="本机回环端口。")
    with listen(Path(__file__).resolve().parent / "viewer", cli.parse_args().port) as server:
        print(f"查看器已启动 http://127.0.0.1:{server.server_port}/", flush=True)
        server.serve_forever()
