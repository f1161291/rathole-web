#!/usr/bin/env bash
# rathole 客户端一键安装脚本（用法对标 frp 的 install_frpc.sh）
# 一键安装：bash <(curl -fsSL https://raw.githubusercontent.com/f1161291/rathole-web/main/install_rathole_client.sh)
# 本地安装：bash install_rathole_client.sh
# 卸载：    bash install_rathole_client.sh uninstall
# 注意：rathole 客户端没有 remote_port，远端端口由 VPS 的 server.toml 决定。
set -euo pipefail

VERSION="${RATHOLE_VERSION:-v0.5.0}"
# GitHub 下载加速地址（直连失败时自动依次尝试；可用 RATHOLE_PROXY 覆盖为自定义前缀）
MIRRORS=(
  "https://js.xiray.de5.net"
  "https://js.xiray.cc.cd"
  "https://js.crash.cc.cd"
  "https://js.fizz.de5.net"
)
PREFIX="${RATHOLE_PROXY:-}"
BIN="/usr/local/bin/rathole"
CONF_DIR="/etc/rathole"
CONF="$CONF_DIR/client.toml"
SERVICE="/etc/systemd/system/rathole-client.service"

if [ "$(id -u)" -ne 0 ]; then
  echo "请用 root 运行本脚本"; exit 1
fi

if [ "${1:-}" = "uninstall" ]; then
  systemctl stop rathole-client 2>/dev/null || true
  systemctl disable rathole-client 2>/dev/null || true
  rm -f "$SERVICE" "$CONF"
  rm -f "$BIN"
  systemctl daemon-reload
  echo "已卸载 rathole 客户端"
  exit 0
fi

# ---------- 1. 按架构选择二进制 ----------
case "$(uname -m)" in
  x86_64)        ART="rathole-x86_64-unknown-linux-gnu.zip" ;;
  aarch64|arm64) ART="rathole-aarch64-unknown-linux-musl.zip" ;;
  armv7l|armv7*) ART="rathole-armv7-unknown-linux-musleabihf.zip" ;;
  armv6l)        ART="rathole-arm-unknown-linux-musleabihf.zip" ;;
  *) echo "不支持的架构: $(uname -m)"; exit 1 ;;
esac

if ! command -v curl >/dev/null 2>&1; then
  apt update && apt install -y curl
fi
if ! command -v unzip >/dev/null 2>&1; then
  apt update && apt install -y unzip
fi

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

URL="https://github.com/rathole-org/rathole/releases/download/${VERSION}/${ART}"
echo "下载 rathole ${VERSION} (${ART}) ..."
if ! download_rathole "$URL" /tmp/rathole.zip; then
  echo "所有下载方式均失败，请检查网络或设置 RATHOLE_PROXY"; exit 1
fi
rm -rf /tmp/rathole-pkg && mkdir -p /tmp/rathole-pkg
unzip -o /tmp/rathole.zip -d /tmp/rathole-pkg >/dev/null
install -m 755 /tmp/rathole-pkg/rathole "$BIN"
echo "二进制已安装到 $BIN"

# ---------- 2. 交互式生成配置 ----------
echo
echo "请输入服务端信息与转发服务（直接回车使用默认值）"
read -rp "VPS 地址（IP 或域名）: " SERVER
if [ -z "$SERVER" ]; then echo "VPS 地址不能为空"; exit 1; fi
read -rp "控制端口 [2333]: " PORT
PORT="${PORT:-2333}"
read -rp "Token（与 VPS 端一致）: " TOKEN
if [ -z "$TOKEN" ]; then echo "Token 不能为空"; exit 1; fi

mkdir -p "$CONF_DIR"
{
  echo "# rathole client 配置 - 由 install_rathole_client.sh 生成"
  echo "[client]"
  echo "remote_addr = \"${SERVER}:${PORT}\""
  echo "default_token = \"${TOKEN}\""
  echo ""
  N=0
  while true; do
    read -rp "服务名（回车结束添加）: " NAME
    if [ -z "$NAME" ]; then break; fi
    case "$NAME" in
      *[!A-Za-z0-9_-]*) echo "服务名只能用字母、数字、下划线、短横线，跳过"; continue ;;
    esac
    read -rp "本地地址 [127.0.0.1:8080]: " LOCAL
    LOCAL="${LOCAL:-127.0.0.1:8080}"
    echo "[client.services.${NAME}]"
    echo "local_addr = \"${LOCAL}\""
    echo ""
    N=$((N+1))
  done
  if [ "$N" -eq 0 ]; then echo "# 尚未添加转发服务，可稍后编辑本文件"; fi
} > "$CONF"
chmod 600 "$CONF"
echo "配置已写入 $CONF"

# ---------- 3. 注册 systemd 服务 ----------
cat > "$SERVICE" <<EOF
[Unit]
Description=rathole client
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
ExecStart=${BIN} --client ${CONF}
Restart=on-failure
RestartSec=3
LimitNOFILE=65535

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable --now rathole-client
echo
echo "===== 完成 ====="
systemctl status rathole-client --no-pager || true
echo
echo "查看日志: journalctl -u rathole-client -f"
echo
echo "===== VPS 端 server.toml 需要对应添加（服务名必须与上面一致）====="
echo "[server]"
echo "bind_addr = \"0.0.0.0:${PORT}\""
grep '^\[client.services\.' "$CONF" 2>/dev/null | while read -r line; do
  NAME=$(echo "$line" | sed 's/\[client.services\.//; s/\]//')
  echo ""
  echo "[server.services.${NAME}]"
  echo "token = \"${TOKEN}\""
  echo "bind_addr = \"0.0.0.0:对外端口\"   # 自行修改"
done || true
echo
echo "修改配置后执行: systemctl restart rathole-client"
