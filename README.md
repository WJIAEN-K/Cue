# Cue

**想看电影？Cue 一下就好 —— 在豆瓣点一下「想看」，或按一下 iPhone 侧键，自动把 4K UHD / 杜比视界蓝光原盘收进你的私人影院海报墙。**

[![Release](https://img.shields.io/github/v/release/Mukicheung/Cue?style=flat-square&label=Release&color=c27c38)](https://github.com/Mukicheung/Cue/releases/latest)
[![Docker](https://img.shields.io/badge/Docker-amd64%20%7C%20arm64-2496ED?style=flat-square)](https://github.com/Mukicheung/Cue/pkgs/container/cue)
[![Platform](https://img.shields.io/badge/Platform-macOS%20%7C%20Windows%20%7C%20Linux%20%7C%20NAS-4a4a4a?style=flat-square)](#两分钟部署启动)
[![License](https://img.shields.io/github/license/Mukicheung/Cue?style=flat-square&color=3a3a3a)](./LICENSE)

[兼容设备与播放器](#支持的-nas系统与海报墙播放器) · [两分钟部署](#两分钟部署启动) · [接进海报墙思路](#怎么把网盘接进海报墙播放器) · [iPhone 侧键识屏](#iphone-侧键识屏自动入库) · [AI 自由改造](#用你自己的-ai-自由改造) · [常见问题](#常见问题)

![Cue — 3D 弧形海报流主舞台与移动端同步界面](./docs/assets/hero-cue-live.webp)

---

## 为什么做 Cue

Cue 把豆瓣片单、网盘分享搜索和自动转存放在同一个本地界面里。

**主要功能**

- **网盘分享搜索**。输入片名或点海报，查看画质、字幕和分享来源，按 4K 或 1080P 筛选。
- **豆瓣「想看」无感自动追更**：填入豆瓣主页链接（首次仅建立历史基线，不误下旧片），之后手机刷豆瓣点一下「想看」，后台自动挑选最优 4K 版本入库。
- **光鸭转存**。扫码绑定光鸭后，可把分享直接转存到指定目录。未绑定时仍可复制分享链接。
- **夸克 MD5 秒传**。绑定夸克和光鸭后，Cue 从分享信息中读取文件 MD5 和大小，交给光鸭匹配。命中时无需下载文件，本地中转默认关闭。

---

## 支持的 NAS、系统与海报墙播放器

Cue 负责「自动发现新片 + 优选 4K 片源 + 推入存储目录」，与底层硬件和末端播放器完全解耦：

- **成品 NAS 系统**：飞牛 NAS（fnOS）、极空间（ZSpace ZOS，如 Z4Pro / Z423 / Z2Ultra 等支持 Docker 机型）、绿联 NAS（UGREEN NASync / UGOS Pro，如 DXP4800 系列）、群晖（Synology DSM）、威联通（QNAP QTS）、铁威马（TerraMaster TOS）。
- **自组 NAS、软路由与电脑**：macOS（Apple Silicon / Intel）、Windows 10 / 11、Linux（Ubuntu / Debian）、Unraid、TrueNAS Scale、CasaOS、1Panel、Proxmox VE（PVE）、iStoreOS / OpenWrt 软路由、N100 迷你主机、Mac mini。
- **海报墙刮削与播放软件**：飞牛影视（FnMovie）、极空间极影视、绿联影视中心、VidHub（Android TV 安卓电视 / Apple TV / iOS / macOS）、Infuse（Apple TV / iPhone / iPad / Mac）、Emby、Jellyfin、Plex、Kodi、网易爆米花（Filmly）。
- **片源**。在设置的“高级设置与 AI 排障”中添加 PanSou、JSON 目录或兼容网关。片源须提供光鸭或夸克分享链接，仅返回资源编号的网关无法提供可用结果。
- **目录浏览**。CloudDrive2（CD2）连接可用于浏览挂载目录。

```mermaid
flowchart LR
    subgraph INPUT["日常找片入口"]
        I1["豆瓣点一下「想看」"]
        I2["iPhone 侧键 / 敲击背面识屏"]
        I3["Cue 3D 海报舞台直搜"]
    end

    subgraph CORE["Cue 本地引擎 (:8766 · 本机加密存储)"]
        C1["内置检索网关 / 自定义私有源"]
        C2["画质优选与分享链接去重"]
    end

    subgraph OUT_A["光鸭云盘与海报墙"]
        A1["光鸭直接转存 / 夸克 MD5 秒传"]
        A2["飞牛影视 / 极影视 / 绿联影视 / VidHub / Infuse / Jellyfin"]
        A3["电视 / 投影仪 / Apple TV / 平板 4K 秒播"]
    end

    INPUT --> CORE
    CORE --> OUT_A
```

---

## 两分钟部署启动

### 1. macOS 桌面版（原生菜单栏应用 · Apple 官方公证开箱即用）

无需打开终端、无需安装 Docker 或 Python，下载 `.dmg` 拖入 `Applications` 双击即可常驻右上角菜单栏并自动打开主界面：

- **国内高速直下（免代理）**：[**下载 Cue-Mac.dmg**](https://cue.mukicheung.com/Cue-Mac.dmg)
- **GitHub 官方源**：[前往 Releases 下载 `Cue-Mac-v2.1.0.dmg`](https://github.com/Mukicheung/Cue/releases/latest)

<details>
<summary>偏好命令行或运行在 Linux 服务器？展开查看一行命令部署</summary>

```bash
# 国内高速直连（免代理，推荐）
curl -fsSL https://cue.mukicheung.com/install.sh | bash

# GitHub 官方源
curl -fsSL https://raw.githubusercontent.com/Mukicheung/Cue/main/scripts/install.sh | bash
```

</details>

### 2. Windows 桌面版（原生系统托盘应用 · 零黑框解压即用）

无需配环境、无黑色命令行窗口，下载解压后双击 `Cue.exe` 即可常驻右下角系统托盘并自动唤起网页（支持开机静默自启）：

- **国内高速直下（免代理）**：[**下载 Cue-Windows.zip**](https://cue.mukicheung.com/Cue-Windows.zip)
- **GitHub 官方源**：[前往 Releases 下载 `Cue-Windows-x64-v2.1.0.zip`](https://github.com/Mukicheung/Cue/releases/latest)

<details>
<summary>偏好 PowerShell 一行命令安装或升级？展开查看</summary>

```powershell
irm https://cue.mukicheung.com/install.ps1 | iex
```

</details>

### 3. 飞牛 NAS（fnOS）原生一键套件（免 Docker · 桌面图标直开）

飞牛用户无需折腾 Docker 网络，下载 `.fpk` 套件包后，打开飞牛桌面「**应用中心 → 左下角手动安装**」上传即可离线秒装，安装完成后飞牛桌面直接生成 **Cue** 快捷图标：

- **国内高速直下（免代理）**：[**下载 Cue-fnOS.fpk**](https://cue.mukicheung.com/Cue-fnOS.fpk)
- **GitHub 官方源**：[前往 Releases 下载 `Cue-fnOS-x86_64-v2.1.0.fpk`](https://github.com/Mukicheung/Cue/releases/latest)

### 4. 极空间（ZOS）· 绿联 NAS（UGOS Pro）· 飞牛 Docker Compose 部署

国产 NAS 均内置图形化 **Docker Compose**，无需敲命令行。打开桌面「**Docker → Compose / 项目 → 新增项目**」，粘贴以下配置点构建启动即可（国内家庭宽带免代理直拉 `x86_64` / `ARM64` 双架构镜像；启动后浏览器打开 `http://你的NAS局域网IP:8766`，请勿使用 `172.17/18.x.x` 容器内部 IP）：

```yaml
services:
  cue:
    image: cue.mukicheung.com/mukicheung/cue:latest
    container_name: cue
    restart: unless-stopped
    ports:
      - "8766:8766"
    environment:
      - TZ=Asia/Shanghai
    volumes:
      - cue-data:/data

volumes:
  cue-data:
```

### 5. 群晖 DSM · 威联通 QNAP · Unraid · 软路由 iStoreOS / 通用 Docker

任何支持 Docker 的 NAS、软路由、CasaOS、1Panel 或 Linux 主机均可直接一行命令拉起常驻：

```bash
docker run -d \
  --name cue \
  --restart unless-stopped \
  -p 8766:8766 \
  -e TZ=Asia/Shanghai \
  -v cue-data:/data \
  cue.mukicheung.com/mukicheung/cue:latest
```

> 海外网络也可将镜像地址替换为 `ghcr.io/mukicheung/cue:latest`。启动后浏览器访问 `http://你的设备局域网IP:8766`（本机访问 `http://127.0.0.1:8766`）。

---

## 核心界面与海报墙联动思路

### 4K 高清去重检索

输入片名或点击中心海报，Cue 会归并重复的分享链接。光鸭与夸克结果会分别标注来源。点击“复制分享链接”可保留链接中的提取码。

### 首次设置

1. **绑定豆瓣「想看」**：粘贴你的豆瓣个人主页链接（支持网页 URL、手机豆瓣 App 分享文本或豆瓣 ID），也可跳过直接当搜片台使用。
2. **连接光鸭云盘**。扫码绑定光鸭并选择保存目录，默认目录为 `/Mediary Scout`。
3. **按需配置**。设置中的“AI 选源”用于自动入库和巡检补缺。在高级设置中可绑定夸克、配置 TMDB 或手动导入网盘分享。

### 夸克秒传与本地中转

豆瓣追更、缺集巡检和手机快捷指令优先选择符合规则的光鸭分享，再尝试夸克 MD5 秒传。首个大文件未命中时，Cue 会尝试其他合适的片源。手动选择分享时只处理该链接。合集已有文件入库后，Cue 会保留该版本，避免混入其他版本。

默认情况下，秒传未命中或缺少 MD5 时，Cue 会显示原因，不下载文件。要允许本地中转，在 **设置 → 光鸭云盘 → 夸克转存到光鸭** 勾选“允许秒传未命中时使用本地中转”，再点“保存转存设置”。开启后，Cue 会将未命中的文件暂存到夸克的“Cue中转”目录，逐个下载到本机再上传到光鸭。请预留足够的临时空间和带宽。

### 取消转存

点顶部的“入库中”，或进入“列表 / 任务 → 光鸭入库”。排队中的任务可点“取消排队”，进行中的任务可点“取消转存”。搜索结果里也能取消对应任务。

Cue 会停止后续传输和校验，并清理本机中转文件。正在等待的网络请求可能需要一点时间才能退出。网盘已接收的操作可能继续，已转存的文件会保留。

### 怎么把网盘接进海报墙播放器

Cue 负责把电影自动塞进你光鸭云盘的指定文件夹（默认 `/Mediary Scout`），播放端只需要把这个目录挂进你的影视软件即可出海报墙。光鸭云盘支持 WebDAV（在光鸭 App / 网页端开启并获取地址与凭据），NAS 与播放器都可通过 WebDAV 或 OpenList / CloudDrive2 挂载：

- **飞牛 NAS（fnOS）**：在飞牛「**文件管理 → 远程挂载**」用 WebDAV 挂上光鸭云盘（或用 Docker 部署 OpenList / CloudDrive2 挂载）→ 打开「**飞牛影视**」添加媒体库，路径选挂载下的 `/Mediary Scout` 并开启媒体库定时扫描，新片入库后自动刮削海报墙（注意只挂 `/Mediary Scout` 专用目录，不要把整个网盘根目录全挂进去扫）。
- **极空间 NAS（ZOS）**：用系统远程挂载 WebDAV（或 Docker 部署 OpenList / CloudDrive2）挂上光鸭云盘 → 打开「**极影视**」添加对应 `/Mediary Scout` 路径即可自动刮削海报墙播放。
- **绿联 NAS（UGOS Pro）**：在 Docker 中通过 OpenList / AList 或 CloudDrive2 挂载光鸭 `/Mediary Scout`（或生成 `.strm` 本地索引目录）→ 打开绿联「**影视中心**」将该目录加入媒体库自动刮削播放。
- **没有 NAS（只有安卓电视 / Apple TV / 投影仪 / 平板）**：用家里电脑跑 Cue 负责将分享转存到光鸭→ 电视或盒子上装 **VidHub TV 版**（Apple TV / iPad 也可装 **VidHub** 或 **Infuse**），在播放器里用 WebDAV 挂载光鸭的 `/Mediary Scout` 文件夹，不用买 NAS 也能直接出海报墙播 4K 原盘。
- **群晖 / 威联通 / Unraid**：用 CloudDrive2 / OpenList 将光鸭映射为本地目录后，在 Emby / Jellyfin / Plex 媒体库中添加该目录即可。

---

## iPhone 侧键识屏自动入库

刷短视频、看影评文章或聊天截图看到感兴趣的电影画面时，无需切出去打字搜片：

1. 在同一 Wi-Fi 下用 iPhone Safari 打开 `http://你的设备局域网IP:8766`；
2. 点击右上角「**设置 → 下载 iPhone 识屏快捷指令**」（或从 [Releases](https://github.com/Mukicheung/Cue/releases/latest) 获取 `Cue.shortcut`）；
3. 将该快捷指令绑定到 **iPhone 操作按钮（Action Button）** 或「设置 → 辅助功能 → 触控 → **轻点背面两下**」。

此后看到任意电影画面按一下侧键，自动截屏识片并推回你的 Cue 队列收好 4K 资源。

---

## 用你自己的 AI 自由改造

Cue 采用纯 Python（FastAPI + SQLite + 原生无构建前端）极简架构，根目录附带 AI 开发契约 [`AGENTS.md`](./AGENTS.md)。把仓库拖进 **Antigravity / Cursor / Codex**，粘贴下面任意一段提示词即可快速定制：

- **改造方向 1：历史豆瓣高分片归档 + AI 口味反推扩充影库**
  > `请阅读 AGENTS.md 与 cinebridge/connectors.py 中的 DoubanSource，帮我扩展一个豆瓣「看过」片单同步模式：自动抓取我打过 3 星及以上的历史电影归档入库，并调用大模型 API 根据我的五星片单风格每周反推 5 部冷门高分电影加入待审队列。`

- **改造方向 2：一键 Follow 常看豆瓣影评博主**
  > `请阅读 AGENTS.md 与 cinebridge/engine.py，帮我在设置页增加一个「Follow 豆瓣博主」列表：支持填入多个豆瓣影评人的主页 ID，后台定时监测他们新标记 4 星及以上的电影并自动同步进我的 4K 入库队列。`

---

## 常见问题

- **极空间、绿联、群晖、威联通 NAS 能用吗？**
  能用。只要你的 NAS 机型支持 Docker（例如极空间 Z4Pro / Z423 / Z2Ultra、绿联 DXP 系列、群晖 Plus 系列等），都可以直接用上面的 Docker Compose 配置 24 小时常驻运行 Cue；如果是早期不支持 Docker 的入门 ARM 型号，也可以在电脑上跑 Cue 往光鸭里收片，NAS 只负责挂载光鸭刮削播放。
- **没有买 NAS，只有一台安卓智能电视和光鸭云盘能玩吗？**
  完全可以。拿家里的电脑跑 Cue（平时关机也没事，想收片时开一下，光鸭直接转存无需在电脑上暂存文件），安卓电视上装个 **VidHub TV 版** 用 WebDAV 挂载光鸭里的 `/Mediary Scout` 目录，就能直接出海报墙播 4K 杜比视界原盘。
- **家里宽带没有公网 IP，能自动监测豆瓣「想看」吗？**
  可以。Cue 采用本地主动出站轮询机制，纯内网运行无需公网 IP、无需内网穿透或路由器端口映射。
- **首次填入豆瓣主页，会把以前点的几百部「想看」一口气全下载吗？**
  不会。首次绑定只会建立历史片单基线（支持 1,500+ 条长片单分页对齐），只有绑定**之后**新点「想看」的电影才会触发自动入库；历史旧片可在「我的片单」里按需手动点选。
- **遇到报错怎么快速排查？**
  点击右上角「**设置 → 高级设置与 AI 排障 → 复制诊断给 AI**」，会生成一份自动剔除所有 Cookie、密码与令牌的脱敏诊断 JSON，发给任意 AI 即可定位。

---

## 隐私与安全

- 所有光鸭云盘登录令牌、私有源凭据与观影记录 `100%` 仅保存在你自己的设备本地数据目录（默认 `~/.local/share/cinebridge` 或容器 `/data`），经本机随机密钥 `Fernet (AES-128-CBC + HMAC-SHA256)` 加密存储。
- **局域网免密与外网自动挡门**：本机、家庭局域网与 Tailscale 组网默认零密码直开；来自公网 IP 或外部域名的远程访问默认自动拦截保护，如需远程使用可在局域网「设置 → 外网访问保护」开启个人访问密码。
- 零遥测、零个人数据上传。安全策略详见 [`SECURITY.md`](./SECURITY.md)。

## 免责声明

- **技术中立工具定位**：Cue 是一款运行于用户自有设备上的开源本地媒体库自动化管理工具，不提供任何在线播放或公共搜索网站，亦不托管、不存储、不制作、不分发任何音视频文件。
- **第三方索引与用户责任**：检索功能仅作为客户端网络协议转换接口，所有检索结果均源自第三方公开网络索引，项目开发者不对任何第三方内容的来源、完整性或合法性背书。
- **合法合规使用**：本软件仅供个人技术学习与研究，以及管理用户本人合法享有著作权或属于公有领域（Public Domain / Creative Commons）的媒体内容。严禁将本软件用于任何商业用途或侵犯他人知识产权的行为，因不当使用产生的一切法律责任均由使用者自行承担。请尊重知识产权，支持正版影视作品。

## License

基于 [MIT License](./LICENSE) 开源。架构与网关协议文档详见 [`docs/ARCHITECTURE.md`](./docs/ARCHITECTURE.md) 与 [`docs/CLOUD-GATEWAY.md`](./docs/CLOUD-GATEWAY.md)。
