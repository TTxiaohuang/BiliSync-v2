# BiliSync v2

极简本地 **YouTube → B站** 自动搬运与 AI 改写工作台。

![BiliSync v2 工作台预览](docs/screenshot.png)

## 免责声明

**请在使用本项目前仔细阅读以下条款：**

1. **仅限合法合规用途**：本项目仅用于个人学习、技术交流、自有内容同步或已获得原作者明确授权的视频搬运。请勿使用本项目搬运、传播任何未经授权的受版权保护内容。
2. **遵守平台规则与法律法规**：使用者须自行遵守 YouTube、哔哩哔哩（B站）等平台的服务条款及所在地法律法规。
3. **风险自负**：本软件按“现状”（AS IS）提供，不对可用性、稳定性或合规性作任何明示或暗示的担保。因使用本项目导致的任何版权纠纷、Cookie 失效、账号限流/风控/封禁或其他直接或间接损失，均由使用者自行承担，项目作者及贡献者不承担任何责任。
4. **本地运行与数据隐私**：本项目默认仅监听 `127.0.0.1:8010`，所有数据库、Cookies、API Key 与下载缓存均保存在本地 `data/` 目录中，不会向作者或第三方上传。请勿在未经鉴权的情况下将服务暴露到公网，也请妥善保管自己的凭证文件。

## 核心特点

- **运行时单栈极简**：后端基于 Python（FastAPI + 原生 SQLite），直接托管预构建的前端静态产物 `web/`，日常运行**无需安装 Node.js**，仅监听本地 `127.0.0.1:8010`。
- **现代工作台 UI**：`frontend/` 采用 Vite + React 19 + TypeScript (strict) + Tailwind CSS v4 + shadcn/ui + Zustand，支持宽屏双栏工作台、深色模式、审核快捷键、切条草稿保留、Tag 胶囊编辑器与实时日志抽屉。
- **单表状态机**：以 SQLite `tasks` 表作为唯一真相源，重启自动恢复中断任务，并支持播放列表/频道批量导入自动去重。
- **AI 改写 + 串行审核**：接入任意 OpenAI 兼容接口（DeepSeek、OpenAI、Kimi、智谱、通义千问、豆包、Ollama 本地等），自动生成中文标题、简介、标签与推荐分区；改写后停在待审核状态，支持可配置倒计时自动放行（设为 `0` 则永久等待手动确认）及「重新 AI 生成」。
- **风控保护与容错**：网络波动 / 超时 / 429 自动指数退避重试；B站 Cookie 过期或账号风控时自动暂停整个队列并告警；上传成功后自动清理本地文件，失败则保留缓存以便免重下直接重传。

## 环境要求

### 必需

- **Python 3.10+**
- **FFmpeg & FFprobe**：用于合并 YouTube 分离的音视频流。

### 可选（推荐）

| 工具 | 作用 | 获取方式 |
| --- | --- | --- |
| `ffmpeg` / `ffprobe` | 必需，音视频合并与转码 | 加入系统 `PATH`，或放到项目 `data/tools/` 目录 |
| `deno` | 可选，用于 `yt-dlp` 解析 YouTube JS 挑战 | 加入系统 `PATH`，或放到 `data/tools/` 目录 |
| `bgutil-pot` | 可选，本地 PO Token 服务，降低 YouTube 机器人验证概率 | 加入系统 `PATH`，或放到 `data/tools/` 目录 |

> 程序会自动在系统 `PATH`、`data/tools/` 以及项目根目录 `tools/` 中查找上述可执行文件。

## 快速开始

### 方式一：下载 Windows 便携包（推荐，解压即用）

1. 前往本仓库右侧的 **[Releases](../../releases)** 页面，下载最新的 `BiliSync-v2-windows-x64.zip`。
2. 解压到本地目录后，双击运行 **`start.bat`**。
3. 浏览器会自动打开 `http://127.0.0.1:8010`（便携包已内置 Python 运行时、`ffmpeg` 与 `ffprobe`，无需任何额外安装）。

### 方式二：从源码一键启动（Windows）

1. 克隆或下载本项目到本地。
2. 双击运行 **`start.bat`**。
   - 首次运行会自动创建 `.venv` 虚拟环境并安装 `requirements.txt` 中的依赖。
   - 随后会自动启动本地服务并打开浏览器 `http://127.0.0.1:8010`。

### 方式三：命令行启动

```powershell
# 1. 创建虚拟环境并安装依赖（首次）
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt

# 2. 启动（默认监听 127.0.0.1:8010，自动打开浏览器，无需 Node.js）
.\.venv\Scripts\python run.py
```

macOS / Linux 用户将上述命令中的 `.\.venv\Scripts\` 替换为 `.venv/bin/` 即可。

## 首次配置指南

打开 Web 界面后，在「设置」中完成以下配置：

1. **B站账号登录**
   - 支持扫码登录或手动导入 Cookies（`SESSDATA` / `bili_jct`）。
2. **YouTube 下载设置（按需）**
   - 若遇到地区限制、需要代理或登录态下载，可配置代理地址及 YouTube Cookies（Netscape 格式）。
   - 如频繁触发机器人验证，可在设置中启用 PO Token 服务并搭配 `bgutil-pot`。
3. **AI 改写配置**
   - 选择预设模型服务商（DeepSeek / OpenAI / Moonshot / 智谱 / 通义千问 / 豆包 / Ollama 等）或自定义 OpenAI 兼容接口，填入 API Key 与模型名即可。
4. **审核与上传策略**
   - 可设置是否开启人工审核、审核倒计时（`0` 为永久等待手动确认）、上传间隔、上传线路以及是否自动清理本地缓存。

## 数据目录与升级

- 所有运行数据默认保存在 `data/` 目录（已被 `.gitignore` 忽略）：
  - `data/bilisync.db`：任务队列、历史去重记录与配置
  - `data/cookies/`：B站与 YouTube 登录凭证
  - `data/downloads/`：视频下载缓存
  - `data/tools/`：本地放置的可执行工具
- **环境变量**：
  - `BILISYNC_DATA_DIR`：自定义数据目录路径（默认 `./data`）
  - `BILISYNC_PORT`：自定义服务端口（默认 `8010`）
- **备份**：升级前只需备份 `data/` 目录即可。

## 常见问题（FAQ）

**Q：YouTube 下载提示需要验证 / 不是机器人？**
- 尝试更新 `yt-dlp`：`.\.venv\Scripts\pip install -U yt-dlp`
- 配置干净的代理节点、导入 YouTube Cookies，或启用本地 `bgutil-pot` PO Token 服务。

**Q：为什么上传失败或队列自动暂停了？**
- 队列自动暂停通常是检测到 B站 Cookie 过期、未登录或账号触发风控。请前往设置页重新扫码登录或更新 Cookies，再手动恢复队列。
- 上传失败的视频文件会保留在本地缓存中，修复问题后可直接重试上传，无需重新下载。

**Q：运行需要安装 Node.js 吗？**
- 不需要。仓库已包含预构建好的前端产物 `web/`，只有在你想二次开发或修改前端源码时才需要 Node.js 和 `pnpm`。

## 前端开发与构建

```powershell
# 安装前端依赖（仅修改前端源码时需要）
pnpm --dir frontend install

# 开发模式（热更新，自动代理 /api 到 127.0.0.1:8010）
pnpm --dir frontend dev

# 类型检查并构建静态产物到 web/
pnpm --dir frontend check
```

## 运行测试

```powershell
.\.venv\Scripts\python -m pytest tests/ -q
```

## 开源协议

本项目基于 [MIT License](./LICENSE) 开源。
