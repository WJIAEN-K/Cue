# Cue

**想看电影？Cue 一下就好 —— 在豆瓣点一下「想看」，或按一下 iPhone 侧键，自动把 4K UHD / 杜比视界蓝光原盘收进你的私人影院海报墙。**

[![Release](https://img.shields.io/github/v/release/Mukicheung/Cue?style=flat-square&label=Release&color=c27c38)](https://github.com/Mukicheung/Cue/releases/latest)
[![Docker](https://img.shields.io/badge/Docker-amd64%20%7C%20arm64-2496ED?style=flat-square)](https://github.com/Mukicheung/Cue/pkgs/container/cue)
[![Platform](https://img.shields.io/badge/Platform-macOS%20%7C%20Windows%20%7C%20Linux%20%7C%20NAS-4a4a4a?style=flat-square)](#两分钟部署启动)
[![License](https://img.shields.io/github/license/Mukicheung/Cue?style=flat-square&color=3a3a3a)](./LICENSE)

[兼容设备与播放器](#支持的-nas系统与海报墙播放器) · [两分钟部署](#两分钟部署启动) · [接进海报墙思路](#怎么把网盘接进海报墙播放器) · [iPhone 侧键识屏](#iphone-侧键识屏自动入库) · [AI 自由改造](#用你自己的-ai-自由改造) · [常见问题](#常见问题)

![Cue 海报舞台](./docs/assets/hero-cue-live.jpg)

---

## 为什么做 Cue

Cue 把豆瓣片单、网盘分享搜索和自动转存放在同一个本地界面里。

**主要功能**

- **网盘分享搜索**。输入片名或点海报，查看画质、字幕和分享来源，按 4K 或 1080P 筛选。
- **豆瓣「想看」无感自动追更**：填入豆瓣主页链接（首次仅建立历史基线，不误下旧片），之后手机刷豆瓣点一下「想看」，后台自动挑选最优 4K 版本入库。
- **光鸭转存**。扫码绑定光鸭后，可把分享直接转存到指定目录。未绑定时仍可复制分享链接。

---

## 支持的 NAS、系统与海报墙播放器

Cue 负责「自动发现新片 + 优选 4K 片源 + 推入存储目录」，与底层硬件和末端播放器完全解耦：

- **成品 NAS 系统**：飞牛 NAS（fnOS）、极空间（ZSpace ZOS，如 Z4Pro / Z423 / Z2Ultra 等支持 Docker 机型）、绿联 NAS（UGREEN NASync / UGOS Pro，如 DXP4800 系列）、群晖（Synology DSM）、威联通（QNAP QTS）、铁威马（TerraMaster TOS）。
- **自组 NAS、软路由与电脑**：macOS（Apple Silicon / Intel）、Windows 10 / 11、Linux（Ubuntu / Debian）、Unraid、TrueNAS Scale、CasaOS、1Panel、Proxmox VE（PVE）、iStoreOS / OpenWrt 软路由、N100 迷你主机、Mac mini。
- **海报墙刮削与播放软件**：飞牛影视（FnMovie）、极空间极影视、绿联影视中心、VidHub（Android TV 安卓电视 / Apple TV / iOS / macOS）、Infuse（Apple TV / iPhone / iPad / Mac）、Emby、Jellyfin、Plex、Kodi、网易爆米花（Filmly）。
- **片源**。在设置的“高级设置与 AI 排障”中添加 PanSou、JSON 目录或兼容网关。片源须提供光鸭分享链接，仅返回资源编号的网关无法提供可用结果。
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
        A1["光鸭分享直接转存"]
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

### 6. Linux 本机 Docker（从源码构建）

在仓库目录运行以下命令。这个配置使用 Linux 的宿主机网络，Cue 监听本机 `127.0.0.1:8766`，可继续访问同一台机器上绑定到回环地址的 PanSou 和 AI 服务。数据保存在项目的 `cue_cinebridge-data` 具名卷中。

```bash
docker compose -p cue -f compose.yaml -f compose.local.yaml up -d --build --wait
```

浏览器打开 `http://127.0.0.1:8766`。可用 `CUE_PORT=8767` 指定其他端口，健康检查会使用同一端口。常规 Docker 和 NAS 部署使用上面的桥接网络配置。

如果从本机 Python 迁移，先等任务结束并停止原 Cue。备份整个数据目录，SQLite 数据库和 `master.key` 一起导入，容器才能读取原来的光鸭和 AI 凭据。

```bash
umask 077
cue_backup=$(mktemp "$HOME/cue-data.XXXXXX.tar")
tar -C "$HOME/.local/share/cinebridge" \
  --exclude='./serve.pid' --exclude='./worker.lock' --exclude='./organize.lock' \
  -cf "$cue_backup" .
docker compose -p cue -f compose.yaml -f compose.local.yaml build
docker compose -p cue -f compose.yaml -f compose.local.yaml run --rm -T --no-deps \
  --entrypoint sh cinebridge -ec 'test ! -e /data/cinebridge.db && test ! -e /data/master.key && tar -xf - -C /data' \
  < "$cue_backup"
docker compose -p cue -f compose.yaml -f compose.local.yaml up -d --no-build --wait
```

如果原服务用了自定义 `--data`，备份时替换成对应目录。请妥善保存备份，里面包含数据库及其解密密钥。停止或重建容器时保留具名卷。

容器部署后，在容器内运行读取本地数据的 Cue 命令。下面以只读整理预演为例。

```bash
docker compose -p cue -f compose.yaml -f compose.local.yaml exec -T cinebridge cinebridge organize-series "第二个信号 두번째 시그널"
```

---

## 核心界面与海报墙联动思路

### 4K 高清去重检索

输入片名或点击中心海报，Cue 只展示光鸭分享。可以复制带提取码的链接，绑定光鸭后还可以直接入库。配置 AI 后，点击“AI 选源”可在当前画质筛选结果中获取推荐。

![光鸭搜索结果示例](./docs/assets/preview-search.jpg)

### 首次设置

1. **绑定豆瓣「想看」**：粘贴你的豆瓣个人主页链接（支持网页 URL、手机豆瓣 App 分享文本或豆瓣 ID），也可跳过直接当搜片台使用。
2. **连接光鸭云盘**。扫码绑定光鸭并选择保存目录，默认目录为 `/Mediary Scout`。
3. **配置片源与选源**。在高级设置中添加 PanSou、JSON 目录或兼容网关。可选配 TMDB 以启用缺集巡检，也可在“AI 选源”中填写兼容 OpenAI 的接口地址、模型名和密钥。

![Cue 设置](./docs/assets/preview-settings.jpg)

自动入库只使用光鸭原生分享。提交前发现分享失效时，Cue 会继续尝试其他符合要求的光鸭分享。如果暂时没有可用片源，新的豆瓣想看会保留在片单中，等待下一轮搜索。

### 剧集分季整理

光鸭剧集分享会在转存前逐集筛选。Cue 优先选择带简体中文字幕的非杜比视界 4K 版本，其次选择合规的 1080p 版本。包含简体中文的双语字幕也符合规则，例如简英或简韩双语。Cue 会核对文件名、版本目录、配套外挂字幕和同一链接的发布说明。只写“中字”或“双语”时，需要其他标记确认其中有简体中文。每集只提交一个视频及其配对字幕。某集缺少合规版本时，Cue 会尝试备用分享。

Cue 会从 TMDB 核对剧名、原名、地区别名和季名，并结合季号、播出年份确认作品身份。唯一匹配时使用标准剧名和第一季首播年份，归档格式为 `TV/剧名(首播年份)/Season NN`。元数据缺失或有多个同等匹配时，以资源提供的剧名及年份归档。以下以《信号》为例。

```text
/Mediary Scout/TV/信号(2016)/
├── Season 01/
│   ├── S01E01 2160p H265 AAC.mkv
│   └── S01E01 2160p H265 AAC.chs.ass
└── Season 02/
    └── S02E01 1080p WEB-DL H264 DDP.mkv
```

新入库的 TV 任务在光鸭根目录下的 `.cue-incoming/` 中单独接收文件，确认转存完成后按文件季集号整理。文件的 `S02E01` 优先于外层目录的季号。“附第 1 季”表示包含其他季，不作为整包的季号。文件名以季集号开头，后接画质、来源和编码等已有标签。剧名放在剧集目录名中。字幕与对应视频同名，保留语言后缀。遇到无法判定季集号、字幕无法匹配或目标重名时，任务会标记为待核对。

在运行 Cue 的主机上，可按唯一的已完成 TV 任务原片名预览历史目录调整。默认只读，加 `--json` 可导出原路径与目标路径的对照表。

```bash
.venv/bin/python -m cinebridge organize-series "第二个信号 두번째 시그널"
```

确认后加 `--apply` 才会在光鸭移动和重命名。源目录下的视频和字幕清单必须与任务记录一致。整理后按文件 ID、名称和大小核验，再更新任务记录。不会主动删除文件、清理空目录或覆盖同名文件。云盘操作中断时，部分文件可能已经移动，需核对两个目录后再处理。

### 只读核验入库文件

在 Cue 服务运行时，按已完成任务中的完整片名检查光鸭上的当前目录。下例明确指定了电视剧、首播年份、TMDB ID 和第一季预期集数。

```bash
.venv/bin/python -m cinebridge audit-library "梦响年代" --category TV --year 2026 --tmdb-id 256726 --season 1 --episodes 22
```

核验会逐层读取该任务目录中的视频和字幕，比较文件名与标准路径，按季集号去重，并报告空文件和目标路径冲突。多层目录会按严格的媒体库结构标记。加 `--json` 可查看全部差异。

未指定分类、年份或 TMDB ID 时，工具会参考已有目录和集号。独立验证这些字段时请显式指定预期值。历史路径差异单独显示，不能据此断定文件已删除。未指定预期集数时不检查缺集。命令不移动、重命名或删除文件。退出码 0 表示通过，2 表示发现差异，1 表示未能完成检查。

### 取消转存

点顶部的“入库中”，或进入“列表 / 任务 → 光鸭入库”。排队中的任务可点“取消排队”，进行中的任务可点“取消转存”。搜索结果里也能取消对应任务。

取消后，Cue 会停止后续提交和校验。光鸭已经接收的操作可能继续，已转存的文件会保留。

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

- 光鸭登录令牌、片源凭据和 AI 密钥保存在本地数据目录中，由本机密钥加密。分享链接和片单也属于私人数据，请妥善保管备份。
- **局域网免密与外网自动挡门**：本机、家庭局域网与 Tailscale 组网默认零密码直开；来自公网 IP 或外部域名的远程访问默认自动拦截保护，如需远程使用可在局域网「设置 → 外网访问保护」开启个人访问密码。
- 搜索时会将查询词发送到已启用的检索接口。配置 AI 后，手动选源、豆瓣追更和巡检补缺会将片名及符合条件的候选名称发送到对应模型服务。详见 [SECURITY.md](./SECURITY.md)。

## 免责声明

- **技术中立工具定位**：Cue 是一款运行于用户自有设备上的开源本地媒体库自动化管理工具，不提供任何在线播放或公共搜索网站，亦不托管、不存储、不制作、不分发任何音视频文件。
- **第三方索引与用户责任**：检索功能仅作为客户端网络协议转换接口，所有检索结果均源自第三方公开网络索引，项目开发者不对任何第三方内容的来源、完整性或合法性背书。
- **合法合规使用**：本软件仅供个人技术学习与研究，以及管理用户本人合法享有著作权或属于公有领域（Public Domain / Creative Commons）的媒体内容。严禁将本软件用于任何商业用途或侵犯他人知识产权的行为，因不当使用产生的一切法律责任均由使用者自行承担。请尊重知识产权，支持正版影视作品。

## License

基于 [MIT License](./LICENSE) 开源。架构与网关协议文档详见 [`docs/ARCHITECTURE.md`](./docs/ARCHITECTURE.md) 与 [`docs/CLOUD-GATEWAY.md`](./docs/CLOUD-GATEWAY.md)。
