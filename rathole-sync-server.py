#!/usr/bin/env python3
# rathole 客户端配置同步服务：仅用 Python 标准库，供配置生成器一键写入/恢复
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CONFIG_DIR = os.environ.get("CONFIG_DIR", "/config")
TOKEN = os.environ.get("SYNC_TOKEN", "")
PORT = int(os.environ.get("PORT", "8000"))
ALLOWED = {"client.toml", "docker-compose.yml", "rathole-ui-state.json"}
MAX_BODY = 2 * 1024 * 1024

if not TOKEN:
    raise SystemExit("SYNC_TOKEN 不能为空：请设置一个强随机 token")


def reply(self, code, obj):
    body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    self.send_response(code)
    self.send_header("Content-Type", "application/json; charset=utf-8")
    self.send_header("Content-Length", str(len(body)))
    self.send_header("Access-Control-Allow-Origin", "*")
    self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Token")
    self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
    self.end_headers()
    self.wfile.write(body)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        print("%s - %s" % (self.address_string(), fmt % args), flush=True)

    def _auth(self):
        return self.headers.get("X-Token", "") == TOKEN

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Token")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Max-Age", "86400")
        self.end_headers()

    def do_GET(self):
        if not self._auth():
            return reply(self, 401, {"ok": False, "error": "token 错误"})
        if self.path.split("?")[0] != "/state":
            return reply(self, 404, {"ok": False, "error": "接口不存在"})
        p = os.path.join(CONFIG_DIR, "rathole-ui-state.json")
        try:
            with open(p, "r", encoding="utf-8") as f:
                state = json.load(f)
            return reply(self, 200, {"ok": True, "state": state})
        except FileNotFoundError:
            return reply(self, 404, {"ok": False, "error": "还没有同步过配置"})
        except Exception as e:
            return reply(self, 500, {"ok": False, "error": str(e)})

    def do_POST(self):
        if not self._auth():
            return reply(self, 401, {"ok": False, "error": "token 错误"})
        if self.path.split("?")[0] != "/sync":
            return reply(self, 404, {"ok": False, "error": "接口不存在"})
        try:
            size = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            size = 0
        if size <= 0 or size > MAX_BODY:
            return reply(self, 400, {"ok": False, "error": "请求体为空或过大"})
        try:
            payload = json.loads(self.rfile.read(size).decode("utf-8"))
        except Exception:
            return reply(self, 400, {"ok": False, "error": "JSON 格式错误"})
        if not isinstance(payload, dict):
            return reply(self, 400, {"ok": False, "error": "JSON 必须是对象"})
        for name, text in payload.items():
            if name not in ALLOWED or not isinstance(text, str):
                return reply(self, 400, {"ok": False, "error": "不允许写入的文件: %s" % name})
        try:
            os.makedirs(CONFIG_DIR, exist_ok=True)
            for name, text in payload.items():
                with open(os.path.join(CONFIG_DIR, name), "w", encoding="utf-8") as f:
                    f.write(text)
        except Exception as e:
            return reply(self, 500, {"ok": False, "error": "写入失败: %s" % e})
        return reply(self, 200, {"ok": True, "written": sorted(payload.keys())})


if __name__ == "__main__":
    os.makedirs(CONFIG_DIR, exist_ok=True)
    print("rathole sync listening on :%d, config dir: %s" % (PORT, CONFIG_DIR), flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
