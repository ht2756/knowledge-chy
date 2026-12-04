# Plan 2 Step 3（M2.4）混合检索与 s3_qa 动态选条验收记录

* **日期**：2026-12-04
* **方案**：`docs/2026-12-03-plan2-v2-standards-vector-retrieval-neon.md`（v2.2）
* **索引**：`wave02-standards-v1`（`publish_id=43`, `batch_id=40`, `status=ready`）
* **模型**：`BAAI/bge-m3`，`model_sha256=c16c0580…`，halfvec(1024)
* **范围**：M2.4 混合检索、API 参数/503、s3_qa 动态参考；未改动 M2.3 灌库模块与迁移。
* **后续修订（同日）**：完成 40 条已入库 `unknown` 版次状态清洗，并修复词法召回内层 `LIMIT` 无排序导致的 Top-5 漂移；见 §9。
* **2026-12-04 口径修订**：迁移 `0012` 后向量路使用 `ix_kb_embedding_standard_hnsw`（`WHERE corpus='standard'` 分区索引），本文历史 EXPLAIN 中的 `ix_kb_embedding_emb_hnsw` 仅代表 `0011` 时期。Phase -1 起按过滤选择率分流：小过滤集走物化精确扫描，宽过滤集走 HNSW + `iterative_scan`，修复了 `track='repair_fund'` 召回 0 条的问题；见 `docs/2026-12-04-plan2-v2.2-remediation-plan-v3.md`。

---

## 1. 修改文件

| 文件 | 变更 |
|---|---|
| `app/services/standards_search_service.py` | 新增 `search_standards_hybrid`、动态索引解析、向量/词法双路召回、RRF、三档版次软加权、同表/同条折叠、`citable_only`、`StandardsIndexUnavailable`；旧 `search_standards_clauses` 保留为兼容路径 |
| `app/api/standards.py` | 新增 `mode=auto/hybrid/clause`、`citable_only`、`view`、`top_k`、`index_version`、`model`；`EmbeddingServiceUnavailable` / `StandardsIndexUnavailable` 映射 503 |
| `app/main.py` | 新增全局 503 handler，覆盖案例消息等非 `/search/standards` 端点 |
| `app/schemas/cases.py` | `StandardClauseSearchItem` 增加 `view/table_id/table_no/parent_clause_no/title/locator/score/matched_by/collapsed_count/folded_pages/reference_only`；响应增加 `search_mode/index_version/model` |
| `app/services/s3_qa.py` | 新增 QA 辅助“待核验参考”证据段（citable=false，不进入 claims）；移除已核验条文 `[:6]` 硬编码截断 |
| `tests/standards_v2/test_standards_hybrid_search.py` | 新增 11 条：三档权重、超长表折叠、citable 双模式、Fail-Fast、动态索引、API 503、s3_qa 参考段 |
| `tests/wave04/conftest.py`、`tests/wave04/test_wave04_e2e.py` | 迁移 head 断言由 `0010` 更新为 `0011_standards_retrieval_v2`（测试维护） |

未修改：`pipeline/model_cache.py`、`pipeline/standards_chunk_ingest.py`、迁移文件。

## 1.1 审查修复

- 混合检索每次自建 `EmbeddingClient` 后，在 `embed_query` 完成/异常时显式 `close()`，避免 httpx 连接与文件描述符泄漏；外部注入的 fake/共享 client 不关闭。
- `s3_qa` 参考证据的 `evidence_id=None`，`report_freeze` 的既有逻辑会跳过无 ID 证据，因此不会进入正式 claims/导出。
- 精确命中排序键补 `NULLS LAST`，避免 `false OR false OR NULL` 的布尔排序把精确条号/标准号压到普通结果之后。
- `jiebacfg` 改为从 `pg_extension`/`pg_namespace` 动态解析并以 `CAST(:jieba_cfg AS regconfig)` 绑定，兼容 pg_jieba 不在 `search_path` 的部署。
- 词法 FTS 拆为独立 `fts_hits` CTE，再用 `chunk_id IN (...)` 合并，修复“标准号+条号”组合精确查询被 `@@`/CROSS JOIN 吞掉的问题。
- `fts_hits` 内层 `LIMIT :lex_limit` 原先没有 `ORDER BY`，实际取任意堆序样本；已补 `ORDER BY ts_rank_cd(c.tsv, lq.query) DESC, c.edition_id, c.clause_no NULLS LAST, c.fragment_no`，保证词法候选是真实最优 50 条（详见 §9.2）。
- 新增 FastAPI 全局 `EmbeddingServiceUnavailable` / `StandardsIndexUnavailable` 503 handler，覆盖案例消息等端点。

## 2. 检索契约

- **动态索引**：默认查询 `wave03_index` 中 `status='ready'`、`governance_publish.status='published'`、且存在 `corpus='standard'` chunk 的最新索引；支持 `index_version` / `model` 显式覆盖；找不到 ready 索引抛 `StandardsIndexUnavailable`。
- **向量路**：`EmbeddingClient.embed_query` → 1024 维；`kb_embedding JOIN kb_chunk` 同时召回 clause/table；同一事务内 `SET LOCAL hnsw.ef_search=100`、`SET LOCAL enable_seqscan=off`；内层严格单键 `ORDER BY b.emb <=> CAST(:q_vec AS {halfvec}) LIMIT :vec_limit`；向量查询后恢复 planner 默认值，避免影响同一事务后续工作。
- **词法路**：标准号/条文号/表号精确匹配 + `tsv @@ OR-tsquery`（jieba lexeme 逐项 `quote_literal` 后 OR）+ `ILIKE`；精确命中额外 +1.0 基础分后再乘版次权重。
- **融合**：RRF（`k=60`），向量权重 1.0、词法权重 0.8；三档软加权 `现行 1.0 / unknown 0.85 / 废止 0.50`。
- **折叠**：按 `(view='table', table_id)` / `(view='clause', clause_id)` 分组，默认每组保留最高分 1 片；被折叠分片记录 `collapsed_count`、`folded_pages`、`folded_page_from/to`。
- **双模式**：`citable_only=False` 返回全量混合结果，逐条透出 `citable=false`、`view`、`edition_status`、`page_from/page_to`、`locator`；`citable_only=True` 严格过滤 `kb_chunk.citable=true`，当前返回空集。
- **Fail-Fast**：在线 `embed_query` 的服务不可达/超时/异常直接抛出 `EmbeddingServiceUnavailable`；API 返回 503，绝不静默降级为纯关键词检索。

## 3. 测试结果

```text
pytest tests/standards_v2/ -q
176 passed, 6 warnings in 50.94s

pytest tests/standards_v2/ tests/wave04/test_core_domain.py tests/wave03/test_r0_app.py -q
225 passed, 6 warnings in 46.97s

pytest tests/wave04/test_review_standard_provenance.py tests/wave04/test_s6_db_and_api.py -q
33 passed, 2 warnings in 9.79s

pytest tests/standards_v2/test_standards_hybrid_search.py -q
11 passed
```

## 4. HNSW 实际 SQL 执行计划

对 `standards_search_service.py` 实际发出的向量召回 SQL（含 `JOIN kb_chunk/standard_edition/standards`、`WHERE index_version/model`、单键 `ORDER BY b.emb <=> ... LIMIT 50`）执行：

```sql
SET LOCAL hnsw.ef_search = 100;
SET LOCAL enable_seqscan = off;
EXPLAIN (ANALYZE, BUFFERS) <captured vector SQL>;
```

```text
Limit  (actual time=1.454..1.861 rows=50 loops=1)
  ->  Nested Loop ...
        ->  Index Scan using ix_kb_embedding_emb_hnsw on kb_embedding b
              (actual time=1.423..1.466 rows=50 loops=1)
              Order By: (emb <=> '[...]'::halfvec(1024))
              Filter: (model = 'c16c0580…'::text)
Execution Time: 1.722 ms
```

## 5. 3 条真实业务查询 Top-5

> 以下 5.1–5.3 为 2026-12-04 状态清洗前的基线（当时 40 条已入库版次为 `unknown`，且词法召回仍是无序采样）。清洗与排序修复后的实测见 §9.3。

### 5.1 表格/限值
`建筑结构荷载规范中雪荷载准永久值系数分区和基本雪压取值是多少？`

| 排名 | 命中 | 状态 | 页码 | 折叠 |
|---|---|---|---|---|
| 1 | `GB 50009-2012` 表 `__unnamed_p140_1` | unknown | p140 | 1 |
| 2 | `GB 50009-2012` 表 `__unnamed_p120_1` | unknown | p120 | 1 |
| 3 | `GB 50009-2012` 表 `__unnamed_p142_1` | unknown | p142 | 1 |
| 4 | `GB 50009-2012` 表 **E.5**「全国各城市的雪压、凤压和基本气温」 | unknown | p114–161 | **30** |
| 5 | `DB11/T 1004-2023` 5.2.4 | unknown | p119 | 0 |

Top-5 含 4 张不同表 + 1 条检查评定条文；E.5 的 30 个后续分片被折叠，不再单表霸榜。

### 5.2 条文
`现浇钢筋混凝土楼板出现贯穿裂缝时应如何评定？`

| 排名 | 命中 | 状态 | 页码 |
|---|---|---|---|
| 1 | `DB11/T 1004-2023` 5.2.4 | unknown | p119 |
| 2 | `DB11/T 1004-2023` 5.3.4 | unknown | p120 |
| 3 | `DB11/T 637-2024` 7.2.5 | 现行 | p63–64 |
| 4 | `DB11/T 637-2024` 7.2.6 | 现行 | p64 |
| 5 | `DB11/T 882-2023` 6.2.8 | 现行 | p22 |

废止的 `DB11/T 637-2009` / `DB11/ 637-2015` 未进入 Top-5；2024 现行条文进入 Top-5。

### 5.3 老旧危房
`上世纪八十年代建造的砖混结构老旧房屋承重墙开裂，安全性鉴定应执行什么标准？`

| 排名 | 命中 | 状态 | 页码 |
|---|---|---|---|
| 1 | `DB11/T 637-2024` 7.1.1 | 现行 | p245 |
| 2 | `DB11/T 689-2009` 8.2.9 | 现行 | p111 |
| 3 | `DB11/T 637-2024` 6.4.1 | 现行 | p58–59 |
| 4 | `GB 50165-1992` S4.14 | unknown | p15–16 |
| 5 | `建村函〔2019〕200号` S4.2 | unknown | p3 |

废止标准未进入 Top-5；现行 2024 综合安全性鉴定标准位列第 1，Top-5 中 3 条现行。

### 5.4 精确查询探针

```text
GB 50009-2012 7.1.1  → Top-2 均为 GB 50009-2012 7.1.1（lexical）
GB 50009-2012        → Top-5 均为 GB 50009-2012（clause/table，lexical）
E.5                  → Top-1 为 GB 50009-2012 表 E.5（parent E.4.3，p114–161）
5.1.1                → Top-5 均为现行 5.1.1（lexical）
```

## 6. Fail-Fast / citable_only 实证

```text
service raised: EmbeddingServiceUnavailable
  embedding service request failed: [Errno 61] Connection refused

API 503 with unreachable TEI_BASE_URL:
  status: 503
  detail: 标准向量检索服务不可用，请稍后重试

citable_only=True:
  service total: 0
  API status: 200, total: 0
```

> `get_settings()` 使用 `lru_cache`；同一进程内切换 `TEI_BASE_URL` 需 `get_settings.cache_clear()`（生产环境通常重启生效）。

## 7. s3_qa 接入

- 新增 `_build_standard_reference_evidence`：仅在存在 ready 标准索引且用户文本命中标准类提示词时调用混合检索；结果写入 `evidence`（`kind='standard_reference'`）并新增 `report_sections["reference_clauses"]` / `sections_preview["reference_clauses"]`。
- 每条参考强制 `citable=false`、`reference_only=true`、`citation_label='待核验参考（不可作依据）'`，带 `view`、`edition_status`、`page_from/page_to`、`locator`；**不进入** `report_clauses` / `claims` / 正式导出。
- 已移除 `_build_multitrack_clause_evidence` 中 `verified[:6]` 的硬编码截断；正式 report 仍只使用已核验 clauses。
- 无 ready 索引时跳过可选参考段（能力探测，不是服务失败降级）；一旦索引 ready 而 embedding 服务失败，异常向上抛出。

## 8. 兼容性与遗留观察

1. **API 兼容**：`mode=auto`（默认）在存在 ready 标准索引且 `q` 非空时走混合检索，否则保留旧 `search_standards_clauses`；`mode=hybrid` 强制混合并严格 503；`mode=clause` 强制旧检索。现有 wave04 S6/API、provenance 测试均通过。
2. **`include_unverified` 兼容**：混合模式下 `include_unverified=False` 等价于 `citable_only=True`。
3. **e2e 残留**：`tests/wave04/test_wave04_e2e.py` 有 3 条既有断言失败（Q1/Q2/browser 期望答案包含“无法确认/未核验”，实际为首轮现场信息确认），失败点在案例问答文案，不在标准检索；S6 DB/API 与 provenance 33 条均通过。**对照实验**：临时用 `HEAD` 版 `s3_qa.py`（M2.4 前）单跑 Q1 仍失败，确认该 3 条与本次 M2.4 改动无关；测试后已恢复 M2.4 版本。
4. **旧版 wave04 head 断言**：已由 `0010` 更新为 `0011`，以匹配当前 Alembic head。
5. **版次软加权**：严格按 1.0/0.85/0.50 乘权，不做硬过滤；5.3 老旧危房查询现行 2024 已排第 1，5.2 条文查询 Top-2 仍为 unknown 的检查评定规程（融合分更高），但 2024 现行前移、废止标准已被显著压后。（以上为清洗前基线；清洗后见 §9.3。）
6. **表 E.5 折叠**：30 个后续分片折叠到同一条目，页码范围 p114–161 保留；前端可按 `folded_pages` 展开。

---

## 9. 后续修订（2026-12-04 同日）：unknown 状态清洗与词法排序确定性修复

### 9.1 40 条已入库 unknown 版次状态清洗

- 范围：69 个已入库版次中的 40 条 `status='unknown'`；另有 40 条空壳版次（0 条文 / 0 表格）不在本轮范围，保持 `unknown`。
- 核定结果：**38 条 `现行`，2 条 `废止`**：
  - `GB 50165-1992`：已被 `GB/T 50165-2020` 替代。
  - `京建发〔2011〕316号`：2011 年老导则，已有现行京标 `DB11/T 882-2023` / `DB11/T 1004-2023` 替代。
- 持久化：
  - `standard_edition.status` 在**单个数据库事务**中更新，rowcount 严格为 38 + 2；任一行数或后置断言不符即回滚。
  - `data/standards_work/inventory/standards_inventory.json` 同步为 38 条 `current` + 2 条 `superseded`，避免后续 `ingest_v2` 重跑覆盖回 `unknown`。
  - `data/standards_work/unknown_editions_review.csv` 仅作本地审查表（`data/standards_work/*` 被 gitignore，不随提交）。
- `kb_chunk.locator.edition_status` 快照同步刷新 **12,143** 条；`kb_chunk` / `kb_embedding` 行数保持 **25,040**，`citable`、`kb_embedding`、`wave03_index` 均未改动，未重算任何向量。
- 清洗后 69 个已入库版次：**现行 56 / 废止 13 / unknown 0**；全库 `unknown` 仅剩 40 条空壳。

### 9.2 词法召回确定性修复

- 问题：`_lexical_candidates` 的 `fts_hits` CTE 使用 `LIMIT :lex_limit` 但没有 `ORDER BY`，返回的是任意堆序样本；外层才按 `ts_rank_cd` 排序。任何 `kb_chunk` UPDATE（例如 9.1 的 12,143 条 locator 刷新）或并发写都会改变采样，导致 Top-5 漂移。
- 实证：`DB11/T 1004-2023 5.2.4` 的真实 FTS 排名为 **21/9042**，但未被无序采样的 50 条选中；清洗前 Q2 第 1 名（0.020010），清洗后、排序修复前一度跌到仅靠向量召回的 fused 第 34 名（0.010640）。
- 修复：在 `fts_hits` 内层补
  `ORDER BY ts_rank_cd(c.tsv, lq.query) DESC, c.edition_id, c.clause_no NULLS LAST, c.fragment_no` 后再 `LIMIT`。
- 验证：pytest 结束后连续 3 次运行 3 条业务查询，Top-5 完全一致；3 条查询整脚本耗时 **2.98s**（含 3 次 query embedding）。

### 9.3 修复后 Top-5

#### Q1 雪荷载
`建筑结构荷载规范中雪荷载准永久值系数分区和基本雪压取值是多少？`

| 排名 | 命中 | 状态 | 视图 | 条/表号 | 页码 | score | matched_by |
|---|---|---|---|---|---|---:|---|
| 1 | `GB 50009-2012` | 现行 | table | `__unnamed_p140_1` | 140 | 0.016393 | vector |
| 2 | `GB 50009-2012` | 现行 | table | `__unnamed_p120_1` | 120 | 0.016129 | vector |
| 3 | `GB 50009-2012` | 现行 | table | `__unnamed_p142_1` | 142 | 0.015873 | vector |
| 4 | `GB 50009-2012` | 现行 | table | `E.5` | 114–161 | 0.015625 | vector |
| 5 | `JGJ 102-2003` | 现行 | clause | `5.4.1` | 116–117 | 0.013115 | lexical |

#### Q2 楼板贯穿裂缝
`现浇钢筋混凝土楼板出现贯穿裂缝时应如何评定？`

| 排名 | 命中 | 状态 | 视图 | 条/表号 | 页码 | score | matched_by |
|---|---|---|---|---|---|---:|---|
| 1 | `DB11/T 882-2023` | 现行 | clause | `6.2.8` | 22 | 0.027506 | lexical,vector |
| 2 | `DB11/T 637-2024` | 现行 | table | `7.2.5` | 64 | 0.026061 | lexical,vector |
| 3 | `DB11/T 1004-2023` | 现行 | table | `5.3.4` | 22 | 0.023016 | lexical,vector |
| 4 | `DB11/T 849-2021` | 现行 | clause | `5.2.10` | 31 | 0.021969 | lexical,vector |
| 5 | `DB11/T 882-2023` | 现行 | clause | `5.2.3` | 19–20 | 0.020520 | lexical,vector |

#### Q3 老旧砖混房屋
`上世纪八十年代建造的砖混结构老旧房屋承重墙开裂，安全性鉴定应执行什么标准？`

| 排名 | 命中 | 状态 | 视图 | 条/表号 | 页码 | score | matched_by |
|---|---|---|---|---|---|---:|---|
| 1 | `DB11/T 849-2021` | 现行 | clause | `A.0.7` | 98–99 | 0.025604 | lexical,vector |
| 2 | `DB11/T 849-2021` | 现行 | clause | `A.0.1` | 97 | 0.023152 | lexical,vector |
| 3 | `DB11/T 849-2021` | 现行 | clause | `3.0.9` | 20–21 | 0.022174 | lexical,vector |
| 4 | `DB11/T 849-2021` | 现行 | clause | `6.4.1` | 47–48 | 0.021260 | lexical,vector |
| 5 | `DB11/T 637-2024` | 现行 | clause | `3.6.1` | 227–228 | 0.020523 | lexical,vector |

#### 状态效果

- `GB 50009-2012`：现行，Q1 第 1–4 名。
- `DB11/T 1004-2023`：现行，Q2 第 3 名（修复后重新进入 Top-5）。
- `GB 50165-1992`：废止，fused 第 **79** 名（0.007812）；清洗前为第 4 名（0.013281），降权比例约 `0.5/0.85`，确认已跌出 Top-5。
- 15 条命中全部为 `现行`，无废止/unknown 混入 Top-5。

> **相关性说明**：修复后 Q3 由 `DB11/T 849-2021` 主导，`建村函〔2019〕200号 S4.2` 跌出 Top-5。这是修正采样后真实词法排序的结果，不是状态清洗造成的；本轮按要求不调整 `LEXICAL_RRF_WEIGHT`，也不回退 `ORDER BY` 修复。

### 9.4 回归

```text
pytest tests/standards_v2/ -q
176 passed, 6 warnings in 53.64s
```

数据库行列数保持 25,040 / 25,040；`wave02-standards-v1` 仍为 `ready`；未重算向量、未改 `citable`。

### 9.5 提交范围

- `app/services/standards_search_service.py`：词法排序确定性修复。
- `data/standards_work/inventory/standards_inventory.json`：40 条版次状态持久化。
- `docs/2026-12-04-m24-hybrid-search-acceptance.md`：本节记录。
- `data/standards_work/unknown_editions_review.csv`、`_ops/` 下的决策文件与执行脚本为本地工作产物（gitignore），不进入提交。
