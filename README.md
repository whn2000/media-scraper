<p align="center">
  <img src="assets/icon.png" alt="Media Scraper" width="96" height="96" />
</p>

# Media Scraper — BD 原盘 / 演唱会 / MV / 音乐 自动化刮削与整理工具

专为私有追踪站 (PT) 保种环境、Jellyfin 12.4+ 与 Navidrome 设计的自托管音视频刮削、同物理盘硬链接整理与 Web 审核工作台。

## 核心能力

- **四类专库精准处理**：
  - **BD 原盘 (`bd`)**：识别单碟与多碟套装（`Disc 1 / Disc 2`）以及同目录 `BDMV/` 结构，自动跳过音频特典碟，输出完整电影型 `.nfo` 与本地/TMDB 海报。
  - **演唱会 (`concerts`)**：支持单文件、多视角/多版本（`[本篇]`、`[定点视角]`）与多日合集（`DAY-1` / `DAY-2`），内置时长/关键词误放检测（自动标记 `mv/` 中疑似演唱会的长视频）。
  - **音乐录影带 (`mv`)**：按 `歌手/歌曲名 (年份)` 规范硬链接，生成 `<musicvideo>` NFO，强制写入 `<lockdata>true</lockdata>` 防止 Jellyfin 覆盖人工核验元数据。
  - **音乐专辑与单曲 (`music`)**：将 `media/music` 同盘硬链接到 `link/music`（散落根目录单曲路由至 `_Singles/<stem>/`），聚合 **iTunes + 网易云音乐 + MusicBrainz + VGMdb** 音轨时长指纹匹配；基于 **MusicBrainz MBID + NFKC + 别名表** 防止中/日/英歌手分裂并自动拆分 `feat.`/`/`/`、` 多艺人，默认统一规范原名（可选 **原语言 (中文翻译)** 双语标签）、**网易云 + LRCLIB** 双语时间轴对齐 `.lrc` 歌词，并自动获取缓存 **Deezer / 网易云 / Wikidata** 本地艺人头像 `artist.jpg` 供 **Navidrome** 展示。
- **PT 做种零风险 & 省空间安全防护**：
  - 按配置物理盘根路径（如 `/mnt/hc620`、`/mnt/hc6202`）独立规划目标路径；严禁修改 `media/` 源目录，视频类校验 `st_nlink >= 2`。
  - 音乐写标签前严格校验目标位于 `link/music/` 且磁盘剩余空间 `>= min_free_gb`（默认 `850 GiB`），通过 `cp --reflink=always` 做 Btrfs CoW 隔离后再改写标签；FLAC 在内存中预探测 Vorbis Comment 是否可利用现有 `PADDING` 块原地写入（`audio_offset` 不变），`0-padding` 文件默认跳过重写以免复制整首音频。
- **多数据源聚合 + FFmpeg 抽帧**：
  - 按分类路由聚合 TMDB、iTunes、网易云音乐、MusicBrainz、VGMdb、IMVDb、LRCLIB、Deezer、Wikidata 与本地封面；支持基于本地代理与 SQLite 响应缓存，并在 Web 审核台通过时间轴滑块实时调用 `ffmpeg` 截取高清剧照作为封面。
- **Jellyfin 12.4+ & Navidrome 联动**：
  - Jellyfin 全程使用 `Authorization: MediaBrowser Token="..."`；Navidrome 使用 Subsonic v1.16.1 加盐 MD5 令牌（`t = md5(password + salt)`）认证并自动绕过出站 HTTP 代理。

---

## 快速部署 (Docker / Dockge / CasaOS)

- 源码仓库：[https://github.com/whn2000/media-scraper](https://github.com/whn2000/media-scraper)
- Docker Hub 镜像：`fuxe/media-scraper:latest`（稳定版本标签如 `v1.2.2`，架构 `linux/amd64`）

1. 直接使用本仓库中的 [compose.yaml](compose.yaml) 部署，或运行：

   ```bash
   docker pull fuxe/media-scraper:latest
   docker compose up -d
   ```

   如需本地从源码构建最新镜像：

   ```bash
   docker build -t fuxe/media-scraper:latest .
   ```

2. `compose.yaml` 默认映射：
   - 端口：`8765:8765`
   - 持久化目录：`/DATA/AppData/media-scraper:/data:rw`（保存 `media_scraper.db`、`config.yaml` 与抽帧/海报缓存）
   - 物理盘根挂载：`/mnt:/mnt:rw`（确保与源目录保持相同底层文件系统设备，支持零拷贝硬链接）
   - 若使用 CasaOS 或 Dockge，顶层 `x-casaos` 元数据会自动渲染应用卡片与 `8765` 快捷入口。

3. 打开浏览器访问 `http://<NAS-IP>:8765`，进入 **设置与迁移 (`/settings`)**：
   - 填写各物理盘根目录、TMDB Read Token、Jellyfin 服务地址与 API Key（以及可选代理地址如 `http://127.0.0.1:20171`），保存前可一键测试连通性；
   - **可选 LLM 兜底解析** 默认关闭，支持 OpenAI 兼容接口与 Google Gemini 原生协议（如 `gemini-4-hydrogen`、`gemini-2.5-flash`）。

---

## GitHub Actions 自动构建与发版

仓库已内置 [CI 工作流](.github/workflows/ci.yml) 与 [Docker 发布工作流](.github/workflows/docker-publish.yml)：
- 推送 `main` 或发起 PR 时自动运行 `ruff`、`pytest` 与 Vue 3 `typecheck + build`；
- 在 GitHub 仓库 `Settings -> Secrets and variables -> Actions` 中配置 `DOCKERHUB_USERNAME` 与 `DOCKERHUB_TOKEN` 后，推送 `v*` 标签（如 `git tag v1.0.1 && git push --tags`）即可自动构建并推送 `fuxe/media-scraper` 到 Docker Hub。

---

## 存量 NAS 媒体库零重刮迁移

针对已在运行中的存量 `link/{bd,concerts,mv}` 目录与旧 `mv_metadata_cache.json`：

- Web UI：进入 `/settings` 底部的 **NAS 存量迁移向导**，填入可选缓存文件路径后先执行 **试跑检测 (Dry-Run)**，确认匹配的 `(st_dev, st_ino)` 数量无误后点击 **执行 Inode 迁移导入**；
- CLI 方式：

  ```bash
  python -m backend.main import-nas --config /data/config.yaml --cache /path/to/mv_metadata_cache.json --dry-run
  python -m backend.main import-nas --config /data/config.yaml --cache /path/to/mv_metadata_cache.json
  ```

---

## 本地开发与测试

```bash
# 后端依赖与测试（Windows PowerShell 示例）
.venv\Scripts\python.exe -m pytest --cov=backend --cov-report=term-missing -q
.venv\Scripts\python.exe -m ruff check backend tests

# 前端类型检查与构建
npm.cmd --prefix web install
npm.cmd --prefix web run typecheck
npm.cmd --prefix web run build

# 启动本地一体化服务（FastAPI + 打包后的 SPA）
.venv\Scripts\python.exe -m backend.main serve --config config.yaml --port 8765
```
