# JM Lens — 禁漫识图搜本桌面工具 (v3.2)

**JM Lens** 是一款面向 Windows 的独立桌面识图搜本工具，通过 **3 波 12 引擎并发召回 + 跨站日文元数据桥接 + 同人本内页视觉实锤比对**，自动清洗汉化组/SEO 噪点并生成繁简变体线索，结合作品版本折叠与视觉校验精准反查 **禁漫（JMComic）** 车牌号。

---

## 核心特性

- **12 引擎 3 波深度流水线**：
  - **第 1 波（主搜）**：**Yandex**、**本地离线 OCR**（`rapidocr-onnxruntime`）、**SauceNAO**（API Key JSON + 匿名网页兜底）、**E-Hentai / ExHentai**（`curl_cffi` 模拟浏览器 TLS）、**ASCII2D**（特征/色合检索）、**IQDB**、**本地 WD14 角色识别**（`wd-vit-tagger-v3` ONNX）、**AnimeTrace**。
  - **第 2 波（深度冗余扩搜）**：**Google Lens**（Playwright）、**Bing Visual Search**、**Baidu 识图**、上下半图/核心区域裁剪重搜、**E-Hentai GData / nHentai 跨站元数据还原**，以及可选的 **VLM 多模态视觉协同推理**（兼容 OpenAI / Gemini 协议）。
  - **第 3 波（内页视觉实锤 + 版本折叠）**：对 Top 候选本子执行内存实时解扰切页，使用 OpenCV **SIFT/ORB + RANSAC 单应性矩阵** 逐页视觉比对（并辅以画面台词 OCR 与可选 VLM 并排复核），命中后生成并排对照图；同作多汉化/单行本/生肉版本自动折叠，可一键手动逐本核验。
- **离线 OCR 与截屏优化**：自动过滤手机阅读器状态栏、控制条与网页翻译器广告噪声；支持「自动去黑边」与 8 控制点画布自由框选单格，内置本地 2 倍高清裁剪 OCR 与繁体/简体变体扩展。
- **原生桌面工作台**：基于 `FastAPI` + `Edge WebView2`（`pywebview`）构建无外链深色界面，支持 `Ctrl+V` 贴图、拖拽上传、远程图片 URL 解析、`Ctrl+Enter` 开搜、SSE 实时流水线进度与一键复制车牌号。
- **纯本地便携存储**：配置、历史缩略图与收藏数据全部保存在与可执行文件同级的 `data\` 目录下，不写系统注册表；自动读取 Windows 系统代理或自定义代理，并将 `certifi` CA 证书镜像至纯 ASCII 临时路径以兼容含中文或特殊字符的安装目录。

---

## 目录结构

```text
jm-lens/
├─ app/
│  ├─ engines/        # 12 路识别适配器与 3 波并发调度器 (yandex, ocr, google_lens, bing, baidu, saucenao, ehentai, ascii2d, iqdb, vlm, wd_tagger, animetrace)
│  ├─ jm/             # JMComic 客户端封装、内存拼图解扰、线索提取、多维评分归并、跨站元数据桥接与内页 SIFT/OCR 校验器
│  ├─ config.py       # 持久化配置模型与系统/自定义代理检测
│  ├─ image_utils.py  # 图像解码、自动去黑边、安全下载与视觉签名计算
│  ├─ main.py         # 桌面窗口 / --web 浏览器启动入口与 --check-startup 自检
│  ├─ paths.py        # 开发环境与 PyInstaller 打包路径解析
│  ├─ server.py       # FastAPI REST 与 SSE 实时推送接口
│  └─ storage.py      # 本地 SQLite (WAL) 历史与收藏存储
├─ web/               # 原生 HTML/CSS/JS 前端工作台（画布裁剪器、并排对照弹窗、版本折叠卡片）
├─ scripts/
│  ├─ build_exe.py    # 图标生成与 PyInstaller 绿色便携打包脚本
│  └─ eval_benchmark.py # 离线批测脚本
├─ tests/             # 单元测试与 API 集成测试
├─ assets/            # 应用图标资源 (icon.ico)
├─ pyproject.toml     # 项目元信息与 pytest 配置
└─ requirements.txt   # Python 运行与打包依赖
```

---

## 快速开始

### 1. 直接使用（Windows 绿色便携版）

1. 前往本仓库 **GitHub Releases** 下载最新便携包 `JMLens-v3.2.0-win64.zip`，解压至任意目录（无需安装 Python）。
2. 双击运行解压目录下的 `JMLens\JMLens.exe`。
3. 首次使用如需离线二次元角色召回，可在右上角 **「设置」** 抽屉中一键下载本地 **WD14 角色模型**（`SmilingWolf/wd-vit-tagger-v3`，约 `361MB`，下载后存于 `data\models\`，不打包在发行压缩包内）。
4. 在窗口内 `Ctrl+V` 粘贴截图或拖入图片，必要时使用 **「自动去黑边」** 或框选单个分格，按 `Ctrl+Enter` 发起识图；点击结果卡片 **`JM 车牌 · 复制`** 即可复制车牌，或点击 **`核验内页` / `查看对照`** 确认实锤页码。

### 2. 源码开发、测试与打包

```powershell
# 创建并激活虚拟环境
python -m venv .venv
.\.venv\Scripts\Activate.ps1

# 安装依赖
pip install -r requirements.txt

# 运行全部单元测试
pytest -v

# 启动桌面窗口（或附加 --web 在默认浏览器中打开）
python -m app.main

# 重新打包 dist\JMLens\JMLens.exe（自动备份/还原便携 data\ 目录）
python scripts\build_exe.py
```

---

## 代理、凭据与诊断（设置抽屉）

- **网络代理**：默认自动读取 Windows 系统代理与环境变量，也可手动切换为 `custom`（例如本地代理端口）或 `direct` 直连。
- **SauceNAO API Key（选填）**：匿名网页模式每日额度有限，填入免费 API Key 后自动切为 JSON 接口。
- **E-Hentai / ExHentai Cookie（选填）**：如需检索里站（ExHentai），填入 `ipb_member_id=...; ipb_pass_hash=...; igneous=...` 并勾选启用即可。
- **VLM 多模态视觉接口（选填）**：支持填入 OpenAI / Gemini 兼容 Base URL 与 Key，在疑难分格或长对话场景辅助语义合成线索与内页比对。
- **连通性诊断**：设置抽屉点击 **「立即测试」** 可并发检测禁漫接口与外站引擎连通状态；**本地 OCR** 与 **本地 WD14** 均纯离线运行于本地 CPU。
