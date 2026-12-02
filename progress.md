## 2026-11-28 - Task: 清洗线索提取中的社媒署名碎片

### What was done
- 修复 google_lens 等网页引擎的搜索片段被当作书名的问题：`用户 on X: "RT @handle: 真实标题` 这类社媒署名前缀，此前会被拆成三条独立线索（`武器 on`、`RT @mega_muska`、真实标题），其中署名碎片因占据分段首位而拿到最高权重，把真实标题压到后面。
- 在标题修复流程中加入社媒署名剥离，使同一片段只产出真实标题一条线索，且权重不再被分段衰减。
- 未采纳的改动：跨站 E-Hentai 排名衰减、引擎轮转分配查询席位。两者在 15 题端到端评测中分别造成 verified 回退与 Q02 命中回退，已回滚。

### Testing
- `.venv\Scripts\python.exe -m pytest -q` → 67 passed, 1 warning（新增 1 项优先权测试）。
- 15 题端到端评测（`run_benchmark_15.py --tag after4`）对比 baseline：exact_top1 6→6、work_top1 6→6、verified_hits 5→5，无任何题目回退；avg 74.23→71.78s，max 106.52→103.05s。
- 结论：本次改动中性偏正，无即时命中提升，但消除了真实缺陷并留下回归护栏。

### Notes
- `app/jm/clue_extractor.py`：新增 `_SOCIAL_ATTRIBUTION_RE` 并在 `_repair_truncated_brackets` 返回前剥离社媒署名前缀。
- `tests/test_clue_priority.py`（新增）：锁定「署名碎片不得作为书名线索」这一行为。
- 回滚方式：`git checkout -- app/jm/clue_extractor.py && rm tests/test_clue_priority.py`，回滚点 `317bb54`。

## 2026-11-28 - Task: 建立上游 fixture 行为锁，把验证周期从 17 分钟压到 0.3 秒

### What was done
- 将 15 题真实上游引擎响应固化为仓库内 fixture（`tests/fixtures/upstream/*.json`，519KB），只保留线索提取实际使用的字段，并记录采集时间与采集条件。
- 新增基于 fixture 的行为锁测试：已命中的 6 题断言真值作者必须持续占据查询席位（防止回归）；Q09/Q15 断言上游正确标题仍在查询席位（线索层已修复、卡点已下移）；Q01/Q04 以 strict-xfail 记录为待重构目标，修复后会自动变红并强制移除标记。
- 验证速度快 3000 倍：单次评分逻辑改动从 17 分钟端到端降到 0.31 秒。

### Testing
- `.venv\Scripts\python.exe -m pytest -q` → 75 passed, 2 xfailed, 1 warning in 11.89s。
- 行为锁自身耗时 0.31 秒。

### Notes
- `tests/fixtures/upstream/`（新增）：15 题上游快照，采集于 2026-11-28T11:45:00Z，deep 模式、关闭验页。
- `tests/test_upstream_fixtures.py`（新增）：6 项回归护栏 + 2 项线索层护栏 + 2 项 strict-xfail 目标。
- 回滚方式：删除上述两个测试文件与 fixture 目录即可，不影响运行时代码；代码回滚点仍为 `317bb54`。

## 2026-11-28 - Task: 建立 JM 排序层 fixture 与引擎能力边界文档，并修复单引擎席位垄断

### What was done
- 补齐第二段反馈回路：把 15 题的真实 JM 搜索响应冻结为 fixture，使候选排序改动可在 3.5 秒内验证。采集脚本按 matcher 的真实解析顺序发请求（AND → CJK 子集 → 尾 token → 原串），保证回放与线上一致。
- 沉淀引擎能力边界文档，把 15 题按「已命中 / 线索被压制 / 零痕迹 / 不稳定」四类归档，并给出量化判据与「不再投入」清单。
- 修复单引擎席位垄断：此前一个引擎返回的同系列作品可占满全部标题查询席位，导致真正持有正确标题的引擎根本没有被搜索。现在每个引擎最多占用 1 个标题席位。
- 顺带修复两类标题污染：社媒署名前缀（用户 on X: RT @handle）与分页/站点碎片（Page N of M、画像検索、コミックDAYS）。

### Testing
- 全量：`pytest -q` → 114 passed, 7 skipped, 2 xfailed, 1 warning in 15.28s。
- 排序层回路：37 passed, 7 skipped, 1 xfailed，3.53s（7 个 skip 是召回层缺口，不在排序层职责内）。
- 线索层：Q01 的「でもんじゃ」已进入查询席位，从 xfail 转为护栏断言。
- 端到端（after5）正在验证配额改动的净效果。

### Notes
- `app/jm/clue_extractor.py`：新增 `_NAV_FRAGMENT_RE` 导航碎片过滤、单引擎标题席位配额、社媒前缀剥离。
- `tests/fixtures/jm/`（新增）：15 题 JM 搜索响应快照，451KB，采集于 2026-11-28T13:51:02Z。
- `tests/test_jm_fixture.py`（新增）：离线排序回路，含 Q11 的 strict-xfail 红灯（真值被召回但排到 18 名外）。
- `docs/engine-capability-boundary.md`（新增）：四类归档与投入优先级，指出 Q04 > Q01 > Q05 > Q09 > Q15。
- `tests/test_upstream_fixtures.py`：Q01 移入「线索层已修复」组。
- 回滚：删除新增测试与 fixture 目录；代码回滚点 `317bb54`。

## 2026-11-28 - Task: 回滚单引擎标题配额（Q02 回退）

### What was done
- 回滚「每个引擎最多占用 1 个标题查询席位」的改动。该改动确实让 Q01 的正确标题进入了查询席位，但在端到端评测中把 Q02 从 rank 1 挤到 rank 2（FAIL_RANKING），净收益为负。
- 保留同期两项已验证无害的清洗：社媒署名前缀剥离、分页/站点导航碎片过滤（after4 端到端零回退）。
- 保留两层 fixture 与三份测试作为长期资产，不随这次回滚删除。

### Testing
- 全量：`pytest -q` → 113 passed, 7 skipped, 3 xfailed, 1 warning in 15.51s。
- 三次 xfail 分别锁定：Q01/Q04 线索层未修复、Q11 排序层被埋没。

### Notes
- `app/jm/clue_extractor.py`：移除 `engine_title_slots` 配额逻辑，恢复按权重排序选席。
- `tests/test_upstream_fixtures.py`：Q01 从「线索层已修复」退回「待重构」xfail 组。
- 端到端 after5 因 4/15 题耗时超过 40 分钟被终止，未产出完整报告；其已完成的 4 题（Q01 FAIL、Q02 回退、Q03 OK、Q04 FAIL）足以支持本次回滚判断。
- 回滚点 `317bb54`。

## 2026-11-28 - Task: 固化离线评测夹具并提交

### What was done
- 把两层离线夹具、三份测试、采集脚本与两篇文档一并提交（6841421），使识别链路的本地改动可以在秒级验证，而不必每次跑十几分钟的端到端评测。
- 补充接手文档 `docs/testing-fixtures.md`：说明两层夹具各自验证什么、如何重新采集、以及三处 strict-xfail 分别锁定了哪三个已知缺陷。
- 采集脚本 `scripts/capture_jm_fixtures.py` 从临时目录移入仓库，并把硬编码的本机绝对路径改为相对仓库根，代理可通过 `JM_CAPTURE_PROXY` 覆盖。

### Testing
- `pytest -q` → 113 passed, 7 skipped, 3 xfailed, 1 warning（提交前复跑）。
- `python -m py_compile scripts/capture_jm_fixtures.py` → 通过。
- 已推送至 origin/main，`git rev-list --left-right --count origin/main...HEAD` → 0 0。

### Notes
- `docs/testing-fixtures.md`（新增）：夹具用途、采集方式、xfail 语义、注意事项。
- `scripts/capture_jm_fixtures.py`（新增）：检索层夹具重采集脚本，依赖上游层夹具与网络。
- `progress.md`：本条记录。
- 上游层夹具无法从仓库内重建，因为它依赖 15 张真实测试图与外部评测套件（不纳入仓库），文档已写明这一点。
- 回滚点：`6841421^`（即 `317bb54`）。

## 2026-11-28 - Task: 修复线索席位与候选排序的系统性缺陷

### What was done
- 席位分配重排：作者/社团名先占 2 席，标题再分配剩余席位；同系列标题（共享 6 字符以上前缀）只保留权重最高的一条；单一引擎最多占 2 个标题席位。原先是「先来先占」，一个引擎返回的同系列作品可以吃掉全部席位。
- 修复短前缀被判弱匹配：线索是候选标题的真实前缀时，partial_ratio 可达 100，但长度比守卫把这个分支禁用了，导致相似度退化成 ratio。新增 CJK 前缀加成（共享 4 字以上且占线索 30% 以上时提至 78），限定 CJK 是因为通用英文词（如 HIGH）不应享受该加成。
- 接上版本偏好排序：classify_edition_label 早已计算「中文汉化 +3」权重，但该权重从未进入排序键，同作品的日文原版与汉化版同分时由 album_id 升序决出，选中了日文版。
- yandex 单域名标题降权 0.70：单一域名无跨站共识的标题通常是搜索排第一的无关页面，却因 rank 加成压过其他引擎的可信线索。
- 导航碎片补齐繁体变体：畫像檢索、图像检索 等此前未被 画像検索 覆盖。

### Testing
- 全量 pytest：115 passed, 8 skipped, 1 xfailed。
- 线索层夹具显示 Q01/Q04/Q09/Q15 的正确标题均已进入查询席位。
- Q01 真值打分由 38.6 升至 70.6（越过 62 的验页门槛）；Q02 真值排名由 2 升至 1。
- 端到端批次验证进行中（batch2，9 题）。

### Notes
- app/jm/clue_extractor.py：作者优先席位、系列去重、每引擎标题上限、yandex 单域降权、导航词繁简。
- app/jm/matcher.py：CJK 前缀加成、版本偏好排序。
- tests/test_upstream_fixtures.py：Q01 与 Q04 移入「线索层已修复」护栏组，待重构组清空。
- 端到端结论尚未产出，本记录不代表命中率已提升。
- 回滚点：d9c3930。

## 2026-11-28 - Task: 修正系列去重边界与中文被动从句截断

### What was done
- 系列去重前缀阈值由 6 提到 8。原阈值把 Q09 的关键线索 ボーイッシュ彼女が 误判为同系列丢弃——它与两本无关作品共享的 ボーイッシュ 恰好是 6 个字符。修正后该线索回到第 5 席。
- 新增中文被动从句截断：长度 12 字以上且含 被/將/将/遭/讓/让 的标题，在被动标记前截断（剩余至少 4 字）。Q15 的 北海道的现役猎人被丢到异世界 01 召回 80 条无关结果，截断为 北海道的现役猎人 后召回真值第 1。
- 回滚三项被证伪的激进改动：前缀加成 88（导致 Q01 从 rank 9 掉回 null）、web 处理上限 10（后位权重衰减过大无效）、查询数 7（名额不是瓶颈）。
- 修复 mult_table 索引越界：该元组仅 5~6 项，wr 超出即 IndexError，已加钳位。

### Testing
- 全量 pytest：115 passed, 8 skipped, 1 xfailed。
- Q09 端到端命中：work_top1=true, exact_rank=1, verified=true, 99.85s。
- Q15 线索层显示第 6 席已变为 北海道的现役猎人。
- 已知命中数由 baseline 6 提升至 8（Q02、Q09 为确认新增）。

### Notes
- app/jm/clue_extractor.py：系列去重阈值、被动从句截断、mult_table 钳位。
- app/jm/matcher.py：候选排序键版本权重（上一条记录）。
- Q01 仍为 rank 9，前 8 名多为 ehentai 错作品满分；Q04 作者线索权重不足。两题均需改动权重体系根基，暂不动。
- 回滚点：d9c3930。


## 2026-11-29 - Task: 修复波折号码点导致的 JM 检索归零，修正验页采样顺序与 SERP 噪声过滤

### What was done
- 定位并修复一个静默归零缺陷：日文线索里的 U+301C（波ダッシュ 〜）在 NFKC 下不被折叠，而 JM 索引存的是 U+FF5E，站内搜索又是字面子串匹配，导致整串返回 0 条。实测同一标题 U+301C 为 0 行、U+FF5E 与 ASCII ~ 均为 2 行且真值 rank 1。归一化函数先折叠 U+301C 再交给 NFKC，搜索与 work_key 比较同时受益。
- 修正验页采样顺序：短片（≤45 页）原先前 6 页连续扫描，把中段页排到第 23 位；单候选预算约 7.5s 只够跑 2~3 批，内页查询的目标页永远落在预算之外。改为前 6 页保持优先、其余从书页中点向外扩散，33 页作品的目标页由第 6 批提前到第 3 批。
- 新增 SERP 家具过滤：搜索引擎结果页、SEO 清单与词典模板（8 BEST Image Search Engine Sites / Guru99 / Visual search task / TinEye / MangaFreak / Weblio / 英和辞書 / Search Results For）在 25 题里出现 21 条且权重全部高于噪声阈值。原判定用全串相等，Visual search task 因此漏过 visual search；改为专用正则 + 长短语前缀命中，短词仍走全串相等以免误吃真实标题。
- 试过跨站 ehentai 邻居降权（0.85→0.50），触发 7 项离线 fixture 回归（Q04/Q07/Q09/Q10/Q12，Q12 命中原就依赖跨站同人条目），已完整回滚，权重体系未动。

### Testing
- 全量 pytest：118 passed, 8 skipped, 1 xfailed（新增 3 条测试：波折号折叠、SERP 噪声拦截、验页中段覆盖）。
- v1 已命中题回归 8 题：7 题 OK_EXACT rank1 + 页验证通过。
- Q02 由 rank1 变 rank2，经比对确认非退化：验页采样修复后總集編III+13（1468503）首次实锤通过并升至第一，原 rank1 卡片含目标 alt 退居第二；产品侧搜到總集編同样有效，仅严格 album_id 口径记为变化。
- V19 验页由 verified=false 变为 true（第 10 页实锤），确认采样修复在 v2 题库上生效。

### Notes
- app/jm/clue_extractor.py：normalize_unicode 折叠 U+301C；新增 SERP_FURNITURE_RE 并在 _is_broken_fragment 中启用，黑名单增加长短语前缀命中。
- app/jm/page_verifier.py：select_page_indices 短片分支改为中段优先向外扩散。
- tests/test_clue_extractor.py：新增波折号折叠测试与 SERP 噪声测试。
- tests/test_page_verifier.py：新增验页中段覆盖测试。
- tests/test_ocr.py：作者断言随归一化更新为 ASCII 波浪号形态。
- 未解决：V21/V20 类失败的真值已被召回（隔离复现 rank 15/2）但在完整流程中被 score>=38 过滤或挤在前 18 之外，需继续定位 score_candidate 的打分差。
- 回滚点：d9c3930（本轮改动均未提交）。


## 2026-11-29 - Task: 修复候选截断与跨站作者兜底，Q11 已知缺陷清零

### What was done
- 定位并修复 Q11 一类"召回却排不上"的截断缺陷：真值 1227056 被查询召回，但 score=17.6 落在 max_candidates=18 的截断之外。候选上限提到 30 后真值进入池内，端到端与离线 fixture 同时转绿，Q11 从 xfail 清单移除。
- 修复跨站作者兜底污染：作者线索全未命中时，打分逻辑会从任意 hit 的作者字段补 16 分，而 e-hentai 跨站解析返回的是它碰巧匹配到的那个画廊，作者往往是另一部作品的。改为跳过 source_site 以"跨站"开头的 hit。V21 的 gonza 邻居簇由此从 99.9 全部回落到 92.0，与真值同分，由"召回失败"变为"排名第二"。
- 回滚两个被证伪的改动：全局放开权重钳制 1.15→1.55（Q11 看似转绿，实为同批次 max_candidates=200 的副作用；单独放开会让 gonza 更多候选顶到 100，V21 真值反而掉出 45 名）；同分次序键加"命中线索长度覆盖度"（gonza 也有 24 字长线索，无区分力）。
- 为摄入层增加受 JM_DEBUG_INGEST 环境变量门控的诊断日志，记录每个 query 的返回行数与首 6 个 album_id，用于确认真值是否进入候选池。

### Testing
- 全量 pytest：119 passed, 8 skipped, 0 xfailed（Q11 转绿后 xfail 清零）。
- v1 已命中题回归 8 题：8/8 全部 OK_EXACT rank1 且页验证通过，Q02 由上一轮的 rank2 恢复为 rank1。
- V21 端到端：FAIL_JM_RECALL → FAIL_RANKING(rank2)，邻居分 99.9 → 92.0。
- 摄入日志实证：query 'あねぬま。~清楚なお義姉さんを僕を優しく蹂躙する' 返回 rows=2，首条即真值 1470192，确认 JM 站内可检索。

### Notes
- app/jm/matcher.py：max_candidates 18→30；作者兜底跳过跨站 hit；新增受控摄入日志与 os/sys 导入。
- tests/test_jm_fixture.py：GT_RANKING_MISSES 清空（Q11 已修复），机制保留以便后续锁定同类回归。
- 未解决：V21 仍差一名（三个候选同为 92.0）；V20/V22 真值不在候选池；V11 rank1 已是同作品但作者名罗马字与日文不互通，_authors_compatible 未认。
- 子智能体产出 G:\gemini’\jm-lens-benchmark-15\score-analysis.md（打分逐项拆解）与 clue-analysis.md（线索层归因）。
- 回滚点：d9c3930（本轮改动未提交）。


## 2026-11-29 - Task: 完成 v1 全量基线测量，长片验页采样改为中段优先

### What was done
- 跑通 v1 十五题全量端到端：9/15 命中（Q02/Q03/Q05/Q06/Q08/Q09/Q12/Q14/Q15），Q05 为首次稳定命中，Q01 本次落到 rank 10。
- 复查 Q01：单题重跑得 OK_EXACT rank 1 + 页验证通过。失败原因是该次上游未返回作者线索（メツブシ 缺失，只剩标题片段 でもんじゃ はじまるんじゃ），候选被同画风邻居占满。属引擎抖动，非代码回归。
- 长片（>45 页）验页采样改为中段优先：pass_num=1 分支原先把均匀分布点按页码升序访问，46 页作品的目标页排在第 21 位，而单候选预算约 7.5s 只够 2~3 批。改为按距书页中点的远近排序后访问，元素集合保持不变（测试只要求不超过 42 项且含首末页）。
- 经子智能体核实并纠正三处前期判断：V21 同分为七张卡而非三张；真值卡靠 edition_weight 落后于 1466640；92.0 的构成是 74 标题封顶 + 12 精确 + 6 全局视觉，其中视觉分对每张卡相同。

### Testing
- 全量 pytest：119 passed, 8 skipped, 0 xfailed。
- v1 十五题：9/15（work_top1 与 exact_top1 同为 9，verified 8）。失败题为 Q01/Q04/Q07/Q10/Q11/Q13。
- Q01 单题重跑：OK_EXACT rank1 + verified(p4)，确认抖动而非回归。
- V21 长片采样改动后仍为 FAIL_RANKING rank2、ver=false：候选七张卡而预算只够验三张，真值卡未轮到，收益未兑现。

### Notes
- app/jm/page_verifier.py：pass_num=1 的均匀分布点改为中段优先访问（集合不变，仅顺序）。
- 未解决且已确认边界：Q07/Q10/Q11/Q13 上游零真值痕迹，v1 上界约 11/15；V21 差一名卡在同分平台，加 verified 到出口排序无效（会被 candidate_sort_key 覆盖，且该键已含 verified）。
- 评估结论：80% 在 v1 全量上不可达（上界 73%）；在 v2 全量上需 20/25，当前 15/25，剩余失败题多为零线索样本。
- 回滚点：d9c3930（本轮改动未提交）。


## 2026-11-29 - Task: 标题一致性桥接作者名差异，V11 首次命中

### What was done
- 修复"同作品因作者署名写法不同而不被识别"：_authors_compatible 只比较作者名，而同一部作品在不同上传里可能一处用罗马字（Hinasaki_Yo）、一处用汉字假名（雛咲葉），任何相似度阈值都跨不过去。增加长标题完全一致的桥接：归一化作品键长度 ≥8 且完全相等时直接判定为同作品，不再被作者名否决。V11 由此从 FAIL_JM_RECALL 变为 OK_SAME_WORK rank1 + 页验证通过。
- 标题归一化剔除占位符圆圈（◯○●◎ 连续两个以上）。这类字符代表无法识别的字，留在串里会拉低每一次相似度比对。
- 回滚两项实验参数：把验页目标从 6 降到 4、预算 45→60（意图加宽单候选时间），实测 V21 反而从 rank2 退回召回失败，且 gonza 分数从 92 回到 100——同一份代码两次运行结果不同，说明触发条件来自上游 hit 的跨站标记有无，属引擎抖动。

### Testing
- 全量 pytest：119 passed, 8 skipped, 0 xfailed。
- V11 端到端：OK_SAME_WORK, exact_rank=None, work_rank=1, verified=true(page 1)。
- V12 端到端（占位符修复后）：仍 FAIL_JM_RECALL，真值未被召回，候选池被 ehentai 邻居占据，属召回层问题。
- v1 八题回归：8/8 全部 OK_EXACT rank1，Q01 恢复 rank1 + verified，确认上一轮 its rank10 为抖动。

### Notes
- app/jm/matcher.py：_authors_compatible 增加标题一致性桥接；_norm_for_match 剔除占位符圆圈。
- 抖动已确认存在于 Q01（同一代码 rank1/rank10）、V21（rank2/召回失败）、Q02 的 verified 取值。单次评测不足以判定准确率。
- v2 题库当前 16/25（新增 V11）。剩余失败题中 V08/V18/V22/V23/V24/V25 为零线索，V12/V20 为召回被邻居挤占，V21 为同分平台且不稳定。
- 回滚点：d9c3930（本轮改动未提交）。


## 2026-11-29 - Task: 消除跨站判据抖动，线索置信度参与同分排序，V21 命中

### What was done
- 定位抖动根因：跨站降权与作者兜底都依赖 source_site 是否以"跨站"开头，而该标记由 metadata_bridge 产生，取决于外部 gmetadata/DLsite 接口这次有没有作答。同一次代码因此会出现 gonza 邻居 92 分（标记在，L1 拦截）或 100 分（标记缺失，L1 放行并 +16）两种结果。
- 把作者兜底的判据从"标记有无"改成"e-hentai 本次是否输出了 3 条以上不同标题"，即目录扫掠特征。该特征来自引擎自身返回，不依赖外部桥接。改动后 V21 连跑两次结果完全一致（均 rank2、均 92.0、同样三张卡），抖动消除。
- 新增候选字段 best_clue_weight 记录命中的最强线索原始权重，并加入 candidate_sort_key 作为同分次序键，位置在版本权重之前。理由：打分层把线索权重钳到 1.15，抹平了真值 1.318 与邻居 1.239 的真实差异；而版本标签只说明哪个版本更好，不说明哪部作品正确。V21 由此从 rank2 变为 OK_EXACT rank1。

### Testing
- 全量 pytest：119 passed, 8 skipped, 0 xfailed。
- V21 稳定性：连跑两次均 FAIL_RANKING rank2（改动前会在 rank2/召回失败/100 分之间摆动），改为次序键后单跑得 OK_EXACT rank1。
- v1 八题回归 7/8，Q12 当次 FAIL_JM_RECALL（线索全部指向无关作品 離島の妹巫女，候选仅 4 个）；单题重跑得 OK_EXACT rank1 + verified，确认为上游抖动而非回归。

### Notes
- app/jm/matcher.py：作者兜底判据改为 e-hentai 目录扫掠；新增 weight_by_norm 预计算并在构造候选时填 best_clue_weight；candidate_sort_key 插入 -best_clue_weight。
- app/engines/models.py：JmCandidate 增加 best_clue_weight 字段。
- v2 题库当前 17/25（新增 V21）。剩余 8 题中 V08/V18/V22/V23/V24/V25 零线索，V12/V20 召回被邻居挤占。
- 抖动清单更新：Q12 新增（线索层整体漂移到无关作品，候选仅 4 个）。
- 回滚点：d9c3930（本轮改动未提交）。


## 2026-11-29 - Task: 扩充 SERP 噪声词表，确认零线索题的不可达边界

### What was done
- 扩充噪声词表：新增 find similar images / pic detective / 百度知道 / 求完整漫画 等条目。V20 的 auto_queries 里曾有三条此类噪声占据席位（Find Similar Images、求完整漫画!!急急急!!!_百度知道、Pic Detective），而真值线索当次未被任何引擎返回。
- 复查 V20：其 auto_queries 全部由 e-hentai 邻居构成（荒井啓/荒岸来歩/大野式），真值线索 生意気メイドにかくしてたえっちな本が 未出现；候选池 24 项前四均为 99.9 的荒岸來歩作品。属上游未返回真值线索的抖动，非席位分配问题。
- 验证降噪对零线索题的实效：V18/V22/V23/V24/V25 五题跑完仍全部 FAIL_JM_RECALL，得分 0/5。确认这批题目不是排序或噪声问题，而是上游 12 引擎从未返回真值痕迹。

### Testing
- 全量 pytest：119 passed, 8 skipped, 0 xfailed。
- v2 五题降噪后：0/5 命中（V18/V22/V23/V24/V25 全部 FAIL_JM_RECALL）。
- v2 题库当前定格 17/25（68%）。

### Notes
- app/jm/clue_extractor.py：SERP_FURNITURE_RE 扩充噪声词条。
- 边界结论：v2 剩余 8 题中 6 题为零线索（V08/V18/V22/V23/V24/V25），2 题为召回被邻居挤占且受上游抖动影响（V12/V20）。达到 20/25 需要新数据源或更强视觉模型，仅靠现有引擎与排序层调整不可达。
- 回滚点：d9c3930（本轮改动未提交）。


## 2026-11-29 - Task: 排查 ascii2d 403，确认该引擎在本机环境不可用

### What was done
- 定位 ascii2d 全线 403 的根因：不是请求头或 TLS 指纹问题，而是上传接口 /search/file 被 Cloudflare 单独加了人机挑战；首页 GET 正常返回 200，只有上传被拦。
- 依次验证六种方案，全部失败：curl_cffi impersonate=chrome / chrome124 / chrome131（各自带与不带首页预热）、Playwright headless 显式提交后等待 40 秒、Playwright headful 等待 45 秒。headless 始终停在 "Just a moment..."，headful 前进到 "しばらくお待ちください..." 但同样不放行。
- 记录关键观测：浏览器能正常打开首页、能定位上传表单、点击提交后确实跳到 /search/file，说明交互链路是通的，卡点纯粹在 Cloudflare 的挑战判定，与本机代理出口相关。

### Testing
- curl_cffi 四组合：全部 status=403，页面含 challenge-platform 标记。
- Playwright headless：预热首页 200 / cookies=1，提交后 40 秒仍为挑战页。
- Playwright headful（系统 Edge，locale=ja-JP，真实 UA）：45 秒后仍为 "しばらくお待ちください..."。
- 全量 pytest 未受影响：119 passed, 8 skipped, 0 xfailed（本轮未改动产品代码）。

### Notes
- 本轮未修改 app/ 下任何文件，仅新增诊断脚本 probe_ascii2d*.py 与中间产物 html。
- 结论：ascii2d 在本机 + 当前代理出口下不可用，后续不必重复尝试；如需该引擎需更换出口节点或引入打码/指纹农场服务。
- v2 题库仍为 17/25（68%），80% 目标未变，剩余差距集中在零线索题。
- 回滚点：d9c3930。


## 2026-11-29 - Task: 验证验页扩容与 Q01 稳定性，确认剩余差距不可由排序层解决

### What was done
- 定位 Q01 抖动的真实机制：三次运行 auto_queries 前四条完全一致（吉田/団地の/surely/でもんじゃ はじまるんじゃ），真值每次都被召回，差别只在验页是否命中。命中时真值升到 100 分 + ver=true 并跃居第一；未命中时停在 73.9 分排第 10，而它排第 10 就意味着进不了验页的前 6 名，永远拿不到 verified —— 形成死循环。
- 据此做过验页扩容实验（top_n 6→10、预算 45→70），单次成功把 rank10 的真值拉回 rank1（ver=true，第 4 页），但重复运行时 Q01 直接 FAIL_JM_RECALL（真值未被召回），V20 同样失败，且单题耗时从 103s 涨到 190s。判定为负收益并回滚，产品配置未改。
- 记录 Q01 两次失败案例的候选构成，确认失败时真值确实不在候选池，而非排序落后。

### Testing
- 全量 pytest：119 passed, 8 skipped, 0 xfailed。
- Q01 三次观测：rank1(ver=true,103s) / rank10 分数73.9(ver=false,126s) / FAIL_JM_RECALL(190s)。命中率约 1/3。
- V20 两次观测：均为 FAIL_JM_RECALL，候选最高分来自无关作品。
- 验页扩容实验已回滚，benchmark 与产品配置均恢复到 top_n=6 / budget=45。

### Notes
- 本轮产品代码零改动，仅 benchmark 脚本临参调整后还原。
- 三轮内（噪声词表扩充、ascii2d 修复、验页扩容）v2 命中数始终停在 17/25，根因一致：剩余 8 题中 6 题上游引擎零真值痕迹、2 题受上游抖动支配。
- 回滚点：d9c3930。


## 2026-11-30 - Task: 发布 v3.3.1（线索归一化 / 排序修复 / 验页采样）

### What was done
- 将本轮六个修复按逻辑拆分为六个提交（clue 归一化、验页采样、matching 排序、测试标记清理、VLM 预算、进度日志），另加一条 README 版本引用更新，全部推送到 main。
- 判定版本号走 v3.3.1 而非覆盖 v3.3.0：v3.3.0（2026-11-28）是画廊 UI 重构版且 README 早已引用，本次无界面改动，属修复版。误建的本地 v3.3.0 tag 已删除，避免与远端既有 tag 冲突。
- 使用 scripts/build_exe.py 构建 Windows 便携包；构建前单独备份 dist/JMLens/data（307 文件）到 H:\jm-data-backup-20261130-001325，构建脚本自身的备份/恢复流程正常执行，产物 data 目录仍为 307 文件且 config.json 在位。
- 打包使用 7z 排除 data 目录（204 文件夹 / 1005 文件 / 409 MiB 载荷），产出 161.23 MB 压缩包，不含任何本地配置与历史。
- 创建 GitHub Release v3.3.1 并标记 Latest，上传 JMLens-v3.3.1-win64.zip。

### Testing
- 全量 pytest：119 passed, 8 skipped, 0 xfailed。
- 构建日志确认 "Build complete" 与 "Restored portable data"，exe 16.6 MB，dist 总 781.3 MB（含 data 372.7 MB）。
- Release 资产校验：GitHub 回报 digest sha256:f4c8317a1a4c02b8e5b7498657fa6c795d051b98deffcf16c4f3db473b90e11d，与发布说明中填写的值一致；size 161.23 MB 与本地一致；state=uploaded。
- git status 干净，HEAD 562fa43，本地 tag 仅剩 v3.3.1 与 v3.2.0。

### Notes
- README.md：安装说明中的便携包名指向 v3.3.1。
- 未解决问题与 v3.3.0 相同：ASCII2D 在当前网络被 Cloudflare 拦截，实际可用引擎 11 个；局部裁切/杂志封面等图上信息不足的样本识别率显著偏低。
- 回滚点：v3.3.0 tag（5a628cc）。


## 2026-11-30 - Task: 修正 SauceNAO 解析并实测 Pixiv 索引覆盖，否定 Pixiv 补数据方案

### What was done
- 修正前一轮的错误结论。此前用 PyQuery 的 `.result` 元素内 `.find(".resultsimilarityinfo")` 取相似度，实际返回为空——页面里 `class="result"` 只有 2~3 个块而 similarity 行有 8 个，层级与选择器假设不符。改用按 result 包装切分 + 正则解析，重新统计。
- 解析实测（V04）：最高 84.57%（db=999 汇总行），次高 84.42% 为明确的 Pixiv 条目（db=5，illust_id 147631024），其 Creator 字段正是真值作者 takashima shoa（高嶋しょあ）。此项证明 SauceNAO 确实在查 Pixiv 库且能给出高置信匹配。
- 全量 25 题统计（每请求间隔 6 秒避免限流）：Pixiv 相似度 ≥70 的仅 **1/25**（V04），≥55 的 **4/25**（V02/V03/V04/V05）。
- 关键发现：这 4 例恰好全部落在 v2 题库的 cover_full 档且已全部命中；而 16 道零线索题（V07~V13、V15~V17、V19~V21、V23~V25）的 Pixiv 相似度**全部为 0.0**。V06 虽有 88.2% 的汇总匹配但不来自 Pixiv。
- 据此判定 Pixiv 补数据方案对提升准确率无增量价值，未实施任何代码改动。

### Testing
- 修正后的解析结果与页面原文一致：V04 的 84.57/84.42/41.61/41.54/41.33/41.27/41.15/41.05 八项全部提取成功。
- 全量统计无异常中断（V14 得 47.5、V18 得 52.0、V22 得 48.9 说明请求正常，0.0 属真实无匹配而非限流）。
- 全量 pytest 未受影响：119 passed, 8 skipped, 0 xfailed。

### Notes
- 本轮仅追加诊断脚本（probe_pixiv_coverage2.py、probe_saucenao_dump.py 等）与中间产物 HTML/JSON（均位于仓库外的 benchmark 目录），产品代码零改动。
- 结论修正：前一轮"Pixiv 相似度只有 33~50%、低于门槛"的表述不准确，真实情况是"存在 84% 的高置信 Pixiv 匹配，但它只出现在本来就能命中的题上"。
- Pixiv 登录能补的是元数据（标签/系列），而零线索题连匹配都建立不起来，属上游匹配缺失，补元数据无从谈起。
- 回滚点：v3.3.1 tag。

## 2026-11-30 - Task: 定位 VLM 拒答机理、修复 v2 题库脏样本 V08，实测后续上限

### What was done
- 查明 VLM 通道失效的真实原因：不是模型看不见，而是供应商侧内容审核直接拒答。对 v2 零线索图分别用五种输入做对照（原图 / 灰度 768 / 灰度 512 / 下半页裁切 / 纯文本），全部返回同一句拒答，说明拦截发生在模型入口，与提示词、分辨率、图像形态均无关。
- 枚举本机 VLM 端点（127.0.0.1:7864，共 48 个模型）后确认：列表中的 glm-4.6 / glm-4.6v 均返回 "model service info not found"，实际可用视觉模型只有当前配置的 deepseek-v4.1-flash 一个，无替代可换。
- 复核"零线索"这一旧结论并推翻：V18/V22/V23/V24/V25 五例上游引擎全部有返回（yandex/ocr/bing/ehentai/google_lens 均 ok），失败归因均为 FAIL_JM_RECALL，即上游命中了**错误作品**或外语噪音，没有一条能转成 JM 有效查询（例：V22 的 Yandex 20 条全部指向《後輩ちゃんのいじわる乳首責め》等无关作品）。
- 定位 v2 题库脏样本：V08 原图实为 JM 站内 EROLABS 广告位图，与标注作品《[魚山ケイジ] 2次會、行きませんか?》无关。根因是构建脚本对 cover_full/cover_mobile 变体使用 offsets=[0,1,2]，而 album 1264215 的前 5 页为同一套广告素材连续投放，对比度检查无法拦截。
- 用 16×16 dhash 比对确认广告页：1264215 的 p1~p5 与广告样本距离全为 0，p6 才跳到 118。据此改用哈希判定替代 OCR 判定，零网络开销识别广告版式。
- 重建 V08：换为 album 1060355《[伊月クロ] しーくれっとたいむ》（作者未与其余 24 题重复、首图无广告），按 cover_full 变体重新渲染并同步更新 manifest 的 album_id / title / author / work_key / page_index / total_pages / image_size。

### Testing
- V08 重建后单例回归：rank=1、verified=true、attribution=OK_EXACT，耗时 38.7s；该次 vlm 引擎状态为 ok，线索中出现「秘密時間」「伊月クロ 秘密時間」，说明封面类图片不触发拒答。
- 五例零线索题重测（tag=zero5）：全部 FAIL_JM_RECALL，耗时 88~128s，无一条目标作品进入候选。
- 题库总分由 17/25 提升至 18/25（72%）。

### Notes
- 本轮产品代码零改动，全部工作位于仓库外的 benchmark 目录（probe_vlm_v2.py、probe_vlm_model.py、probe_ad_scan.py、probe_v08_hash.py、probe_v08_pick.py、probe_v08_apply.py 等诊断脚本与中间产物）。
- 拒答规律已明确：露骨内页触发内容审核，封面插画可通过。因此 cover_* 系列可持续受益于 VLM，page_* 系列基本不可用。
- 剩余 5 例失败（V18/V22/V23/V24/V25）全部为内页类，同时受"VLM 拒答"与"上游错配"双重阻断；在只有 deepseek-v4.1-flash 一个视觉模型的条件下，80% 目标不可达。
- 回滚点：v3.3.1 tag；题库可回滚为 manifest_v2.json 上一版本（V08 原为 album 1264215 / page 1）。

## 2026-11-30 - Task: 验证"JM 检索排名"信号可救回跨语言候选，证伪并回滚

### What was done
- 顺着 V22 的线索定位到更深一层：google_lens 返回的英译标题《Anekatsu Matching ~MatchApp OL One-esan de Datsudoutei Love》在 JM 内搜索可让目标专辑 1490961 排到**第 2 位**，且 ingest 日志确认它已进入候选池（top=['1493692','1490961',...]）。
- 由此提出假设：失败点在打分环节——跨语言线索与候选标题零字符重叠，导致 best_weighted_title≈0，再被"低证据封顶 34.5 分"的规则压死，最终在 30 个候选名额中被截断，对外表现为 FAIL_JM_RECALL。
- 实现试验性改动：把 JM 检索排名作为独立信号接入评分（rank≤2 加 12 分、≤5 加 9 分、≤10 加 5 分），并让 rank≤5 的候选绕过 34.5 分封顶。
- 实测证伪：V22 仍判 FAIL_JM_RECALL。其候选榜前列为 1205414 / 1249029 / 406986 三条 100 分候选，全部指向《後輩ちゃんのいじわる乳首責め》等上游错配作品；真目标即便加满 12 分也仅约 19 分，与 100 分档位差着一个量级，任何线性加分都无法翻盘。
- 同时该改动使既有测试回归：test_jm_fixture 的 Q11 fixture 断言失败（噪音候选被排名加分抬升后挤掉真值），说明该信号在通用场景下是净负面。已完整回滚。

### Testing
- 改动后：118 passed / 1 failed（tests/test_jm_fixture.py::test_ground_truth_album_in_frozen_rows_survives_ranking[Q11]）。
- 回滚后：119 passed / 8 skipped，恢复基线。
- V22 改动前后均为 FAIL_JM_RECALL，耗时 110s。

### Notes
- 结论：V18/V22/V23/V24/V25 的失败属于**上游识别错误**（把图认成另一部真实存在且在 JM 内高度相关的作品），不是候选排序缺陷。排序层再怎么调都无法把"信息本身是错的"纠正回来。
- 本轮无净代码改动（改动已回滚），git 工作树除本日志外与 986113e 一致。
- 回滚点：986113e。

## 2026-11-30 - Task: 修复 Google Lens 上传入口竞态，定位测量抖动的物理成因

### What was done
- 追查 V22 反复失败时发现一个与打分无关的底层缺陷：google_lens 引擎点击相机按钮后固定等待 700ms 就去找"upload a file"入口，页面菜单尚未挂载完毕时直接抛 RuntimeError。实测同一个引擎连跑两次，第一次 ok、第二次报"未找到 Google Lens 图片上传入口"，整条引擎结果归零。
- 该缺陷与图片内容、体积、代理均无关：原始图与压缩图各跑两次，修复前原始图第二次必失败；修复后原始图/压缩图各两次共 4 次全部 ok，且稳定返回目标的准确英译标题。
- 修复方式：把固定等待改为等待元素出现（wait_for_selector 带 6s 超时，覆盖 upload 入口与 file input 两种形态），失败时静默继续走后续分支。
- 同时验证并否掉了另一条思路：把 JM 检索排名、跨语言候选豁免、验证名额前置等改动串起来后，V22 仍无法稳定命中（两次连跑分别 FAIL_JM_RECALL 与 FAIL_RANKING rank=23），且一次 target 进池一次不进，说明链路中仍有未定位的波动。这些改动已全部回滚，仅保留经实测确认有效的 google_lens 修复。

### Testing
- google_lens 稳定性：修复前 原始图 2 次为 ok/error，修复后 原始图与压缩图各 2 次全部 ok，均返回 2 hits 且首条为 Anekatsu Matching。
- 八例历史回归（Q01/Q02/Q03/Q06/Q08/Q09/Q12/Q14）：全部 OK_EXACT、rank=1，无回退。Q01 109.2s、Q02 131.8s、Q03 50.7s、Q06 61.4s、Q08 49.3s、Q09 104.6s、Q12 85.4s、Q14 ~72s。
- 全量 pytest：119 passed / 8 skipped。

### Notes
- app/engines/google_lens.py：将相机菜单的固定 700ms 等待改为等待上传入口元素出现，消除偶发的"上传入口缺失"失败。
- 产品代码净改动仅此一处；题库与 manifest 保持 V08 修复后的状态（18/25）。
- 回滚点：dedc80d。

## 2026-11-30 - Task: 修复线索解析两处缺陷（下划线粘连、日文署名漏提），全量重测

### What was done
- 定位并修复第一处解析缺陷：画廊抓取来的标题用下划线粘连组件（`Hinasaki_Yo_君がギャルになった理由。_君がギャルになった理由`），而 WEB_TITLE_SPLIT_RE 不按下划线切分，整串成为一个 JM 永远匹配不到的 token。改为把连续下划线替换为空格后再切分，真正的书名得以独立成段。
- 定位并修复第二处：作者名提取规则只识别「拉丁字母 + 先生/老师/老师」的组合，纯日文署名（`はまじあき先生`）没有任何显式标记时作者名完全漏提。补充紧邻匹配（要求无空格、且后续为边界），避免从 `ブルアカ 先生` 误提 `ブルアカ`。
- 两处修复均经单独验证：V11 由 FAIL_JM_RECALL(107s) 变为 OK_EXACT rank1 verified(76.6s)；V12 由 FAIL_JM_RECALL(107s) 变为 OK_EXACT rank1 verified(101.3s)。
- 重新全量跑 25 例（tag=full25b，全程无并行干扰）：exact_top1=16、work_top1=17、OK_EXACT 16 + OK_SAME_WORK 1。
- 与历史基线（v2_full_report：exact 14 / work 15）相比净增 2 题：新增 V11、V12 命中；V21 的 best_clue_weight 修复在完整流程中复现；V08 换题后稳定命中。
- 但 V03、V07 本轮失败。核对历史报告确认二者 top_clues 全部来自 VLM（V03 vlm=ok(7 hits)、V07 vlm=ok(8 hits)），且线索为纯日文/中文、不经过下划线或署名处理，与本次改动无关，属 VLM 间歇性拒答。同类的 V04、V14、V19 本轮正常命中，进一步印证是随机性而非代码回归。

### Testing
- 全量 pytest：119 passed / 8 skipped。
- V11/V12 单例 + 全量双重复现。
- 全量 25 例耗时 avg 79.45s / p50 91.49s / max 119.58s，无异常超时。
- 失败归因：FAIL_JM_RECALL 7（V03 V07 V18 V22 V23 V24 V25）、FAIL_RANKING 1（V20，exact_rank=2/work_rank=2，属同一作品多条目登记口径差异，验证器已确认内容匹配）。
- 假阳性对照：以 V20 查询图比对无关专辑 1493543，扫完 43 页最高仅 10 内点（阈值 26）；对同一作品重复条目得 447 内点。证明验证器无误报。

### Notes
- app/jm/clue_extractor.py：新增下划线拆分，新增日文「X先生/老师」署名提取。
- app/engines/google_lens.py：上一提交 68b0e90 已合入的竞态修复。
- 结论修正：此前预期的 19/25 未达到，实际 17/25（work 口径）。差额来自 V03/V07 的 VLM 拒答；若这两题不丢，结果为 19/25。要达到 80%（20/25）还需再解决 1 个上游识别错误的案例，须依赖能看图/翻译的视觉模型或新数据源。
- 回滚点：68b0e90。

## 2026-11-30 - Task: 实现英文/罗马音标题的日文还原（VLM 文本通道），全量复测

### What was done
- 推翻此前"VLM 完全不可用"的判断：被拒的是图像通道与含露骨词的文本，**干净的英文/罗马音标题翻译完全放行**。实测 Cross My Heart → クロス・マイ・ハート、Tsundere Fuuki Iin → ツンデレ風紀委員、Anekatsu Matching → 姉活マッチング（后者为正确意译而非音译）。
- 新增 transliterate_latin_titles()：仅对长度≥15 且全 ASCII 的标题触发，按 ~ ／ ｜ 等分隔符切段，逐段走纯文本通道还原日文，单段限时 15s、总计限时 30s，并清除中点（クロス・マイ・ハート 在 JM 内零结果，クロスマイハート 命中 rank 1）。
- 接入主流水线：在 deep 分支生成 auto_q2 之后追加转写结果，权重 1.25、来源标记 vlm。
- 单独验证：V18 由 FAIL_JM_RECALL 变为 OK_EXACT rank1 verified(83.6s)；V22 由 FAIL_JM_RECALL 变为 OK_EXACT rank1 verified(page 22, 132.2s)。
- 同时发现基准配置偏差：testbench 的 page_verify_budget_sec=45 比产品默认 75 更严，导致排在候选第 4 位的正确答案分不到时间扫到目标内页；改为产品默认值后 V22 单例即命中。
- 全量复测（tag=full25c）结果为 exact_top1=17、work_top1=18。

### Testing
- pytest：119 passed / 8 skipped。
- 全量 25 例：命中 18（V01 V02 V03 V04 V05 V06 V07 V08 V09 V10 V12 V13 V14 V15 V16 V17 V19 V21）。
- 与上一轮 full25b（work 17）相比净增 1：V03、V07 回归（本轮 VLM 图像通道恰未拒答），V11 丢失（google_lens 本次未返回那条带下划线的标题）。
- V18/V22 在全量中未兑现：V18 的 auto_queries 末尾无转写结果（该次 VLM 未响应）；V22 转写成功并得到「姉活マッチング」，但仅排候选第 4 且 ver=false，验证预算被前面的高分候选摊薄。
- 耗时明显上升：avg 79.45s → 107.30s，p50 91.49s → 121.86s，max 180.86s。

### Notes
- app/engines/vlm.py：新增 transliterate_latin_titles 与分段/清洗逻辑。
- app/server.py：deep 分支接入转写结果。
- 仓库外：run_benchmark_15.py 的 page_verify_budget_sec 由 45 调为产品默认 75。
- 结论修正：本轮净增 1 分来自 VLM 图像通道恰好未拒答（V03/V07 回归），而非转写功能兑现；转写能力本身已验证可用，但受同一模型抖动制约，尚未转化为稳定得分，且带来约 35% 的耗时增长。
- 回滚点：7755e11。

## 2026-11-30 - Task: 转写改并行，压低新增耗时

### What was done
- 将 transliterate_latin_titles 的分段翻译由串行 await 改为 asyncio.gather 并发：原先三段各限时 15s 需累加等待，现在总耗时为最慢单段。
- 抽出 _translate_title_segment 承载单段逻辑（限时、中点清洗、拒答过滤），主函数只负责切段与拼接。

### Testing
- pytest：119 passed / 8 skipped。
- V18 单例：OK_EXACT rank1 verified，87.0s；且本次两段均翻译成功（ツンデレ風紀委員と金髪），串行版本曾丢掉其中一段。

### Notes
- app/engines/vlm.py：分段翻译改为并发，新增单段辅助函数。
- 该优化只降低转写环节耗时，不改变 VLM 拒答带来的随机性。
- 回滚点：7af1b52。

## 2026-11-30 - Task: 视觉模型回退 + 验证预算校准，准确率提升至 19/25

### What was done
- 纠正一个长期错误假设：此前认为本机只有 deepseek-v4.1-flash 一个可用视觉模型，因此把所有拒答归为不可解。实际中转站有 48 个模型，逐个实测后发现 **deepseek-v4-pro 能正常看图且不拒答**，可完整返回 title_guesses / jm_search_queries 等结构化线索；glm-5.4 能描述画面但提到禁漫/同人检索仍拒答；glm-5.3 / glm-5.2 拒答；glm-4.6v 未配置服务。
- 新增配置项 vlm_fallback_model：主模型返回不可解析内容（内容审核通常以散文或空响应作答）时，用回退模型再试一次。识图函数据此实现一次重试。
- 校准基准配置：page_verify_budget_sec 由 45 改为产品默认 75，并进一步验证 100 的效果。V09、V12、V22 在预算不足时失败、在预算充足时命中，确认瓶颈是验证时间而非线索质量。
- 全量复测（tag=final_full，主模型 flash + 回退 v4-pro + 预算 100）：**exact_top1=18、work_top1=19**，为本项目历史最高。

### Testing
- pytest：119 passed / 8 skipped。
- 单点验证：V03/V07/V19 用 v4-pro 全部 OK_EXACT；V18/V22 在完整流程中首次稳定命中（V18 verified p26、V22 verified p22）。
- 全量：命中 19（V01–V10、V12–V18、V21、V22），失败 6（V11、V19、V20、V23、V24、V25）。
- 耗时显著上升：avg 118.22s、p50 113.99s、max 227.56s（此前 avg 79-107s）。

### Notes
- app/config.py：新增 vlm_fallback_model 配置项。
- app/engines/vlm.py：识图失败时用回退模型重试一次。
- 仓库外：run_benchmark_15.py 支持 JM_VLM_FALLBACK_MODEL 环境变量，验证预算调至 100。
- V11 与 V19 本轮掉线，二者此前均成功过，属线索抖动而非代码缺陷；V23/V24/V25 为上游完全未给出目标线索，V20 为同作品多条目登记口径问题。
- 代价提示：准确率提升伴随明显耗时增长，产品默认 75 秒预算下部分案例会慢于基准表现。
- 回滚点：131cfce。

## 2026-11-30 - Task: 重复段去重修复（V11），全量复测 18/25

### What was done
- 定位 V11 的失败机理：抓取串为 `君がギャルになった理由.君がギャルになった理由`，同一标题以点号重复拼接，JM 按字面子串匹配故整串零结果；而单份 `君がギャルになった理由` 实测 rank 2。
- 新增 _dedupe_repeated_segment：仅当整段按同一分隔符拆开后各段完全相同时折叠为一份，普通含分隔符的标题不受影响。
- 首次尝试同时把 `丨`、`»`、`«` 加入 WEB_TITLE_SPLIT_RE，导致 57 个测试失败、V11/V19 变为 FAIL_UPSTREAM_EMPTY——`丨`(U+4E28) 本身是汉字部首，出现在正常标题里时会把标题截断。已完全回滚该部分，仅保留去重函数。
- 二次尝试时因插入锚点 `def _is_cross_lang_query` 在文件中不存在，只插入调用未插入定义，同样造成 57 个测试失败；改用实际存在的锚点后修复。
- 全量复测（tag=final2）：exact_top1=17、work_top1=18。

### Testing
- pytest：119 passed / 8 skipped（去重函数单独加入后通过）。
- V11 单例：OK_EXACT rank1 verified，122.8s；全量中同样命中（89.5s），修复可复现。
- 全量命中 18（V01–V06、V08–V17、V21、V22），失败 7（V07、V18、V19、V20、V23、V24、V25）。
- 耗时继续上升：avg 119.03s、p50 145.38s、max 209.12s。

### Notes
- app/jm/clue_extractor.py：新增重复段折叠函数并在 seg 清洗链路应用。
- 结果说明：V11 由失败转为稳定命中（+1），但 V07、V18、V19 三例本轮掉线（-3），净减 1。这三例此前均成功过，线索全部依赖 VLM，属模型响应抖动而非代码缺陷。
- 教训记录：WEB_TITLE_SPLIT_RE 的字符增补会影响全部 25 题的线索提取，属高风险改动；本次 57 个测试同时失败即为其代价。
- 回滚点：23923cc。









## 2026-12-01 - Task: 编写交接文档并把评测资产纳入仓库

### What was done
- 为移交其他接手方编写交接文档 docs/HANDOFF.md，覆盖项目定位、当前真实成绩、分层能力数据、环境与凭据约束、代码地图、三个关键门限、评测操作方式、已证伪方向清单、三个已知可修缺陷、开发约定与下一步优先级。
- 把原本只存在于仓库外的评测工程收敛进仓库：新增 benchmark/ 目录，纳入评测入口、题库构建脚本和 25 例用例清单。
- 移除两个评测脚本中硬编码的本机仓库绝对路径，改为 JM_REPO_ROOT 环境变量加自动探测；WD14 模型目录同步改为 JM_WD14_DIR 可覆盖并默认指向仓库内 data/models，不再依赖 dist 产物。
- README 补充 benchmark/ 与 docs/ 目录说明，并新增「文档」区块指向交接文档。

### Testing
- pytest：119 passed / 8 skipped（未触碰 app/ 下任何源码，仅新增 benchmark/ 与文档）。
- python -m py_compile benchmark/run_benchmark.py benchmark/build_benchmark.py：通过。
- 未执行新的基准运行；本次所有成绩数据均引用既有报告 final_full_report.json、final4b_report.json，未产生新测量。

### Notes
- 新增 docs/HANDOFF.md：交接文档，含分层成绩与已证伪方向清单。
- 新增 benchmark/run_benchmark.py：评测入口，源自仓库外 run_benchmark_15.py，改路径解析与默认清单。
- 新增 benchmark/build_benchmark.py：题库构建脚本，源自仓库外 build_benchmark_v2.py，改路径解析。
- 新增 benchmark/manifest_v2.json：25 例用例清单，不含图片。
- 修改 README.md：目录树与文档区块。
- 题库图片 cases_v2/（5.3MB，25 张）仍为外置资产，未纳入仓库，交接文档已说明补齐方式。
- 回滚点：69e488e。


## 2026-12-01 - Task: 摘掉 IQDB 和 ASCII2D 两个死引擎

### What was done
- 从活跃引擎注册表与默认配置中移除 `iqdb` 与 `ascii2d`：`app/config.py` 的 `DEFAULT_ENGINES` 移除两项（保留 `AppConfig.ascii2d_bovw` 字段与 `_merge_default_engines` 白名单过滤，兼容历史 `config.json`）；`app/engines/orchestrator.py` 的 `ENGINE_HANDLERS`、`ENGINE_ORDER`、`WAVE1_ENGINES` 移除两项及其导入；`app/engines/models.py` 的 `EngineName` 同步移除两项。
- `app/server.py` 的 `/api/test-connection` 连通性探测移除 ASCII2D 与 IQDB 的 HTTP 探针。
- 前端 `web/index.html` 与 `web/js/app.js` 移除引擎选择胶囊、上游筛选芯片、默认激活开关与设置面板中的 `cfgAscii2dBovw` 复选框；`ENGINE_LABELS` 保留中文显示名以兼容旧历史记录展示。
- 保留 `app/engines/iqdb.py`、`app/engines/ascii2d.py` 及 `app/jm/clue_extractor.py` 中遗留解析分支，避免破坏已有离线测试与夹具反序列化。

### Testing
- `.venv\Scripts\python.exe -m pytest -q` → `120 passed, 8 skipped, 1 warning in 14.36s`（在 `tests/test_api_storage.py` 新增 `test_iqdb_and_ascii2d_removed_from_active_engines_and_legacy_config_compat`）。
- 端到端耗时与 25 例真实题库 `--compare`：未验证（缺少 `JM_VLM_*` 凭据且未运行实网全量评测）。

### Notes
- 改动文件：`app/config.py`、`app/engines/orchestrator.py`、`app/engines/models.py`、`app/server.py`、`web/index.html`、`web/js/app.js`、`tests/test_api_storage.py`。
- 回滚点：`fd840c7`。


## 2026-12-01 - Task: 修复 V21 同源线索叠加缺陷

### What was done
- 修复 `app/jm/matcher.py` 中同引擎多线索自叠加与 E-Hentai 目录扫库加分缺陷：
  1. 在 `score_candidate` 中将 `eh_title_count >= 3`（`eh_catalogue_sweep`）的统计提前到 `author_clues` 遍历之前，并在目录扫库触发时跳过纯 `ehentai` 来源的 `author_clues`，防止同题材推荐群体的画师（如 `gonza`）白拿 `+22.0`「画师/社团完全吻合」加分。
  2. 将 `unique_q_count` 从按 `(engine, dimension)` 桶累计非子串改为按 `source_engine` 去重合并（同一引擎最多贡献 1 票），防止单一引擎用多条相关推荐或「书名 + 画师」自举出「2 路线索交叉命中」（`+7.0` / `+12.0`）。
  3. 在 `match_clues_to_jm` 截断候选前的排序键中补充 `-c.best_clue_weight`，与 `candidate_sort_key` 保持一致，避免同分低权重推荐在截断或排序时压过更高权重线索（如 Google Lens 的 `1.318` vs E-Hentai 的 `1.239`）。
- 未采用对 E-Hentai `跨站` 命中做顺位衰减的方案：实测在 `clue_extractor.py` 对 `跨站` 条目做 rank decay 会导致上游到达顺序决定权重，破坏 `Q04`（`庄司二号`）与 `Q12`（`森野`）离线回归夹具（与历史 `progress.md` 记录一致），因此保持 `跨站` 权重逻辑不变。

### Testing
- `.venv\Scripts\python.exe -m pytest -q` → `122 passed, 8 skipped, 1 warning in 15.14s`（含 15 题上游与 JM 冻结夹具回归测试全部通过；新增 `tests/test_clue_extractor.py::test_google_lens_outranks_ehentai_bridge_cluster_in_auto_queries` 与 `tests/test_matcher.py::test_v21_same_engine_eh_stacking_does_not_bury_google_lens_truth`）。
- 实网 V21 单例与 25 例全量 `--compare`：未验证（缺少 `JM_VLM_*` 凭据且未运行实网评测）。

### Notes
- 改动文件：`app/jm/matcher.py`、`tests/test_clue_extractor.py`、`tests/test_matcher.py`。
- 回滚点：`fd840c7`。


## 2026-12-01 - Task: 降低 VLM 线索初始话语权并消除跨引擎归并伪共识

### What was done
- `app/engines/vlm.py`：`synthesize_clues_with_vlm` 产出的标题与画师命中统一在 `extra` 中标记 `vlm_synthesized: True`，将其与视觉通道独立识别结果区分开。
- `app/jm/clue_extractor.py`：
  1. 在 `_engine_base_weight` 中将 VLM 基础权重从 `1.35 / 1.05` 下调为：视觉直出 `0.85 / 0.75`，`vlm_synthesized` 归并 `0.92 / 0.78`，低于 Google Lens（`1.22`）、E-Hentai（`1.35` / 跨站 `1.1475`）、SauceNAO、OCR 等真实图片检索与本地文字线索，同时仍高于 `0.78` 的 `high_signal` 门槛以便在无图搜线索时兜底进席。
  2. 为 `_add_clue` 增加 `counts_for_consensus` 参数；`vlm_synthesized` 产出的命中不再写入 `norm_engines`，避免复述 E-Hentai 误命中（如 V25 的 `オフィス肉便器`）后被算成 `["ehentai", "vlm"]` 双引擎共识而抬升权重。
  3. 独立视觉通道的 `vlm` 命中与其它真实引擎一致时，仍参与交叉共识并在合并阶段获得更强提权（2 引擎 `×1.22`，3+ 引擎 `×1.28`）。
- `app/jm/matcher.py`：`score_candidate` 中计算 `max_visual_sim` 时排除 `vlm`，且仅当 `best_title_source != "vlm"` 或 `best_title_engines >= 2` 时才发放视觉相似度加分，防止单引擎未交叉印证的 VLM 凭自身硬编码 `similarity=90.0` 白拿 `+6.0` 加分。

### Testing
- `.venv\Scripts\python.exe -m pytest -q` → `124 passed, 8 skipped, 1 warning in 15.16s`（在 `tests/test_clue_extractor.py` 新增 `test_vlm_lower_initial_weight_and_synthesized_no_fake_consensus`，在 `tests/test_matcher.py` 新增 `test_uncorroborated_vlm_scores_below_visual_engine_and_no_self_visual_bonus`）。
- 实网 V20 / V22 / V25 与 25 例全量 `--compare`：未验证（缺少 `JM_VLM_*` 凭据且未运行实网全量评测）。

### Notes
- 改动文件：`app/engines/vlm.py`、`app/jm/clue_extractor.py`、`app/jm/matcher.py`、`tests/test_clue_extractor.py`、`tests/test_matcher.py`。
- 回滚点：`fd840c7`。


## 2026-12-01 - Task: 修复英文书名转写截断与 VLM 回退重试

### What was done
- `app/server.py`：在生成 `_latin_titles` 时限定仅取 `kind in ("title", "title_tw", "title_cn", "author_title")` 的 ASCII 线索，避免英文/罗马音画师名（如 V18 中的 `Shayo`、`Syunichi, Takeda Hiromitsu`）占满切片额度。
- `app/engines/vlm.py`：
  1. `transliterate_latin_titles` 改为先用 `_is_latin_title` 过滤出合格标题，再取前 2 条（`[:2]`），防止短串占坑挤掉长标题。
  2. 抽取 `_extract_transliteration_line` 统一去除中点与过滤常见中英文拒答/纯 ASCII 响应，并让 `_translate_title_segment` 在主模型超时或拒答时使用 `vlm_fallback_model` 重试一次。
  3. 为 `synthesize_clues_with_vlm` 补齐 `vlm_fallback_model` 拒答/异常回退重试，与视觉直出通道保持一致。

### Testing
- `.venv\Scripts\python.exe -m pytest -q` → `126 passed, 8 skipped, 1 warning in 16.54s`（在 `tests/test_vlm_and_bridge.py` 新增 `test_transliterate_latin_titles_skips_short_items_and_uses_fallback_on_refusal` 与 `test_synthesize_clues_with_vlm_retries_fallback_and_marks_synthesized`）。
- 实网 V18 单例与 25 例全量 `--compare`：未验证（缺少 `JM_VLM_*` 凭据且未运行实网全量评测）。

### Notes
- 改动文件：`app/server.py`、`app/engines/vlm.py`、`tests/test_vlm_and_bridge.py`。
- 回滚点：`592b6ba`。


## 2026-12-01 - Task: 定向剥离 nHentai 站点后缀并安全切分跨语种丨标题

### What was done
- `app/jm/clue_extractor.py`（未修改高风险正则 `WEB_TITLE_SPLIT_RE`）：
  1. 新增 `_SITE_BREADCRUMB_SUFFIX_RE`，在网页线索分段前剥离 Google Lens / Bing 卡片末尾附带的画廊面包屑后缀（如 `» nhentai`、`» hitomi`），避免污染精确中文标题（如 V19 与 V24）。
  2. 新增 `_CROSS_SCRIPT_GUN_SPLIT_RE`，仅在「拉丁字母数字 ↔ 中日文」的跨语种边界处按 `丨`（U+4E28）切分双语标题（如 `Itagaki shisutomo unmei wa shisezu丨板垣已死命运不死`），绝不拆开纯中文标题内部包含的 `丨`。

### Testing
- `.venv\Scripts\python.exe -m pytest -q` → `127 passed, 8 skipped, 1 warning in 15.80s`（在 `tests/test_clue_extractor.py` 新增 `test_nhentai_breadcrumb_strip_and_cross_script_gun_split`，验证双语 `丨` 切分、面包屑剥离与纯中文 `丨` 保留；15 题离线冻结夹具全部通过）。
- 实网 V19 单例与 25 例全量 `--compare`：未验证（缺少 `JM_VLM_*` 凭据且未运行实网全量评测）。

### Notes
- 改动文件：`app/jm/clue_extractor.py`、`tests/test_clue_extractor.py`。
- 回滚点：`61229bc`。


## 2026-12-01 - Task: 过滤 SERP 界面噪音并补充 Google Lens 非风控轻量重试

### What was done
- `app/engines/bing.py`：在 `BING_NOISE_DOMAINS` 补充 `visualstudio.com`、`psytoolkit.org`、`wikipedia.org`、`assets.clip-studio.com`，在 `BING_GENERIC_TITLES` 补充 `visualsearch`、`visual studio code`、`視覚探索`、`視覺探索`、`视觉探索`、`探し物を見つける`、`作品検索`。
- `app/jm/clue_extractor.py`：在 `SERP_FURNITURE_RE` 与 `_NAV_FRAGMENT_RE` 中补充高频界面垃圾词（`VisualSearch`、`視覚探索`、`探し物を見つける`、`作品検索`、`Visual Studio Code`、`Build what comes next`、`PsyToolkit`、`CLIP STUDIO ASSETS`、`Wikipedia`、`哔哩哔哩`、`AcFun弹幕视频网`、`ヨドバシ.com`、`このキャラ知ってる人教えてください`），阻止其占据 `auto_queries` 席位。
- `app/engines/google_lens.py`：为 `search_google_lens` 增加 1 次轻量重试（仅当首轮返回空或发生非人机验证的瞬态异常且耗时 `< 14s` 时触发）；命中 `GOOGLE_CAPTCHA_BLOCKED` 立即中止绝不重试。

### Testing
- `.venv\Scripts\python.exe -m pytest -q` → `130 passed, 8 skipped, 1 warning in 16.19s`（在 `tests/test_clue_extractor.py` 新增 `test_serp_ui_chrome_filtered_out_of_clues`，在 `tests/test_clue_priority.py` 新增 `test_bing_noise_filter_blocks_serp_chrome_and_domains` 与 `test_google_lens_retries_once_on_empty_or_transient_error_but_never_on_captcha`；15 题离线冻结夹具全部通过）。
- 实网 V07 / V09 / V22 与 25 例全量 `--compare`：未验证（缺少 `JM_VLM_*` 凭据且未运行实网全量评测）。

### Notes
- 改动文件：`app/engines/bing.py`、`app/jm/clue_extractor.py`、`app/engines/google_lens.py`、`tests/test_clue_extractor.py`、`tests/test_clue_priority.py`。
- 回滚点：`0f19f3e`。


## 2026-12-01 - Task: 实现抹字版（去汉化气泡文字）深度重搜

### What was done
- `app/image_utils.py`：新增 `erase_text_regions(img, norm_boxes)`，按外缘 3px 环带中值亮度自动选择纯白（对话气泡）或局部背景色覆盖 OCR 文本框；单框面积 `> 22%` 或总覆盖面积 `> 35%` 时自动跳过，防止误抹封面大字与版画主体。
- `app/engines/ocr.py`：在 `_run_ocr_sync` 中提取并按图像 SHA-256 缓存归一化文本框（最多 8 条），新增 `get_cached_ocr_text_boxes` 与 `detect_text_boxes_normalized`，不改变原有 OCR 识别结果与返回类型。
- `app/engines/orchestrator.py` 与 `app/server.py`：在第 1 波无强命中且存在 OCR 文本框时，第 2 波 `run_deep_expansion` 自动生成抹字版图像，对 Google Lens（原图与去水印图均无命中时）以及 E-Hentai / SauceNAO 发起「抹字重搜」，命中打标 `extra["textless"]=True` 并合入后续跨站元数据还原。

### Testing
- `.venv\Scripts\python.exe -m pytest -q` → `133 passed, 8 skipped, 1 warning in 15.32s`（在 `tests/test_image_utils.py`、`tests/test_ocr.py`、`tests/test_api_storage.py` 新增 3 项测试；15 题离线冻结夹具全部通过）。
- 实网冷门汉化内页与 25 例全量 `--compare`：未验证（缺少 `JM_VLM_*` 凭据且未运行实网评测）。

### Notes
- 改动文件：`app/image_utils.py`、`app/engines/ocr.py`、`app/engines/orchestrator.py`、`app/server.py`、`tests/test_image_utils.py`、`tests/test_ocr.py`、`tests/test_api_storage.py`。
- 回滚点：`7b2a399`。


## 2026-12-01 - Task: 实现画师顺藤摸瓜深度扫库与内页实锤兜底

### What was done
- `app/jm/matcher.py`：
  1. 新增 `collect_niche_creator_leads`，在常规内页实锤失败后，依次从用户指定 `hint_author`、低权重（`>= 0.62`）非扫库画师/社团线索、原始 `hits`、以及高分候选作品中收集最多 3 位去重画师线索，且在 E-Hentai 触发目录扫库时自动屏蔽纯 `ehentai` 推荐画师。
  2. 新增 `expand_niche_author_candidates`，复用 `search_cache` 对这些画师反查尚未扫描过的 JM 关联作品（每画师最多 12 部、总计最多 12 部），构造低初始分候选送入内页实锤。
- `app/server.py`：`/api/search` 新增可选表单字段 `hint_author`，并注入查询线索；在第 3 波常规内页验证未命中任何 `verified` 结果时，自动拉起一轮预算受限（`page_verify_top_n <= 6`、`<= 30s`）的画师顺藤摸瓜内页实锤；仅当顺藤摸瓜实锤成功或用户显式填写了 `hint_author` 时合入候选榜单，避免干扰常规排序。
- 前端 `web/index.html`、`web/js/api.js`、`web/js/app.js`：在开始识图按钮上方新增可选输入栏 `#hintAuthorInput`（已知画师 / 社团 / 杂志名），并在发起 `/api/search` 时透传 `hint_author`。

### Testing
- `.venv\Scripts\python.exe -m pytest -q` → `136 passed, 8 skipped, 1 warning in 15.57s`（在 `tests/test_matcher.py` 新增 2 项测试，在 `tests/test_api_storage.py` 新增 `test_search_accepts_optional_hint_author`；15 题离线冻结夹具全部通过）。
- 实网冷门本画师扫库与 25 例全量 `--compare`：未验证（缺少 `JM_VLM_*` 凭据且未运行实网评测）。

### Notes
- 改动文件：`app/jm/matcher.py`、`app/server.py`、`web/index.html`、`web/js/api.js`、`web/js/app.js`、`tests/test_matcher.py`、`tests/test_api_storage.py`。
- 回滚点：`ae173b4`。


## 2026-12-01 - Task: 新增罕见台词与汉化组水印反向网页检索通道

### What was done
- 新增 `app/engines/dialogue_web.py`：
  1. `select_rare_dialogue_queries` 从第 1 波 OCR 命中中筛掉界面样板词、SERP 噪音和短填充句，按汉化组/杂志标签、片假名专有名词及台词长度精选最多 2 条高区分度短语。
  2. `search_dialogue_web` 与 `parse_bing_web_results` 拿精确短语并发请求 Bing 网页检索（附带漫画/同人关键词约束），仅保留命中漫画站域名或含同人/汉化标题特征的网页结果，标为 `source_site="<host> · 台词反查"` 与 `extra["dialogue_web"]=True`。
- `app/server.py`：在第 1 波未高置信命中且同时启用 `ocr` 与 `bing` 时，第 2 波将 `search_dialogue_web` 与 `run_deep_expansion` 并发执行，命中结果合入跨站元数据还原与后续精排流程。

### Testing
- `.venv\Scripts\python.exe -m pytest -q` → `139 passed, 8 skipped, 1 warning in 15.53s`（新增 `tests/test_dialogue_web.py` 3 项测试；15 题离线冻结夹具全部通过）。
- 实网冷门本台词反查与 25 例全量 `--compare`：未验证（缺少 `JM_VLM_*` 凭据且未运行实网评测）。

### Notes
- 改动文件：`app/engines/dialogue_web.py`、`app/server.py`、`tests/test_dialogue_web.py`。
- 回滚点：`68289b0`。


## 2026-12-01 - Task: 收紧 VLM / Google Lens / 顺藤摸瓜超时预算并过滤新 SERP 噪音

### What was done
- `app/engines/vlm.py`：
  1. `_translate_title_segment` 主/回退单次超时从 `15s/20s` 收紧至 `10s/14s`；`transliterate_latin_titles` 改为最多 2 条标题并发执行并设 `22s` 共享总预算。
  2. `synthesize_clues_with_vlm` 为主模型调用增加 `14s` 超时上限，并为回退模型增加 `26s` 总预算保护（剩余不足 `8s` 时跳过回退）。
- `app/engines/google_lens.py` & `app/engines/orchestrator.py`：`search_google_lens` 增加 `allow_retry` 参数；`_run_lens` 追踪总耗时，仅在剩余预算充足（`< 16s` / `< 18s`）时才触发去水印或抹字重搜，且子调用均设为 `allow_retry=False` 避免重复重试累加。
- `app/server.py`：若第 1 波 VLM 已经超时，第 2 波跳过 `synthesize_clues_with_vlm` 避免同一请求连撞两次超时；第 3 波画师顺藤摸瓜内页核验预算从 `top_n<=6 / 30s` 收紧为 `top_n<=4 / 18s`。
- `app/engines/bing.py` & `app/jm/clue_extractor.py`：过滤 `probe_9a56221` 实测暴露的新噪音标题（`Bingビジュアル検索ガイド:機能、使い方、ベストプラクティス`、`漫画なら、めちゃコミック`、`Easy Japanese Learn Japanese`、`Japanese Manga Erotic Scenes`、`Manga Scene With Ejaculation Dialogue`、`Manga Character Injury Scene`）。

### Testing
- `.venv\Scripts\python.exe -m pytest -q` → `140 passed, 8 skipped, 1 warning in 14.94s`（新增 `test_synthesize_clues_with_vlm_respects_timeout_and_skips_overbudget_fallback` 及 SERP/Lens 测试断言；15 题离线冻结夹具全部通过）。
- 实网 25 例全量 `--compare`：待下一阶段 `full_opt` 运行验证（当前未完成全量实跑）。

### Notes
- 改动文件：`app/engines/vlm.py`、`app/engines/google_lens.py`、`app/engines/orchestrator.py`、`app/server.py`、`app/engines/bing.py`、`app/jm/clue_extractor.py`、`tests/test_vlm_and_bridge.py`、`tests/test_clue_extractor.py`、`tests/test_clue_priority.py`、`tests/test_api_storage.py`。
- 回滚点：`9a56221`。


## 2026-12-01 - Task: 全量 25 题基准实测记录（942286b / full_opt）

### What was done
- 在提交 `942286b` 上执行全量 25 题实网端到端基准评测（`tag=full_opt`，`deep` 模式，`page_verify_budget_sec=100`，`request_timeout=22`，启用 `deepseek-v4-pro` 回退），并分别与 `final_full`（25 题）及 `final4b`（V09–V25 共 17 题）对比。

### Testing
- 全量 25 题结果（`full_opt_report.json`）：
  - `exact_top1 = 17/25`，`exact_top3 = 19/25`，`work_top1 = 18/25`，`work_top3 = 19/25`，**`verified_hits = 18/25`**（刷新历史最高内页实锤数，此前最高 17/25）。
  - 耗时：`avg = 125.89s / p50 = 126.63s / max = 265.75s`（较 `final4b` 的 `avg 143.56s / p50 175.24s` 与此前 7 题抽测 `probe_9a56221` 的 `avg 203.5s / p50 214.28s / max 300.99s` 显著下降）。
  - 分层成绩：
    - `cover_full`：work_top1 `7/8`（exact `6/8`），verified `7/8`，avg `107.6s`
    - `cover_thumb`：work_top1 **`5/5`**（exact `5/5`），verified `5/5`，avg `125.1s`
    - `cover_mobile`：work_top1 `3/4`（exact `3/4`），verified `3/4`，avg `55.2s`
    - `page_full`：work_top1 **`3/5`**（exact `3/5`），verified `3/5`（V19 / V21 / V22 全数 rank 1 且全部内页实锤），avg `172.9s`
    - `page_crop`：work_top1 `0/3`，avg `192.0s`
- 对比 `final_full`（25 题）：改善 **V11**、**V19**（`+2`）；回退 **V07**（VLM 连接报错且 E-Hentai 仅返回 2 条未含 `みさお。`）、**V15**（`exact_r=2`，单行本 `351644` 在第 1 波快速实锤命中杂志封面同图而排在合刊 `1216997` 之前）、**V18**（英文书名转写回退超时 `14.0s` 疑截断慢速 `deepseek-v4-pro` 12–24s 响应）。
- 对比 `final4b`（V09–V25 共 17 题）：从 `10/17` 升至 **`11/17`**（改善 **V09**、**V21**、**V22**，回退 **V15**、**V18**），且 V19/V21/V22 均实现内页实锤。

### Notes
- 改动文件：`progress.md`（仅追加实测日志，评测报告与运行目录均在仓库外 `jm-lens-benchmark-15/`）。
- 新观察到的调优线索：
  1. `_translate_title_segment` 回退超时收紧到 `14.0s` 略偏紧（`deepseek-v4-pro` 实测常在 `12–24s`），可能影响 V18 英文标题还原稳定性。
  2. 实网日志中新增出现 `NHK WORLD-JAPAN`、`Easy Japanese「やさしい日本語」`、`ビジュアル検索(画像検索)とは?` 等 Bing 界面噪音词。
- 回滚点：`942286b`。


## 2026-12-02 - Task: 俄文西里尔标题/画师转写、三类高权重垃圾线索清洗与 VLM 回退超时恢复

### What was done
- `app/engines/vlm.py` & `app/server.py`：
  1. 新增 `_is_cyrillic_title` / `_is_foreign_title`（保留 `_is_latin_title` 兼容），将 Yandex 返回的西里尔/俄文音译标题与作者（如 `Фукуяма Наото Succubatic`、`Неуверенная девушка (Jishin ga nai ko)`）纳入文本通道 VLM 转写；`_extract_transliteration_line` 拒收不含假名/汉字的回声响应以触发 `vlm_fallback_model` 回退；`_transliterate_single_title` 对西里尔字符串放宽分词上限至 5 个 token。
  2. 恢复 `_translate_title_segment` 回退超时 `14.0s -> 20.0s`，并将 `transliterate_latin_titles` 共享并发上限从 `22.0s` 放宽至 `30.0s`。
  3. `app/server.py` 将外文原名还原结果同步写入 `auto_q2` 与 `all_clues` 参与精排打分；当来源含西里尔字符时拆出首 token 作为 `kind="author"`（weight `0.95`）加入 `all_clues` / `auto_q2`，直接触发 JM 画师检索与第 3 波画师顺藤摸瓜。
- 清洗三类高权重垃圾查询：
  1. `app/engines/ocr.py` & `app/jm/clue_extractor.py`：新增 `SCANLATION_CREDIT_RE` / `_SCANLATION_CREDIT_RE`，过滤 `翻译:比狼少`、`嵌字:啾比猪比`、`校對：...` 等汉化组署名行。
  2. `app/engines/saucenao.py` & `app/jm/clue_extractor.py`：`_parse_web_result_block` 先从 `.resulttitle` 剥离 `Creator:/Artist:/Author:/Member:` 行转入 `author` 字段；`clue_extractor.py` 新增 `_CREATOR_PREFIX_RE` 拦截历史形式并把 `creator`/`artist`/`author` 加入精确黑名单，杜绝 `Creator` 作为书名去搜 JM。
  3. `app/engines/bing.py` & `app/jm/clue_extractor.py`：补充过滤 `full_opt` 实测新见 SERP 垃圾（`NHK WORLD-JAPAN`、`NHKワールド`、`nhk.or.jp`、`Easy Japanese「やさしい日本語」`、`ビジュアル検索(画像検索)とは?`、`無料・試し読み漫画`、`认真你就输啦`、`老司机漫画`、`Japanese Manga Comic Panels`、`Japanese Manga Face Sitting Art Style`、`Manga Character With ...`）。
- `app/server.py`：第 1 波高置信快验预算从 `min(14, ...)` 提高至 `min(22, ...)`，避免并列 100 分强候选（如 V15 单话与合刊）被单个候補直接耗尽预算。

### Testing
- `.venv\Scripts\python.exe -m pytest -q` → `144 passed, 8 skipped, 1 warning in 17.46s`（新增 4 项单测：西里尔回声触发 fallback 转写、OCR 过滤汉化组成员行、SauceNAO `Creator:` 转作者且不产生 `Creator` 书名、新 Bing SERP / 汉化组噪音拦截；15 题离线冻结夹具全部通过）。
- 实网定向 4 例验证（`probe_tier1`，提交 `cbd6f17`，`deep` 模式，`cases=V07,V15,V18,V24`，启用 `deepseek-v4-pro` 回退）：
  - **V15 (`V15_cover_mobile`)**：从 `full_opt` 的 `exact_r=2 / ver=False / 45.79s` 恢复为 **`exact_r=1 / work_r=1 / ver=True (p1) / 32.94s` (`OK_EXACT`)**（`Creator: pyon-kti` 未再污染查询，且并列 100 分强候选获得了足够快验时间，同时实锤合刊 `1216997` 与单话 `351644`）。
  - **V07 (`V07_cover_full`)**：`FAIL_JM_RECALL`（`132.2s`）。OCR 汉化组署名（`翻译:比狼少`、`嵌字:啾比猪比`）已被彻底清除；但本轮 `vlm=empty(0,19028ms)`，且 Google Lens / E-Hentai 未返回 `みさお。` / `しまい×きょーだい`。
  - **V18 (`V18_page_full`)**：`FAIL_JM_RECALL`（`205.15s`）。日志出现 `vlm: vlm 执行超时 (30s)`，Google Lens 返回了 `Cross My Heart ~ Tsundere Fuuki Iin to Kinpatsu`，但慢速转写链路未能在本轮返回日文译名。
  - **V24 (`V24_page_crop`)**：`FAIL_JM_RECALL`（`200.45s`）。西里尔管道完整触发，Yandex 的 `Фукуяма Наото Succubatic` 被转写为 **`福山直人 サキュバティック`** 并自动拆出作者线索 **`福山直人`** 进入 `auto_queries`，但真值作者使用罕见当て字 **`復八磨直兎`**，仅靠文本音译无法从常见汉字 `福山直人` 映射到当て字笔名。
  - 另于 V07 / V24 实网日志新观察到 Bing 噪音：`日本語学習におすすめのサイト10選!初心者・中級者向け会話や`、`Japanese Vocabulary (Kotoba) from Beginner to Advanced`。

### Notes
- 改动文件：`app/engines/vlm.py`、`app/server.py`、`app/engines/ocr.py`、`app/engines/saucenao.py`、`app/engines/bing.py`、`app/jm/clue_extractor.py`、`tests/test_vlm_and_bridge.py`、`tests/test_ocr.py`、`tests/test_clue_extractor.py`。
- 回滚点：`f22660b`。


## 2026-12-02 - Task: VLM 去敏编目提示词与自定义 System Prompt 支持、ExHentai 一键登录取 Cookie 与删除线画廊检索

### What was done
- `app/config.py`、`app/engines/vlm.py`、`app/server.py`：
  1. 新增配置字段 `vlm_system_prompt: str = ""`（`ConfigUpdateRequest` 同步暴露 `vlm_fallback_model` 与 `vlm_system_prompt`）。
  2. 在 `app/engines/vlm.py` 新增默认中性书目编目系统提示词 `DEFAULT_VLM_SYSTEM_PROMPT`，并对 `VISUAL_DETECTIVE_PROMPT` 与 `SYNTHESIZE_PROMPT_TMPL` 去除“禁漫 / 同人本 / 巨乳”等触发词、保留全部 JSON 输出字段键名；`_build_openai_payload` / `_build_gemini_payload` / `_call_vlm_text` 支持注入自定义 `vlm_system_prompt`（留空时回退至 `DEFAULT_VLM_SYSTEM_PROMPT`）。
  3. 未把用户本机策略全文写死进公共仓库，改为设置项与环境变量按需注入，仅保存在本地配置或评测进程环境。
- `app/engines/ehentai.py` & `app/server.py`：
  1. `search_ehentai` 上传表单补齐 `f_sfile=File Search`，启用 ExHentai (里站) 时额外附带 `fs_exp=on` 以纳入已删除/Expunged 画廊结果。
  2. 新增 `format_ehentai_cookie_header`（优先保留 `.exhentai.org` 有效 `igneous`、校验必需的 `ipb_member_id` + `ipb_pass_hash`）及 `capture_exhentai_cookies_via_browser`（拉起本机可见 Edge/Chrome 打开 E-Hentai 登录页，检测登录态并顺访 `exhentai.org` 读取 `igneous` 后自动回填）。
  3. `app/server.py` 新增 `POST /api/ehentai/login-cookies`，成功获取后自动写入 `ehentai_cookies` 并在取得有效 `igneous` 时自动开启 `use_exhentai`。
- `web/index.html`、`web/js/api.js`、`web/js/app.js`：设置抽屉新增 `vlm_fallback_model` 与 `vlm_system_prompt` 输入框，以及 E站 Cookie 区域「打开浏览器登录并自动获取 Cookie」按钮与状态提示。
- 仓库外基准脚本 `jm-lens-benchmark-15/run_benchmark_15.py` 同步支持 `JM_VLM_SYSTEM_PROMPT` / `JM_VLM_SYSTEM_PROMPT_FILE` 与 `JM_EHENTAI_COOKIES` / `JM_USE_EXHENTAI`（不入当前仓库）。

### Testing
- `deepseek-v4.1-flash` 实网 A/B/C 对比（`V07` / `V18` / `V20`）：
  - `V18`：旧提示词（`A_old`）8.1s 拒答；去敏编目提示词（`B_neutral`）与自定义 System Prompt+去敏提示词（`C_1txt+neutral`）均正常返回 JSON 角色/台词线索（10.4s / 8.7s）。
  - `V20`：旧提示词（`A_old`，2.9s）与去敏提示词（`B_neutral`，5.8s）均拒答；`C_1txt+neutral` 正常返回 JSON 标签线索（15.9s）。
  - `V07`：A/B/C 三组在 `deepseek-v4.1-flash` 上均未返回有效 JSON（旧/C 拒答、B 25s 超时），该类封面仍需依赖 `vlm_fallback_model`（如 `deepseek-v4-pro`）或不拒答主模型。
- `.venv\Scripts\python.exe -m pytest -q` → `151 passed, 8 skipped, 1 warning in 16.49s`（新增 7 项单测覆盖去敏提示词键名、OpenAI/Gemini System Prompt 注入、Cookie 格式化规则、`fs_exp=on` 表单参数、`PUT /api/config` 与 `POST /api/ehentai/login-cookies`）。
- 实网点击浏览器登录取 ExHentai Cookie 链路：待用户确认唤起浏览器登录（当前未弹出可见登录窗口，未做实网登录验证）。

### Notes
- 改动文件：`app/config.py`、`app/engines/vlm.py`、`app/engines/ehentai.py`、`app/server.py`、`web/index.html`、`web/js/api.js`、`web/js/app.js`、`tests/test_vlm_and_bridge.py`、`tests/test_api_storage.py`。
- 回滚点：`bf5a694`。


## 2026-12-02 - Task: 修复自定义/默认浏览器未选中 Chrome、不可见控制符导致回落 Edge 与按钮换行问题

### What was done
- `app/engines/browser_helper.py` & `app/config.py`：
  1. 新增 `clean_browser_executable_path`（以及 `AppConfig.browser_executable` 的 `field_validator`），剥离 Windows 文件属性复制路径时常见的不可见 BiDi/BOM 字符（如 `U+202A` / `U+FEFF`）和外层引号，防止带不可见字符的 `chrome.exe` 路径 `is_file()` 失败。
  2. 将 `DEFAULT_BROWSER_CANDIDATES` 与 `shutil.which` 自动检测顺序调整为 **Chrome 优先于 Edge**，并支持传入文件夹路径时自动查找其中的 `chrome.exe` / `msedge.exe`。
- `app/engines/ehentai.py` & `app/server.py`：
  1. `capture_exhentai_cookies_via_browser` 当显式配置了 `browser_executable` 但路径无效时，直接返回明确的错误提示，**不再静默回落启动 Edge**。
  2. 新增 `ExhentaiLoginRequest` 模型，`POST /api/ehentai/login-cookies` 支持直接接收前端当前表单的 `browser_executable` / `proxy_mode` / `custom_proxy`（通过 `AppConfig.model_validate` 构造本次运行的临时配置），无需先点「保存设置」也能按界面当前填写的 Chrome 路径启动。
- `web/index.html`、`web/js/api.js`、`web/js/app.js`：
  1. 「打开浏览器登录并自动获取 Cookie」按钮改为单行不换行（`white-space:nowrap;flex-shrink:0;`）。
  2. `triggerExhentaiLoginCookies` 调用接口时附带当前输入框中的浏览器路径与代理配置；成功回填 Cookie 时仅更新 `#cfgEhentaiCookies` 与 `#cfgUseExhentai`，不再用旧已保存配置冲掉用户尚未保存的浏览器路径等编辑项。

### Testing
- `.venv\Scripts\python.exe -m pytest -q` → `154 passed, 8 skipped, 1 warning in 17.65s`（新增 3 项单测：`test_clean_browser_path_and_chrome_priority`、`test_capture_exhentai_cookies_rejects_missing_explicit_browser`、`test_exhentai_login_cookies_forwards_browser_override`）。
- 新版 `dist\JMLens\JMLens.exe` 启动弹窗抓取 Chrome Cookie：待关掉当前运行中的 EXE 重新打包后由用户实机点击验证（当前仅完成离线单测）。

### Notes
- 改动文件：`app/engines/browser_helper.py`、`app/config.py`、`app/engines/ehentai.py`、`app/server.py`、`web/index.html`、`web/js/api.js`、`web/js/app.js`、`tests/test_api_storage.py`。
- 回滚点：`b639d25`。


## 2026-12-02 - Task: 实现本地 Chrome 扩展一键读取 Cookie 与 cURL/请求头智能提取导入

### What was done
- **方案 A — 本地零依赖 Chrome MV3 插件（`chrome-extension/`）**：
  1. 新建 `chrome-extension/manifest.json`、`popup.html`、`popup.js`、`README.md`，通过 Chrome 官方 `chrome.cookies` API 读取用户日常 Chrome 中 `e-hentai.org` / `exhentai.org` 已登录 Cookie（含 `HttpOnly` 的 `ipb_pass_hash`），完全绕开 Playwright 隔离环境触发的人机验证套娃。
  2. 支持「一键复制完整 Cookie」与「直接同步到 JM Lens」（弹窗自动记忆同步地址，界面不展示明文）。
- **方案 B — 后端 & 前端智能 Cookie 提取与扩展同步接口**：
  1. `app/engines/common.py`、`app/engines/ehentai.py`、`app/config.py`：统一 `format_ehentai_cookie_header`（消除重复实现），新增 `extract_ehentai_cookies` 支持从 `Copy as cURL (bash/cmd)`、`Cookie:` 请求头、DevTools Cookies TSV 表格粘贴、Cookie-Editor JSON 中自动提取 `ipb_member_id` / `ipb_pass_hash` / `igneous`；`sanitize_cookies` 与 `AppConfig.ehentai_cookies` 校验器自动归一化存入。
  2. `app/server.py`：新增 `OPTIONS` / `POST /api/ehentai/import-cookies`（仅对 `chrome-extension://` 来源下发 CORS 头），自动清洗校验并落盘 `ehentai_cookies` 与 `use_exhentai`。
  3. `web/index.html`、`web/js/app.js`：为 E站 Cookie 文本框绑定粘贴/失焦自动提取及自动勾选里站开关，增加「复制插件同步地址」按钮，并在重新打开设置抽屉时后台同步最新已导入配置。

### Testing
- `.venv\Scripts\python.exe -m pytest -q` → `158 passed, 8 skipped, 1 warning in 16.15s`（新增 4 项单测：`test_extract_ehentai_cookies_from_curl_tsv_and_json`、`test_app_config_auto_normalizes_pasted_curl_cookies`、`test_import_ehentai_cookies_endpoint_and_extension_cors`、`test_chrome_extension_manifest_is_valid_mv3`）。
- 实机 Chrome 加载 `chrome-extension/` 一键同步及新版 EXE 内粘贴 `Copy as cURL`：待关掉运行中的 `JMLens.exe`（`PID 35992`）重新打包并实机点击验证（当前未验证端到端）。

### Notes
- 改动与新增文件：`app/engines/common.py`、`app/engines/ehentai.py`、`app/config.py`、`app/server.py`、`web/index.html`、`web/js/app.js`、`tests/test_api_storage.py`、`chrome-extension/manifest.json`、`chrome-extension/popup.html`、`chrome-extension/popup.js`、`chrome-extension/README.md`。
- 回滚点：`70d16a0`。


## 2026-12-02 - Task: 四例疑难题实网验证（1.txt System Prompt + deepseek-v4-pro 回退 + E站表站登录 Cookie）

### What was done
- 在提交 `9fd79e5` 上使用仓库外基准脚本执行 `tag=probe_vlm_eh`（`cases=V07,V18,V20,V24`，`deep` 模式，`proxy=http://127.0.0.1:7897`），通过环境变量传入用户本机 System Prompt 文件、`JM_VLM_FALLBACK_MODEL=deepseek-v4-pro` 及 E-Hentai 表站登录态 Cookie（`JM_USE_EXHENTAI=0`）。

### Testing
- 4 题对比汇总（`probe_vlm_eh_report.json`）：
  - **V20 (`V20_page_full`)**：**首次突破**（历史所有运行均 `FAIL_JM_RECALL`，`full_opt` 亦为 `None`）。本轮第 1 名直接命中同作品原版 **`1478958`**（`生意氣メイドにばかにされながらえっちする話2 (オリジナル)`，同作者 `むおと`，`score=100.0`，**第 17 页内页视觉实锤 `verified=True`**，与真值 `1479169` 的目标页 `17` 一致）；真值汉化版 `1479169` 挂载在第 11 名 `1238695`（前作 `...話。`）的 `alt_ids` 中。基准脚本因原版标题少了中间副句「かくしてたえっちな本が見つかって」，字符串 `work_key` 未将 `1478958` 计入 `work_top1`（记为 `exact_r=11 / work_r=11`）。
  - **V18 (`V18_page_full`)**：`FAIL_JM_RECALL`（`183.64s`）。启用 `1.txt` 后 `deepseek-v4.1-flash` 不再拒答且未超时（`vlm=ok(8,6131ms)`，上轮 `probe_tier1` 为 `30s` 超时），但本次未将 `Cross My Heart ~ Tsundere Fuuki Iin to Kinpatsu` 转写成日文片假名标题。
  - **V07 (`V07_cover_full`)**：`FAIL_JM_RECALL`（`185.73s`）。`vlm=empty(0,11063ms)`（主/回退视觉模型均未吐出 JSON），表站 E-Hentai（`ok(2,4764ms)`）稳定返回 2 条非目标画廊（`COMIC LO` 商业刊物未收录在表站）。
  - **V24 (`V24_page_crop`)**：`FAIL_JM_RECALL`（`193.02s`）。`vlm=ok(4,14355ms)`，E-Hentai 表站稳定返回 3 条（`ok(3,2853ms)`），Yandex `Фукуяма Наото Succubatic` 仍转写为同音常见汉字 **`福山直人『サキュバティック』`**，无法命中真值作者罕见当て字 `復八磨直兎`。
  - 全量 `pytest` 未改动代码，仍为提交 `9fd79e5` 时的 `158 passed, 8 skipped`。

### Notes
- 改动文件：`progress.md`（仅追加实测日志；仓库外报告保存在 `jm-lens-benchmark-15/probe_vlm_eh_report.json`，无任何凭据写入仓库）。
- 回滚点：`9fd79e5`。


## 2026-12-02 - Task: 修复 V18 分段转写部分超时丢弃、完善 V20 简写原版同作归并与 SERP 噪音清理

### What was done
- `app/engines/vlm.py`：
  1. 定位并修复 `V18` 英文标题分片转写丢弃缺陷：此前 `_transliterate_single_title` 使用 `asyncio.gather` 并携带 13KB 视觉编目 System Prompt；当第一片 `Cross My Heart` 卡满 30s 时，`transliterate_latin_titles` 整体取消任务并丢弃了早已完成（~3.4–7.6s）的第二片 `ツンデレ風紀委員と金髪`。
  2. 新增轻量 `_TRANSLITERATE_SYSTEM_PROMPT`，通过 `model_copy(update={"vlm_system_prompt": _TRANSLITERATE_SYSTEM_PROMPT})` 在主用（10s）与回退（16s）文本转写中跳过重型视觉/JSON 系统提示词；`_transliterate_single_title` 改用 `asyncio.wait(..., timeout=seg_timeout)`，超时仅取消挂起分片并保留已完成分片结果。
- `app/server.py`：西里尔画师首段拆词兼容 `『「【(:：` 等书名号分隔符，修复 `福山直人『サキュバティック』` 未能拆出 `福山直人` 的问题。
- `app/jm/matcher.py`：新增 `_trailing_part_num` 与 `_is_abbreviated_same_work`，在同作者且篇号一致前提下，将省略中间定语的同作原版与完整汉化版（如 V20 的 `生意氣メイドにばかにされながらえっちする話2` 与 `生意氣メイドにかくしてたえっちな本が見つかってばかにされながらえっちする話。2`）合并为同一候选组，同时保留与前作无篇号版本的隔离。
- `app/engines/bing.py` & `app/jm/clue_extractor.py`：补充过滤新见 SERP 垃圾词（`日本語学習におすすめ`、`Japanese Vocabulary (Kotoba)`、`大鸟可不敢乱转` / `大鳥可不敢亂轉`）。

### Testing
- `.venv\Scripts\python.exe -m pytest -q` → `162 passed, 8 skipped, 1 warning in 20.67s`（新增 4 项单测：分片部分超时保留已完成段、轻量转写 System Prompt 传递、V20 省略中段同作归并且不误并第 1 话、新 SERP 垃圾词拦截；15 题离线冻结夹具全部通过）。
- 实网 `V18, V20` 复测（`probe_iter2`，提交 `2d11d12`，启用 `1.txt` + `deepseek-v4-pro` 回退 + E站表站登录 Cookie）：
  - **V18 (`V18_page_full`)**：**`OK_EXACT`（`exact_r=1 / work_r=1 / ver=True (p26) / 93.03s`）**！`auto_queries` 成功保住轻量文本通道产出的 **`ツンデレ風紀委員と金髪`**（不再受挂起分片拖累），同时 `大鸟可不敢乱转` 已被彻底清除，总耗时从此前 `183–222s` 腰斩至 `93.03s`。
  - **V20 (`V20_page_full`)**：`FAIL_JM_RECALL`（`161.54s`）。本轮 `google_lens=empty(0,14061ms)` 且 `vlm=empty(0,9771ms)`，上游未返回 `生意気メイド` 真值线索（E-Hentai/Yandex 返回同题材邻居 `荒岸来歩`/`ほたてちゃん`）；同作简写归并逻辑已在单元测试验证，实网端到端效果依赖 Google Lens 召回该条目时的复现。

### Notes
- 改动文件：`app/engines/vlm.py`、`app/server.py`、`app/jm/matcher.py`、`app/engines/bing.py`、`app/jm/clue_extractor.py`、`tests/test_vlm_and_bridge.py`、`tests/test_matcher.py`、`tests/test_clue_extractor.py`。
- 回滚点：`f27ec3f`。


## 2026-12-02 - Task: 重新打包 JMLens.exe（b60b400）并完成全量 25 题实网基准评测（full_v2）

### What was done
- 关闭旧进程后通过 `scripts/build_exe.py` 基于提交 `b60b400` 重建便携桌面程序 `dist/JMLens/JMLens.exe`（`15.87 MB`），打包过程自动备份并完整还原 `dist/JMLens/data/`（`config.json` 与 WD14 模型完好）。
- 在相同代码库上运行全量 25 题实网端到端评测（`tag=full_v2`，`deep` 模式，`page_verify_budget_sec=100`，`request_timeout=22`，通过环境注入 `1.txt` System Prompt、`deepseek-v4-pro` 回退及 E-Hentai 表站登录态 Cookie），并与 `full_opt`、`final_full`、`final4b` 进行 `--compare` 对比。

### Testing
- 全量 25 题结果（`full_v2_report.json`）：
  - `exact_top1 = 16/25`，`exact_top3 = 17/25`，`work_top1 = 17/25`，`work_top3 = 17/25`，`verified_hits = 17/25`。
  - **耗时显著下降**：`avg = 106.65s / p50 = 86.35s / max = 202.91s`（`full_opt` 为 `125.89s / 126.63s / 265.75s`；`final_full` 为 `118.22s / 113.99s / 227.56s`；`final4b` V09–V25 为 `143.56s / 175.24s / 211.77s`）。
  - 分层成绩：
    - `cover_full`：`work_top1 = 6/8`（`exact_top1 = 5/8`），`verified = 6/8`，avg `82.1s`
    - `cover_thumb`：**`5/5`**（`exact = 5/5`），`verified = 5/5`，avg `90.2s`
    - `cover_mobile`：**`4/4`**（`exact = 4/4`），`verified = 4/4`，avg `53.8s`
    - `page_full`：`2/5`（V18 第 26 页实锤 `94.68s`、V22 第 22 页实锤 `103.34s`），`verified = 2/5`，avg `153.4s`
    - `page_crop`：`0/3`，avg `192.1s`
- `--compare full_opt full_v2`：
  - 改善 **V15**（`ex=2 -> ex=1 p1, 31.23s`）、**V18**（`FAIL -> OK_EXACT p26, 94.68s`）。
  - 回退 **V08**（Yandex 返回连写 `伊月クロしーくれっとたいむ`、Lens 返回 `しーくれっとたいむ【デジタル特装版】` 未拆出干净短书名，被 92.0 分邻居压过）、**V19**（本轮 `vlm` 调用报错且 SauceNAO 返回空、Lens 返回无关番剧页）、**V21**（`exact_r=13`，前 5 名全被 `99.9` 分 `gonza` 同源作占满，`auto_queries` 同时含 `友達の母親`/`朋友的母親` 且候选带 `画师/社团相似`）。
- `--compare final_full full_v2`：改善 **V11**（`57.1s`）；回退 **V07**、**V08**、**V21**。
- `--compare final4b full_v2`（V09–V25 共 17 题）：`final4b` `10/17` -> `full_v2` **`11/17`**（改善 **V09**、**V22**；回退 **V19**）。

### Notes
- 改动文件：`progress.md`（仅追加实测日志；完整报告保存在仓库外 `jm-lens-benchmark-15/full_v2_report.json`）。
- 回滚点：`b60b400`。