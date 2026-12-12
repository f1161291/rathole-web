#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
rathole Web 管理面板（对标 frpc-web 的使用体验，从头实现，不依赖第三方库）
功能：密码登录、服务增删改、生成 client.toml、重启客户端、状态与日志查看。
支持两种运行模式：systemd（裸机脚本安装）与 docker（compose 安装）。
"""
import json
import os
import re
import secrets
import subprocess
import sys
import time
import urllib.request
import urllib.error
from http.cookiejar import CookieJar
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
HTML_FILE = os.path.join(BASE_DIR, "rathole-web.html")
DATA_DIR = os.environ.get("RATHOLE_WEB_DATA", "/etc/rathole-web")
STATE_FILE = os.path.join(DATA_DIR, "state.json")
PASS_FILE = os.path.join(DATA_DIR, "password")
CLIENT_CONF = os.environ.get("RATHOLE_CLIENT_CONF", "/etc/rathole/client.toml")
COMPOSE_FILE = os.environ.get("RATHOLE_COMPOSE_FILE", "/etc/rathole/docker-compose.yml")
UNIT_NAME = "rathole-client"
LISTEN = os.environ.get("RATHOLE_WEB_LISTEN", "0.0.0.0")
PORT = int(os.environ.get("RATHOLE_WEB_PORT", "7600"))
SESSION_TTL = int(os.environ.get("RATHOLE_WEB_TTL", "86400"))

SESSIONS = {}  # token -> expire timestamp
NAME_RE = re.compile(r"^[A-Za-z0-9_-]+$")
ADDR_RE = re.compile(r"^[^:\s]+:\d+$")


# ---------- 基础工具 ----------
def log(msg):
    print("[rathole-web] %s" % msg, flush=True)


def load_password():
    env = os.environ.get("RATHOLE_WEB_PASSWORD", "").strip()
    if env:
        return env
    try:
        with open(PASS_FILE, "r", encoding="utf-8") as f:
            return f.read().strip()
    except Exception:
        return ""


def default_state():
    return {
        "host": "",
        "port": "2333",
        "token": "",
        "sync_url": "",
        "sync_pass": "",
        "services": [{"name": "nas_web", "local": "127.0.0.1:5000", "remote": "0.0.0.0:8080", "token": ""}],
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
        "host": str(s.get("host", "")).strip(),
        "port": str(s.get("port", "2333")).strip(),
        "token": str(s.get("token", "")).strip(),
        "sync_url": str(s.get("sync_url", "")).strip(),
        "sync_pass": str(s.get("sync_pass", "")),
        "services": [],
        "mode": "docker" if s.get("mode") == "docker" else "systemd",
    }
    if not out["host"]:
        errors.append("请填写 VPS 地址")
    if not re.match(r"^\d+$", out["port"]) or not (1 <= int(out["port"]) <= 65535):
        errors.append("控制端口必须是 1-65535")
    seen = set()
    for i, svc in enumerate(s.get("services", [])):
        if not isinstance(svc, dict):
            continue
        name = str(svc.get("name", "")).strip()
        local = str(svc.get("local", "")).strip()
        remote = str(svc.get("remote", "")).strip()
        token = str(svc.get("token", "")).strip()
        if not name and not local and not remote:
            continue
        if not NAME_RE.match(name):
            errors.append("第 %d 个服务名只能用字母、数字、下划线、短横线" % (i + 1))
            continue
        if name in seen:
            errors.append("服务名重复：%s" % name)
            continue
        seen.add(name)
        if not ADDR_RE.match(local):
            errors.append("服务 %s 的本地地址格式应为 主机:端口" % name)
            continue
        if remote and not ADDR_RE.match(remote):
            errors.append("服务 %s 的对外地址格式应为 主机:端口" % name)
            continue
        if not token and not out["token"]:
            errors.append("服务 %s 缺少 token" % name)
            continue
        out["services"].append({"name": name, "local": local, "remote": remote, "token": token})
    return out, errors


def toml_quote(v):
    return json.dumps(str(v))


def build_toml(s):
    lines = [
        "# 由 rathole-web 面板生成，请勿手动修改",
        "[client]",
        "remote_addr = %s" % toml_quote("%s:%s" % (s["host"], s["port"])),
    ]
    if s["token"]:
        lines.append("default_token = %s" % toml_quote(s["token"]))
    lines.append("")
    for svc in s["services"]:
        lines.append("[client.services.%s]" % svc["name"])
        if svc["token"]:
            lines.append("token = %s" % toml_quote(svc["token"]))
        lines.append("local_addr = %s" % toml_quote(svc["local"]))
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def run_cmd(cmd, timeout=10):
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        text = (p.stdout + p.stderr).strip()
        return p.returncode, text[:20000]
    except FileNotFoundError:
        return 127, "命令不存在：%s" % cmd[0]
    except Exception as e:
        return 1, str(e)


def detect_mode(state):
    """用户显式选择优先；否则自动探测"""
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
    cmd = compose_prefix() + ["-f", COMPOSE_FILE, "ps", "--format", "json"]
    rc, out = run_cmd(cmd)
    active = False
    try:
        items = json.loads(out) if out.startswith("[") else []
        active = any(i.get("State") == "running" for i in items)
    except Exception:
        active = rc == 0 and "rathole" in out
    return {"mode": "docker", "active": active, "text": out[:800] or "未知"}


def restart_client(state):
    mode = detect_mode(state)
    if mode == "systemd":
        rc, out = run_cmd(["systemctl", "restart", UNIT_NAME])
    else:
        rc, out = run_cmd(compose_prefix() + ["-f", COMPOSE_FILE, "restart"])
    return rc, out


def sync_to_server(url, password, services, default_token):
    """登录服务端面板并推送服务列表，返回 (成功?, 提示信息)"""
    try:
        cj = CookieJar()
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
        # 1) 登录服务端面板
        login_req = urllib.request.Request(
            url + "/api/login",
            data=json.dumps({"password": password}).encode("utf-8"),
            headers={"Content-Type": "application/json"}, method="POST")
        with opener.open(login_req, timeout=10) as resp:
            login = json.loads(resp.read().decode("utf-8"))
        if not login.get("ok"):
            return False, "服务端面板登录失败：请检查面板密码"
        # 2) 推送服务列表（全量替换，服务端以客户端为准）
        payload = {"services": services, "prune": True, "restart": True}
        if default_token:
            payload["default_token"] = default_token
        merge_req = urllib.request.Request(
            url + "/api/services/merge",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"}, method="POST")
        with opener.open(merge_req, timeout=15) as resp:
            result = json.loads(resp.read().decode("utf-8"))
        if result.get("ok"):
            return True, result.get("message", "已同步到服务端")
        return False, "服务端拒绝：" + str(result.get("error") or result.get("errors"))
    except urllib.error.HTTPError as e:
        return False, "服务端返回 HTTP %d：%s" % (e.code, "鉴权失败请检查面板密码" if e.code == 401 else str(e.reason))
    except Exception as e:
        return False, "连接服务端失败：%s" % e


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


# ---------- HTTP ----------
def json_bytes(obj):
    return json.dumps(obj, ensure_ascii=False).encode("utf-8")


class Handler(BaseHTTPRequestHandler):
    server_version = "rathole-web/1.0"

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
            if os.environ.get("RATHOLE_WEB_PASSWORD", "").strip():
                return self._json(400, {"ok": False, "error": "当前密码由环境变量 RATHOLE_WEB_PASSWORD 设置，改文件不生效；请修改 systemd 服务里的环境变量后重启"})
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
        if path == "/api/sync":
            st = load_state()
            url = st.get("sync_url", "").strip().rstrip("/")
            pwd = st.get("sync_pass", "")
            if not url:
                return self._json(400, {"ok": False, "error": "请先填写「服务端面板地址」（如 http://VPS_IP:7600）"})
            if not re.match(r"^https?://", url):
                url = "http://" + url
            services = []
            for svc in st.get("services", []):
                if not svc.get("name") or not svc.get("remote"):
                    continue
                services.append({
                    "name": svc["name"],
                    "bind": svc["remote"],
                    "token": svc.get("token", "") or st.get("token", ""),
                })
            ok, msg = sync_to_server(url, pwd, services, st.get("token", ""))
            return self._json(200 if ok else 502, {"ok": ok, "message": msg})
        if path == "/api/config":
            if not isinstance(body, dict):
                return self._json(400, {"ok": False, "error": "请求格式错误"})
            clean, errors = validate_state(body)
            if errors:
                return self._json(400, {"ok": False, "errors": errors})
            atomic_write(STATE_FILE, json.dumps(clean, ensure_ascii=False, indent=2) + "\n")
            atomic_write(CLIENT_CONF, build_toml(clean))
            return self._json(200, {"ok": True, "message": "配置已保存到 %s" % CLIENT_CONF})
        if path == "/api/restart":
            rc, out = restart_client(load_state())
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
    log("监听 http://%s:%d  |  配置目录 %s  |  client.toml %s" % (LISTEN, PORT, DATA_DIR, CLIENT_CONF))
    ThreadingHTTPServer((LISTEN, PORT), Handler).serve_forever()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(0)
