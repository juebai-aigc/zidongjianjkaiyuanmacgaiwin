# Editroom Windows 架构说明

## 资源安装更新（assets-v1）

贴纸和模型优先读取 `offline_assets` 中的原始 ZIP，缺包时从 [GitHub Releases](https://github.com/juebai-aigc/zidongjianjkaiyuanmacgaiwin/releases/tag/assets-v1) 下载，按源码固定摘要校验。详见[安装指引](../README.md)。


本文档说明 Windows 自动剪辑版的整体架构、模块职责、自动成片数据流、资源加载方式与扩展点，方便二次开发与问题定位。

- 仓库：https://github.com/juebai-aigc/zidongjianjkaiyuanmacgaiwin
- 相关文档：[README](../README.md) · [安装包发布说明](../RELEASE_NOTES.md)

---

## 1. 总体分层

```text
┌──────────────────────────────────────────────────────────────┐
│ 入口与外壳层                                                  │
│ main.py / start.bat / app.py / workspace.py / theme.py       │
│ icons.py / shortcuts.py / timeline.py / inspector.py         │
├──────────────────────────────────────────────────────────────┤
│ 工程模型与持久化                                              │
│ model.py / project_io.py / store.py                          │
├──────────────────────────────────────────────────────────────┤
│ 媒体与预览                                                    │
│ media.py / thumbs.py / waveform.py / filmstrip.py / meters.py│
├──────────────────────────────────────────────────────────────┤
│ 剪辑分析与智能操作                                            │
│ analysis.py / aesthetics.py / beats.py / auto.py / improve.py│
│ magic.py / magicshow.py / actions.py                         │
├──────────────────────────────────────────────────────────────┤
│ 字幕与口播理解                                                │
│ captions.py / transcripts.py / proofread.py                  │
│ ocr.py / ocr_job.py / ocr_local.py                           │
├──────────────────────────────────────────────────────────────┤
│ 自动包装与成片交付                                            │
│ delivery.py / delivery_job.py / packaging.py                 │
│ flowerlib.py / stickerlib.py / templatelib.py / commercial.py│
│ writer.py / vision.py                                        │
├──────────────────────────────────────────────────────────────┤
│ 渲染与导出                                                    │
│ render.py / export.py / effects.py                           │
├──────────────────────────────────────────────────────────────┤
│ 外部接入与运维                                                │
│ mcp_server.py / bridge.py / updates.py                       │
└──────────────────────────────────────────────────────────────┘
```

设计原则：

- 编辑动作以工程数据模型为核心，界面、本地规划器与 MCP 工具共用同一套操作。
- 自动成片走独立子进程，避免语音识别、绘制与渲染阻塞界面线程。
- 自动成片必须通过 AI 逐句字幕核对，失败时停止当前视频的导出。
- 大体积资源与私人配置不进入 Git，安装时按需下载到程序读取路径。

---

## 2. 模块职责

### 2.1 入口与界面外壳

| 模块 | 职责 |
|---|---|
| `main.py` | 程序入口，调用 `editroom.app.run()` |
| `editroom/app.py` | 主窗口、菜单、面板、后台任务线程（导出、批量出片、缩略图、波形） |
| `editroom/workspace.py` | 多文档标签管理 |
| `editroom/timeline.py` | 多轨时间线：缩放、吸附、拖拽、裁剪、转场、素材配色 |
| `editroom/inspector.py` | 检查器：查看并编辑片段/轨道参数 |
| `editroom/theme.py` | 多套配色主题与样式表，支持跟随系统 |
| `editroom/icons.py` | 自绘线性图标 |
| `editroom/shortcuts.py` | 快捷键表与用户自定义 |

### 2.2 工程模型与持久化

| 模块 | 职责 |
|---|---|
| `editroom/model.py` | 工程、轨道、片段、字幕块、导出设置等核心数据模型 |
| `editroom/project_io.py` | 工程 JSON 保存/加载，媒体使用相对路径 |
| `editroom/store.py` | 门店档案：店名、地址、菜名、卖点等事实与专有名词 |

### 2.3 媒体与预览

| 模块 | 职责 |
|---|---|
| `editroom/media.py` | 基于 FFprobe 的媒体探测与导入 |
| `editroom/thumbs.py` | 素材库缩略图 |
| `editroom/waveform.py` | 音频波形峰值 |
| `editroom/filmstrip.py` | 时间线胶片条抽帧（在 UI 线程外生成） |
| `editroom/meters.py` | 轨道与输出电平表 |

### 2.4 分析与智能剪辑

| 模块 | 职责 |
|---|---|
| `editroom/analysis.py` | 画面亮度、对焦、运动、色彩随时间分析 |
| `editroom/aesthetics.py` | 画面美学评分（可选外部模型） |
| `editroom/beats.py` | 节拍检测与卡点剪辑 |
| `editroom/auto.py` | 整段自动剪辑：挑选最佳片段并按节拍剪切 |
| `editroom/improve.py` | LocalImprover：在已有时间线上做改进，保留用户顺序与音乐 |
| `editroom/magic.py` | 本地离线规划器：一句话生成编辑动作；可调用云端规划 |
| `editroom/magicshow.py` | 自动成片的分阶段可视化演出，支持暂停、继续、立即完成、取消 |
| `editroom/actions.py` | 统一编辑动作，供 Magic 与 MCP 共用 |

### 2.5 字幕与口播理解

| 模块 | 职责 |
|---|---|
| `editroom/captions.py` | 字幕解析、导出、分句排版、烧录；语音转写入口 |
| `editroom/transcripts.py` | 本地 faster-whisper 转写、句间停顿与逐词时间戳、结果缓存 |
| `editroom/proofread.py` | 口播同音字、店名、菜名错字纠正 |
| `editroom/ocr.py` | 本地 OCR 读取画面已烧录字幕，与语音识别结果交叉校对 |
| `editroom/ocr_job.py` | OCR 独立子进程，避免主进程初始化卡死 |
| `editroom/ocr_local.py` | RapidOCR（ONNX Runtime CPU）适配 |

### 2.6 自动包装与成片交付

| 模块 | 职责 |
|---|---|
| `editroom/delivery.py` | 交付链路核心：素材 → 包装工程 → 导出 → 交付自检 |
| `editroom/delivery_job.py` | 批量交付命令行入口，由界面以子进程方式启动 |
| `editroom/packaging.py` | 水印、贴纸、花字、配乐、字体注册、垫底配乐生成 |
| `editroom/flowerlib.py` | 1000 套花字库渲染：多字槽排版 + 矢量装饰 |
| `editroom/stickerlib.py` | 扩展贴纸库检索：中文名、语义标签、口语别名、分类 |
| `editroom/templatelib.py` | 外部成套「花字 + 贴纸」模板库接入 |
| `editroom/commercial.py` | 外部商用素材库接入（字体、贴纸、配乐） |
| `editroom/writer.py` | OpenAI 兼容文本模型：花字选词、贴纸选择、字幕纠错与方案生成 |
| `editroom/vision.py` | 多模态模型：关键帧分析、花字/贴纸落点、避让要求 |

### 2.7 渲染与导出

| 模块 | 职责 |
|---|---|
| `editroom/render.py` | FFmpeg 多轨合成、转场、调色、混音；二进制查找与硬件编码探测 |
| `editroom/export.py` | 导出设置、分段并行渲染、GPU 优先与 CPU 回退、FCPXML 输出 |
| `editroom/effects.py` | 片段效果 |

### 2.8 外部接入与运维

| 模块 | 职责 |
|---|---|
| `editroom/mcp_server.py` | stdio MCP 服务：`python -m editroom.mcp_server` |
| `editroom/bridge.py` | MCP 桥接：外部 AI 工具操作当前工程 |
| `editroom/updates.py` | 在线更新检查与版本比较 |

---

## 3. 自动成片数据流

```text
口播视频
   │
   ▼
[媒体探测] media.probe_media
   │
   ▼
[语音转写] transcripts / captions.transcribe
   │  · 优先使用本地 assets/models/faster-whisper-small
   │  · 注入门店档案专有名词热词
   ▼
[字幕校对] proofread + OCR 交叉校验（ocr_job 子进程）
   │  · 同音字、菜名、店名纠错
   │  · 可疑句标记
   ▼
[AI 规划] writer（文本模型）+ vision（多模态模型）
   │  · 花字选词、样式、颜色
   │  · 贴纸选择、落点与避让要求
   │  · 包装规划可以回退，字幕复核不可跳过
   ▼
[包装构建] delivery.build + packaging + flowerlib + stickerlib
   │  · 台词字幕与艺术字
   │  · 花字、贴纸、装饰、左上角水印
   │  · 人脸检测避让（YuNet，回退 Haar）
   │  · 配乐垫底、侧链闪避、结尾收束
   ▼
[成片导出] export.export_media
   │  · 默认 GPU 优先，失败自动回退 CPU
   │  · 分段并行渲染
   ▼
[交付自检] delivery.check_delivery
   │  · 画布、帧率、码率、时长、音频、响度、峰值
   │  · 花字、字幕、贴纸、BGM、遮挡检查
   ▼
成片文件 + 自检报告
```

批量交付由 `delivery_job.py` 逐条处理，每条素材独立生成一个成片文件，界面通过读取子进程输出显示进度。

---

## 4. 资源加载与路径约定

| 资源 | 代码读取路径 | 来源 |
|---|---|---|
| 花字语义配置 | `assets/flower/templates.json` | 仓库内置 |
| 花字库 | `assets/library/flowers/index.json`、`templates/`、`decor/` | 仓库内置（1000 套） |
| 字幕/花字字体 | `assets/library/fonts/index.json` 与字体文件 | 仓库内置（含 20 款自研字体） |
| 花字专用字体 | `assets/fonts/` | 仓库内置 |
| 内置贴纸 | `assets/stickers/index.json` 与图片 | 仓库内置 |
| 扩展贴纸库 | `assets/library/stickers/metadata/catalog.json` | 优先读取 `offline_assets`，缺包时从 GitHub Releases 下载 |
| 配乐 | `assets/library/music/index.json` 与音频 | 仓库内置（20 首 CC0） |
| 人脸模型 | `assets/models/face_detection_yunet_2023mar.onnx` | 优先读取 `offline_assets`，缺包时从 GitHub Releases 下载 |
| 本地语音模型 | `assets/models/faster-whisper-small/` | 优先读取 `offline_assets`，缺包时从 GitHub Releases 下载 |
| FFmpeg / FFprobe | `bin/ffmpeg.exe`、`bin/ffprobe.exe` | 安装脚本下载并校验 |
| 门店档案 | `assets/stores/*.json` | 本地私有，未入库，缺失自动跳过 |
| 商用素材库 | `commercial_assets/` | 可选外部目录，缺失自动跳过 |
| 外部模板库 | 由模板库接入层查找 | 可选外部目录，缺失自动跳过 |

路径解析统一以 `editroom/` 所在目录的上一级为项目根目录，不依赖固定盘符；贴纸库可通过环境变量 `EDITROOM_STICKER_LIB` 覆盖。

---

## 5. AI 调用与回退策略

- **文本模型**：`writer.py` 使用 OpenAI 兼容接口，接口地址、密钥、模型名来自软件设置，不写入仓库。
- **视觉模型**：`vision.py` 将关键帧与口播文本发给多模态模型，获取花字/贴纸落点与避让建议；本地人脸检测做二次兜底。
- **重试与截断处理**：模型返回被截断时尝试提取已完成的 JSON 片段；格式不合法时自动重试并放宽 token 上限。
- **本地回退**：本地关键词与锚点算法可辅助包装；字幕复核缺失、漏句或金额冲突时不导出。
- **OCR 隔离**：OCR 在独立子进程执行并设置超时，卡住或失败时跳过字幕校准，不拖慢出片。
- **隐私**：密钥只保存在本机设置中；仓库、工程文件、日志均不包含密钥。

---

## 6. 安装与发布架构

```text
GitHub 仓库
  ├─ 源码 editroom/、main.py、tests/
  ├─ 脚本 install.bat、start.bat、tools/setup_assets.py
  ├─ 内置资源 assets/（花字、字体、内置贴纸、配乐、装饰）
  └─ 文档 README.md、RELEASE_NOTES.md、docs/
          │
          │ 用户运行 install.bat
          ▼
本地环境
  ├─ .venv/                       Python 依赖
  ├─ bin/                         FFmpeg、FFprobe（SHA256 校验）
  ├─ assets/library/stickers/     扩展贴纸库（1500 张）
  └─ assets/models/               YuNet 与 faster-whisper-small
```

- `.gitignore` 排除虚拟环境、FFmpeg、扩展贴纸库、模型、门店档案与运行标记，避免把大文件和私有数据提交进仓库。
- `setup_assets.py` 以「URL + 包内前缀」写入标记文件，重复运行可跳过已完成下载。
- 下载与解压均做完整性校验：FFmpeg 校验 SHA256 并验证可执行；贴纸库校验 `catalog.json` 引用文件；模型校验必要文件存在。
- 任意步骤失败以非零状态码退出并打印原因。

---

## 7. 测试与验证

- `tests/` 包含模型、渲染、字幕、效果、主题、时间线、工作区、快捷键、更新检查等单元测试。
- 发布前验证覆盖：全量 Python 语法编译、夹具安装测试、真实安装流程、运行时资源加载、离屏启动与敏感信息扫描。
- 验证范围与已知限制见 [RELEASE_NOTES.md](../RELEASE_NOTES.md)。

---

## 8. 扩展指引

| 需求 | 修改位置 |
|---|---|
| 新增花字模板 | 在 `assets/library/flowers/templates/` 添加模板 JSON 并更新 `index.json` |
| 新增花字语义样式 | 修改 `assets/flower/templates.json` |
| 新增字体 | 放入 `assets/library/fonts/` 并更新 `index.json` |
| 新增内置贴纸 | 放入 `assets/stickers/` 对应分类并更新 `index.json` |
| 新增配乐 | 放入 `assets/library/music/` 并更新 `index.json`（记录来源与授权） |
| 新增编辑动作 | 在 `actions.py` 中实现，Magic 与 MCP 自动复用 |
| 新增 MCP 工具 | 在 `mcp_server.py` 注册 |
| 调整 AI 提示词 | 修改 `writer.py` / `vision.py` 中的提示与解析逻辑 |
| 调整交付自检项 | 修改 `delivery.check_delivery` |
