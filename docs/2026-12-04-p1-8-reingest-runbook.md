# P1-8 切片修复与 v2 重灌操作单

- **日期**：2026-12-04
- **对应**：Plan 2 v2.2 修复方案 v3 / P1-8
- **状态**：切片代码与 dry-run 已完成；**正式灌库与索引切换需另开窗口执行**（本文件只写不执行）。
- **脚本**：`pipeline/standards_chunk_ingest.py`（切片规则 `standards-slice-v2.3`）
- **白名单**：`data/standards_work/inventory/numeric_wall_clause_whitelist.json`（83 chunk / 80 clause_id）

---

## 1. 本轮已改内容

| 项 | 变化 |
|---|---|
| 数字墙 clause | 表体/纯数字条文不再写入 `view='clause'`；改写为 `view='table'`（`source_type='clause_table_fallback'`） |
| 重复入库 | 同版次已有覆盖表（`clause_tables` markdown ≥ 条文文本 50%）时，不再生成 fallback 表切片，仅保留可读散文行 |
| 表头 | 表头缺失/OCR 塌陷时，内容固定标记 `表头未识别（header_repeated=false）`，`locator.header_repeated=false`；原始表头行保留为数据行 |
| 白名单 | 80 个 review 确认的 clause_id 强制不走 clause 流（回归兜底） |
| 切片版本 | `SLICE_RULES_VERSION` 从 `standards-slice-v2.2` 升为 `standards-slice-v2.3` |

dry-run 结果（`wave02-standards-v2`，全量 69 版次）：

| 指标 | v1（已入库） | v2（dry-run） |
|---|---:|---:|
| chunks | 25,040 | **25,031** |
| clause 视图 | 23,073 | **22,959** |
| table 视图 | 1,967 | **2,072**（含 105 条 fallback） |
| max_chunk_chars | 900 | 900 |
| corpus_sha256 | `a0dfdbe9…64f7376` | **不变**（原始条文/表未改） |
| manifest_sha256 | `0a6a5ae9…51fdbed` | **`8914a1d2…32dd28`（必须新 index_version）** |

> 复用旧 `index_version` 会触发 `ValueError("index_version already bound to different fingerprints")`，这是预期保护。

---

## 2. 正式灌库（另开窗口）

前置：

```sh
curl -s http://127.0.0.1:8081/health   # model_sha256 必须与 v1 相同：c16c0580…
docker compose ps db                   # house-safety-db healthy
# 确认没有并行 pytest / 其他会话在写库
```

先复跑 dry-run 确认指纹未漂移：

```sh
source .venv/bin/activate
python -m pipeline.standards_chunk_ingest \
  --publish-tag wave02-standards-v2 --dry-run
# 期望 manifest_sha256 = 8914a1d226dd7ed1ec691945415af4d4aef090de01c4c324b2978ef17d32dd28
```

正式灌库（预计 20–40 分钟，写入 kb_chunk/kb_embedding，未变文本命中 `embedding_cache`）：

```sh
python -m pipeline.standards_chunk_ingest --publish-tag wave02-standards-v2
```

说明：

- `import_batch` 以 `corpus_sha256` 去重，v2 会复用 v1 的 batch/publish（原始语料未变），因此两个 `wave03_index` 行共享同一 `publish_id`；
- 索引选择 `resolve_standards_index` 按 `published_at DESC`，同 publish 时以 `index_version DESC` 兜底，`wave02-standards-v2` 会排在 v1 前；
- 中断后可用同一命令续跑（chunk 与向量均幂等）；**若中途又改了切片代码，必须换新 tag（v3），不要复用 v2**。

---

## 3. 灌库后验证

```sql
-- 1) 两版索引并存，v2 ready
SELECT index_version, status, publish_id FROM wave03_index ORDER BY index_version;

-- 2) chunk/embedding 1:1，无孤儿
SELECT count(*) FROM kb_chunk c
LEFT JOIN kb_embedding b ON b.chunk_id=c.chunk_id AND b.corpus='standard'
WHERE c.index_version='wave02-standards-v2' AND b.chunk_id IS NULL;

-- 3) 数字墙不再进入 clause 流（应为 0）
SELECT count(*) FROM kb_chunk
WHERE index_version='wave02-standards-v2' AND corpus='standard'
  AND view='clause' AND content ~ '\[.*\] 条文 [^ ]+ [0-9.() ]{200,}$';
```

接口冒烟（服务在 127.0.0.1:8000）：

```sh
curl -s 'http://127.0.0.1:8000/api/v1/search/standards?q=外墙裂缝如何评定&track=repair_fund&mode=hybrid&top_k=10'
curl -s 'http://127.0.0.1:8000/api/v1/search/standards?q=雪压&view=table&mode=hybrid&top_k=10'
```

期望：`track='repair_fund'` 向量候选 31/31；`view='table'` 50/50；`index_version` 返回 `wave02-standards-v2`。分路径测试：

```sh
python -m pytest tests/standards_v2/test_vector_recall_routing.py -q
```

---

## 4. 回滚（保留 v1）

- 线上回滚：调用方显式传 `index_version=wave02-standards-v1`（API 支持），或：

```sql
UPDATE wave03_index SET status='retired' WHERE index_version='wave02-standards-v2';
```

- `resolve_standards_index` 只选 `status='ready'`，v2 retired 后自动回落到 v1；
- 不建议立刻删除 v1，至少保留到 v2 冒烟与一轮真实问答通过。

---

## 5. 退役 v1 的删除顺序（FK 依赖）

```sql
BEGIN;
DELETE FROM kb_embedding
WHERE chunk_id IN (
  SELECT chunk_id FROM kb_chunk
  WHERE index_version='wave02-standards-v1' AND corpus='standard'
);
DELETE FROM kb_chunk
WHERE index_version='wave02-standards-v1' AND corpus='standard';
DELETE FROM wave03_index WHERE index_version='wave02-standards-v1';
-- governance_publish / import_batch 与 v2 共享，不要删除
COMMIT;
```

顺序必须是 **kb_embedding → kb_chunk → wave03_index**；先删 kb_chunk 会违反 `kb_embedding.chunk_id` 外键。

---

## 6. 已知残差

- Review 记 84 个数字墙 chunk；本口径复现为 83 chunk / 80 clause_id（同一批 80 个 clause_id，差 1 个 chunk 为同条文分片字符差异）。
- `GB/T 50621-2010 3.4.4` 为“中文散文 + 表格”混合条文，按白名单整条移入 table 流；其散文仍可检索，但不再以 clause 身份出现。
- `header_repeated=false` 目前只写 locator 与正文标记；检索降权逻辑需在检索侧另行接入（本轮未改 app 检索层）。
