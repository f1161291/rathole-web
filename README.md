# rathole-web

rathole 服务端 + 客户端的 Web 管理面板与配套部署工具集。

[rathole](https://github.com/rathole-org/rathole) 是一个用 Rust 写的高性能内网穿透工具，对标 frp。但官方只提供命令行与配置文件，没有可视化管理界面。本项目对标 [frpc-web](https://github.com/atanzhen/frpc-web) / frp.atusu.cn 的使用体验，从头实现了 rathole **服务端与客户端**两套管理工具，不依赖第三方 Python 库，也不依赖 Docker。

- **服务端面板**跑在公网 VPS，管理 `server.toml` 的对外端口与 Token
- **客户端面板**跑在内网设备，管理 `client.toml` 的本地转发服务

> **重要差异**：frp 客户端配置里写 `remote_port`，rathole 客户端**没有远端端口字段**——对外端口由 VPS 上 `server.toml` 的 `bind_addr` 决定，客户端只写服务名和本地地址，服务名两端必须一致。

## 只动客户端加减服务（一键同步服务端）

rathole 的设计是「服务端决定对外端口」，原生不像 frp 那样客户端自己声明远端端口。本项目在客户端面板加了**一键同步**：在客户端一处填好服务，推送到服务端自动改 `server.toml` 并重启，之后加减服务**不用再登录 VPS**。

用法：

1. 服务端已装好服务端面板（`http://VPS_IP:7600`）
2. 客户端面板「服务端连接」区填 **服务端面板地址** `http://VPS_IP:7600` 和 **面板密码**，保存配置
3. 服务表格里每个服务多填一列 **对外地址**（如 `0.0.0.0:8080`，即公网访问端口）
4. 点「**同步到服务端 ⤴**」→ 客户端配置先保存，再把服务列表推到 VPS，服务端自动重写 `server.toml` 并重启

同步采用**全量替换**：服务端以客户端的服务列表为准，客户端删掉的服务会从 VPS 上一并移除，服务名/对外端口/token 两端自动保持一致。因此**只需维护客户端这一份配置**。

> 注意：同步需要客户端能访问服务端的 7600 面板端口。若服务端面板做了 IP 白名单或只监听内网，请放行客户端出口 IP，或改用内网/VPN 连接。多客户端共用一个服务端时不要各自同时同步（会互相覆盖），那种场景请各自在服务端面板手工分配端口。

## 端口与配置对照（一眼看懂）

| 概念 | 在哪配 | 例子 | 谁访问 |
| --- | --- | --- | --- |
| 客户端接入端口 | 服务端面板「客户端接入地址」 | `0.0.0.0:2333` | 客户端连 VPS |
| 对外业务端口 | 服务端面板「对外监听地址」 | `0.0.0.0:8080` | 公网用户访问 |
| 本地服务地址 | 客户端面板「本地地址」 | `127.0.0.1:5000` | 客户端连本机服务 |
| 服务名 / Token | 两端都要一致 | `nas_web` / 随机串 | 用于匹配 |

即：公网用户访问 `VPS_IP:8080` → VPS 的 rathole server 转发 → 客户端 → `127.0.0.1:5000`。

## 功能

- **服务端 + 客户端双面板**：服务端管对外端口/Token，客户端管本地转发，两端服务名一致即可
- **传输加密**：服务端面板可一键切换 tcp / noise / tls（两端需一致）
- **密码登录**：随机生成管理密码，cookie session 鉴权，默认端口 7600
- **Web 改密**：面板内直接修改管理密码（验证当前密码 + 至少 6 位），实时生效无需重启
- **一键同步服务端**：客户端加减服务后推送到 VPS，服务端自动改 `server.toml` 并重启，日常只维护客户端一处
- **服务管理**：浏览器里增删改转发服务（服务名 / 本地地址 / Token）
- **一键生效**：保存配置后可直接重启客户端，无需登录服务器敲命令
- **状态与日志**：查看 rathole-client 运行状态与最近 100 行日志
- **双模式**：自动适配 systemd（裸机脚本安装）与 docker compose 两种部署方式
- **零依赖后端**：仅用 Python 标准库，不需要 pip install

## 文件清单

| 文件 | 用途 |
| --- | --- |
| `rathole-web.py` | Web 面板后端（标准库 HTTP 服务 + 登录/配置/重启/日志接口） |
| `rathole-web.html` | Web 面板前端（单文件，深色主题） |
| `rathole-server-web.py` | **服务端** Web 面板后端：登录/配置/重启/日志，生成 server.toml |
| `rathole-server-web.html` | **服务端** Web 面板前端（单文件，深色主题） |
| `install_rathole_server.sh` | **一键安装服务端面板**（跑在公网 VPS），对标 `frps_web.sh` |
| `install_rathole_web.sh` | **一键安装客户端 Web 面板**：下载 rathole、注册两个 systemd 服务、生成随机密码 |
| `install_rathole_client.sh` | 一键安装纯命令行客户端（对标 frp 的 `install_frpc.sh`），交互式生成配置并注册 systemd |
| `rathole-client-ui.html` | 纯前端配置生成器，生成 `client.toml` / `compose.yml` / VPS 端 `server.toml` 参考 / 部署命令，支持复制到剪贴板与下载 |
| `rathole-sync-server.py` | 轻量 HTTP 同步服务，供上面的配置生成器推送/恢复配置（token 鉴权，白名单文件，CORS 预检） |
| `rathole-sync-compose.yml` | 同步服务的 docker compose 文件 |

## 快速开始：一键安装服务端面板（公网 VPS）

在**有公网 IP 的 VPS** 上以 root 执行一条命令（对标官网 `bash <(curl -sSL frp.atusu.cn/frps_web.sh)`）：

```bash
bash <(curl -fsSL https://raw.githubusercontent.com/f1161291/rathole-web/main/install_rathole_server.sh)
```

WGET 版：`bash <(wget -qO- https://raw.githubusercontent.com/f1161291/rathole-web/main/install_rathole_server.sh)`

脚本自动：下载 rathole 二进制 → 生成占位 `/etc/rathole/server.toml` → 注册 `rathole-server` 和 `rathole-server-web` 两个 systemd 服务 → 生成随机密码（`/etc/rathole-server-web/password`，权限 600）→ 打印面板地址。

登录 `http://VPS_IP:7600` 后：

1. 「客户端接入设置」填接入地址（默认 `0.0.0.0:2333`）、默认 Token，传输加密建议选 `noise`
2. 「转发服务」添加服务：服务名（与客户端一致）+ 对外监听地址（如 `0.0.0.0:8080`，即公网访问端口）
3. 点「保存并重启」，在 VPS 安全组放行 2333 和对外业务端口

之后的**客户端**在内网设备上安装（见下一节），填 VPS 地址、同样的 Token、同样的服务名。卸载：`bash install_rathole_server.sh uninstall`。

## 快速开始：一键安装客户端 Web 面板（内网设备）

环境要求：Ubuntu / Debian / CentOS 等主流 Linux 发行版，Python 3.4+，root 权限。

**真正的一键命令**——和 frp.atusu.cn 官网同款形态，在服务器上执行一条即可，无需预先上传任何文件（面板文件自动从仓库下载）：

**CURL 安装（推荐）**

```bash
bash <(curl -fsSL https://raw.githubusercontent.com/f1161291/rathole-web/main/install_rathole_web.sh)
```

**WGET 安装**

```bash
bash <(wget -qO- https://raw.githubusercontent.com/f1161291/rathole-web/main/install_rathole_web.sh)
```

用 `bash <(curl ...)` 而不是 `curl ... | bash` 是为了不占用 stdin——命令行客户端脚本有交互式输入，管道方式会导致读不到你的输入。

如果 GitHub raw 拉取失败，把上面的 raw 地址前面加上加速前缀即可（如 `https://js.xiray.de5.net/https://raw.githubusercontent.com/...`）：

```bash
bash <(curl -fsSL https://js.xiray.de5.net/https://raw.githubusercontent.com/f1161291/rathole-web/main/install_rathole_web.sh)
```

**本地文件方式**——如果你已经把 `rathole-web.py`、`rathole-web.html`、`install_rathole_web.sh` 放到同一目录，也可以直接：

```bash
bash install_rathole_web.sh
```

脚本会自动：

1. 按 CPU 架构下载 rathole v0.5.0 官方二进制（支持 x86_64 / aarch64 / armv7 / armv6）
2. 生成占位配置 `/etc/rathole/client.toml`
3. 注册 `rathole-client.service` 与 `rathole-web.service` 两个 systemd 服务并设置开机自启
4. 生成随机管理密码，写入 `/etc/rathole-web/password`（权限 600）
5. 打印面板地址与密码

完成后浏览器访问 `http://服务器IP:7600`，输入密码登录。在页面里填 VPS 地址、控制端口、Token，增删服务，点「保存并重启」即可生效。

### GitHub 下载加速

两个安装脚本内置了加速地址故障转移：**先直连 GitHub，失败后自动依次尝试**以下加速地址，全部内置无需额外配置：

```
https://js.xiray.de5.net
https://js.xiray.cc.cd
https://js.crash.cc.cd
https://js.fizz.de5.net
```

如需指定自定义镜像，可用环境变量覆盖（此时优先使用它，失败后仍会回退到内置地址）：

```bash
RATHOLE_PROXY=https://ghproxy.net/ bash install_rathole_web.sh
```

卸载：

```bash
bash install_rathole_web.sh uninstall
```

### 常用运维命令

```bash
systemctl status rathole-client        # 客户端状态
journalctl -u rathole-client -f        # 客户端日志
systemctl restart rathole-client       # 改完配置后重启
journalctl -u rathole-web -f           # 面板日志
cat /etc/rathole-web/password          # 查看管理密码
```

## 只装命令行客户端（不要 Web 面板）

一键命令（无需预先上传脚本）：

```bash
bash <(curl -fsSL https://raw.githubusercontent.com/f1161291/rathole-web/main/install_rathole_client.sh)
```

本地已放脚本时：`bash install_rathole_client.sh`。脚本交互式询问 VPS 地址、控制端口、Token，然后逐个添加服务（服务名 + 本地地址），最后打印 VPS 端 `server.toml` 需要补充的配置片段。同样内置 GitHub 下载加速故障转移，支持 `RATHOLE_PROXY` 自定义镜像和 `uninstall` 参数。

## Docker 方式部署

### 客户端

```yaml
services:
  rathole:
    image: rapiz1/rathole:latest
    container_name: rathole-client
    restart: unless-stopped
    network_mode: host
    command: ["--client", "/config/client.toml"]
    volumes:
      - ./client.toml:/config/client.toml:ro
    environment:
      RUST_LOG: info
```

`network_mode: host` 不可省略——否则容器里的 `127.0.0.1` 指向容器自身，连不到宿主机服务。

### 服务端（VPS）

```yaml
services:
  rathole:
    image: rapiz1/rathole:latest
    container_name: rathole-server
    restart: unless-stopped
    command: ["--server", "/config/server.toml"]
    volumes:
      - ./server.toml:/config/server.toml:ro
    ports:
      - "2333:2333"   # 控制通道
      - "5202:5202"   # 对外业务端口，按实际修改
    environment:
      RUST_LOG: info
```

对应 `server.toml`：

```toml
[server]
bind_addr = "0.0.0.0:2333"

[server.services.nas_web]
token = "与客户端一致"
bind_addr = "0.0.0.0:5202"
```

## 纯前端配置生成器

直接用浏览器打开 `rathole-client-ui.html`，无需安装任何东西。适合不想在机器上常驻服务、只想快速生成配置的场景。数据默认存在浏览器 localStorage。

如需把配置同步到 NAS：在 NAS 上用 `rathole-sync-compose.yml` 启动 `rathole-sync-server.py`，然后在页面底部填 NAS 地址与同步 Token，点「同步到 NAS」；换设备时点「从 NAS 恢复」即可还原表格。

## 安全提示

1. **不要把 7600 或 18080 端口映射到公网**。面板与同步服务都只应在内网使用，或者放在反向代理后面加一层认证。
2. 管理密码与 rathole 的 Token 使用不同的强随机字符串，不要复用。
3. rathole 默认 tcp 传输是明文，生产环境建议在两端 `[transport]` 里启用 `noise` 或 `tls`。
4. 配置文件权限：`client.toml` 设为 `600`，密码文件 `600`。
5. 本项目从零实现，没有使用 frpc-web 的代码；frpc-web 是 GPL-3.0 且作者附加了禁止商用变卖条款，本项目不继承其许可证限制。

## 工作原理

Web 面板把浏览器提交的表单按 rathole 的配置格式写成 TOML：

```toml
[client]
remote_addr = "1.2.3.4:2333"
default_token = "xxx"

[client.services.nas_web]
local_addr = "127.0.0.1:5000"
```

保存时后端把状态写入 `/etc/rathole-web/state.json`，把 TOML 写入 `/etc/rathole/client.toml`，然后按需调用 `systemctl restart rathole-client`（或 `docker compose restart`）。日志与状态通过 `journalctl` / `docker compose ps` 读取。

## 许可证

MIT
