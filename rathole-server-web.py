#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
rathole Server 管理面板（对标 frps-web 的使用体验，从头实现，Python 标准库）
功能：密码登录、服务增删改、生成 server.toml、重启服务端、状态与日志查看。
支持 systemd 与 docker compose 两种运行模式。
"""
import json
import os
import re
import secrets
import subprocess
import sys
import time
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
HTML_FILE = os.path.join(BASE_DIR, "rathole-server-web.html")
DATA_DIR = os.environ.get("RATHOLE_SERVER_WEB_DATA", "/etc/rathole-server-web")
STATE_FILE = os.path.join(DATA_DIR, "state.json")
PASS_FILE = os.path.join(DATA_DIR, "password")
SERVER_CONF = os.environ.get("RATHOLE_SERVER_CONF", "/etc/rathole/server.toml")
COMPOSE_FILE = os.environ.get("RATHOLE_SERVER_COMPOSE", "/etc/rathole/docker-compose.yml")
UNIT_NAME = "rathole-server"
LISTEN = os.environ.get("RATHOLE_SERVER_WEB_LISTEN", "0.0.0.0")
PORT = int(os.environ.get("RATHOLE_SERVER_WEB_PORT", "7600"))
SESSION_TTL = int(os.environ.get("RATHOLE_SERVER_WEB_TTL", "86400"))

SESSIONS = {}
NAME_RE = re.compile(r"^[A-Za-z0-9_-]+$")
ADDR_RE = re.compile(r"^[^:\s]+:\d+$")


def log(msg):
    print("[rathole-server-web] %s" % msg, flush=True)


def load_password():
    env = os.environ.get("RATHOLE_SERVER_WEB_PASSWORD", "").strip()
    if env:
        return env
    try:
        with open(PASS_FILE, "r", encoding="utf-8") as f:
            return f.read().strip()
    except Exception:
        return ""


def default_state():
    return {
        "bind": "0.0.0.0:2333",
        "token": "",
        "transport": "tcp",
        "services": [{"name": "nas_web", "bind": "0.0.0.0:8080", "token": ""}],
        "mode": "systemd",
    }


def load_state():
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            s = json.load(f)
        if not isinstance(s.get("services"), list):
            return default_state()
        return s
    except Exception:
        return default_state()


def atomic_write(path, text, mode=0o600):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def validate_state(s):
    """返回 (清洗后的 state, 错误列表)"""
    errors = []
    out = {
        "bind": str(s.get("bind", "")).strip(),
        "token": str(s.get("token", "")).strip(),
        "transport": str(s.get("transport", "tcp")).strip() or "tcp",
        "services": [],
        "mode": "docker" if s.get("mode") == "docker" else "systemd",
    }
    if not ADDR_RE.match(out["bind"]):
        errors.append("客户端监听地址格式应为 主机:端口（如 0.0.0.0:2333）")
    else:
        p = int(out["bind"].rsplit(":", 1)[1])
        if not (1 <= p <= 65535):
            errors.append("客户端监听端口必须是 1-65535")
    if out["transport"] not in ("tcp", "noise", "tls"):
        errors.append("传输加密方式只能是 tcp / noise / tls")
    seen_port = set()
    seen = set()
    for i, svc in enumerate(s.get("services", [])):
        if not isinstance(svc, dict):
            continue
        name = str(svc.get("name", "")).strip()
        bind = str(svc.get("bind", "")).strip()
        token = str(svc.get("token", "")).strip()
        if not name and not bind:
            continue
        if not NAME_RE.match(name):
            errors.append("第 %d 个服务名只能用字母、数字、下划线、短横线" % (i + 1))
            continue
        if name in seen:
            errors.append("服务名重复：%s" % name)
            continue
        seen.add(name)
        if not ADDR_RE.match(bind):
            errors.append("服务 %s 的对外地址格式应为 主机:端口" % name)
            continue
        port = bind.rsplit(":", 1)[1]
        if port in seen_port:
            errors.append("对外端口重复：%s" % port)
            continue
        seen_port.add(port)
        if not token and not out["token"]:
            errors.append("服务 %s 缺少 token" % name)
            continue
        out["services"].append({"name": name, "bind": bind, "token": token})
    return out, errors


def toml_quote(v):
    return json.dumps(str(v))


def build_toml(s):
    lines = [
        "# 由 rathole-server-web 面板生成，请勿手动修改",
        "[server]",
        "bind_addr = %s" % toml_quote(s["bind"]),
    ]
    if s["token"]:
        lines.append("default_token = %s" % toml_quote(s["token"]))
    if s["transport"] and s["transport"] != "tcp":
        lines += ["", "[server.transport]", 'type = "%s"' % s["transport"]]
    lines.append("")
    for svc in s["services"]:
        lines.append("[server.services.%s]" % svc["name"])
        if svc["token"]:
            lines.append("token = %s" % toml_quote(svc["token"]))
        lines.append("bind_addr = %s" % toml_quote(svc["bind"]))
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def run_cmd(cmd, timeout=10):
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return p.returncode, (p.stdout + p.stderr).strip()[:20000]
    except FileNotFoundError:
        return 127, "命令不存在：%s" % cmd[0]
    except Exception as e:
        return 1, str(e)


def detect_mode(state):
    m = state.get("mode")
    if m in ("systemd", "docker"):
        return m
    rc, _ = run_cmd(["systemctl", "is-active", UNIT_NAME])
    if rc == 0:
        return "systemd"
    if os.path.exists(COMPOSE_FILE):
        return "docker"
    return "systemd"


def compose_prefix():
    rc, _ = run_cmd(["docker", "compose", "version"])
    return ["docker", "compose"] if rc == 0 else ["docker-compose"]


def get_status(state):
    mode = detect_mode(state)
    if mode == "systemd":
        rc, out = run_cmd(["systemctl", "is-active", UNIT_NAME])
        return {"mode": "systemd", "active": out == "active", "text": out or "未知"}
    rc, out = run_cmd(compose_prefix() + ["-f", COMPOSE_FILE, "ps", "--format", "json"])
    active = False
    try:
        items = json.loads(out) if out.startswith("[") else []
        active = any(i.get("State") == "running" for i in items)
    except Exception:
        active = rc == 0 and "rathole" in out
    return {"mode": "docker", "active": active, "text": out[:800] or "未知"}


def restart_server(state):
    mode = detect_mode(state)
    if mode == "systemd":
        return run_cmd(["systemctl", "restart", UNIT_NAME])
    return run_cmd(compose_prefix() + ["-f", COMPOSE_FILE, "restart"])


def get_logs(state, n=100):
    try:
        n = max(1, min(int(n), 500))
    except Exception:
        n = 100
    mode = detect_mode(state)
    if mode == "systemd":
        rc, out = run_cmd(["journalctl", "-u", UNIT_NAME, "-n", str(n), "--no-pager"])
    else:
        rc, out = run_cmd(compose_prefix() + ["-f", COMPOSE_FILE, "logs", "--tail", str(n)])
    return out or "（暂无日志）"


def json_bytes(obj):
    return json.dumps(obj, ensure_ascii=False).encode("utf-8")


class Handler(BaseHTTPRequestHandler):
    server_version = "rathole-server-web/1.0"

    def log_message(self, fmt, *args):
        log("%s - %s" % (self.address_string(), fmt % args))

    def _send(self, code, body, ctype="application/json; charset=utf-8", headers=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, code, obj, headers=None):
        self._send(code, json_bytes(obj), headers=headers)

    def _token(self):
        try:
            c = SimpleCookie()
            c.load(self.headers.get("Cookie", ""))
            return c["rathole_session"].value if "rathole_session" in c else ""
        except Exception:
            return ""

    def _authed(self):
        t = self._token()
        exp = SESSIONS.get(t, 0)
        if exp > time.time():
            return True
        if t:
            SESSIONS.pop(t, None)
        return False

    def _body(self):
        try:
            n = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            n = 0
        if n <= 0 or n > 1024 * 1024:
            return None
        try:
            return json.loads(self.rfile.read(n).decode("utf-8"))
        except Exception:
            return None

    def do_GET(self):
        path = self.path.split("?")[0]
        if path in ("/", "/index.html"):
            try:
                with open(HTML_FILE, "r", encoding="utf-8") as f:
                    return self._send(200, f.read(), "text/html; charset=utf-8")
            except Exception as e:
                return self._send(500, "HTML 文件缺失：%s" % e, "text/plain; charset=utf-8")
        if path == "/api/session":
            return self._json(200, {"ok": self._authed()})
        if not self._authed():
            return self._json(401, {"ok": False, "error": "未登录"})
        if path == "/api/state":
            state = load_state()
            state["status"] = get_status(state)
            return self._json(200, {"ok": True, "state": state})
        if path == "/api/logs":
            q = self.path.split("?", 1)[1] if "?" in self.path else ""
            n = 100
            for part in q.split("&"):
                if part.startswith("n="):
                    try:
                        n = int(part[2:])
                    except Exception:
                        pass
            return self._json(200, {"ok": True, "logs": get_logs(load_state(), n)})
        return self._json(404, {"ok": False, "error": "接口不存在"})

    def do_POST(self):
        path = self.path.split("?")[0]
        body = self._body()
        if path == "/api/login":
            pwd = load_password()
            if not pwd:
                return self._json(500, {"ok": False, "error": "未设置密码，请检查安装配置"})
            if not isinstance(body, dict) or body.get("password") != pwd:
                return self._json(401, {"ok": False, "error": "密码错误"})
            token = secrets.token_hex(24)
            SESSIONS[token] = time.time() + SESSION_TTL
            cookie = "rathole_session=%s; HttpOnly; SameSite=Strict; Path=/; Max-Age=%d" % (token, SESSION_TTL)
            return self._json(200, {"ok": True}, headers={"Set-Cookie": cookie})
        if not self._authed():
            return self._json(401, {"ok": False, "error": "未登录"})
        if path == "/api/logout":
            SESSIONS.pop(self._token(), None)
            return self._json(200, {"ok": True}, headers={"Set-Cookie": "rathole_session=; Max-Age=0; Path=/"})
        if path == "/api/password":
            if os.environ.get("RATHOLE_SERVER_WEB_PASSWORD", "").strip():
                return self._json(400, {"ok": False, "error": "当前密码由环境变量 RATHOLE_SERVER_WEB_PASSWORD 设置，改文件不生效；请修改 systemd 服务里的环境变量后重启"})
            if not isinstance(body, dict):
                return self._json(400, {"ok": False, "error": "请求格式错误"})
            cur = str(body.get("current", ""))
            new = str(body.get("new", ""))
            if cur != load_password():
                return self._json(401, {"ok": False, "error": "当前密码错误"})
            if len(new) < 6:
                return self._json(400, {"ok": False, "error": "新密码至少 6 位"})
            if new == cur:
                return self._json(400, {"ok": False, "error": "新密码不能与当前密码相同"})
            atomic_write(PASS_FILE, new + "\n", 0o600)
            return self._json(200, {"ok": True, "message": "管理密码已修改，下次登录请使用新密码"})
        if path == "/api/services/merge":
            # 供客户端面板推送服务列表：按服务名合并或全量替换，复用同一套校验与写盘逻辑
            incoming = body.get("services") if isinstance(body, dict) else None
            if not isinstance(incoming, list):
                return self._json(400, {"ok": False, "error": "services 必须是数组"})
            prune = bool(body.get("prune", True))
            restart = bool(body.get("restart", True))
            cur = load_state()
            items = []
            for svc in incoming:
                if not isinstance(svc, dict):
                    continue
                items.append({
                    "name": str(svc.get("name", "")).strip(),
                    "bind": str(svc.get("bind", "")).strip(),
                    "token": str(svc.get("token", "")).strip(),
                })
            if prune:
                merged = items
            else:
                names = set(s["name"] for s in items)
                merged = [s for s in cur.get("services", []) if isinstance(s, dict) and s.get("name") not in names] + items
            candidate = dict(cur)
            candidate["services"] = merged
            if body.get("transport") is not None:
                candidate["transport"] = str(body["transport"]).strip() or "tcp"
            if body.get("default_token") is not None:
                candidate["token"] = str(body["default_token"]).strip()
            clean, errors = validate_state(candidate)
            if errors:
                return self._json(400, {"ok": False, "errors": errors})
            atomic_write(STATE_FILE, json.dumps(clean, ensure_ascii=False, indent=2) + "\n")
            atomic_write(SERVER_CONF, build_toml(clean))
            out = {"ok": True, "message": "服务端配置已同步（%d 个服务）" % len(clean["services"]), "count": len(clean["services"])}
            if restart:
                rc, text = restart_server(clean)
                out["restarted"] = rc == 0
                if rc != 0:
                    out["warning"] = "服务端重启失败：" + text[:200]
            return self._json(200, out)
        if path == "/api/config":
            if not isinstance(body, dict):
                return self._json(400, {"ok": False, "error": "请求格式错误"})
            clean, errors = validate_state(body)
            if errors:
                return self._json(400, {"ok": False, "errors": errors})
            atomic_write(STATE_FILE, json.dumps(clean, ensure_ascii=False, indent=2) + "\n")
            atomic_write(SERVER_CONF, build_toml(clean))
            return self._json(200, {"ok": True, "message": "配置已保存到 %s" % SERVER_CONF})
        if path == "/api/restart":
            rc, out = restart_server(load_state())
            return self._json(200 if rc == 0 else 500, {"ok": rc == 0, "output": out or "已发送重启指令"})
        return self._json(404, {"ok": False, "error": "接口不存在"})


def main():
    pwd = load_password()
    if not pwd:
        pwd = secrets.token_urlsafe(12)
        os.makedirs(DATA_DIR, exist_ok=True)
        atomic_write(PASS_FILE, pwd + "\n")
        log("未预设密码，已生成随机密码并写入 %s" % PASS_FILE)
    os.makedirs(DATA_DIR, exist_ok=True)
    if not os.path.exists(STATE_FILE):
        atomic_write(STATE_FILE, json.dumps(default_state(), ensure_ascii=False, indent=2) + "\n")
    log("监听 http://%s:%d  |  配置目录 %s  |  server.toml %s" % (LISTEN, PORT, DATA_DIR, SERVER_CONF))
    ThreadingHTTPServer((LISTEN, PORT), Handler).serve_forever()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(0)
