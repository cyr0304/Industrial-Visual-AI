"""只监听本机回环的生产控制台和已发布产品目录。"""

import argparse
import hmac
import json
import os
import re
import secrets
from http.server import ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

from config import HOME, MAX_INPUT, OUTPUT, STAGES, STATUS, VIEWER, Blocked, load
from engine import Engine
from standalone import LocalHandler

WEB = HOME / "web"
DELIVERY_FILES = {"README.md", "SHA256SUMS.txt", "reports/交付验收.json", "reports/CAD审计.json",
                  "reports/GLB验收.json", "reports/源几何验收.json", "reports/Blender重开.json",
                  "reports/浏览器验收.json", "reports/分离预览.png"}


class Handler(LocalHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(15)

    @property
    def engine(self):
        return self.server.engine

    def error(self, status, message):
        return self.json_response(status, {"message": message})

    def checked(self, method):
        if not self.local_host():
            self.error(403, "请通过本机回环地址访问。")
            return False
        origin = self.headers.get("Origin")
        if origin and origin != f"http://127.0.0.1:{self.server.server_port}":
            self.error(403, "不接受跨站请求。")
            return False
        if method == "POST" and not hmac.compare_digest(self.headers.get("X-Workspace-Token", ""), self.server.token):
            self.error(403, "工作台会话已变更，请刷新页面。")
            return False
        return True

    def complete_folder(self, job):
        row = self.engine.get(job)
        if row["status"] != "COMPLETED":
            raise KeyError("此任务尚无正式交付。")
        return self.engine.jobs / job / "stages/delivery"

    def products(self):
        # 相同产品的新轮次仍使用独立的任务 ID，历史交付均可直接访问。
        return [load(self.complete_folder(row["id"]) / "viewer/products.json")[0]
                for row in self.engine.list() if row["status"] == "COMPLETED"]

    def do_GET(self):
        if not self.checked("GET"):
            return
        try:
            path = self.local_path()
            if path in ("/", "/app.js", "/style.css"):
                return self.file_response(WEB, "index.html" if path == "/" else path[1:])
            if path == "/api/工作台":
                return self.json_response(200, {"token": self.server.token, "stages": STAGES, "statuses": STATUS,
                                               "max_input": MAX_INPUT, "workers": 1})
            if path == "/api/tasks":
                return self.json_response(200, self.engine.list())
            if path == "/api/reports":
                query = parse_qs(urlsplit(self.path).query)
                selection = set(query.get("job", []))
                reports = []
                for row in self.engine.list():
                    job = row["id"]
                    if selection and job not in selection:
                        continue
                    item = {"id": job, "input": row["input"]["name"], "status": row["status"], "error": row["error"],
                            "stages": {key: step["status"] for key, step in row["stages"].items()}}
                    if row["status"] == "COMPLETED":
                        reports.append({**item, "result": load(self.complete_folder(job) / "reports/交付验收.json")})
                    else:
                        reports.append(item)
                self.send_header_for_export({"tasks": reports})
                return
            if path == "/viewer/products.json":
                return self.json_response(200, self.products())
            if path == "/viewer/" or path.startswith("/viewer/assets/"):
                return self.file_response(VIEWER / "dist", path.removeprefix("/viewer/") or "index.html")
            match = re.fullmatch(r"/viewer/cad/(job-[0-9a-f]{20})/(model\.glb|scene-manifest\.json|整体预览\.png)", path)
            if match:
                job, name = match.groups()
                return self.file_response(self.complete_folder(job) / "viewer/cad" / job, name)
            match = re.fullmatch(r"/api/tasks/(job-[0-9a-f]{20})(?:/(.*))?", path)
            if match:
                job, name = match.groups()
                row = self.engine.get(job)
                if not name:
                    return self.json_response(200, row)
                if name == "result":
                    return self.file_response(self.complete_folder(job), "reports/交付验收.json")
                if name.startswith("logs/"):
                    file = name.removeprefix("logs/")
                    if re.fullmatch(r"(?:receive|audit|geometry|blender|export|qa|viewer|browser|delivery)-\d{3,}\.log", file):
                        return self.file_response(self.engine.jobs / job / "logs", file)
                if name.startswith("files/") and name.removeprefix("files/") in DELIVERY_FILES:
                    return self.file_response(self.complete_folder(job), name.removeprefix("files/"))
            self.error(404, "未找到页面、任务或本地资源。")
        except (KeyError, ValueError, OSError):
            self.error(404, "未找到所请求的本地资源。")

    do_HEAD = do_GET

    def send_header_for_export(self, result):
        payload = json.dumps(result, ensure_ascii=False, indent=2).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Disposition", 'attachment; filename="Phase3-3-Batch-QA.json"')
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(payload)

    def do_POST(self):
        if not self.checked("POST"):
            return
        try:
            path = self.local_path()
            if path == "/api/tasks":
                if self.headers.get("Content-Type") != "application/octet-stream" or self.headers.get("Transfer-Encoding"):
                    raise ValueError("请提交 STEP 二进制数据。")
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= MAX_INPUT:
                    return self.error(413, "单个 STEP 文件须在 16 MiB 以内且包含数据。")
                name = unquote(self.headers.get("X-Step-Name", ""), errors="strict")
                with self.server.uploads:
                    data = self.rfile.read(length)
                    if len(data) != length:
                        raise ValueError("STEP 读取不完整。")
                    row, reused = self.engine.submit(name, data)
                return self.json_response(200 if reused else 202, {"task": row, "reused": reused})
            if path == "/api/clean":
                return self.json_response(200, {"removed_bytes": self.engine.clean()})
            match = re.fullmatch(r"/api/tasks/(job-[0-9a-f]{20})/(cancel|retry|folder)", path)
            if not match:
                return self.error(404, "未找到请求的任务操作。")
            job, action = match.groups()
            if action == "folder":
                os.startfile(self.complete_folder(job))
                return self.json_response(200, {"message": "已在资源管理器打开交付目录。"})
            return self.json_response(200, getattr(self.engine, action)(job))
        except Blocked as error:
            self.error(409, str(error))
        except (ValueError, UnicodeError) as error:
            self.error(400, str(error))
        except KeyError:
            self.error(404, "未找到任务或任务尚未生成交付。")
        except OSError:
            self.error(500, "无法完成本地文件操作。")


def listen(engine, port):
    import threading
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.engine = engine
    server.token = secrets.token_urlsafe(32)
    server.uploads = threading.BoundedSemaphore(1)
    return server


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="启动 Phase 3-3 本地 CAD 生产工作台。")
    parser.add_argument("--port", type=int, default=5333, help="回环监听端口。")
    parser.add_argument("--output", type=type(OUTPUT), default=OUTPUT / "工作台数据", help="独立任务目录。")
    parser.add_argument("--workers", type=int, choices=[1], default=1, help="已验证的最大任务并发数。")
    parser.add_argument("--chrome-only", action="store_true", help="只使用 Chrome 做生产浏览器测试。")
    args = parser.parse_args()
    engine = Engine(args.output, ("chrome",) if args.chrome_only else ("chrome", "msedge"), args.workers)
    try:
        with listen(engine, args.port) as server:
            print(f"本地工作台已启动 http://127.0.0.1:{server.server_port}/", flush=True)
            server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        engine.close()
