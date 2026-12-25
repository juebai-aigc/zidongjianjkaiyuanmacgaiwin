# Editroom Windows 自动剪辑版

## Windows 安装与资源下载（assets-v1）

**在线安装**：下载[主分支源码 ZIP](https://github.com/juebai-aigc/zidongjianjkaiyuanmacgaiwin/archive/refs/heads/main.zip)，完整解压。安装 Python 后双击 `install.bat`，成功后双击 `start.bat`。自动成片前请在设置中配置自己的 AI 接口，字幕复核未通过时不会导出。

**预下载贴纸和模型**：从[资源发行页](https://github.com/juebai-aigc/zidongjianjkaiyuanmacgaiwin/releases/tag/assets-v1)下载以下两个 ZIP，保持原名，不要解压。将它们放在与 `install.bat` 同级的 `offline_assets` 文件夹内，再运行安装程序。

- [扩展贴纸库，约 1.27 GB](https://github.com/juebai-aigc/zidongjianjkaiyuanmacgaiwin/releases/download/assets-v1/bangfu-stickers.zip)
- [人脸检测及语音识别模型，约 457 MB](https://github.com/juebai-aigc/zidongjianjkaiyuanmacgaiwin/releases/download/assets-v1/bangfu-models.zip)

安装程序先检查已安装资源，缺失时优先使用本地 ZIP，再从 GitHub Releases 下载缺少的包。首次升级旧版可能重新安装资源。压缩包必须通过源码内固定的 SHA256 校验；本地包损坏时请替换或移走后重试。预下载仅覆盖贴纸和模型，首次安装 Python 依赖及 FFmpeg 仍可能需要联网。


基于原 Editroom 开源项目移植的 Windows 桌面视频剪辑软件，并加入面向探店、口播短视频的自动成片与包装能力。

- 技术栈：Python + PySide6 + FFmpeg
- 支持系统：Windows 10 / 11（64 位）
- 仓库地址：https://github.com/juebai-aigc/zidongjianjkaiyuanmacgaiwin
- 当前版本说明：[RELEASE_NOTES.md](RELEASE_NOTES.md)
- 架构说明：[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)

> 本仓库不包含任何个人 API 密钥、中转站配置、门店私有档案或本机绝对路径。联网 AI 能力由使用者自行在软件设置中配置。

---

## 目录

- [功能概览](#功能概览)
- [环境要求](#环境要求)
- [快速开始](#快速开始)
- [安装脚本做了什么](#安装脚本做了什么)
- [使用说明](#使用说明)
- [AI 接口配置](#ai-接口配置)
- [素材与授权说明](#素材与授权说明)
- [项目结构](#项目结构)
- [架构说明](#架构说明)
- [常见问题](#常见问题)
- [已验证范围](#已验证范围)

---

## 功能概览

### 1. 基础剪辑

- 多轨时间线：缩放、吸附、拖拽、裁剪、转场，按素材类型区分配色。
- 素材库与缩略图、波形、胶片条预览。
- 检查器面板：逐项调整片段与轨道参数。
- 片段效果与画面调色。
- 完整的撤销 / 重做操作栈。
- 多套界面主题，支持跟随系统切换。
- 工程保存与打开，使用相对媒体路径，便于整体迁移。
- 自定义快捷键。
- 在线更新检查。

### 2. 导出

- 输出 MP4 视频、WAV 音频或 FCPXML 工程。
- 编码支持 H.264 / HEVC。
- 硬件加速策略：`auto`（默认 GPU 优先，失败自动回退 CPU）、`cpu`、`gpu`。
- 分段并行渲染：硬件编码可用时让 GPU 编码与 CPU 滤镜同时工作。
- 可自定义导出位置与输出参数。

### 3. 自动成片与交付包装

`editroom/delivery.py` 提供「一条口播素材进，一条包装好的竖屏成片出」的交付链路，包括：

- 竖屏成片合成、转场、水印、配乐与音量控制。
- 台词字幕生成、字幕校准、OCR 交叉校验与口播错字纠正。
- 花字与贴纸按台词、画面、语速综合决策，并做人脸、嘴部、字幕之间的避让。
- 配乐自动垫底并启用侧链闪避，结尾收束。
- 出片后执行交付自检（画布、帧率、码率、时长、音频、响度、峰值、花字、字幕、贴纸、BGM 等）。
- 批量处理：整库素材逐条独立生成成片文件，界面通过子进程读取进度。
- 自动成片必须通过 AI 逐句字幕核对，未通过时不导出该条视频。

### 4. 字幕

- 导入与导出 SRT / VTT 字幕文件。
- 本地 faster-whisper 语音转写（支持本地模型目录）。
- 字幕分句排版与烧录，支持艺术字体、彩色描边、关键词高亮。
- 本地 OCR 读取画面已烧录字幕并与语音识别结果交叉校对。
- 门店档案专有名词热词注入与错字纠正。

### 5. 花字与贴纸

- **花字库**：仓库内置 1000 套花字排版模板与装饰笔画，按口播词字数、语义匹配套用，同一成片内不重复使用同一套排版。
- **语义配置**：`assets/flower/templates.json` 定义价格、招牌、食材等语义对应的形状、配色、字体与字号。
- **贴纸库**：内置 96 个贴纸文件；安装脚本额外下载 1500 张扩展贴纸库，按中文名、语义标签、口语别名与分类检索。
- **避让规则**：通过 YuNet 人脸检测（缺失时回退 Haar 级联）确保花字、贴纸不遮挡人脸；装饰元素之间做重叠避让。
- **模板库**：`editroom/templatelib.py` 支持接入外部「花字 + 贴纸」成套模板库，目录不存在时自动跳过。

### 6. AI 能力

- **云端大模型**：通过 OpenAI 兼容接口完成花字选词、贴纸选择、字幕纠错与排版决策，接口地址、密钥、模型名由用户在软件内配置。
- **多模态视觉分析**：把关键帧交给多模态模型，判断花字与贴纸的推荐落点与避让要求；本地人脸检测做二次兜底。
- **本地规划器**：可辅助剪辑与包装，不替代最终字幕核对。
- **Magic 功能**：一句话生成剪辑方案；时间线为空时执行自动成片，已有内容时只做改进（LocalImprover），保留用户已排顺序与音乐。
- **MagicShow**：自动成片的分阶段可视化演出，支持暂停、继续、立即完成与取消。
- **MCP 服务**：`python -m editroom.mcp_server` 启动 stdio MCP 服务，供外部 AI 工具操作当前工程。

---

## 环境要求

| 项目 | 要求 |
|---|---|
| 操作系统 | Windows 10 / 11 64 位 |
| Python | 3.10 及以上（推荐 3.12），安装时勾选 `Add python.exe to PATH` |
| 网络 | 首次安装需要访问 GitHub、PyPI、GitHub Releases、gyan.dev |
| 磁盘空间 | 建议预留 8 GB 以上 |
| FFmpeg | 无需手动安装，`install.bat` 会自动准备 |

Python 依赖见 [requirements.txt](requirements.txt)：

- `PySide6>=6.8,<7`
- `opencv-python>=4.10,<5`（固定在 4.x：OpenCV 5 移除了级联分类器）
- `faster-whisper>=1.2`
- `av>=16,<17`（固定在 16，避免新版 PyAV 导致转写参数报错）
- `onnxruntime>=1.17`
- `Pillow>=10`（字幕字号测量与图片处理）
- `zhconv>=1.4`（繁简转换）
- `rapidocr-onnxruntime>=1.4`（本地 OCR 字幕交叉校对）

---

## 快速开始

### 1. 获取代码

```powershell
git clone https://github.com/juebai-aigc/zidongjianjkaiyuanmacgaiwin.git
```

也可以在 GitHub 页面点击 `Code → Download ZIP` 后解压。

### 2. 一键安装

进入项目目录，双击运行 `install.bat`。看到以下提示即表示安装完成：

```text
Editroom Windows Core is ready. Run start.bat to launch it.
```

### 3. 启动软件

双击 `start.bat` 启动程序。

---

## 安装脚本做了什么

`install.bat` 会调用 `tools/setup_assets.py`，按以下顺序准备运行环境：

1. 检测 Python，创建独立虚拟环境 `.venv`。
2. 升级 pip 并安装 `requirements.txt` 依赖。
3. 检查 PySide6 能否正常导入。
4. 下载 FFmpeg 与 FFprobe 到 `bin/`：
   - 使用 HTTPS 下载；
   - 下载 `.sha256` 校验文件并核对哈希；
   - 解压后验证两个可执行文件都能正常运行。
5. 从项目 GitHub Releases 下载扩展贴纸库并解压到 `assets/library/stickers/`，随后逐条校验 `metadata/catalog.json` 引用的文件是否存在。
6. 从项目 GitHub Releases 下载模型包，分别解压到：
   - `assets/models/`：YuNet 人脸检测模型等；
   - `assets/models/faster-whisper-small/`：本地语音识别模型。
7. 任意步骤失败都会输出失败原因并以非零状态码退出，不会虚假提示成功。

其他特性：

- 重复运行 `install.bat` 或 `tools\setup_assets.py` 时，已完成的资源通过标记文件跳过下载。
- 下载使用临时文件，失败自动清理，不会留下半成品。
- 解压前校验压缩包内路径，拦截 `..`、绝对路径、盘符等不安全路径。
- 若需使用自定义 FFmpeg 下载源，可设置环境变量 `EDITROOM_FFMPEG_URL` 与 `EDITROOM_FFMPEG_SHA256`。

---

## 使用说明

1. 启动软件后，将视频、音频素材拖入素材库或时间线。
2. 在时间线上完成剪辑、转场、调色、字幕等操作，右侧检查器可调整选中片段参数。
3. 使用「导出」选择输出格式、编码、分辨率、码率与导出位置；默认优先使用 GPU，失败自动回退 CPU。
4. 使用自动成片 / 交付功能时：
   - 单条素材会生成一条独立成片；
   - 可批量选择整库素材，按条输出到指定目录；
   - 成片完成后自动执行交付自检，失败项会记录在结果说明中。
5. 自动成片前须在设置中配置自己的 AI 接口地址、API Key 与模型名。

> 界面与交互尽量对齐原 macOS 版本的设计与操作习惯，包括时间线配色、淡入淡出样式、素材库两列网格、检查器参数行样式、Magic 弹出面板等。

---

## AI 接口配置

- 在软件设置中填写 OpenAI 兼容接口的 `base_url`、`api_key`、`model`。
- 默认模型与请求格式见 `editroom/writer.py`、`editroom/vision.py`、`editroom/magic.py`。
- 配置只保存在本机，不会写入仓库或随工程提交。
- 字幕复核会发送字幕和门店事实给所配置的服务。接口不可用、漏句、未确认或金额校验冲突时，该条自动成片停止，请核实后重试。
- 如需接入自定义视觉模型，确保接口支持带图片的 OpenAI 兼容多模态请求。

---

## 素材与授权说明

| 素材 | 位置 | 来源 / 授权 |
|---|---|---|
| 自研「剪字原生」字体 | `assets/library/fonts/cth01–cth20.ttf`、`selfcut/` | 项目自研字体，已获作者授权随仓库发布 |
| 开源字体 | `assets/library/fonts/`、`assets/fonts/` | 站酷系列、马善政、龙藏、霞鹜文楷、思源黑体、刘建毛草、志莽行书等，遵循各自开源许可 |
| 花字库 | `assets/library/flowers/` | 1000 套排版模板与装饰笔画，随仓库发布 |
| 内置贴纸 | `assets/stickers/` | Twemoji（CC-BY 4.0）与自绘，来源记录在 `assets/stickers/index.json` |
| 配乐 | `assets/library/music/` | 20 首 OpenGameArt 标注 CC0 1.0 的曲目，来源与授权记录在 `index.json` |
| 扩展贴纸库（安装时下载） | `assets/library/stickers/` | 来自项目 GitHub Releases 资源包，授权信息以资源包内 `metadata` 说明为准；公开再分发前请先核对 |
| 人脸与语音模型（安装时下载） | `assets/models/` | 来自项目 GitHub Releases 资源包，遵循各模型上游许可 |
| FFmpeg（安装时下载） | `bin/` | gyan.dev essentials 构建，许可与分发条款遵循其上游说明 |

说明：

- 商用素材库 `commercial_assets`、外部模板库、门店档案 `assets/stores` 属于可选外部资源，不存在时程序自动跳过对应功能，不影响基础使用。
- 仓库内不包含任何视频素材、生成成片或私人配置。

---

## 项目结构

```text
.
├─ install.bat                 # 一键安装：虚拟环境、依赖、FFmpeg、资源
├─ start.bat                   # 启动程序
├─ main.py                     # 程序入口
├─ requirements.txt            # Python 依赖
├─ tools/
│  └─ setup_assets.py          # 下载与校验运行资源
├─ editroom/
│  ├─ app.py                   # 主窗口与应用外壳
│  ├─ model.py                 # 工程数据模型
│  ├─ timeline.py              # 多轨时间线
│  ├─ inspector.py             # 检查器
│  ├─ media.py / thumbs.py / waveform.py / filmstrip.py
│  ├─ analysis.py / aesthetics.py / beats.py / auto.py / improve.py
│  ├─ magic.py / magicshow.py / actions.py
│  ├─ render.py / export.py    # FFmpeg 渲染与导出
│  ├─ captions.py / transcripts.py / ocr.py / proofread.py / store.py
│  ├─ delivery.py / delivery_job.py / packaging.py
│  ├─ flowerlib.py / stickerlib.py / templatelib.py / commercial.py
│  ├─ writer.py / vision.py    # 云端文本与多模态模型调用
│  ├─ mcp_server.py / bridge.py # MCP 与外部 AI 工具接入
│  ├─ theme.py / icons.py / shortcuts.py / workspace.py
│  └─ updates.py / project_io.py
├─ assets/
│  ├─ flower/                  # 花字语义配置
│  ├─ decorations/             # 装饰元素
│  ├─ stickers/                # 内置贴纸与索引
│  ├─ fonts/                   # 花字用开源字体
│  ├─ stores/                  # 门店档案（本地私有，未入库）
│  ├─ models/                  # 模型（安装时下载，未入库）
│  └─ library/
│     ├─ flowers/              # 1000 套花字模板与装饰
│     ├─ fonts/                # 字幕与花字字体及索引
│     ├─ music/                # 20 首 CC0 配乐及索引
│     └─ stickers/             # 扩展贴纸库（安装时下载，未入库）
├─ tests/                      # 单元测试
├─ docs/
│  └─ ARCHITECTURE.md          # 架构说明：模块职责、自动成片数据流、资源路径、扩展指引
├─ RELEASE_NOTES.md            # 安装包发布说明
└─ README.md                   # 项目说明
```

---

## 架构说明

整体分为八层：入口与外壳、工程模型与持久化、媒体与预览、剪辑分析与智能操作、字幕与口播理解、自动包装与成片交付、渲染与导出、外部接入与运维。

自动成片主流程：

```text
口播视频 → 媒体探测 → 语音转写（本地 faster-whisper）
        → 错字纠正 + OCR 交叉校验
        → AI 规划（文本模型选词 + 多模态模型定落点）
        → 包装构建（字幕、花字、贴纸、水印、配乐、人脸避让）
        → FFmpeg 导出（GPU 优先，失败回退 CPU）
        → 交付自检（画布、码率、时长、响度、花字、字幕、贴纸、BGM 等）
```

各模块职责、资源读取路径、AI 回退策略与扩展方式详见 [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)。

---

## 常见问题

| 现象 | 处理方式 |
|---|---|
| 提示 `Python 3.10 or newer is required` | 安装 Python 3.10+ 并勾选 `Add python.exe to PATH`，重新运行 `install.bat` |
| 依赖安装失败 | 检查网络与 PyPI 访问，确认磁盘空间后重新运行 `install.bat` |
| FFmpeg 下载或校验失败 | 检查 gyan.dev 连通性；必要时设置 `EDITROOM_FFMPEG_URL` 与 `EDITROOM_FFMPEG_SHA256` 后重试 |
| GitHub Releases 资源下载失败 | 检查GitHub Releases 连通性，重新运行 `install.bat` 或 `.venv\Scripts\python.exe tools\setup_assets.py` |
| 启动提示 `Please run install.bat first` | 先完整执行 `install.bat` |
| 安装中途断开 | 直接重新运行 `install.bat`，已完成资源会跳过 |
| 自动转写无法使用 | 确认已安装 faster-whisper 与本地模型目录，或直接导入 SRT / VTT 字幕 |
| 无网络时 AI 功能不可用 | 属正常现象，程序会回退到本地规则完成剪辑与导出 |

---

## 已验证范围

本次发布在 Windows 64 位、Python 3.12.10 环境中完成了以下验证：

- 69 个 Python 文件语法编译检查通过。
- 真实执行 `install.bat`：虚拟环境创建、依赖安装、FFmpeg 下载校验、1517 个贴纸文件与模型下载解压全部成功。
- 重复执行资源安装脚本时全部跳过下载并正常退出。
- 运行时验证：30 款字体注册、1000 套花字索引与模板加载、花字实际渲染出 PNG、1500 张贴纸入库、配乐索引命中、YuNet 人脸模型加载、本地 faster-whisper 模型加载。
- 主程序离屏启动保持运行，无崩溃。
- **从 GitHub 下载仓库 ZIP 到全新目录复测**：在该目录重新执行 `install.bat` 成功，运行时资源加载验证全部通过，主程序离屏启动 10 秒保持运行。
- **两条真实探店样片出片测试**：第一条 19.1 秒、验收 16/16；第二条 19.9 秒、验收 14/16（未通过「花字 4–6 个」「字幕无可疑句」）。
- 敏感信息扫描未发现 API Key、本机管理员路径或云服务密钥。

未验证或需注意：

- 尚未在第二台物理电脑上重复执行完整安装。
- 图形界面仅做离屏启动验证，未逐项人工点选测试。
- 未生成示例视频。

---

## 更新记录

当前版本更新内容、安装包说明与已知限制见 [RELEASE_NOTES.md](RELEASE_NOTES.md)。
