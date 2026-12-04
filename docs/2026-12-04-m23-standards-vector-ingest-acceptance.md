# Plan 2 Step 2（M2.3）标准全量切片与向量灌库验收记录

* **日期**：2026-12-04
* **方案**：`docs/2026-12-03-plan2-v2-standards-vector-retrieval-neon.md`（v2.2）
* **范围**：仅 M2.3 切片、`import_batch → governance_publish → wave03_index` 建链、全量向量入库与 HNSW 实测；**未修改** M2.4 检索服务。
* **结论**：M2.3 全量灌库完成，24,019 条原始条文/附表 → 25,040 个 chunk，`kb_chunk` 与 `kb_embedding` 1:1，案例基线未被劫持，HNSW 索引可用。
* **2026-12-04 口径修订**：`25,040` 指 `corpus='standard'` 的 chunk 数；迁移 `0012` 后全局索引 `ix_kb_embedding_emb_hnsw` 已由两个分区索引（`ix_kb_embedding_standard_hnsw` / `ix_kb_embedding_case_hnsw`）取代，本文历史 EXPLAIN 中的索引名仅代表 `0011` 时期。`embedding_cache` 实测 26,814 行（含 Step 1 冒烟与历史测试内容），不再是“比 25,031 片多 6 行”。

---

## 1. 变更文件

| 文件 | 变更 |
|---|---|
| `pipeline/standards_chunk_ingest.py` | 新增：条文/表格切片、5 键指纹、独立建链、缓存批量向量化、CLI |
| `tests/standards_v2/test_standards_chunk_ingest.py` | 新增：14 条切片/指纹/建链/幂等测试 |
| `docs/2026-12-03-plan2-v2.1-standards-vector-retrieval-neon.md` | 删除（重复文档） |
| `docs/2026-12-03-plan2-v2.2-standards-vector-retrieval-neon.md` | 删除（重复文档） |

未修改：`pipeline/model_cache.py`、`pipeline/wave03_store.py`、`app/services/standards_search_service.py`、`app/services/s3_qa.py`。

## 2. 执行口径

```bash
# 小批量冒烟（含 48,435 字最长表所在版次）
python -m pipeline.standards_chunk_ingest \
  --publish-tag wave02-standards-v1-smoke \
  --editions "GB 50009-2012,GB 50011-2010,DB11/T 509-2025" \
  --batch-size 32 --timeout 180

# 全量（69 个版次）
python -m pipeline.standards_chunk_ingest \
  --publish-tag wave02-standards-v1 \
  --batch-size 32 --timeout 300
```

切片参数：目标 850 字、硬上限 900 字、条文 overlap 100 字；表格正文目标 800 字、硬上限 900 字，每片重复表头；条文与表格 `citable=false`。

> 小批量 `--editions` 必须使用独立的 `--publish-tag`（本次为 `wave02-standards-v1-smoke` 并在验收后清理）。`wave02-standards-v1` 的 5 键指纹按全量 69 个版次计算，用该 tag 跑部分版次会造成后续全量指纹不一致。

## 3. 单测

```text
pytest tests/standards_v2/ -q
165 passed, 5 warnings in 54.18s
```

新增测试（29 条）覆盖：普通/超长/无标点条文、短表/超长表/超长单元格、表注附末片、无 `clause_id` 表 locator、5 键指纹顺序无关与稳定性、建链不劫持案例基线、二次写入幂等。

## 4. 落库链路

```text
alembic current → 0011_standards_retrieval_v2 (head)

batch_id | source_namespace | source_sha256(前16) | row_count | publish_id | mapping_version | pub_status | index_version        | idx_status | model(前16)
       40| standards_wave02| a0dfdbe9b91b1767    |     24019 |         43 | v2.2            | published  | wave02-standards-v1  | ready      | c16c05809c339c55
```

- 新 `governance_publish` 对应的 `published_timeline_snapshot` 行数：**0**
- 案例基线 active publish：**publish 1**（`resolve_active_publish_id` / `get_active_publish_id` 均为 1）
- `wave03_index.status = ready`

## 5. 数据量与质量

```text
view    | citable | count
clause  | f       | 23073
table   | f       |  1967

chunks = 25040
vectors = 25040
1:1 = True
max content chars = 900
distinct clause_id = 22364 / 22364
distinct table_id  = 1655 / 1655
page_from/page_to locator 覆盖 = 25040 / 25040
embedding_cache = 26814
```

- 最长表 `GB 50009-2012::附录::E.5::114`（48,435 字）：**72 片**，首片 886 字、末片 433 字，前缀含表名「全国各城市的雪压、凤压和基本气温」，每片重复表头与分隔行，单片 ≤900 字。
- 首次全量（审查修复前）耗时 **3,421.957s（约 57 分钟）**，平均 **7.3 chunk/s**；审查修复后重建同一 tag 耗时 **665.668s（约 11 分钟）**，缓存命中 **23,263**、仅表格重算 **1,777**，平均 **37.6 chunk/s**。

## 6. HNSW 索引与召回

索引：

```sql
CREATE INDEX ix_kb_embedding_emb_hnsw ON public.kb_embedding
USING hnsw (emb halfvec_cosine_ops) WITH (m='16', ef_construction='64');
```

同一事务内 `SET LOCAL hnsw.ef_search = 100` + 单键 `ORDER BY emb <=> $q LIMIT 50`：

```text
默认计划（重建后 25,040 行）：
Limit (actual time=2.095..3.580 rows=50)
  -> Index Scan using ix_kb_embedding_emb_hnsw on kb_embedding b
     (actual time=2.094..3.573 rows=50)
Execution Time: 3.817 ms
```

**结论**：重建后默认 `EXPLAIN` 已自然走 HNSW 索引，50 行召回约 **3.8 ms**。若其他数据规模下规划器回退到 Seq Scan，M2.4 检索事务应补 `SET LOCAL enable_seqscan = off`（或 `enable_sort = off`）作为保险。

## 7. 语义 Top-5 冒烟

| 查询 | Top-1 | 说明 |
|---|---|---|
| `建筑结构荷载规范中雪荷载准永久值系数分区和基本雪压取值是多少？` | `GB 50009-2012` 表 `__unnamed_p140_1`（unknown，p140），距离 0.185 | Top-5 全部为表格片，含表 E.5「全国各城市的雪压、凤压和基本气温」（p114–161，距离 0.202）及 p120/p142 同名表；表名进入正文后表格召回更明确 |
| `现浇钢筋混凝土楼板出现贯穿裂缝时应如何评定？` | `DB11/T 637-2009` 5.3.6（废止，p24）距离 0.2676 | 后续命中 `DB11/ 637-2015`、`DB11/T 637-2024` 裂缝评级条文；砌体层高查询 Top-3 命中 `GB 50003-2011` 表 10.1.6（带表名） |
| `上世纪八十年代建造的砖混结构老旧房屋承重墙开裂，安全性鉴定应执行什么标准？` | `DB11/ 637-2015` 7.1.6（废止，p111）距离 0.325 | 同时命中 `DB11/T 637-2024`、`建村函〔2019〕200号` 等 |

## 8. 代码审查与修复

审查聚焦 `pipeline/standards_chunk_ingest.py` 与新增测试，修复/加固如下：

1. `build_fingerprints` 对 5 个指纹值统一校验 64 位小写 hex，避免无效指纹写入 `wave03_index`。
2. `run` 在写入前校验 `EMBED_EXPECTED_DIM == 1024`，与 `halfvec(1024)` 列类型保持一致，避免配置漂移后写到一半才失败。
3. `CachedEmbeddingService` 构造失败时显式关闭 `cache_conn`，避免异常路径连接泄漏。
4. `_insert_chunk` 在幂等冲突时同时比较 `locator`、`clause_id`、`clause_no`、`parent_id`、`text_part`；内容相同但页码/元数据被修正时显式报错，不再静默沿用旧 locator。
5. 对应新增 4 条参数化指纹校验用例、1 条“内容相同、locator 不同”冲突用例、1 条零向量写入拒绝用例、1 条表格单元转义/列补齐用例与 10 条表头边界参数化用例。
6. **表格单元转义与列补齐**：`_render_row` 对单元内 `|` 转义为 `\|`，并按表头列宽补齐空单元，避免重建 Markdown 时多出伪列（实测 12 张表含 `|`、32 张表行宽不齐）。
7. **表头边界修复**：紧凑表头回退阈值从 `>850` 改为 `>=849`，覆盖 prefix+header 合计 849–850 字时 `hard_data<=50` 的漏网区间。
8. **表名前缀**：`_table_prefix` 追加 `clause_tables.title`（1,492/1,655 张表有标题），使每片正文同时携带表号、表名与关联条文号，提升表格语义召回。

## 9. 边界情况

1. **MPS 显存驱动膨胀**：首次冒烟时 driver 涨到 15.9 GB，系统换页导致 30s 超时；客户端按 Fail-Fast 契约抛出 `EmbeddingServiceUnavailable`，未写入零向量或半截数据。重启服务并设置 `EMBED_EMPTY_CACHE_EVERY=1 EMBED_BULK_CACHE_MIN_BATCHES=1` 后稳定；首次全量 57 分钟完成，审查修复后重建 11 分钟完成。服务当前仍运行于 `http://127.0.0.1:8081`，`max_length=2048`，`model_sha256=c16c0580…`。
2. **OCR 畸形表头**：`GB 50003-2011::附录::D.0.1-2::131` 的整表被塞进 1,241 字表头单元格；已回退为“紧凑表号表头 + 完整表头转数据行”，每片仍 ≤900 字且内容不丢失。
3. **超长表 Top-5 同表多片**：同一张超长表会以多个分片占满 Top-5；M2.4 需按 `table_id` / `parent_clause_no` 去重或做多样性重排。
4. **HNSW 默认计划**：见第 6 节，需在 M2.4 显式禁用顺序扫描/排序。
5. `embedding_cache` 实测 26,814 行，包含 Step 1 的 5 条冒烟及历史测试内容，不影响本次索引。

## 10. 下一步（M2.4，待确认后执行）

- `app/services/standards_search_service.py` / `app/services/s3_qa.py` 接入 `wave02-standards-v1`。
- 向量召回增加 `SET LOCAL hnsw.ef_search = 100`；重建后默认计划已走 HNSW，保留 `SET LOCAL enable_seqscan = off` 作为规划器回退时的保险。
- 实现 `citable_only` 双模式、现行/unknown/废止三档软加权、表格独立召回与表内去重。
