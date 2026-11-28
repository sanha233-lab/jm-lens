# 离线评测夹具（fixtures）

本项目用两层冻结夹具替代「跑一次端到端搜图」来验证识别链路，把反馈周期从分钟级压到秒级。

## 为什么需要

端到端评测（15 题真实图 + 12 个联网引擎）单次要十几分钟，且上游返回结果本身不稳定——同一份代码两次运行结论可能相反。
直接拿端到端结果判断改法好坏，容易把噪声当成信号。

夹具把「上游返回什么」与「本地怎么处理」分离：上游冻结成文件，本地逻辑改动可反复验证。

## 两层夹具

| 层 | 目录 | 内容 | 验证什么 | 耗时 |
| :--- | :--- | :--- | :--- | :--- |
| 上游层 | `tests/fixtures/upstream/` | 15 题各引擎的原始 hits（title/author/circle/tags 等） | 线索提取：哪些线索能进入 JM 查询席位 | ~0.3s |
| 检索层 | `tests/fixtures/jm/` | 15 题实际发往 JMComic 的查询及其返回行 | 候选打分与排序：给定查询结果，真值能否排在前面 | ~3.5s |

对应测试：

- `tests/test_clue_priority.py` —— 两类标题污染不得成为书名（社媒署名前缀、分页/站点导航碎片）。
- `tests/test_upstream_fixtures.py` —— 已命中题的护栏（真值作者必须持续占据查询席位）、线索层已修复项、未修复项的 strict-xfail。
- `tests/test_jm_fixture.py` —— 用 `FrozenJmClient` 回放冻结行，验证候选非空、真值召回后仍在候选内、按分数降序。

三层测试都不访问网络。

## xfail 的含义

三处 `@pytest.mark.xfail(strict=True)` 是**已知未修复且已被证据锁定**的缺陷，不是被忽略的失败：

| 用例 | 现象 | 为什么标 xfail |
| :--- | :--- | :--- |
| Q01 | `でもんじゃ はじまるんじゃ` 能召回真值第 1，但端到端 `exact_rank=null` | 中间环节丢失，尚未定位 |
| Q04 | 真值 `VictimGirls Compiled Vol.1` 权重被同引擎更靠前的条目压制 | 需要合辑形态识别，未实现 |
| Q11 | 真值被通用词召回但排第 27，无区分性线索 | 排序层无法补救，属线索缺失 |

`strict=True` 的作用：将来修好后测试会通过，pytest 会因 XPASS 报错，强制移除标记，避免「修好了却没人知道」。

## 重新采集

### 检索层（可在仓库内重建）

```powershell
$env:JM_CAPTURE_PROXY = "http://127.0.0.1:7897"   # 可选，默认即此值
python scripts/capture_jm_fixtures.py
```

脚本从 `tests/fixtures/upstream/` 重建每题的查询集，按 `matcher._run_query_text` 的真实解析顺序（AND → CJK 子集 → 尾词 → 原串）发请求，所以回放给 matcher 的行与线上一致。

### 上游层（无法从仓库内重建）

上游层需要 15 张真实测试图与原始评测套件（`manifest.json` + `cases/*.jpg`），这些文件因包含版权内容与个人数据**不纳入仓库**。
若要更新上游层，需要另外准备评测套件，按其脚本重新采集后，保持相同的字段结构写入 `tests/fixtures/upstream/`：

```json
{
  "case_id": "Q01",
  "scenario": "Q01_panel_crop",
  "captured_at": "<ISO8601>",
  "captured_with": "<采集条件>",
  "ground_truth": {"album_id": "...", "author": "...", "title": "...", "page_index": 4},
  "engine_results": [{"engine": "...", "status": "ok", "hits": [ ... ]}]
}
```

采集时请关闭内页验证（`enable_page_verify=False`），只保留上游线索层，避免夹具随验页逻辑变化而失效。

## 注意事项

- 夹具是**某一次**采集的快照。它锁的是「给定这批输入，本地逻辑必须这样表现」，不保证线上每次拿到同样输入。它防逻辑退化，不替代端到端验收。
- 修改 `app/jm/clue_extractor.py` 的线索评分或 `app/jm/matcher.py` 的打分排序时，先跑这两层测试；端到端跑批只用于最终确认。
- 端到端结果本身有噪声（同一份代码同一张图，两次运行可能一次命中一次不中），单次跑批的小幅差异不足以支撑结论。
