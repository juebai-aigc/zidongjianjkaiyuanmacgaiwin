# Windows 自动剪辑版 安装包发布说明

## v0.2.0 轻量版（2026-12-26）

- 自动成片按口播与停顿收尾，保护尾音，减少贴纸动效偏移。逐帧检查镜头边界，优先修复有相邻画面余量的短镜；导出后检出不足 0.35 秒的突切片段时阻止自动学习。仍需人工观看运动密集、原片自带快速切换的镜头。
- 在剪辑偏好飞轮中按行业记录「闪切」返工反馈，后续短镜检查范围从 1 秒扩至 1.2 秒；对应节奏或镜头反馈满意后恢复默认。
- 优化店名、金额和词组断行，逐句复核字幕；补充餐饮词与正常叠词识别。
- 设置中新增剪辑偏好飞轮。内置 11 个行业，支持依据复核口播发现新行业，自动验收通过后本机建档；可关联样片记录满意、返工或退回。
- 已安装上一版并备齐资源：退出程序，备份旧目录，解压 [轻量升级包](https://github.com/juebai-aigc/zidongjianjkaiyuanmacgaiwin/releases/tag/v0.2.0) 至原程序根目录，合并同名文件夹并覆盖同名文件，运行 `start.bat`。勿删除已有资源和环境。
- **新电脑请下载 [Setup.zip 联网安装包](https://github.com/juebai-aigc/zidongjianjkaiyuanmacgaiwin/releases/download/v0.2.0/Editroom-Windows-v0.2.0-Setup.zip)，不要只下载 Lite.zip。** 安装 Python 3.12 x64，完整解压后双击 `install.bat`，安装成功后双击 `start.bat`。包内有 30 款字体、1000 套花字和 95 张基础贴纸；1500 张扩展贴纸、模型、FFmpeg 和依赖由脚本联网安装。详见[部署指南](README.md)。

### 当前发布内容与边界

- **程序基线**：[v0.2.0 源码 ee77db6](https://github.com/juebai-aigc/zidongjianjkaiyuanmacgaiwin/commit/ee77db60cf80120701287974f03cd0f129c4519f)。后续说明修订不改变这个版本的程序和升级包。
- **轻量升级包**：[Editroom-Windows-v0.2.0-Lite.zip](https://github.com/juebai-aigc/zidongjianjkaiyuanmacgaiwin/releases/download/v0.2.0/Editroom-Windows-v0.2.0-Lite.zip)，334,762 字节，SHA-256：`87cba97ef850366be39eb90b4fc613c7cf1985d8f835633df72653fe2560c898`。
- **首次安装**：[完整源码](https://github.com/juebai-aigc/zidongjianjkaiyuanmacgaiwin/archive/refs/heads/main.zip) 含基础素材；[assets-v1](https://github.com/juebai-aigc/zidongjianjkaiyuanmacgaiwin/releases/tag/assets-v1) 提供扩展贴纸和模型等资源，FFmpeg 由安装脚本从 gyan.dev 另行获取。自动成片需自行配置 AI 接口。
- **本机数据**：发行包不包含私人 API 配置、`%APPDATA%\Editroom\preferences.json` 本机飞轮档案、原始素材、回归样片、内部 SOP 或虚拟环境。升级前请另行备份个人数据。
- **如何反馈**：在「文件 → 设置 → 剪辑偏好飞轮」选行业、关联样片并记录结果。自动通过记 1 分，人工满意 4 分，返工或退回 0 分。分行业调整候选排序，不重新训练模型。AI 字幕核对失败不导出；导出后自检失败则保留文件供复核，不自动记为正例。
- **验证与已知问题**：轻量包完整性、包内 Python 语法及 21 项闪帧与飞轮专项检查通过。最近一次全量运行中，两个短镜失败项修正后已通过专项复测；字幕导出对话框默认勾选状态的测试仍未通过。修正后尚未完成全量复测和五条样片重导复检。
- **当前没有 EXE 安装包**：本项目发布方式是 GitHub 源码 ZIP + `install.bat`，以及给已有环境使用的轻量升级 ZIP。

---

## 历史记录：资源安装更新（assets-v1）

以下为原版安装和测试记录，不代表 v0.2.0 的回归结果。

贴纸和模型优先读取 `offline_assets` 中的原始 ZIP，缺包时从 [GitHub Releases](https://github.com/juebai-aigc/zidongjianjkaiyuanmacgaiwin/releases/tag/assets-v1) 下载，按源码固定摘要校验。详见[安装指引](README.md)。


- **原版发布提交**：`8edfe78`。新安装请使用[最新 main 源码](https://github.com/juebai-aigc/zidongjianjkaiyuanmacgaiwin/archive/refs/heads/main.zip)，不要使用资源标签附带的旧源码快照。
- **发布日期**：2026-12-24
- **适用系统**：Windows 10 / Windows 11（64 位）
- **仓库地址**：https://github.com/juebai-aigc/zidongjianjkaiyuanmacgaiwin
- **分支**：`main`
- **已验证环境**：Windows 64 位、Python 3.12.10

---

## 一、安装包说明

本安装包不是单个离线 `.exe`，而是「仓库源码 + BAT 一键安装脚本」的交付方式：

- 程序代码、花字库、字体、内置贴纸、配乐等随 GitHub 仓库一起发布。
- FFmpeg、扩展贴纸库、人脸模型、语音识别模型由 `install.bat` 在首次安装时自动下载并放到程序实际读取的目录。
- 仓库不包含任何个人 API 密钥、中转站配置、门店私有档案或本机绝对路径。

---

## 二、环境要求

| 项目 | 要求 |
|---|---|
| 操作系统 | Windows 10 / 11 64 位 |
| Python | 3.10 及以上（推荐 3.12），安装时勾选 `Add python.exe to PATH` |
| 网络 | 首次安装需访问 PyPI 和 gyan.dev（FFmpeg）；缺少离线资源包时还需访问 GitHub Releases |
| 磁盘空间 | 项目盘和系统临时目录合计建议预留至少 10 GB，素材和导出另计 |
| 其他 | 无需单独安装 FFmpeg，安装脚本会自动准备 |

---

## 三、安装步骤

1. 下载或克隆仓库：

   ```powershell
   git clone https://github.com/juebai-aigc/zidongjianjkaiyuanmacgaiwin.git
   ```

   也可以在 GitHub 页面点击 `Code → Download ZIP` 后解压。

2. 进入项目目录，双击运行 `install.bat`。

   脚本会依次完成：
   - 检测 Python 并创建独立虚拟环境 `.venv`；
   - 升级 pip 并安装 `requirements.txt` 中的依赖；
   - 执行 `pip check`，并验证界面、媒体处理、语音识别、OCR 和字幕处理模块能否导入；
   - 下载并校验 FFmpeg、FFprobe；
   - 优先读取 `offline_assets` 中的贴纸和模型包，仅从 GitHub Releases 下载缺少的包，校验 SHA256 后解压；
   - 校验资源完整性后输出 `Editroom Windows Core is ready.`。

3. 安装完成后，双击 `start.bat` 启动程序。

4. 如需使用 AI 花字、贴纸、字幕纠错等联网能力，在程序设置中填写自己的 OpenAI 兼容接口地址、API Key 与模型名；不填写时程序自动使用本地规则，不影响基础剪辑与导出。

---

## 四、安装脚本会自动准备的内容

| 资源 | 安装后位置 | 数量 / 说明 |
|---|---|---|
| FFmpeg / FFprobe | `bin/ffmpeg.exe`、`bin/ffprobe.exe` | 来自 gyan.dev essentials 构建，下载时做 SHA256 校验并验证可执行 |
| 扩展贴纸库 | `assets/library/stickers/` | 1500 张贴纸及 `metadata/catalog.json`，解压后逐条校验文件存在 |
| 人脸检测模型 | `assets/models/face_detection_yunet_2023mar.onnx` 等 | YuNet 模型，供花字、贴纸避让人脸使用 |
| 本地语音识别模型 | `assets/models/faster-whisper-small/` | `model.bin`、`config.json`、`tokenizer.json`、`vocabulary.txt` |
| Python 依赖 | `.venv/` | PySide6、OpenCV 4.x、faster-whisper、PyAV 16.x、onnxruntime |

安装脚本支持重复运行：已完成的资源会通过标记文件跳过下载，不会每次重装都重新下载大文件。

---

## 五、随仓库内置的资源

| 资源 | 位置 | 数量 / 说明 |
|---|---|---|
| 花字库 | `assets/library/flowers/` | 1000 套排版模板、装饰笔画及索引 |
| 花字语义配置 | `assets/flower/templates.json` | 语义到样式、配色、字体的映射 |
| 自研「剪字原生」字体 | `assets/library/fonts/selfcut/`、`cth01–cth20.ttf` | 20 款，字幕与花字使用 |
| 开源字体 | `assets/library/fonts/`、`assets/fonts/` | 站酷系列、马善政、龙藏、霞鹜文楷、思源黑体等 |
| 内置贴纸 | `assets/stickers/` | 96 个文件（Twemoji CC-BY 4.0 与自绘），含 `index.json` |
| 配乐 | `assets/library/music/` | 20 首 CC0 1.0 曲目及索引，来源记录在 `index.json` |
| 装饰元素 | `assets/decorations/` | 箭头、云朵、线框、星芒等 PNG |
| 字幕排版参考 | `assets/library/caption_styles.json` | 字幕描边、阴影、字距等参数 |

---

## 六、本次更新内容（相对 `fa5a4a1`）

- 修复贴纸库下载后程序识别不到的问题：按 GitHub Releases 压缩包实际目录映射到 `assets/library/stickers`，1500 张贴纸可被贴纸检索模块读取。
- 内置贴纸（96 个文件）纳入仓库，保证其他电脑无需额外下载即可使用内置贴纸与模型贴纸名单。
- 移除与现有花字索引格式不兼容的 GitHub Releases 花字包解压逻辑，避免覆盖仓库自带的 1000 套花字库。
- 不再解压缺少程序索引的 GitHub Releases 音频包，改为将 20 首 CC0 配乐及 `index.json` 纳入仓库。
- 新增本地 faster-whisper 模型下载与接入：存在本地模型时优先使用，缺失时仍按原逻辑回退。
- 安装脚本增强：下载完整性校验、临时文件清理、压缩包路径穿越拦截、FFmpeg SHA256 校验、可执行验证、重复运行跳过下载、贴纸索引完整性检查。
- `requirements.txt` 补全运行所需依赖：新增 `Pillow`、`zhconv`、`rapidocr-onnxruntime`，并将 OpenCV 统一为 `opencv-python>=4.10,<5`，避免 OpenCV 5 移除级联分类器以及缺少 Pillow 导致出片失败。
- `install.bat` 增加 Python 缺失提示与 PySide6 导入检查，失败时明确报错退出。

---

## 七、本次发布前的实际验证

以下项目均已在发布副本中实际执行并通过：

- 全部 69 个 Python 文件语法编译检查通过。
- 真实运行 `install.bat`：创建虚拟环境、安装依赖、下载并解压 1517 个贴纸文件与模型、下载 FFmpeg，全流程成功。
- 重复运行资源安装脚本：全部跳过下载并正常退出。
- 运行时资源加载检查：
  - 30 款字体注册成功，默认字幕字体为思源黑体；
  - 1000 套花字索引与模板加载成功，并实际渲染出花字 PNG；
  - 贴纸检索模块读取 1500 张贴纸、10 个分类；
  - 贴纸总表识别 1720 个名称，模型可选贴纸名单 90 个；
  - 配乐索引命中并返回存在的音频文件；
  - YuNet 人脸模型可创建检测器；
  - 本地 faster-whisper-small 模型可正常加载；
  - 主程序离屏启动保持运行，无崩溃。
- **GitHub 全新下载复测**：从 GitHub 下载仓库 ZIP 到全新目录，重新执行 `install.bat` 成功，运行时资源加载验证全部通过，主程序离屏启动 10 秒保持运行。
- **两条真实样片出片测试**（全新安装目录）：
  - 尹三顺自助烤肉屋样片：19.1 秒、16 个镜头、10 条字幕、4 个花字、2 张贴纸、1 段配乐，验收 16/16；
  - 艾克斯健身房样片：19.9 秒、15 个镜头、15 条字幕、0 个花字、1 张贴纸、1 段配乐，验收 14/16，未通过项为「花字 4–6 个」「字幕无可疑句」。
- 敏感信息扫描：未发现 API Key、本机管理员路径、云服务密钥等；个人 API 配置与门店私有档案未提交。

---

## 八、已知说明与限制

- 本次验证在开发机及全新解压目录中完成，未在第二台物理电脑上重复执行完整安装。
- 图形界面只做了离屏启动验证，未逐项人工点选界面功能。
- 自动成片需要自行配置 AI 接口、模型和密钥。无法完成逐句字幕复核时，该条视频不导出。
- 扩展贴纸库来自项目 GitHub Releases 资源包，其授权信息以资源包内 `metadata` 说明为准；如需公开再分发，请先核对对应授权。
- FFmpeg 使用 gyan.dev essentials 构建，许可与分发条款遵循其上游说明。
- 本安装包不生成示例视频，也不包含任何视频素材。

---

## 九、常见问题

| 现象 | 处理方式 |
|---|---|
| 提示 `Python 3.10 or newer is required` | 安装 Python 3.10+ 并勾选 `Add python.exe to PATH`，重新运行 `install.bat` |
| 依赖安装失败 | 检查网络与 PyPI 访问，确认磁盘空间后重新运行 `install.bat` |
| FFmpeg 下载或校验失败 | 检查 gyan.dev 网络连通性；必要时设置环境变量 `EDITROOM_FFMPEG_URL` 与 `EDITROOM_FFMPEG_SHA256` 后重试 |
| GitHub Releases 资源下载失败 | 按[安装指引](README.md)将贴纸和模型 ZIP 原名放入 `offline_assets`，再运行 `install.bat` |
| 启动时提示 `Please run install.bat first` | 先完整执行 `install.bat`，确认出现 `Editroom Windows Core is ready.` |
| 安装中途断开 | 直接重新运行 `install.bat`，已完成的资源会自动跳过 |
