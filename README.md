# JM Lens — 禁漫识图搜本桌面工具

[![Release](https://img.shields.io/github/v/release/sanha233-lab/jm-lens?label=Release&color=ff4d6d)](https://github.com/sanha233-lab/jm-lens/releases/latest)
[![CI](https://github.com/sanha233-lab/jm-lens/actions/workflows/ci.yml/badge.svg)](https://github.com/sanha233-lab/jm-lens/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.12+](https://img.shields.io/badge/Python-3.12+-3776ab.svg)](pyproject.toml)
[![Platform](https://img.shields.io/badge/Platform-Windows%20x64-0078d4.svg)](https://github.com/sanha233-lab/jm-lens/releases)

**JM Lens** 是一款面向 Windows 的独立桌面识图搜本工具，通过 **3 波 12 引擎并发召回 + 跨站日文元数据桥接 + 同人本内页视觉实锤比对**，自动清洗汉化组/SEO 噪点并生成繁简变体线索，结合作品版本折叠与视觉校验精准反查 **禁漫（JMComic）** 车牌号。

---

## 工作流架构（3 波冗余流水线）

```mermaid
flowchart TD
    A["截图 / 贴图 / 拖入图片"] --> B["自动去黑边 & 8控制点框选单格"]
    B --> C["第 1 波并发主搜: Yandex / 离线 OCR / SauceNAO / E-Hentai / ASCII2D / IQDB / WD14 / AnimeTrace"]
    C --> D["跨站元数据还原 (E-Hentai GData / nHentai) & 线索清洗/繁简映射"]
    D --> E["JMComic 站内并发召回 & 画师目录扩散 & 封面视觉重排"]
    E --> F["第 2 波深度扩搜: Google Lens (Playwright) / Bing / Baidu / 上下半图重搜 / 可选 VLM"]
    F --> G["第 3 波内页实锤: 内存实时解扰切页 + OpenCV SIFT/ORB + RANSAC + 台词 OCR / VLM 复核"]
    G --> H["同作多版本折叠卡片 + 并排对照实锤页码 + 一键复制 JM 车牌"]
```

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
├─ .github/workflows/ci.yml # Windows CI 自动化测试与 JS 语法检查
├─ app/
│  ├─ engines/              # 12 路识别适配器与 3 波并发调度器
│  ├─ jm/                   # JMComic 客户端封装、内存拼图解扰、线索清洗评分、跨站桥接与内页 SIFT/OCR 校验
│  ├─ config.py             # 持久化配置模型与系统/自定义代理检测
│  ├─ image_utils.py        # 图像解码、自动去黑边、安全下载与视觉签名计算
│  ├─ main.py               # 桌面窗口 / --web 启动入口与 --check-startup 自检
│  ├─ paths.py              # 开发环境与 PyInstaller 打包路径解析
│  ├─ server.py             # FastAPI REST 与 SSE 实时推送接口
│  └─ storage.py            # 本地 SQLite (WAL) 历史与收藏存储
├─ web/                     # 原生 HTML/CSS/JS 前端工作台（画布裁剪器、并排对照弹窗、版本折叠卡片）
├─ scripts/
│  ├─ build_exe.py          # 图标生成与 PyInstaller 绿色便携打包脚本
│  └─ eval_benchmark.py     # 离线批测脚本
├─ benchmark/               # 25 例真实题库评测入口与用例清单
├─ tests/                   # 单元测试与 API 集成测试
├─ docs/                    # 交接文档、引擎边界与夹具说明
├─ assets/                  # 应用图标资源 (icon.ico)
├─ LICENSE                  # MIT 开源协议
├─ pyproject.toml           # 项目元信息与 pytest 配置
└─ requirements.txt         # Python 运行与打包依赖
```

---

## 文档

- [`docs/HANDOFF.md`](docs/HANDOFF.md) — **交接文档**。当前真实成绩、分层能力数据、已被证伪的方向、已知缺陷与下一步优先级。接手前先读这一份。
- [`docs/engine-capability-boundary.md`](docs/engine-capability-boundary.md) — 各识别引擎的能力边界与失效场景。
- [`docs/testing-fixtures.md`](docs/testing-fixtures.md) — 离线测试夹具说明。
- [`benchmark/`](benchmark/) — 25 例真实题库的评测入口、用例清单与构建脚本。

---

## 快速开始

### 1. 直接使用（Windows 绿色便携版）

1. 前往 [GitHub Releases](https://github.com/sanha233-lab/jm-lens/releases/latest) 下载便携包 `JMLens-v3.3.1-win64.zip`，解压至任意目录（无需安装 Python）。
2. 双击运行 `JMLens\JMLens.exe`。
3. 如需开启本地二次元角色识别（WD14），在右上角 **「设置」** 抽屉滑到「本地二次元角色模型 (WD14)」栏，点击 **`一键下载 (~361MB)`**（支持 HuggingFace / `hf-mirror` 自动回退，保存至 `data\models\`，未打包在发行压缩包内）。
4. 在窗口内 `Ctrl+V` 粘贴截图或拖入图片，必要时使用 **「自动去黑边」** 或框选单个分格，按 `Ctrl+Enter` 发起识图；点击 **`JM 车牌 · 复制`** 复制车牌，或点击 **`核验内页` / `查看对照`** 确认实锤页码。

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

## 代理、凭据与常见排查

- **网络代理**：默认自动读取 Windows 系统代理与环境变量，也可在设置抽屉切换为 `custom` 或 `direct` 直连。
- **ASCII2D 返回 `HTTP 403`**：通常为当前代理出口 IP 触发了 Cloudflare 人机验证，在代理客户端切换其他出口节点即可恢复。
- **SauceNAO / E-Hentai 限流**：SauceNAO 填入免费 API Key 可解除匿名每日配额；E-Hentai 若切换代理节点仍提示限流，可在设置中填入个人 Cookie（纯本地保存在 `data\config.json`）。
- **一般向商业漫查不到 JM 车牌**：若待搜截图出自正版连载商业恋爱/少女漫画（未被 JM 收录且非同人二创），即使 Google Lens / VLM 能猜出商业漫原作名，JM 站内亦无对应本子。
- **VLM 多模态协同（选填）**：支持 OpenAI / Gemini 兼容 Base URL 与 API Key；留空则自动跳过。

---

## 免责声明

本项目仅供个人计算机视觉识别、多引擎检索工程架构与本地离线 OCR/ONNX 推理学习交流使用。用户通过本工具输入的图片、第三方接口凭据及本地配置均仅存储于本机 `data\` 目录，请遵守相关平台服务条款及所在地法律法规。
