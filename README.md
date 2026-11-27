# JM Lens — 禁漫识图搜本桌面工具

**JM Lens** 是一款面向 Windows 的独立桌面识图工具（无需本地 GPU 与海量图库），通过并发聚合多路外站视觉识图与本地离线文字识别，自动清洗汉化/SEO 噪点并生成繁简变体线索，再结合相关性与封面视觉重排反查 **禁漫（JMComic）** 对应车牌号。

---

## 核心特性

- **6 引擎并发聚合**：支持 **Yandex**、**本地离线 OCR**（`rapidocr-onnxruntime`）、**SauceNAO**（API Key JSON 模式 + 匿名网页自动兜底）、**E-Hentai / ExHentai**（支持 Cookie 与里站切换）、**ASCII2D**（支持 `bovw` 特征检索）、**IQDB**。
- **离线 OCR 与长截图优化**：针对外站尚未收录的新连载或商业单行本，支持最高 `2800px` 分辨率入图、手机竖屏长截图顶部标题栏 2 倍放大专扫、跨行重复实体优先与无重叠多组台词交叉印证；自动过滤手机阅读器 UI 与广告条文字。
- **智能清洗与精准排位**：自动剥离同人本社团/画师/汉化组/展会括号与 Yandex 空格噪声，完成 `zhconv` 繁简互转；支持双语书名分段对齐、非 OCR 视觉相似度隔离，以及基于 `dHash` + RGB 直方图的候选封面视觉重排。
- **高效桌面交互工作台**：基于 `FastAPI` + `Edge WebView2`（`pywebview`）打造无外链深色界面，支持 `Ctrl+V` 贴图、拖放、远程图片 URL 读取、8 控制点画布框选、一键「自动去黑边」、`Ctrl+Enter` 开搜、SSE 实时进度流水线，以及可点击的线索微调重搜。
- **纯本地便携数据与网络兼容**：配置、搜索历史缩略图与车牌收藏夹全部保存在运行目录同级 `data/` 下；自动识别 Windows 系统代理 / Clash Fake-IP 与自定义代理，并自动将 `certifi` 证书镜像至纯 ASCII 临时路径以规避非 ASCII 工作路径下的 `libcurl` CA 异常。

---

## 目录结构

```text
jm-lens/
├─ app/
│  ├─ engines/        # 6 路并发识别适配器与调度器 (yandex, ocr, saucenao, ehentai, ascii2d, iqdb)
│  ├─ jm/             # JMComic 客户端封装、线索提取与多维评分匹配器
│  ├─ config.py       # 配置模型与系统/自定义代理检测
│  ├─ image_utils.py  # 图像预处理、自动去黑边、安全下载与视觉签名计算
│  ├─ main.py         # 桌面窗口 / Web 启动入口与自检开关
│  ├─ paths.py        # 开发与 PyInstaller 打包路径解析
│  ├─ server.py       # FastAPI REST 与 SSE 实时推送接口
│  └─ storage.py      # 本地 SQLite (WAL) 历史与收藏存储
├─ web/               # 原生 HTML/CSS/JS 前端工作台（画布裁剪器与结果视图）
├─ scripts/           # 图标生成与 PyInstaller 打包脚本 (build_exe.py)
├─ tests/             # 单元测试与 API 集成测试
├─ assets/            # 应用图标资源 (icon.ico)
├─ pyproject.toml     # 项目元信息与 pytest 配置
└─ requirements.txt   # Python 运行与打包依赖
```

---

## 快速开始

### 1. 直接使用（Windows 绿色便携版）

1. 运行打包产物 `dist\JMLens\JMLens.exe`。
2. 所有配置、历史缩略图与收藏数据自动写入同级 `data\` 目录，不写注册表，可整目录迁移。
3. 在窗口内 `Ctrl+V` 粘贴截图或拖入图片，必要时使用 **「自动去黑边」** 或拖框选中单格，按 `Ctrl+Enter` 发起并发搜索；点击结果卡片 **`JM 车牌 · 复制`** 或上方的线索标签即可复制或微调重搜。

### 2. 源码开发、测试与打包

```powershell
# 创建并激活虚拟环境
python -m venv .venv
.\.venv\Scripts\Activate.ps1

# 安装依赖
pip install -r requirements.txt

# 运行全部测试
pytest -v

# 启动桌面窗口（或附加 --web 仅以本地浏览器模式启动）
python -m app.main

# 重新生成图标并打包 dist\JMLens\JMLens.exe（会自动备份恢复 dist\JMLens\data\）
python scripts\build_exe.py
```

---

## 代理、凭据与接口诊断（设置抽屉）

- **网络代理**：默认自动读取 Windows 系统代理与环境变量，也可手动切换为 `custom`（如 `http://127.0.0.1:7897` 或 `socks5://127.0.0.1:10808`）或 `direct` 直连。
- **SauceNAO API Key（选填）**：匿名每天与短时配额有限；填写免费 API Key 后自动切为 JSON 接口模式（留空时自动回退网页解析）。
- **E-Hentai / ExHentai Cookie（选填）**：如需检索里站（ExHentai），填入 `ipb_member_id=...; ipb_pass_hash=...; igneous=...` 并勾选启用即可。
- **连通性诊断**：在设置抽屉点击 **「立即测试」**，可一键并发检测 **禁漫接口 (JM)** 及 **Yandex / SauceNAO / E-Hentai / ASCII2D / IQDB** 的 HTTP 连通状态与延迟；**本地 OCR** 纯离线运行于本地 CPU，无需联网或外部 API。
