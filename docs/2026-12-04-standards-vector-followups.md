# 标准向量检索底座 — 后续待办清单（Plan 2 v2.2 封板后）

* **日期**：2026-12-04
* **状态**：M2.2 / M2.3 / M2.4 已封板；当前主线切回**重定 Excel 判定范围**，以下事项延后处理。
* **关联文档**：
  * Plan 2 v2.2：`docs/2026-12-03-plan2-v2-standards-vector-retrieval-neon.md`
  * M2.3 验收：`docs/2026-12-04-m23-standards-vector-ingest-acceptance.md`
  * M2.4 验收：`docs/2026-12-04-m24-hybrid-search-acceptance.md`
  * 分步提示词记录：`docs/2026-12-04-plan2-v2.2-step-prompts.md`

> 当前状态：M2.2 / M2.3 / M2.4 全链路已封板（索引 `wave02-standards-v1`，69 版次 / 25,040 chunks，HNSW 召回 ~1.7ms）。当前主线切回**重定 Excel 判定范围**，以下事项延后处理。

## 1. 清洗 40 个 `unknown` 标准版次状态（已基本完成，剩 inventory 回写）

- **状态（2026-12-04）**：已入库 69 个版次的 DB 状态已完成清洗（现行 56 / 废止 13 / unknown 0，commit `04a548b`）；DB 与 `kb_chunk.locator->>'edition_status'` 69/69 一致。
- **剩余**：`standards_inventory.json` 仍有 10 条状态与 DB 不一致、2 条 ID 写法差异，按 P1-4 回写并以 DB 为权威做 CI 断言。

- **背景**：首批已入库的 69 个版次中，有 40 个（10,736 条，含 `GB 50009-2012`、`DB11/T 1004-2023`、`GB 50165-1992` 等）的 `standard_edition.status` 为 `unknown`，目前检索走 `0.85` 兜底权重。
- **操作**：
  1. 导出 `SELECT edition_id, status FROM standard_edition WHERE status = 'unknown' ORDER BY edition_id;` 清单；
  2. 核对并标注为 `现行` 或 `废止`；
  3. 批量 `UPDATE standard_edition SET status = ...`（顺手核对是否需同步更新 `kb_chunk.locator->>'edition_status'`）。
- **成本**：纯元数据刷表，**不需要重跑 OCR，不需要重算向量**。

## 2. 承接 OCR 第二波数据增量入库

- **触发条件**：第二波 OCR 问题数据修复返回并入库 `clauses` / `clause_tables` 后。
- **操作**：运行 `python -m pipeline.standards_chunk_ingest --publish-tag wave02-standards-v2 --batch-size 32 --timeout 300`。
- **说明**：未改动条文直接命中 `embedding_cache`；新索引置为 `ready` 后，M2.4 混合检索会自动切到最新版本。

## 3. 核验台账建立后翻标 `citable=true`

- **背景**：当前全量标准 chunk 为 `citable=false`（仅作 QA 辅助“待核验参考”，不进正式报告 claims）。
- **操作**：后续核验台账就绪后，严格按 **`standard_review_ledger` → `clauses` → `kb_chunk`** 单事务顺序翻标，**不重算向量**。

## 4. 同步 Neon 与前端双栏 UI 联调

- **触发条件**：Excel 判定范围重定完成后推进。
- **要点**：联调 `/search/standards` 与 `s3_qa` 返回的 `reference_only`、`edition_status`、`folded_pages` 及 `page_from/page_to` PDF 预览定位。
