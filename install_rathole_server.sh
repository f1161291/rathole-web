#!/usr/bin/env bash
# rathole Server 一键安装脚本（跑在公网 VPS 上，对标 frp 的 frps_web.sh）
# 一键安装：bash <(curl -fsSL https://raw.githubusercontent.com/f1161291/rathole-web/main/install_rathole_server.sh)
# 本地安装：bash install_rathole_server.sh
# 卸载：    bash install_rathole_server.sh uninstall
set -euo pipefail

VERSION="${RATHOLE_VERSION:-v0.5.0}"
PREFIX="${RATHOLE_PROXY:-}"
# GitHub 下载加速地址（直连失败时自动依次尝试）
MIRRORS=(
  "https://js.xiray.de5.net"
  "https://js.xiray.cc.cd"
  "https://js.crash.cc.cd"
  "https://js.fizz.de5.net"
)
WEB_PORT="${RATHOLE_SERVER_WEB_PORT:-7600}"
INSTALL_DIR="/opt/rathole-server-web"
DATA_DIR="/etc/rathole-server-web"
CONF_DIR="/etc/rathole"
CONF="$CONF_DIR/server.toml"
SERVER_UNIT="/etc/systemd/system/rathole-server.service"
WEB_UNIT="/etc/systemd/system/rathole-server-web.service"
SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" 2>/dev/null && pwd)" || SRC_DIR="$PWD"
REPO_RAW="${RATHOLE_WEB_REPO:-https://raw.githubusercontent.com/f1161291/rathole-web/main}"

if [ "$(id -u)" -ne 0 ]; then echo "请用 root 运行"; exit 1; fi

if [ "${1:-}" = "uninstall" ]; then
  systemctl stop rathole-server-web rathole-server 2>/dev/null || true
  systemctl disable rathole-server-web rathole-server 2>/dev/null || true
  rm -f "$WEB_UNIT" "$SERVER_UNIT"
  rm -rf "$INSTALL_DIR" "$DATA_DIR"
  rm -f "$CONF"
  systemctl daemon-reload
  echo "已卸载 rathole-server-web 与 rathole 服务端"
  exit 0
fi

# ---------- 0. 面板文件：同目录优先，缺失则从仓库下载 ----------
fetch_repo_file() {
  local f="$1" out="$2" m url="${REPO_RAW}/$1"
  curl -fSL --connect-timeout 15 --retry 1 "$url" -o "$out" && return 0
  for m in "${MIRRORS[@]}"; do
    echo "  尝试加速地址下载 $f: $m"
    curl -fSL --connect-timeout 15 --retry 1 "${m}/${url}" -o "$out" && return 0
  done
  return 1
}

ASSET_DIR="$SRC_DIR"
NEED_DL=0
for f in rathole-server-web.py rathole-server-web.html; do
  [ -f "$ASSET_DIR/$f" ] || NEED_DL=1
done
if [ "$NEED_DL" -eq 1 ]; then
  echo "== 同目录未找到面板文件，从仓库下载 =="
  ASSET_DIR="$(mktemp -d)"
  for f in rathole-server-web.py rathole-server-web.html; do
    fetch_repo_file "$f" "$ASSET_DIR/$f" || { echo "下载 $f 失败，可设置 RATHOLE_WEB_REPO 指定镜像源"; exit 1; }
  done
fi

# ---------- 1. 系统依赖 ----------
echo "== 检查依赖 =="
if ! command -v curl >/dev/null 2>&1; then apt update && apt install -y curl; fi
if ! command -v unzip >/dev/null 2>&1; then apt update && apt install -y unzip; fi
if ! command -v python3 >/dev/null 2>&1; then apt update && apt install -y python3; fi

# ---------- 2. 下载 rathole 二进制（直连 -> 加速地址故障转移）----------
download_rathole() {
  local url="$1" out="$2" m
  if [ -n "$PREFIX" ]; then
    echo "  使用自定义镜像: $PREFIX"
    curl -fSL --connect-timeout 15 --retry 2 "${PREFIX}${url}" -o "$out" && return 0
    echo "  自定义镜像失败，尝试内置加速地址"
  fi
  echo "  尝试直连 GitHub ..."
  curl -fSL --connect-timeout 15 --retry 1 "$url" -o "$out" && return 0
  for m in "${MIRRORS[@]}"; do
    echo "  尝试加速地址: $m"
    curl -fSL --connect-timeout 15 --retry 1 "${m}/${url}" -o "$out" && return 0
  done
  return 1
}

case "$(uname -m)" in
  x86_64)        ART="rathole-x86_64-unknown-linux-gnu.zip" ;;
  aarch64|arm64) ART="rathole-aarch64-unknown-linux-musl.zip" ;;
  armv7l|armv7*) ART="rathole-armv7-unknown-linux-musleabihf.zip" ;;
  armv6l)        ART="rathole-arm-unknown-linux-musleabihf.zip" ;;
  *) echo "不支持架构 $(uname -m)"; exit 1 ;;
esac
if [ ! -x /usr/local/bin/rathole ]; then
  URL="https://github.com/rathole-org/rathole/releases/download/${VERSION}/${ART}"
  echo "== 下载 rathole ${VERSION} =="
  if ! download_rathole "$URL" /tmp/rathole.zip; then
    echo "所有下载方式均失败，请检查网络或设置 RATHOLE_PROXY"; exit 1
  fi
  rm -rf /tmp/rathole-pkg && mkdir -p /tmp/rathole-pkg
  unzip -o /tmp/rathole.zip -d /tmp/rathole-pkg >/dev/null
  install -m 755 /tmp/rathole-pkg/rathole /usr/local/bin/rathole
fi

# ---------- 3. 初始配置（占位，装完在 Web 面板里改）----------
echo "== 初始化配置 =="
mkdir -p "$CONF_DIR" "$DATA_DIR"
if [ ! -f "$CONF" ]; then
  cat > "$CONF" <<'EOF'
# 安装脚本生成的占位配置，请登录 Web 面板填写真实信息
[server]
bind_addr = "0.0.0.0:2333"
default_token = "CHANGE_ME"

[server.services.nas_web]
bind_addr = "0.0.0.0:8080"
EOF
  chmod 600 "$CONF"
fi

# ---------- 4. rathole 服务端 systemd 服务 ----------
cat > "$SERVER_UNIT" <<EOF
[Unit]
Description=rathole server
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
ExecStart=/usr/local/bin/rathole --server ${CONF}
Restart=on-failure
RestartSec=3
LimitNOFILE=65535

[Install]
WantedBy=multi-user.target
EOF

# ---------- 5. 部署 Web 面板 ----------
echo "== 安装 Web 面板 =="
mkdir -p "$INSTALL_DIR"
install -m 644 "$ASSET_DIR/rathole-server-web.py" "$INSTALL_DIR/rathole-server-web.py"
install -m 644 "$ASSET_DIR/rathole-server-web.html" "$INSTALL_DIR/rathole-server-web.html"

if [ ! -f "$DATA_DIR/password" ]; then
  WEB_PASS="$(python3 -c 'import secrets;print(secrets.token_urlsafe(12))')"
  printf '%s\n' "$WEB_PASS" > "$DATA_DIR/password"
else
  WEB_PASS="$(cat "$DATA_DIR/password")"
fi
chmod 600 "$DATA_DIR/password" "$DATA_DIR" 2>/dev/null || true

cat > "$WEB_UNIT" <<EOF
[Unit]
Description=rathole Server Web Manager
After=network.target

[Service]
Type=simple
WorkingDirectory=${INSTALL_DIR}
ExecStart=/usr/bin/python3 ${INSTALL_DIR}/rathole-server-web.py
Restart=always
RestartSec=3
Environment=RATHOLE_SERVER_WEB_PORT=${WEB_PORT}

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable --now rathole-server
systemctl enable --now rathole-server-web

IP="$(hostname -I 2>/dev/null | awk '{print $1}')"
[ -z "$IP" ] && IP="服务器IP"
echo
echo "==================== 安装完成 ===================="
echo "面板地址: http://${IP}:${WEB_PORT}"
echo "管理密码: ${WEB_PASS}"
echo "密码文件: ${DATA_DIR}/password"
echo "客户端接入: ${IP}:2333（默认，可在面板修改）"
echo "服务端配置: ${CONF}"
echo "服务端日志: journalctl -u rathole-server -f"
echo "面板日志: journalctl -u rathole-server-web -f"
echo
echo "下一步：登录面板 -> 设置接入地址/Token -> 添加转发服务（对外端口）-> 保存并重启"
echo "注意：服务名与客户端必须一致；对外端口需在 VPS 安全组放行。"
echo "安全提示：面板端口 ${WEB_PORT} 建议只内网访问或套 HTTPS + IP 白名单，不要直接暴露公网。"
