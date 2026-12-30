# Nexus · Agent 部署与开发指南

[返回产品介绍与界面预览](README.md) · [非商业使用许可](LICENSE) · [第三方声明](THIRD_PARTY.md)

Android 客户端、桌面代理和中继服务均提供完整源码，可自行部署与修改，仅限非商业使用。

这份指南供负责安装、联调、排错或维护的 AI Agent 和开发者使用。以下路径以源码根目录为基准，命令默认在该目录执行。

## 先确定任务范围

- **只构建聊天客户端**。直接看[第 4 步](#4-android-构建)。不需要中继、桌面代理或 Codex 登录。
- **接入电脑**。按第 1–5 步部署。若已有中继，沿用已有配置，只新增对应的主机或手机凭据。使用者需知晓配对手机可访问的范围。
- **只验证源码**。先创建虚拟环境并安装依赖，再运行[本地测试](#测试排错与源码分发)。测试不需要真实配对、上游账户或公开端口。
- **准备分发**。检查许可和第三方声明，按文末清单打包。不要把真实令牌、部署地址、个人截图、签名私钥或配对码写入源码、文档、日志及测试报告。

验收时区分构建成功、服务可达、手机已配对、主机在线和真实任务完成。只报告实际测试的环节，未验证的平台和外部依赖需单独说明。

## 选择使用方式

| 目标 | 需要准备 |
| --- | --- |
| 只在手机上聊天 | 按下文构建 APK。在「连接设置 → 聊天服务」填写兼容的 HTTPS API 基址及自己的密钥。通常基址以 `/v1` 结尾 |
| 从手机操作电脑 | 推荐使用虚拟组网、自建中继、桌面代理和已登录的 Codex CLI。构建手机端时指定组网内的 HTTPS 入口，安装后配对 |
| 通过中继聊天 | 在上一步基础上给中继配置模型上游，手机填写自己的模型密钥。无须为聊天启动桌面代理 |
| 先验证实现 | 运行 `tools/test.sh`。本地模拟手机、模型请求和 CLI，不要求真实模型账号 |

项目没有公共服务、内置账号、示范密钥或默认更新站。文中的 `example.org` 是保留示例域名，部署时请替换。没有配置中继的 APK 仅提供自定义服务聊天，界面里的 `relay.invalid` 是占位符。

## 本机启动与配对

以下命令在 Linux 上执行。需要 Go 1.26 或以上、支持竞态检测的 C 工具链、Python 3.11 或 3.12 和 venv。示例使用同一个用户的独立测试环境。长期运行建议用专用低权限账户和独立的项目目录。

### 1. 初始化

在源码根目录运行以下命令。

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r agent/requirements.txt
mkdir -p build
(cd relay && go build -trimpath -o ../build/nexus-relay .)
python tools/manage.py init
```

初始化会在 `~/.config/org.nexus/` 创建私有目录和三个权限为 0600 的文件。每个角色使用独立的随机凭据。再次初始化会拒绝覆盖。格式为每行一个 `名称=值`，不加引号，不执行 shell 语句。

| 文件 | 用途 |
| --- | --- |
| `relay.env` | 仅中继持有，含凭据映射、端口和配对记录路径 |
| `agent.env` | 默认主机的 `AGENT_TOKEN` 和连接地址 |
| `desktop.env` | 管理员使用的 `NEXUS_DESKTOP_TOKEN`，可签发及撤销手机配对 |

如果需要中继聊天，在 `relay.env` 设置 `NEXUS_UPSTREAM_URL`，仅填写服务的 HTTPS 源地址，例如 `https://models.example.org`。同机上游可用带端口的回环 HTTP 地址。不要附加路径、密钥、查询参数或 `/v1`。留空时模型转发返回 503。中继不读取反向代理配置、不保存模型密钥。修改配置后重启相应进程。

### 2. 启动中继

```bash
.venv/bin/python tools/manage.py relay
```

在另一个终端验证。

```bash
curl -fsS http://127.0.0.1:9180/health
.venv/bin/python tools/manage.py status
```

两个 TCP 监听都只接受回环地址。手机和其他电脑通过 HTTPS / WSS 入口访问 **9180**。管理端 **9181** 留在本机。以下两种方式任选其一。

#### 推荐方式 · 用内网穿透建立虚拟局域网

以 Tailscale 为例。组网工具负责穿透 NAT，条件允许时设备间直连，无法直连时可走组网工具的中继。Nexus 的 Go 中继在这个网络内负责鉴权和转发消息。两层各司其职，不需要公网 IP 或路由器入站端口映射。

1. 在手机、中继主机和需要跨网络连接的电脑上安装并登录组网客户端，加入同一受信网络。限制组网访问权限，仅授权所需设备访问入口。使用 Tailscale Serve 时需开启 MagicDNS 和 HTTPS 证书。证书中的主机域名可能进入公开的证书透明度日志，选用不含个人信息的设备名。
2. 先确认本机 `/health` 正常。在中继主机检查已有 Serve 配置，确认 HTTPS 入口空闲后运行下列命令。不要覆盖已有服务，不要启用公开互联网的 Funnel。

```bash
tailscale serve status
tailscale serve --bg --https=443 http://127.0.0.1:9180
```

3. 在手机启用组网后，切换到移动网络，用浏览器打开 Serve 输出的 HTTPS 地址并追加 `/health`。预期返回 `nexus-relay ok`。手机端构建和其他电脑代理的 `NEXUS_RELAY_URL` 使用同一个 HTTPS 地址，不带路径。第 4 步的示例域名需要替换。与中继同机的代理可继续使用回环地址。
4. 保留 `NEXUS_DIRECT_PORT=0`，让组网工具处理跨网连接，无需再打开 Nexus 自带的 UDP 端口，也无需配置出口节点。手机系统可能显示 VPN 图标，代表组网客户端在运行。远控不要求将普通上网流量送经其他地区。模型服务的访问能力仍由实际发起请求的设备决定。
5. 配对后，在 Wi-Fi 和移动网络间切换，检查设备能否重新上线、原会话能否恢复。未确认发送状态的任务先核对历史记录，避免重复执行。若 `/health` 可达但无法配对或远控，分别检查配对码、WebSocket 升级和桌面代理状态。未做跨网实测时，不要将本机联调当成稳定性测试。

#### 其他方式 · 自管 HTTPS 入口

已有 HTTPS 入口也可用自己控制的 TLS 反向代理，保留原始路径、查询参数和 WebSocket Upgrade。下面是 Caddy 配置示例。仅在组网内部使用时无需再开公网入口。

```caddyfile
relay.example.org {
    reverse_proxy 127.0.0.1:9180 {
        flush_interval -1
    }
}
```

**不要对外转发 9181。** 它提供管理、配对和模型代理接口。外地管理可经可信 SSH 本地端口转发访问。请关闭记录请求体、授权头和配对响应的访问日志。TLS 终止端和中继都必须受信任。

### 3. 启动桌面代理

先在所用账户安装并登录 Codex CLI，确认 `codex` 在 PATH 中，且支持 `app-server`。从项目根目录执行以下命令，让默认任务工作目录独立于源码目录。

```bash
repo="$PWD"
mkdir -p "$HOME/NexusProjects"
cd "$HOME/NexusProjects"
"$repo/.venv/bin/python" "$repo/tools/manage.py" agent
```

**配对手机能访问中继下所有主机。** 代理能显示该账户的项目、会话历史及文件夹，也能按指令运行任务、传输文件。启动目录无法限制对整个账户的访问。请先使用只含测试数据的系统账户，确认信任所有配对人。Codex 新任务请求 `workspace-write` 和 `on-request`，实际权限由本机后端及其策略决定。

增加主机时，在中继配置增加 `AGENT_TOKEN_<设备ID>`，每台生成独立的 32 字节随机值并用十六进制表示。ID 用 1–40 位字母、数字、下划线或短横线。`default` 与 `mac` 已保留。仅将该主机自己的值以 `AGENT_TOKEN` 提供给代理，另设 `NEXUS_RELAY_URL` 为 HTTPS 入口，在项目目录直接运行代理的 `nexus.py`。不要复制整份中继配置。设置了 `NEXUS_PRIVATE_RELAY` 时会先尝试该地址，再尝试 HTTPS 入口。

### 4. Android 构建

需要 Linux、Bash、Python 3、JDK 17、Android SDK Platform 35、Build Tools 35.0.0、curl 和 sha256sum。设置 `ANDROID_HOME` 为 SDK 绝对路径，确保 JDK 的 bin 在 PATH 中。自定义 SDK 布局可设置 `ANDROID_BUILD_TOOLS` 与 `ANDROID_JAR`。

```bash
# 仅自定义聊天可省略这一行
export NEXUS_RELAY_URL=https://relay.example.org
./android/build.sh
```

脚本从 Maven Central 获取固定版本的 OkHttp、Okio 和 ZXing Core，逐个校验 SHA-256。离线构建可用 `NEXUS_JAR_DIR` 指定已缓存这三个 JAR 的绝对路径。脚本内联 WebView 资源、执行 Java 测试、编译 DEX、对齐 APK、签名并验签。结果在 `build/Nexus.apk`，包名为 `org.nexus.mobile`，支持 Android 10 及以上。

默认使用一次性测试签名，构建结束即删除私钥。后续构建不能覆盖安装上一份临时签名包，卸载会清空本机数据。长期使用请在首次安装前自行生成并妥善备份单密钥 PKCS#12 签名库，通过 `NEXUS_KEYSTORE` 指定源码目录外的绝对路径，通过安全的环境注入 `NEXUS_KEYSTORE_PASS`。不要将密钥或密码提交到仓库。中继地址编译进 APK，改变地址需重新构建，原中继的连接凭据不会自动带到新地址。

### 5. 绑定手机

回到源码目录，在可信终端执行 `.venv/bin/python tools/manage.py issue`。在手机「连接设置 → 绑定远程设备」输入一次性配对码。有效期两分钟，连续五次校验错误会失效。新码会替换未用的旧码。勿分享终端截图。

- 手机配对完成后，进入远程控制选择在线主机、项目和对话。中继聊天使用设置页显示的中继 API 地址，手机仍需单独填写模型 API Key。
- `status` 查询在线状态，`revoke` 撤销全部动态手机配对并作废待用码。初始化生成的静态 `PHONE_TOKEN`、主机令牌和 Mac 专用绑定另行管理。静态令牌泄露时要轮换并重启中继。Mac 可重新配对替换，或停服后移除配对文件旁的 `.mac` 记录。
- 手机授权仅控制接入。桌面任务使用各主机的 CLI 登录，直接聊天使用用户填写的服务和密钥，两者分别计费。

## 各桌面管理界面

三种系统都可以只运行 Python 代理。图形界面需要访问管理端，默认地址为 `http://127.0.0.1:9181`。从其他机器管理时先建立安全的本地端口转发，或配置可受控访问的 `NEXUS_PRIVATE_RELAY`。

| 系统 | 启动方式 |
| --- | --- |
| Linux | 安装 GTK 3、PyGObject 和 qrcode，使用能导入这些模块的 Python 运行 `agent/linux_gui.py`。启停按钮使用 [用户服务模板](tools/org.nexus.agent.service)，按实际路径调整后放入用户 systemd 目录并执行 `systemctl --user daemon-reload`。手动启动的代理不会被该模板接管 |
| Windows | Python 3.11，安装 `agent/requirements-windows.txt`，运行 `python agent/setup_desktop.py`，按提示输入此机的代理令牌和管理令牌，随后启动 `pythonw agent/desktop.pyw`。令牌由当前用户的 DPAPI 保护。普通代理无需管理令牌 |
| macOS | 安装 `agent/requirements.txt` 和 `rumps`。在管理机运行 `tools/manage.py mac`（用 Python 执行），在 Mac 运行 `python3 agent/setup_desktop.py` 输入专用配对码，然后运行 `python3 agent/mac.py`。令牌保存在用户私有文件中，菜单栏可查看状态 |

桌面程序按源码运行，更新时手动替换源码。未附带预签名安装器或自动部署到其他机器的脚本。

**升级到 0.12.9（构建 39）**

等正在执行的任务结束后，用同一份源码更新各台电脑的代理，安装依赖并重启代理。保留原有配对信息和配置。在安卓端沿用原应用标识和签名密钥构建并安装，核对应用版本与 `agent/version.json`。只更新手机时，旧代理仍可能只返回图片说明。

用一个测试项目验收。让 Codex 在两个标题之间放两张本地图片，确认手机按原顺序显示、能点开切换，重新进入对话后仍然可见。用选择题和文字题分别验证答案送回同一轮任务。有步骤清单时检查当前步骤，没有清单时核对实际操作记录。

正文图片预览限会话工作目录内的 PNG、JPEG、WebP 和 GIF，每条回复最多四张。手机不会为预览自动请求外部图片。出现「暂无预览」时，检查运行中的代理版本、Pillow、文件是否存在和所在目录的读取权限。

## 实现和通信协议

```text
Android 手机
  ├─ 直接聊天 ── HTTPS ── 自选模型服务
  └─ 远控与中继聊天 ── 虚拟局域网内的 HTTPS / WSS 入口 ── Go 中继
                                                        ├─ 桌面代理 ── Codex / ACP
                                                        └─ 可选模型上游
```

- [手机端](android/MainActivity.java) 用 WebView 显示 [本地界面](design/index.html)。Java 负责网络、Android Keystore、图片、语音与系统下载。会话、草稿、流式回复和队列按对话分开管理。API Key 与手机令牌用 Keystore 支持的 AES-GCM 加密保存。聊天记录和图片仍属于本机应用数据，不承诺整个数据库加密。语音识别和朗读受系统服务的隐私设置影响。
- [中继](relay/main.go) 通过 Bearer 凭据区分手机和主机。客户端使用 `/ws?v=3&inst=<随机实例标识>` 建立连接。每次主机接入产生新的 session。手机帧含 `id`、`session`、`payload`，过期会话会得到 `unavailable`。中继覆盖客户端提供的 `_phone`，按已验证身份路由回复。同一实例可接管旧连接，不同实例抢占会被拒绝。
- [桌面代理](agent/nexus.py) 通过 JSON-RPC 操作 Codex app-server。[Antigravity 适配器](agent/agy_backend.py) 使用 ACP。按任务和手机归属处理排队、引导、停止、问答及审批。网络中断后恢复视图，已发出的模型请求不会自动重放。
- [模型代理](relay/mobile.go) 独立校验手机和模型凭据。手机入口只接受下表的操作，把模型 Key 转成上游 Bearer 头，重建请求并流式转发 SSE。手机令牌、Cookie、来源地址头和任意客户端目标 URL 不发往上游。模型上游会收到用户的密钥与请求内容。切勿把未经审查的第三方中继当作可信服务。

| 路径 | 作用 |
| --- | --- |
| `GET /health` | 检查进程可达性，不验证上游或主机 |
| `POST /pair` | 请求体为 12 位配对码，返回手机令牌。中继只持久化令牌摘要 |
| `GET /ws` | 主机与手机的 WebSocket 升级 |
| `GET /ws?mobile=models` | 模型列表，对应 `/v1/models` |
| `POST /ws?mobile=responses` | Responses，对应 `/v1/responses` |
| `POST /ws?mobile=chat` | Chat Completions，对应 `/v1/chat/completions` |
| `GET /quota` | 已授权手机读取可选匿名额度快照 |
| `POST /desktop?action=…` | 仅管理端。支持 `issue`、`status`、`revoke`、`mac` |
| `POST /pair?device=mac` | 仅管理端。兑换 Mac 专用令牌 |
| `/v1/models`、`/v1/responses`、`/v1/chat/completions` | 仅管理端。支持省略 `/v1` 的别名，使用调用方模型 Bearer 凭据 |

手机模型入口同时要求 `Authorization: Bearer <手机令牌>` 和 `X-Api-Key: <模型密钥>`。手机 HTTPS 请求体上限 32 MiB，超时 155 秒。普通 WebSocket 和 HTTPS 的 TLS 保护止于受信任的服务端，中继可以看到转发内容。

## 可选功能

- **UDP 直连**。在中继配置设置非零 `NEXUS_DIRECT_PORT` 时，额外打开双栈 UDP 端口，向已连接手机提供可用地址。此模式会暴露端点网络地址，默认关闭。手机和中继通过已鉴权 WebSocket 协商临时 P-256 密钥，以 HKDF-SHA256 派生两个方向的 AES-GCM 密钥。控制、分块文件及流式 API 分通道传输。详见 [Go 端](relay/direct.go) 和 [Java 端](android/DirectTunnel.java)。手机可选择仅用中继。仅在构建时提供 `NEXUS_STUN_HOST` 才会向指定 STUN 服务器探测映射。可选 `NEXUS_GATEWAY` 用于受信 Wi-Fi 网关，仍需有效 TLS 证书并在同一域名提供 `/ws`。
- **桌面扩展**。在 `agent.env` 用 `NEXUS_ENABLE_AGY=1` 开启已安装并登录的 agy，或用 `NEXUS_SHARE_CODEX=1` 尝试连接同一用户的 Codex 控制套接字。Windows 通过 Codex 自带的 app-server proxy 连接。共享会话受桌面已有授权和工作区权限影响。只有共享服务可达时，手机才能接手由电脑发起、仍在等待的问题。用已配对的手机打开该对话，验证选择和文字回答都能让原任务继续。活动对话优先使用实时步骤，缺少步骤时显示操作数。临时图片预览只读取同一会话记录最近 32 MiB 中与轮次、图片标识匹配的已保存图像。SSH 项目元数据可以通过 `agent/export_ssh_projects.py` 手动导出，目标代理读取 `~/.config/org.nexus/ssh-projects.json`。此文件可能含路径与会话标识，禁止公开。
- **图片复用**。用 `NEXUS_ENABLE_UPLOAD=1` 开启。仅独立 app-server、匹配本机私有 HTTP 地址的 Responses 提供商等满足条件时使用。中继按 WebSocket 和模型授权隔离图片缓存，单连接上限 24 MiB，闲置 15 分钟失效。仅在上游尚未收到请求且中继明确报告图片缺失时补传。
- **额度**。只适用于自管的兼容 Sub2API 服务。Linux 用户可在私有的 `~/.config/org.nexus/sub2api.env` 中配置 `SUB2API_URL` 和 `SUB2API_ADMIN_KEY`，权限 0600。按需或每分钟运行 `python agent/quota_snapshot.py` 生成匿名快照，超过三分钟失效。加上 `NEXUS_ENABLE_QUOTA=1` 才向手机开放主动查询能力，需在本地代理模式下使用。主动查询有五分钟冷却。管理密钥仅交给本机额度工具，勿配置到手机或模型转发入口。
- **Android 更新**。默认关闭。长期使用需固定 APK 签名库。另行生成 P-256 更新签名密钥，构建时提供 `NEXUS_UPDATE_PUBLIC_KEY`（Base64 编码的 DER SubjectPublicKeyInfo）与 HTTPS 中继地址。递增清单中的版本号并重新构建后，仅在签名机设置 `NEXUS_UPDATE_SIGNER` 指向源码外的 PEM 私钥，运行 `python tools/mobile_update.py`。核对 `build/updates/` 后自行部署到 `NEXUS_RELEASES` 指定的目录，最后替换 `latest.json`。手机验签并比对哈希，原生指纹一致时可更新 WebView 页面，启动失败可回退。更新签名者能替换运行在原生桥上的代码，请离线保护私钥。

## 测试、排错与源码分发

```bash
. .venv/bin/activate
./tools/test.sh
python -m pip install playwright
python -m playwright install chromium
./tools/test.sh --ui
python tools/package.py
```

基础测试包含 Go 竞态检测、多手机会话、真实回环中继与模拟 CLI 联调、历史图片、额度和审批。可设置 `NEXUS_BROWSER=chrome` 使用已安装的 Chrome。Android 测试由构建脚本单独执行。模拟环境无法验证具体设备的系统权限、网络或第三方账号可用性。

- 连接失败时先检查 `/health`、TLS 证书、WebSocket Upgrade 和管理端 `status`。返回 401 且带 `Nexus-Pairing: required` 时请重新绑定手机，其余模型鉴权错误请检查模型密钥。
- 打包脚本只收录 [文件清单](tools/source.list) 中的文件，检查常见私密内容和链接，固定 ZIP 元数据并回读校验，输出 `build/Nexus-src.zip`。新增文件需先审阅再更新清单。文档图片只允许使用虚构的演示数据。检查画面和图片元数据后，在打包脚本的 REVIEWED_IMAGES 中记录文件路径和 SHA-256。图片变更后必须重新审阅。自动检查不能取代人工审阅。只分享审查后的源码包，勿递归上传工作目录、凭据、截图、日志、签名材料或设备记录。
