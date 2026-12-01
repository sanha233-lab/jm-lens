# 交接文档 — JM Lens

> 给接手本项目的人或 AI。读完这一份就能开始工作，不需要再翻历史。
> 最后更新：2026-12-01 ｜ 对应提交 `69e488e` ｜ 分支 `main`

---

## 一、这是什么

Windows 桌面工具：用户丢进一张漫画截图，程序反查出它在 **禁漫（JMComic）** 上对应的作品 ID（俗称车牌号）。

技术形态：FastAPI + PyWebView + PyInstaller onedir 打包。后端 Python 3.12，前端原生 HTML/CSS/JS（`web/`），无构建步骤。

对外发布：GitHub Release，当前 Latest 为 **v3.3.1**。

---

## 二、现在处于什么状态

### 成绩（25 例真实题库）

| 指标 | 数值 |
|---|---|
| 历史最好（全量 25 例） | exact_top1 = 18，work_top1 = **19** |
| 最近一次分段复测（V09–V25，17 例） | **10 / 17** |
| 单元测试 | `119 passed / 8 skipped` |

**注意：同一套代码、同一批图，跑两次结果会差 3–4 例。** 这是响应抖动，不是代码不稳定。接手后不要拿单次结果下结论，至少跑两轮。

### 分层真实能力（来自 V09–V25 分段复测）

| 输入类型 | 命中 | 单例耗时 | 结论 |
|---|---|---|---|
| 封面手机截图 `cover_mobile` | 4 / 4 | 26.6–90.0s | 可用 |
| 封面缩略图 `cover_thumb` 400×400 | 4 / 5 | 94.7–190.7s | 基本可用 |
| 内页整页 `page_full` | 2 / 5 | 103.0–204.1s | 看运气 |
| 内页裁切 `page_crop` | 0 / 3 | 189.9–211.8s | 目前完全失效 |

封面合计 8/9（89%），内页合计 2/8（25%）。**准确率不高是内页这一类拖下来的，不是全局问题。**

### 耗时

`avg 143.6s / p50 175.2s / max 211.8s`（deep 模式，验证预算 100s）。产品默认预算 75s，实际会更慢或更低。

---

## 三、接手前必须知道的约束

1. **禁止读取 `dist/JMLens/data/config.json`**。里面是用户真实配置与 API Key。唯一例外是 VLM 相关字段（`vlm_provider` / `vlm_base_url` / `vlm_model` / `vlm_api_key`），且只能报长度，不能输出 key 内容。
2. **`data/` 目录不进仓库**，Release 产物也不含 `data/`。
3. **不要修改 `dist/JMLens/data/`**。
4. 本机路径含特殊字符：仓库在 `g:\gemini’\jm-lens`，那是一个 **U+2019 右单引号**，不是普通撇号。所有脚本拼接路径时必须用 `chr(0x2019)` 或等效方式，直接手打会失败。
5. 中文 Windows 上 `Get-Content` 显示 UTF-8 中文会乱码，**不能据此判断文件损坏**。读文件用 Python 或 Node。
6. 本机 `$env:USERPROFILE` 指向空壳目录，真实桌面在 `D:\Users\sanha\Desktop`。

---

## 四、代码地图

```text
app/
├─ engines/            12 路识别引擎适配器 + 3 波并发调度
│  ├─ orchestrator.py  流水线总调度（先看这个）
│  ├─ yandex.py / bing.py / baidu.py / google_lens.py   通用图片搜索引擎
│  ├─ saucenao.py / ehentai.py / iqdb.py / ascii2d.py / animetrace.py  二次元专项
│  ├─ ocr.py           本地离线 OCR（rapidocr-onnxruntime）
│  ├─ wd_tagger.py     本地 WD14 角色识别（ONNX）
│  └─ vlm.py           多模态视觉推理（含英文转写、回退模型）
├─ jm/                 JMComic 站内逻辑
│  ├─ client.py        JM 客户端、内存拼图解扰
│  ├─ clue_extractor.py  线索提取与清洗（改动最频繁、最危险的文件）
│  ├─ matcher.py       候选打分与排序
│  ├─ page_verifier.py 内页 SIFT/ORB 视觉实锤
│  └─ metadata_bridge.py 跨站元数据还原（E-Hentai GData / nHentai）
├─ server.py           FastAPI 路由与 SSE 推送
├─ config.py           持久化配置模型 + 代理检测
└─ storage.py          SQLite (WAL) 历史与收藏

benchmark/             评测工程（本次交接新增，见第八节）
docs/                  设计文档
tests/                 单元与集成测试
progress.md            历史施工日志（510 行，按时间倒序追加）
```

---

## 五、数据流

```text
图片
 ├─ 第 1 波并发：Yandex / OCR / SauceNAO / E-Hentai / ASCII2D / IQDB / WD14 / AnimeTrace
 ├─ 跨站元数据还原 → 线索清洗 → 繁简变体扩展
 ├─ JM 站内并发召回 → 画师目录扩散 → 候选打分排序
 ├─ 第 2 波深度扩搜：Google Lens / Bing / 百度 / 上下半图重搜 / VLM
 └─ 第 3 波内页实锤：内存解扰切页 → SIFT/ORB + RANSAC → 台词 OCR 复核
```

### 三个必须记住的门限

**验证通过条件**（`page_verifier.py`）：

```python
verified = (inliers >= 26 and inlier_ratio >= 0.40) or (inliers >= 34 and inlier_ratio >= 0.26)
```

**候选打分**（`matcher.py`）：

```python
score = min(74.0, best_weighted_title * 0.72) + author_match_score + ...
# 低证据时封顶
score = min(score, 34.5)
```

**排序键**：

```python
(-score, is_fallback, -edition_weight, -len(matched_queries), album_id)
```

改这三个中的任何一个都会影响全部 25 题，改之前先跑基准。

---

## 六、配置与环境

### VLM（侧信道，很多案例依赖它）

真实情况（已实测，不是猜测）：

| 模型 | 表现 |
|---|---|
| `deepseek-v4.1-flash` | 快，但会拒答，返回散文或空串 |
| `deepseek-v4-pro` | **能看图、不拒答**，但慢（12–24s） |
| `glm-5.4` | 能描述画面，提到禁漫/同人检索语境就拒答 |
| `glm-4.6v` / `glm-4.6` | 返回 11102，未配置服务 |

中转站共 48 个模型，逐个探过。**v4-pro 是当前唯一可靠的视觉来源。**

VLM 配置支持回退：主模型返回不可解析内容时，用 `vlm_fallback_model`（配 `deepseek-v4-pro`）重试一次。

### 其他

- 代理：`http://127.0.0.1:7897`
- 本机 38650 端口是 chatgpt2api 号池，**只有 `gpt-image-2`，只能生成图，不能识图**。
- 验证预算 `page_verify_budget_sec`：**100 明显优于 75 和 45**，已实测。
- 请求超时 `request_timeout`：**22 已是最优**。实测 35 更慢且没有收益。
- WD14 模型目录：开发环境从 `data/models/wd-vit-tagger-v3` 读，可用 `JM_WD14_DIR` 覆盖。

---

## 七、评测怎么做

题库 **25 例**，覆盖 4 种输入形态。题库图片是外置资产（5.3 MB，25 张 JPG），**不在仓库里**——内容不适合公开分发。

### 目录布局

```text
<任意目录>/                     # 例如 benchmark-work/
├─ cases_v2/                   # 25 张 JPG，V01.jpg … V25.jpg
├─ manifest_v2.json            # 用例清单（仓库内已有，可复制过去）
├─ run_benchmark.py            # 仓库 benchmark/ 下复制过去
└─ <tag>_report.json           # 跑完自动生成
```

### 跑单例

```powershell
$env:JM_VLM_PROVIDER="openai"
$env:JM_VLM_BASE_URL="<中转站地址>"
$env:JM_VLM_API_KEY="<key>"
$env:JM_VLM_MODEL="deepseek-v4.1-flash"
$env:JM_VLM_FALLBACK_MODEL="deepseek-v4-pro"
$env:JM_REPO_ROOT="g:\gemini’\jm-lens"

python benchmark\run_benchmark.py --tag probe_v21 --cases V21 --manifest manifest_v2.json
```

### 跑全量

```powershell
python benchmark\run_benchmark.py --tag full --manifest manifest_v2.json
```

### 对比两轮

```powershell
python benchmark\run_benchmark.py --compare final_full final2
```

会逐例打印 `[REGRESSION]` / `[IMPROVED]`，并在末尾汇总回归列表。

### 结果怎么读

报告顶层是 `{summary, cases}`。单例关键字段：

- `exact_rank`：精确 album_id 的排名（1 = 第一名就是答案）
- `work_rank`：同作品归一化后的排名（同作品不同汉化版本算命中）
- `verified_hit`：是否通过内页视觉实锤
- `attribution`：`OK_EXACT` / `FAIL_JM_RECALL` / `FAIL_UPSTREAM_EMPTY` 等

**看 `work_rank` 比 `exact_rank` 更接近用户体验。**

---

## 八、已被证伪的方向（不要重走）

这一节最省时间。以下每一条都实际跑过，不是推测。

| 尝试 | 结论 |
|---|---|
| 用英文/罗马音标题直接检索 JM | **无效**。JM 只索引中日文，`Cross My Heart` 返回 80 行全无关。必须先用 VLM 转写成日文。 |
| 标题含中点 `・` 检索 | **零结果**。`クロス・マイ・ハート` 无结果，`クロスマイハート` rank 1。 |
| 把 `丨` `»` `«` 加入 `WEB_TITLE_SPLIT_RE` | **灾难性**。`丨`(U+4E28) 是汉字部首，会截断正常标题，**当场 57 个测试失败**。已完全回滚，不要重试。 |
| 用「JM 站内检索排名」做跨语言信号 | **证伪**。排名与实际匹配无关，已回滚。 |
| 用 Pixiv 索引补数据 | **证伪**。实测 SauceNAO 的 Pixiv 索引覆盖不足以支撑。 |
| `request_timeout` 调到 35 | **更慢且无收益**，保持 22。 |
| 把验证预算调到 45 | **不够**。V09/V12/V22 在这个预算下失败，100 才稳定。 |
| 认为本机只有一个视觉模型 | **早期错误判断**。48 个模型逐个探过，v4-pro 可用。 |
| 用 38650 号池识图 | **不行**。只有 `gpt-image-2`，只能生成图。 |
| ASCII2D | 本机环境 **17/17 撞 Cloudflare 403**，不可用。 |
| IQDB | 本机环境 **17/17 超时**，固定烧掉 12 秒。 |

---

## 九、当前已知的可修缺陷

按性价比排序。

### 缺陷 1：同源弱线索叠加压死精确线索（V21）

**这是最值得修的一个。** V21 的正确线索其实已经拿到了：

- Google Lens 返回完整标题 `あねぬま。～清楚なお義姉さんは僕を優しく蹂躙する`，权重 **1.318**，排在第 8 位。
- 但 E-Hentai 的相关推荐一口气塞进 4 条同题材线索（`続・友達の母親`、`新・友達の母親`、`ゾクゾク 友達の母親`、`続・友達の母親 新婚生活編III`），每条 **1.239**。
- 四条叠加后击败了那一条精确命中，最终候选第一位是 gonza 的《新・友達の母親》。

**修法方向**：同一引擎产出的多条线索不应逐条累加权重，而应合并后取最高值，或按引擎配额衰减。改完只验 V21 一个案例即可判断方向对不对。

### 缺陷 2：VLM 给出「高置信度的错误答案」

比空返回更危险。三个实例：

- V25：正确答案是《徐福ちゃん》(FGO 同人)，VLM 吐出 `オフィス肉便器`（SINK 的另一本书），权重 1.633 独占榜首，检索得分直接 100。
- V20：认成《メイド樫野ちゃんと發情えっち》(きびぃもか)。
- V22：认成《後輩ちゃんのいじわる乳首責め》(プライドビーンズ)。

这些作品都真实存在，所以下游无法靠"是否存在"过滤。**方向**：VLM 线索单独成组、降低初始权重、必须与图片搜索引擎线索交叉才提权；或对 VLM 结果做二次确认（把 VLM 给的标题回搜图片，比对是否同一图）。

### 缺陷 3：两个死引擎白烧时间

IQDB 每例超时 12s，ASCII2D 每例 403。合计每例浪费约 13 秒，占平均耗时 9%。**直接摘掉即可，零风险。**

---

## 十、当前的开发约定

1. **改动必须跑 pytest**，基线是 `119 passed / 8 skipped`，少于这个数就是弄坏了。
2. **改 `WEB_TITLE_SPLIT_RE`、打分公式、验证门限属于高风险改动**，会影响全部 25 题。必须前后各跑一次全量并 `--compare`。
3. **进度日志只追加不改写**，`progress.md` 固定格式：`## 日期 - Task: 描述` + `### What was done` + `### Testing` + `### Notes`（含改动文件清单和回滚点）。
4. 单次基准全量约 40–60 分钟。跑之前设好超时，不要用默认 120 秒。
5. VLM 凭据只从环境变量读，**不要写进任何提交的文件**。

---

## 十一、建议的下一步

按投入产出排序：

1. **摘掉 IQDB 和 ASCII2D**（10 分钟，纯收益：省 13 秒/例）
2. **修 V21 的同源线索叠加**（1–2 小时，改完验单例即可，是唯一"答案已到手却输掉"的案例）
3. **降低 VLM 线索的初始话语权**，让它必须与图片搜索引擎交叉才提权（半天，能救 V20/V22/V25 中的一到两个）
4. **接受内页裁切的物理上限**。裁切后的漫画格子既没有书名也没有署名，OCR 只有碎片台词，图片搜索引擎只能给同作者其他作品。这是信息量不足，不是算法差距。想突破必须换思路（例如建立页级指纹库），成本极高。

**不要做的事**：继续在同一套线索上做小参数调整。方向已经跑满了，剩下的空间主要在排序和 VLM 话语权上。

---

## 十二、历史日志

`progress.md` 共 510 行，26 个施工记录，按时间倒序追加。想了解某个改动为什么这么做、踩了什么坑，去那里搜关键字。最近几条：

| 提交 | 内容 |
|---|---|
| `69e488e` | 记录去重修复结果 18/25 |
| `5969aca` | 重复段去重修复（V11） |
| `23923cc` | 记录 19/25（历史最高） |
| `131cfce` | 回滚错误的 SPLIT_RE 改动 |
| `7674c5b` | 转写改并行 |
| `e67ff3c` | 英文/罗马音标题的日文还原 |
| `7755e11` | 下划线粘连 + 日文署名提取 |
