# 标准向量检索（Plan 2 v2.2）独立只读 Review 报告

- **审查日期**：2026-12-04
- **仓库**：`/Users/huangtao/Desktop/房屋安全知识库`（branch `main`，HEAD `cf88979`）
- **审查性质**：全程只读。未修改代码、迁移、配置或数据库；仅执行 `git`、`pytest`、`SELECT` / `EXPLAIN (ANALYZE, BUFFERS)` 与只读脚本。
- **审查范围**：Plan 2 v2.2 文档、`0011` 迁移、在线嵌入客户端、M2.3 灌库、M2.4 混合检索、`s3_qa` 参考证据、40 条 unknown 状态清洗、`0012` 已应用但未提交的索引变更。
- **结论**：**需先修 P0 再放行**（1 个 P0，10 个 P1，12 个 P2）。

---

## 0. 审查基线说明（重要）

审查开始时的基线：HEAD `cf88979` + 当前工作区 + 已应用的未提交迁移 `0012_case_5d_upgrade`（`alembic_version=0012`）。

审查进行中（**14:44:58**）检测到**外部进程 / 并行会话**向 `app/services/standards_search_service.py` 写入 1 行（非本审查所为）：

```diff
@@ -411,6 +411,7 @@ def _vector_candidates(
                 JOIN standard_edition se ON se.edition_id = c.edition_id
                 JOIN standards s ON s.standard_id = se.standard_id
                 WHERE {_COMMON_WHERE}
+                  AND b.corpus = 'standard'
                   AND b.model = :model
                 ORDER BY b.emb <=> CAST(:q_vec AS {halfvec})
                 LIMIT :vec_limit
```

这恰好是让 `0012` 分区 HNSW 索引可用的最小补丁。因此本报告区分两个基线：

| 基线 | 状态 | 向量路行为 |
|---|---|---|
| **A（HEAD + 0012 库，无 `b.corpus`）** | 审查开始时 | 分区 HNSW 无法被规划器使用，退化为 `kb_embedding_pkey` 全扫描 + 排序 |
| **B（当前工作区，外部补丁后）** | 审查中/后 | HNSW 可用，但过滤条件为 post-filter，选择性过滤召回崩塌 |

> 注意：该补丁未提交、未加测试；单独应用会把 P1-1 的召回问题从"潜在"变成"现网"。

---

## 1. 总体结论

**需先修 P0 再放行。**

- **P0（1 项）**：S3/S6 问答命中标准类查询时，新增的"待核验参考证据"无法通过 `TurnResponse` 校验 → 接口 500；且坏数据先写入 `turn_snapshot`，导致案例详情页后续持续 500。现有 176 个 `tests/standards_v2/` 测试全部通过，但没有任何用例走完整的 `TurnResponse` 序列化，因此未发现该问题。
- **P1（10 项）**：过滤召回退化、HNSW 未命中（基线 A）、异构 schema 裸 `<=>`、inventory 三方状态不一致、冻结/导出含参考段、`publish 43` 污染主线查询、正文→附表关联召回未实现、切片质量、输入健壮性（NUL 500 / 197s 查询 / 空格词元）、全量回归门禁为红。
- **P2（12 项）**：参数上限、GUC 恢复、LIKE 转义、空查询契约、文档口径、运维细节等。

---

## 2. P0（阻断 / 必修）

### P0-1 参考证据条目无法通过响应模型校验 → S3/S6 消息 500，并持久化坏快照

**位置**

- `app/schemas/cases.py:84-88`
  ```python
  class EvidenceItemOut(BaseModel):
      evidence_id: str
      kind: Literal["excel_cell", "clause", "case_fact", "neighbor_chunk"]
  ```
- `app/services/s3_qa.py:196-252`：`_build_standard_reference_evidence` 固定 `evidence_id=None`、`kind="standard_reference"`、`citable=False`
- `app/api/cases.py:266-272`：`_serialize_turn_response` 把 `qa.evidence` 原样放入响应
- `app/api/cases.py:1060-1082`：先写 `turn_snapshot`（`response_json=resp_dict`），后校验
- `app/api/cases.py:1166` / `:1415`：`TurnResponse.model_validate(resp_dict)`
- `app/api/cases.py:573`：`GET /cases/{id}` 再次校验 `latest_turn`
- `app/main.py:44-62`：只注册了 `EmbeddingServiceUnavailable` / `StandardsIndexUnavailable` / `PublishVersionUnavailableError` handler，无 `ValidationError` 兜底

**复现实证**

1. 真实库 + 本地嵌入服务（127.0.0.1:8081），查询 `"外墙裂缝如何评定"`：

   ```
   _build_standard_reference_evidence(...) -> 5 refs
   [('standard_reference', False, 'DB11/T 849-2021', '5.2.10'),
    ('standard_reference', False, 'DB11/T 637-2024', '7.2.5'),
    ('standard_reference', False, 'GB 50204-2015', 'B.2.9')]
   ```

2. `EvidenceItemOut.model_validate(item)`：

   ```
   VALIDATION FAILED: ValidationError
    - ('evidence_id',) string_type Input should be a valid string
    - ('kind',) literal_error Input should be 'excel_cell', 'clause', 'case_fact' or 'neighbor_chunk'
   ```

3. 因 `turn_snapshot.response_json` 在校验前已写入，案例详情页再次 `TurnResponse.model_validate(latest_turn)` 会复现同样错误。

**影响面**

- 任意 ≥6 字且含 `标准 / 规范 / 条文 / 限值 / 要求 / 鉴定 / 评定 / 裂缝 / 荷载 / 等级 / 类别 / 检测 / 加固 / 抗震` 等提示词的 S3 或 S6 用户消息（业务常态输入）；
- 一次触发后该案例详情页持续 500，需人工清理 `turn_snapshot` 才能恢复；
- 与"参考证据不进入正式引用"的验收目标无关——问题出在响应模型层，不是引用层。

**最小修复**

- `EvidenceItemOut.evidence_id: str | None = None`；
- `kind` 增加 `"standard_reference"`，并补齐 `view / table_no / parent_clause_no / citable / reference_only / score / locator` 等前端需要字段；
- `evidence_ids = [e["evidence_id"] for e in qa.evidence if e.get("evidence_id")]`；
- 新增 API 级回归：`/cases/{id}/messages` 全链路 + `GET /cases/{id}`。

---

## 3. P1（上线前应修）

### P1-1 过滤条件为 post-filter，选择性过滤召回崩塌

**位置**

- `app/services/standards_search_service.py:257-271`：`view / citable / track / edition` 全部在 `WHERE`
- `app/services/standards_search_service.py:393-430`：单键 `ORDER BY b.emb <=> ... LIMIT :vec_limit`
- `app/services/standards_search_service.py:749`：`SET LOCAL hnsw.ef_search = 100`
- 全仓从未设置 `hnsw.iterative_scan`（默认 `off`）

**实测（基线 B，真实查询 + 真实向量）**

| 过滤条件 | 过滤后行数 | 向量子查询返回 | 说明 |
|---|---:|---:|---|
| 无过滤 | 25,040 | 50 | 正常 |
| `view='table'` | 1,967（7.8%） | **5 条**（直接 SQL）/ 6 条（业务查询） | ef_search=100 只扫 100 个邻居，过滤后剩 5–6 条 |
| `view='table'` + 跨域查询 | 1,967 | **0 条** | 100 个近邻里没有 table |
| `track='repair_fund'` | 31（0.12%） | 跨域 **0 条**；域内 25/31 | 服务层实测：`"外墙裂缝如何评定"` → 0 条；域内查询 → 7 条 |
| `edition='GB 50009-2012'` | 475 | 50 条 | 规划器改用 `kbc_standard_filter` 精确扫描，未走 HNSW |

**EXPLAIN 证据（`view='table'`，ef_search=100）**

```text
Limit (actual time=0.777..1.234 rows=5 loops=1)
  ->  Nested Loop
        ->  Index Scan using ix_kb_embedding_standard_hnsw on kb_embedding b
              Order By: (emb <=> $0)
              (actual time=0.655..0.730 rows=100 loops=1)
        ->  Index Scan using kb_chunk_pkey on kb_chunk c
              Filter: (... AND view = 'table'::text)
              Rows Removed by Filter: 1
              (loops=100)
```

**影响面**：按附表 / 轨道 / 版次过滤时，库里有几十到上千条相关内容，向量路只回个位数甚至 0 条，且是静默的 200 空结果。

**最小修复**

- `SET LOCAL hnsw.iterative_scan = relaxed_order`（0.8.7 实测可用：同条件恢复 50 条，扫描 675 元组，100ms）；
- 或按过滤选择率放大 `ef_search` / 超采样后过滤；
- 为过滤召回增加 EXPLAIN + 数量断言测试。

---

### P1-2 基线 A 下 HNSW 完全未被使用（全表扫描）

**位置**

- `app/services/standards_search_service.py:409-414`：join 只按 `chunk_id`，未约束 `b.corpus`
- `migrations/versions/0012_case_5d_upgrade.py:478-492`（未提交但已应用）：删除全局 `ix_kb_embedding_emb_hnsw`，改为 `ix_kb_embedding_case_hnsw` / `ix_kb_embedding_standard_hnsw` 两个 `WHERE corpus=...` 分区索引

**实测**

| 基线 | 计划 | 耗时 |
|---|---|---|
| A（无 `b.corpus`） | `Index Scan using kb_embedding_pkey` + `Sort`，25,040 行 | 219ms（agent 复测 1.3s，受缓存影响） |
| B（加 `b.corpus='standard'`） | `Index Scan using ix_kb_embedding_standard_hnsw` | 10ms |

**影响面**：向量路 O(N)，Plan 2 Step 2/3 验收要求的 `EXPLAIN ... ix_kb_embedding_emb_hnsw` 在基线 A 下失效，随语料增长线性劣化。

**最小修复**：`AND b.corpus = 'standard'` 或 `JOIN kb_embedding b ON b.chunk_id = c.chunk_id AND b.corpus = c.corpus`；`0012` 纳入版本控制并同步文档索引名；补 EXPLAIN 回归断言。

---

### P1-3 扩展不在 `public` schema 时，裸 `<=>` 导致混合检索 100% 503

**位置**：`app/services/standards_search_service.py:408`、`:415`

**实测**

```text
SET LOCAL search_path = pg_catalog;
SELECT public.halfvec <=> public.halfvec ...
-> UndefinedFunction: operator does not exist: public.halfvec <=> public.halfvec

SELECT ... OPERATOR(public.<=>) ...
-> 成功
```

`0011` 迁移本身对 `halfvec` / `halfvec_cosine_ops` 做了 `%I` 限定，**迁移兼容**；断点在运行期 SQL。全仓唯一未限定的扩展操作符就是这两处（`pipeline/wave03_store.py:517,637` 已是正确写法）。

**影响面**：目标环境若把 pgvector 装在 `extensions`（Supabase 等常见布局）且不在 search_path，检索接口直接 503。

**最小修复**：`_halfvec_type` 同时返回 schema 名，SQL 改为 `OPERATOR({vec_ns}.<=>)`；补"扩展在非 path schema"集成测试。

---

### P1-4 inventory 与 DB / locator 状态三方不一致 10 条（验收要求 0）

**位置**：`data/standards_work/inventory/standards_inventory.json`；DB `standard_edition.status` / `kb_chunk.locator->>'edition_status'`

**实测**

- 69 个已入库版次：`现行 56 / 废止 13 / unknown 0`（DB 侧达标）；
- 但 inventory 仍为 `unknown`、DB 与 locator 均为 `现行` 的有 **10 条**：

  `DB11/T 243-2014`、`DB11/T 689-2009`、`GB 50550-2010`、`GB 55021-2021`、`GB/T 50784-2013`、`JGJ 8-2016`、`京建发〔2010〕272号`、`京房地修字〔1999〕第930号`、`城住字〔84〕第678号`、`建设部令第110号`

- 另有 2 条 ID 写法不一致：DB `DB11/ 509-2017` ↔ inventory `DB11/509-2017`；DB `DB11/ 637-2015` ↔ inventory `DB11/637-2015`；`T/CECS 252-2019` ↔ inventory `CECS 252-2019`。

根因：`pipeline/standards/ingest_v2.py:152-154` 的 `_resolve_status` 优先取 `core/tracks/seeds.py` 的 seed 覆盖，`commit 04a548b` 只同步了 40 条 DB-unknown，漏掉这批 seed 覆盖项。

**影响面**：不改变线上检索（locator 来自 DB），但"三方比对必须为 0"的验收硬指标未达成；后续以 inventory 驱动的工具/重切可能回灌错误状态。

**最小修复**：以 `standard_edition` 为准回写 inventory，统一 ID 规范化，并加 CI 一致性断言。

---

### P1-5 冻结报告 JSON 与 revision API 含 `citable=false` 参考段

**位置**

- `app/services/report_freeze.py:490-493`：S3 路径整体 `deepcopy(dict(snap_json["_report_sections"]))`
- `core/report/builder.py:181`：`"sections": deepcopy(dict(report_sections))`
- `app/api/reports.py:258`：revision JSON 原样返回

**实测**

- 冻结载荷 `sections` 包含 `reference_clauses`；
- `_refresh_clause_references_from_disk` 只刷新 `clause_references`，不剔除参考段；
- DOCX/PDF 模板没有 `reference_clauses` 占位符，渲染产物不含；
- 与 `docs/2026-12-04-m24-hybrid-search-acceptance.md:29,154`"不进入正式导出"的表述冲突。

**影响面**：不会崩溃、不会进 `claims`，但 revision JSON 会外带待核验条文。

**最小修复**：冻结前 `report_sections.pop("reference_clauses", None)`，或在 `build_s3_report_json` 做 section 白名单。

---

### P1-6 标准灌库的 `publish 43` 污染 `max(publish_id)` 主线查询

**位置**

- `pipeline/ingest/timeline_query.py:238`
- `pipeline/ingest/governor.py:247`

**实测**

```text
governance_publish: publish_id=1 (published, 快照 2,239 行)
                    publish_id=43 (published, 快照 0 行，标准索引)
max(publish_id) WHERE status='published' = 43
publish_id=43 的快照行数 = 0
```

**影响面**：CLI 时间线查询返回空；后续发布把 parent 挂到标准 publish 上，血缘错误。App 侧 `resolve_active_publish_id` 要求 `EXISTS published_timeline_snapshot`，仍稳定返回 **1**（已实测），线上案例不受影响。

**最小修复**：两处补 `EXISTS published_timeline_snapshot` 过滤，或给 `governance_publish` 增加 `kind/source_namespace` 区分。

---

### P1-7 "正文命中后关联附表"未实现（Plan v2.2 §4.4 契约）

**位置**

- `docs/2026-12-03-plan2-v2-standards-vector-retrieval-neon.md:118-120`
- `app/services/standards_search_service.py:247-249,643-651`：`parent_clause_no` 只用于展示

**实测**：仅支持 `view='table'` 直接召回与同表折叠，没有按 `clause_id` / `parent_clause_no` 把条文命中的附表拉回候选集。

**影响面**：查询命中条文时，相关附表只能靠语义碰运气，验收契约缺口。

**最小修复**：对 Top-N clause 命中反查同 edition 的 table chunk，以低 RRF 分附加并标 `matched_by=['related_table']`；或明确延期并改文档。

---

### P1-8 切片质量：84 个"数字墙"chunk 误入 clause 视图；复杂表表头丢失

**位置**：`pipeline/standards_chunk_ingest.py` 切片阶段；数据见 `kb_chunk`

**实测**

- `GB 50017-2017` E.0.5 / E.0.6（chunk 45483 / 45484 / 45489）：900 字纯数字串、无表头，却标成 `view='clause'`；同表另有 4 条 table 切片（45664–45667），属同表重复入库。全库同类 **84 chunk / 80 clause_id**，涉及 11 个版次（GB 50017 26、GB 50009 14、GB 50011-2010 13、DB11/T 214 12 等）。
- `GB 50003-2011` 表 D.0.1-2（42154 / 42157）：只剩 `| 表 D.0.1-2 |`，列头行头全丢，整表压成单 cell 数字串，表名有 OCR 错字（"影晌系数ψ{"）。
- 合格样本：`GB 50009-2012` 表 E.5（42598）每片重复表名/表头，切片边界在行间、未截断；但 72 片页码全为整表范围 114–161。

**影响面**：clause 视图会返回无意义的数字片段并参与 RRF 排序；与 table 视图重复计数。

**最小修复**：切片阶段把表体元素只写入 table 流，先固化 80 个 clause_id 清单作为重切白名单；复杂表表头识别失败时至少重复表号 + 表名 + 原始表头行，或标 `header_repeated=false` 供检索降权。

---

### P1-9 输入健壮性：NUL 500、超长查询 197s、空格词元使词法路失效

**位置**

- `app/api/standards.py:25-42`：`q/track/edition_id/index_version/model` 无长度 / 控制字符校验
- `app/services/standards_search_service.py:449-478`：全部 lexeme 用 `' | '` 拼成 OR tsquery，无上限
- `app/services/standards_search_service.py:518-532`、`:453-458`

**实测**

| 输入 | 结果 |
|---|---|
| `q=a\x00b`（NUL） | `auto/hybrid/clause` 全部 **500**（`psycopg.DataError: PostgreSQL text fields cannot contain NUL`），无 handler |
| 600 个互异汉字 | 16.48s 被 `QueryCanceled`（`statement_timeout=0`） |
| 1,500 个互异汉字 | 词法 CTE 持续 **192s**，总耗时 197s 仍未完成，需人工 `pg_cancel_backend` |
| 2,500 个重复汉字（3 个 lexeme） | 3.57s |
| `房屋 安全`（含空格） | jieba 产出词元 `' '`，命中 **25,040** 块；`房屋安全` 命中 3,799 块；Top-50 重叠 **0** |
| `%` / `_` / `---` | 200，但 LIKE 未转义，返回任意候选（`%_'` 命中 704 行） |

**影响面**：已登录用户即可制造 500 与连接池占用（池上限 20；embedding 最长 30s 期间也占连接）；带空格的常见查询词法信号失真。

**最小修复**

- 入口拒绝 NUL / C0 控制字符，`q` 加 `max_length`（200–500）；
- lexeme 数设上限 + `SET LOCAL statement_timeout` + 捕获 `QueryCanceled`；
- CTE 过滤 `btrim(lexeme) <> ''`；
- LIKE 转义 `\`、`%`、`_`。

---

### P1-10 全量回归门禁为红（4 个既有失败）

**位置**：`tests/wave04/`（4 例）

**实测**

| 套件 | 通过 | 失败 | 跳过 | warnings | 耗时 |
|---|---:|---:|---:|---:|---:|
| `tests/standards_v2/` | 176 | 0 | 0 | 4 | 79.9s |
| `tests/wave04/ + tests/wave03/` | 529 | **4** | 5 | 43 | 145.1s |
| `tests/cases_5d/`（补充，未跟踪） | 109 | 0 | 0 | 0 | 11.5s |

失败用例：

1. `test_http_current_danger_and_neighbor_subject_boundary[...]`：日期敏感（`core/ontology/emergency.py:49-62` 用 `date.today()` 判断，2026-12-02 已成过去）；
2. `test_q1_recurrence_without_completion_and_pdf_docx_domains`
3. `test_q2_next_day_correction_late_ai_no_rollback_and_rev1_sha_immutable`
4. `test_wave04_browser_e2e_three_pages_and_multiwindow_sse`

后三例共同根因：`app/services/s3_qa.py:1614-1617` 的 `elif pending_qs:` 分支优先返回"请确认下一项"，不再输出缺证结论（由 `c63f658` 于 2026-12-03 引入，早于 Plan2 提交链）。

**判定**：在隔离复跑与 clean HEAD worktree（0011 head、无未提交 5D / 0012 变更）中均稳定复现，**不是 Plan 2 引入**，但当前全量回归门禁为红。

**最小修复**：冻结时钟修日期敏感用例；修复 pending 分支或测试期望；清理 `ResourceWarning`。

---

## 4. P2（可延后）

| # | 问题 | 位置 / 证据 | 建议 |
|---|---|---|---|
| 1 | `recall_limit` 上限 200 与 `ef_search=100` 不一致，`top_k=100` 填不满 | `standards_search_service.py:231,736,749` | `ef_search = max(100, recall_limit*2)` 或降 API 上限并改文档 |
| 2 | `SET LOCAL` 恢复不在 `finally`，`ef_search` 硬编码回 40 | 同文件 `:749-750,792-793` | 保存原值 + `try/finally` |
| 3 | LIKE 通配符未转义，`%`/`_` 命中全库 | `:499,520`；实测 `%_'` 704 行 | 转义后再包 `%...%` |
| 4 | 空查询契约不一致 | `app/api/standards.py:53-55,69-79`；`q=` auto→200/30 条，hybrid→400 | 统一为 400 或统一空集 |
| 5 | 停用词 / 标点仍返回向量近邻 | `:779-806`；`"的了吗"` 返回 10 条，`matched_by=['vector']` | 无词法命中时返回空/提示，或设距离阈值 |
| 6 | 参考证据与正式条文未去重 | `s3_qa.py:196-252`；实测 `1.2` 同时以 clause 与 reference 出现 | 排除已正式条文集 |
| 7 | `0011` 表名 / downgrade 未限定 schema；`to_regclass('embedding_cache')` 未限定 | `0011:55,64,88`；`embedding_client.py:265` | 与扩展 schema 一并固定 |
| 8 | `kb_embedding.model` 存 64 位指纹；`embedding_cache` 口径文档矛盾（26,814 vs "多 6 行"） | 库实测；`docs/...m23...:76,130` | 增加模型名列 / 改文档 |
| 9 | 文档过时：24,019 vs 25,040、`ix_kb_embedding_emb_hnsw`、RRF 契约未回填、followups 仍列 unknown 清洗待办 | plan `:129`、m24 `:62-80`、followups `:13-20` | 统一更新 |
| 10 | 每次查询新建 `EmbeddingClient`（无连接复用） | `standards_search_service.py:752-767` | 进程级复用 httpx client |
| 11 | 线上 `kb_chunk.tsv` 定义与迁移漂移：DB 为 `'jiebacfg'::regconfig`，`0005:48` 写入的是 `'public.jiebacfg'` | `pg_get_expr` 实测 | 重建/对齐环境 |
| 12 | `s3_qa` 未透出 `folded_pages/collapsed_count` | `s3_qa.py:226-251,908-942`；followups 声称有 | 补字段或改文档 |

---

## 5. 专项 1–6 核查结果

### 专项 1：带过滤条件的 HNSW 召回

| 过滤条件 | 过滤后行数 | 基线 A（无 `b.corpus`） | 基线 B（补 `b.corpus`） |
|---|---:|---|---|
| 无过滤 | 25,040 | `kb_embedding_pkey` + Sort，219ms，50 条，recall 1.0 | HNSW，~10ms，50 条，recall 1.0 |
| `view='table'` | 1,967（7.8%） | 全表 50 条，recall 1.0 | HNSW **5 条**（直接 SQL）/ 6 条（业务查询）；跨域 **0** |
| `edition='GB 50009-2012'` | 475 | `kbc_standard_filter` 精确，50 条 | 规划器仍走精确索引，50 条 |
| `track='repair_fund'` | 31（0.12%） | 精确，31 条 | 服务层跨域 **0 条**；域内 7 条（向量 25/31） |

补充实测：

- `hnsw.ef_search = 100` 生效；
- `hnsw.iterative_scan` 全仓从未设置，默认 `off`；
- 手动 `iterative_scan=relaxed_order`：`view='table'` 从 5 条恢复到 50 条（扫 675 元组，100ms）；
- `citable_only=true`：全库 25,040 行 `citable=false`，两路均 0（文档已声明"当前为空集"，非缺陷）。

**EXPLAIN 关键片段（基线 A，无过滤）**

```text
Limit (actual time=218.958..218.998 rows=50 loops=1)
  ->  Sort (Sort Key: (b.emb <=> $0))
        ->  Hash Join (b.chunk_id = c.chunk_id)
              ->  Index Scan using kb_embedding_pkey on kb_embedding b (rows=25040)
              ->  Hash -> Bitmap Heap Scan on kb_chunk c (rows=25040)
Execution Time: 219.470 ms
```

**EXPLAIN 关键片段（基线 B，`view='table'`）**

```text
Limit (rows=5)
  ->  Nested Loop
        ->  Index Scan using ix_kb_embedding_standard_hnsw (rows=100)
        ->  Index Scan using kb_chunk_pkey
              Filter: (... AND view = 'table'::text)
              Rows Removed by Filter: 1   (loops=100)
```

### 专项 2：极端输入与词法路边界

HTTP（TestClient，`limit=30`）：

| 输入 | auto | hybrid | clause |
|---|---|---|---|
| `房屋安全鉴定` | 200/30/3.31s | 200/30/1.74s | 200/**0**/0.22s |
| `的了吗` | 200/30/3.82s | 200/30/1.23s | 200/0/0.06s |
| `---` | 200/30/2.12s | 200/30/1.13s | 200/0/0.06s |
| `""` / `"   "` | 200/30 | **400** | 200/30 |
| `%` / `_` | 200/30 | 200/30 | 200/0 |
| `\' OR 1=1--` | 200/30 | 200/30 | 200/0 |
| 2,500 重复汉字 | 200/30/4.15s | 200/30/3.78s | 200/0/2.55s |
| `a\x00b` | **500** | **500** | **500** |

补充：

- SQL 注入未发现，用户值全部走绑定参数；
- `to_tsquery(..., NULL)` 返回 NULL；`c.tsv @@ NULL` 为空集；`ts_rank_cd(..., NULL)` 返回 NULL，均不报错；
- `citable_only=true` × 各模式 → 全部 200/0；
- `top_k=999`、`mode=vector`、`view=fragment` → 422；`index_version=nope`、`model=deadbeef` → 503；未登录 → 401。

### 专项 3：Fail-Fast 与主线隔离

| 检查点 | 结论 |
|---|---|
| 静默降级关键词检索 | 未发现；`EmbeddingServiceUnavailable` 在 API / `main.py` 均映射 503 |
| `except Exception` 吞异常 | 未发现（`standards_search_service.py:766` 只包 `client.close()`） |
| 参考证据 → `claims` | 不进入（`report_freeze.py:331-333` 跳过空 `evidence_id`） |
| 参考证据 → 冻结 / 导出 | **进入** S3 `report_json.sections` 与 revision JSON（P1-5）；DOCX 不含 |
| `publish 1` 基线 | `resolve_active_publish_id=1`、`get_active_publish_id=1`，稳定；`assessment_case` 85 条全部 pin 1 |
| `publish 43` 副作用 | CLI 侧 `max(publish_id)` 取到 43 且快照 0 行（P1-6） |

### 专项 4：数据与状态体检

| 检查项 | 期望 | 实测 |
|---|---|---|
| 69 个已入库版次 unknown | 0 | **0**（56 现行 / 13 废止） |
| DB vs locator | 一致 | 69/69 一致 |
| DB vs inventory | 0 不一致 | **10 条状态 + 2 条 ID 写法**（P1-4） |
| `kb_chunk` ↔ `kb_embedding` | 1:1 | 25,040 / 25,040，孤儿 0，重复 0，单一模型 1024 维 |
| content > 900 / 空 / NULL | 0 | 0 / 0 / 0（恰好 900 的 214 条） |
| 页码缺失 / 非法 locator | 0 | 0 / 0 |
| 分片连续性 | 无重无断 | 22,364 clause 组 + 1,655 table 组，0 异常 |
| 超长条文抽检 | 可读 | 3 条均为数字墙，且与 table 切片重复（P1-8） |
| E.5 / D.0.1-2 抽检 | 表头完整 | E.5 表头重复、页码为整表范围；D.0.1-2 列头丢失（P1-8） |

### 专项 5：异构环境与二期重跑

| 检查点 | 结论 |
|---|---|
| `0011` 对扩展独立 schema | 兼容（`halfvec` / opclass 均 `%I` 限定） |
| 运行期裸 `<=>` | **不兼容**（P1-3），`OPERATOR(ns.<=>)` 可修复 |
| `0011` 表名 / `embedding_cache` | 未限定 schema，依赖 search_path（P2） |
| dry-run 零写入 | 确认（`standards_chunk_ingest.py:756-758` 在写路径前 return；前后行数一致） |
| 语料指纹 | 与 `wave03_index` 已存值**全部一致** |

dry-run 指纹对比（`--publish-tag wave02-standards-v1 --dry-run`，exit 0）：

| 字段 | 已存 | 本次 | 一致 |
|---|---|---|---|
| index_version | wave02-standards-v1 | wave02-standards-v1 | 是 |
| clauses | a0dfdbe9…64f7376 | a0dfdbe9…64f7376 | 是 |
| manifest | 0a6a5ae9…51fdbed | 0a6a5ae9…51fdbed | 是 |
| extractor | da83e1ae…b0940ad | 同值 | 是 |
| dictionary | 07bf9b32…0ee817 | 同值 | 是 |
| model | c16c0580…bbef099 | dry-run 不访问 TEI，未获取 | 未验证（重跑时须 `/health` 同值） |
| chunks | 25,040 | 25,040 | 是 |

零写入前后：`kb_chunk` 25,040→25,040、`kb_embedding` 25,040→25,040、`wave03_index` 1→1 且指纹逐字段相同、`embedding_cache` 26,814→26,814、`import_batch` 2→2、`governance_publish` 2→2。

`pipeline/model_cache.py` 与 `pipeline/wave03_store.py`：未被 v2 改动（`git log` 仅初始提交，`git diff` 为空），无冲突。

### 专项 6：全量测试现状

| 套件 | 通过 | 失败 | 跳过 | warnings | 耗时 |
|---|---:|---:|---:|---:|---:|
| `tests/standards_v2/` | 176 | 0 | 0 | 4 | 79.9s |
| `tests/wave04/ + tests/wave03/` | 529 | **4** | 5 | 43 | 145.1s |
| `tests/cases_5d/`（补充） | 109 | 0 | 0 | 0 | 11.5s |

- `tests/standards_v2` 的 4 条 warning：3 条 PyMuPDF SWIG `__module__` DeprecationWarning + 1 条 Starlette/httpx 弃用警告；
- wave04 的 43 条 warning 多为 psycopg `ResourceWarning`（连接/文件未关闭）；
- 5 个 skip 全部来自 wave03（未设置 `WAVE03_PG_URL` / `R0_TEST_DATABASE_URL`）；
- 环境：`.venv/bin/python` 实际为 **Python 3.13.13**（AGENTS.md 写 3.11；`pyproject.toml` 仅要求 `>=3.11`）。

**覆盖缺口（要点）**

1. HNSW 过滤召回与索引使用无测试（EXPLAIN 无断言）；
2. 参考证据没有走 `TurnResponse` 全链测试（P0 的直接原因）；
3. NUL / 超长 / 通配符 / 空查询无测试；
4. `0011` 迁移无专项测试（upgrade/downgrade、`embedding_cache`、非 public vector schema）；
5. 混合检索测试直接使用真实 `.env` 数据库，CI 无库/无索引时会静默 skip 6 个核心用例；
6. `attach_search_evidence_tokens` 的 table 跳过分支与 `citable=true` 正向路径未覆盖；
7. 无 `standard_edition.status` ↔ `kb_chunk.citable` 三方一致性测试。

---

## 6. 修复顺序建议

1. **P0-1**：改 `EvidenceItemOut`（`evidence_id` 可空 + `kind` 增加 `standard_reference` + 补齐字段）、过滤空 `evidence_id`、补 `/messages` + `GET /cases/{id}` 全链测试。半天内可完成。
2. **P1-2 + P1-1**：保留 `b.corpus` 补丁，同时启用 `hnsw.iterative_scan` 并写 EXPLAIN 召回断言；否则修好索引会让过滤查询从"慢"变成"0 条"。
3. **P1-3 / P1-4 / P1-5 / P1-6**：`OPERATOR(ns.<=>)`、inventory 回写、冻结段剔除、`publish` 查询加快照存在性过滤。
4. **P1-9**：入口校验（NUL / 长度）+ `statement_timeout` + 空格词元过滤 + LIKE 转义。
5. **P1-7 / P1-8 / P1-10**：契约补齐、切片重做、wave04 红灯隔离或修复。
6. 其余 P2 与文档口径统一。

---

## 7. 附录：证据文件

完整原始证据（SQL 输出、EXPLAIN、traceback、pytest warnings 原文）保存在：

- `/tmp/review-v22/A-专项1.md`（HNSW 过滤召回）
- `/tmp/review-v22/B-专项2.md`（极端输入）
- `/tmp/review-v22/C-专项3.md`（Fail-Fast / 主线隔离）
- `/tmp/review-v22/D-专项4.md`（数据一致性）
- `/tmp/review-v22/E-专项5.md`（异构环境 / 重跑）
- `/tmp/review-v22/F-专项6.md`（测试现状）
- `/tmp/review-v22/G-文档一致性.md`（Plan v2.2 对照）

复现环境：PostgreSQL 16.16（Docker `house-safety-db`），pgvector 0.8.7 / pg_jieba 1.1.1 / pg_trgm 1.6 均位于 `public`，`search_path="$user", public`；本地 BGE 服务 `127.0.0.1:8081`；`alembic_version=0012_case_5d_upgrade`。
