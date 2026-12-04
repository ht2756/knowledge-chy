# Plan 2 (v2.2)：标准条文与附表向量检索实施方案（Neon / pgvector）

> **2026-12-04 口径修订**：本文为 v2.2 定稿存档。实际落地规模为 `corpus='standard'` 25,040 chunks（原始 24,019 条条文/附表）；迁移 `0012` 后索引名为 `ix_kb_embedding_standard_hnsw` / `ix_kb_embedding_case_hnsw` 两个分区索引，文中 `ix_kb_embedding_emb_hnsw` 仅指 `0011` 时期。过滤召回的 Phase -1 修复见 `docs/2026-12-04-plan2-v2.2-remediation-plan-v3.md`。

* **文档版本**：v2.2（最终定稿：在 v2.1 基础上补齐 `0011` 扩展命名空间、`import_batch` 外键前置、HNSW 单键排序与 `ef_search`、`citable` 翻标事务顺序、确定性指纹口径 5 项代码级约束）
* **修订日期**：2026-12-03
* **核心目标**：在不阻塞于 OCR 第二波数据回归的前提下，先以现有 69 个标准版次（22,364 条条文 + 1,655 张附表）跑通「底层索引与缓存 → 全量向量入库 → 混合检索与附表召回」全链路；OCR 第二波就绪后通过内容摘要缓存实现幂等增量重刷。

---

## 1. 现状基线与 v2.2 修订要点

### 1.1 已就绪资产（可直接复用）
* **本地向量服务**：MPS `bge-m3` FP16 已运行于 `http://127.0.0.1:8081`，输出 1024 维，吞吐约 `20.9 条/s`；现有 24,019 条/表全量计算约 20 分钟。
* **表结构与页码覆盖**：
  * 数据库当前迁移版本 `0010`，`kb_chunk` 已放开 `view='table'`，`kb_embedding.emb` 已为 `halfvec(1024)`，pgvector `0.8.7` 原生支持 `halfvec` HNSW 索引。
  * `clause_tables` 的 `table_id / parent_clause_no / table_no / markdown / footnotes` 齐全；条文与表格的 `page_from / page_to` 覆盖率 100%，`standard_page_audit` 有 7,547 页可读性记录。
* **数据规模**：69 个入库版次（18 现行 / 11 废止 / 40 unknown），共 22,364 条条文 + 1,655 张附表（其中 1,070 张挂正文条，585 张挂条文说明/附录或 `clause_id` 为空）。

### 1.2 核心修正清单（v2 → v2.2）
1. **补齐 M2.2 遗留硬前置**：新增迁移 `0011` 与独立在线向量客户端；严禁复用离线 CLI `pipeline/model_cache.py`。
2. **迁移 `0011` 命名空间安全与可回滚**：参照 `0005_wave03_store.py` 动态解析 `vector` 扩展所在 schema（`__VECTOR__`），避免 Neon/CI 因 `search_path` 差异报错；完整提供 `downgrade()`；删除多余的 `(emb::halfvec(1024))` 强转表达式。
3. **`import_batch` 前置与独立快照隔离**：新建标准 `governance_publish` 前必须先建 `import_batch`；因案例侧 `resolve_active_publish_id` / `get_active_publish_id` 强依赖 `EXISTS published_timeline_snapshot`，无 timeline 行的标准 publish 天然不会劫持案例基线。
4. **全确定性 5 键指纹**：`wave03_index` 当前 0 行，不存在可继承指纹；未涉案例键固定取空集常量 SHA256，且明确区分原始条文指纹与切片 manifest 指纹。
5. **HNSW 单键排序与 `ef_search`**：向量召回子查询严格使用单键 `ORDER BY emb <=> :q LIMIT :k` 并配 `SET LOCAL hnsw.ef_search = 100`（避开默认 40 截断 `LIMIT 50`），并列项 tie-breaker 放外层或应用层。
6. **`citable` 双轨与原子翻标**：本轮全量入库置 `citable=false`；未来核验台账建立后按单事务顺序 `standard_review_ledger → clauses → kb_chunk` 同步翻标，防止 G3-04 运行时口径与 `kb_chunk` 分叉。

---

## 2. M2.2 收尾：硬前置底座（先于 M2.3 执行）

### 2.1 Alembic 迁移 `0011`
基于当前最新迁移 `0010` 新增 `0011`，**必须参照 `migrations/versions/0005_wave03_store.py` 动态查询 `pg_extension` / `pg_namespace` 解析 `vector` 扩展的 `nspname`（如 `__VECTOR__`）**，对 `halfvec(1024)` 和 `halfvec_cosine_ops` 均做显式 schema 限定：

1. **`kb_embedding` 原生 HNSW 索引**：
   ```sql
   CREATE INDEX ix_kb_embedding_emb_hnsw
   ON kb_embedding
   USING hnsw (emb __VECTOR__.halfvec_cosine_ops)
   WITH (m = 16, ef_construction = 64);
   ```
   *严禁使用 `(emb::halfvec(1024))` 表达式索引。*
2. **持久化向量缓存表 `embedding_cache`**：
   * 字段：
     * `content_sha256 CHAR(64) NOT NULL`
     * `model_sha256 CHAR(64) NOT NULL`
     * `dims SMALLINT NOT NULL DEFAULT 1024`
     * `emb __VECTOR__.halfvec(1024) NOT NULL`
     * `created_at TIMESTAMPTZ NOT NULL DEFAULT now()`
   * 联合主键：`PRIMARY KEY (content_sha256, model_sha256)`。
   * 作用：确保本地灌库中断续跑及 OCR 第二波回归重刷时，未变更文本 100% 命中缓存，零重复算力消耗。
3. **完整 `downgrade()`**：
   * 依次 `DROP TABLE IF EXISTS embedding_cache;` 与 `DROP INDEX IF EXISTS ix_kb_embedding_emb_hnsw;`。

### 2.2 在线 Embedding Client 与 Fail-Fast 契约
* **严禁修改 `pipeline/model_cache.py`**（保留离线管理员 CLI）。
* **配置收敛（`app/config.py` & `.env.example`）**：
  * `TEI_BASE_URL`（本地默认 `http://127.0.0.1:8081`，接口解耦以便平滑切换生产端 `bge-m3`）
  * `EMBED_TIMEOUT_SEC`（默认 `30.0`）
  * `EMBED_BATCH_SIZE`（默认 `32`）
  * `EMBED_EXPECTED_DIM`（默认 `1024`）
* **模块实现（`core/retrieval/embedding_client.py`）**：
  * 定义异常 `EmbeddingServiceUnavailable(RuntimeError)`。
  * 实现 `EmbeddingClient`（`embed_texts` / `embed_query`）与 `CachedEmbeddingService`（按 `(content_sha256, model_sha256)` 批量查 `embedding_cache`，仅对 miss 项发 HTTP 请求并 `ON CONFLICT DO NOTHING` 回写）。
  * **严格 Fail-Fast**：配置缺失、连接失败、超时、非 200 响应、返回条数不匹配、维度 `!= 1024` 或向量含 `NaN/Inf` 时，一律抛出 `EmbeddingServiceUnavailable`，禁止任何静默降级或返回空/零向量。

### 2.3 本地 MPS 服务扩容
* 将 `127.0.0.1:8081` 服务端的 `EMBED_MAX_LEN` 默认值从 `1024` 调整为 **`2048`**，并在 `/health`（或 `/info`）端点暴露 `model_sha256` / 模型标识供客户端缓存键使用。

---

## 3. M2.3：标准条文与附表全量入库口径

### 3.1 独立入库管线与 `citable` 双轨制
* 不改动 `pipeline/wave03_store.py` 既有的 `_CLAUSES` 严格核验过滤逻辑，新增独立入库脚本 `pipeline/standards_chunk_ingest.py`。
* 本轮所有标准条文与表格 chunk 一律写入 **`citable = false`**。
* **未来翻标原子事务契约（防口径分叉）**：
  * 因 G3-04 链路及 `search_standards_clauses` 运行时读取的是 `clauses.transcription_verified` 与 review ledger 哈希，而非仅看 `kb_chunk.citable`，未来核验台账建立后，翻标必须在**单个数据库事务**内按以下严格顺序执行（无需重算向量）：
    1. 写入 `standard_review_ledger`
    2. 更新 `clauses.transcription_verified` 及 `review_*_sha256`
    3. 同步更新 `kb_chunk.citable = true`

### 3.2 快照归属、前置 `import_batch` 与确定性指纹
* **前置 `import_batch`**：因 `governance_publish.batch_id NOT NULL REFERENCES import_batch`，新建标准发布行前必须先插入对应的 `import_batch` 行（显式填充非空 `source_file`、`source_namespace`（如 `standards_wave02`）、`source_sha256` 及 `mapping_version`，满足 `(source_namespace, source_sha256, mapping_version)` 唯一约束）。
* **独立 `governance_publish` 行**：
  * 首轮全量：`wave02-standards-v1`
  * OCR 第二波回归：`wave02-standards-v2`
  * *架构隔离依据*：`app/repo/building_repo.py` 与 `app/repo/case_repo.py` 中的 `resolve_active_publish_id` / `get_active_publish_id` 均强校验 `EXISTS published_timeline_snapshot`，无 timeline 快照行的标准 publish 不会劫持案例基线 `wave01-v1`。
* **五键 64 位 hex 指纹（全确定性，不继承 `wave01-v1`）**：
  * 因 `wave03_index` 当前为 0 行，无历史指纹可继承，五键全部采用确定性计算：
    * `clauses` 键：对参与入库的**原始**条文与附表记录按主键排序后，计算 `(source_type, id, raw_text_sha256)` 序列的 SHA256。
    * `manifest` 键：对**切片规则版本号 + 加前缀后的最终 chunks** 按 `(chunk_id, content_sha256)` 排序计算 SHA256（与 `clauses` 原始文本解耦，避免重刷时触发 `already bound to different fingerprints` 漂移）。
    * 其余未涉及的案例相关键：统一写入空集固定常量 SHA256（如 `sha256(b"").hexdigest()`）。

### 3.3 切片与超长表格策略
1. **条文切片（`view='clause'`）**：
   * 移除不存在的 `{section_title}` 强依赖，统一前缀模板：
     `[{标准号} {标准简称}] 条文 {clause_no}`（若 `standard_topic_map` 命中主题，可选追加主题标签）。
   * 目标长度 **≤ 850 字**，硬上限 **900 字**；优先按句号、分号、换行边界切分，相邻分片保留约 **100 字 overlap**。
2. **附表切片（`view='table'`）**：
   * 全部 1,655 张表（包括 585 张挂在条文说明/附录或 `clause_id` 为空的表）均作为独立 `view='table'` chunk 向量化入库。
   * **超长表格策略**（覆盖 62 张 >1,200 字、最长 48,435 字的表格）：按 Markdown 数据行切分，每片 **≤ 800 字**；**每一片强制重复「表号/表名 + 关联条文号 + Markdown 表头行 + 分隔行」**，`footnotes` 附于末片；所有分片共享 `table_id`、`page_from`、`page_to` 与递增分片序号。
3. **定位器（Locator）**：
   * 条文与表格均完整写入 `edition_id`、`clause_no` / `table_id`、`page_from`、`page_to` 及可读性审计引用，支持前端直达原文页。

---

## 4. M2.4：混合检索与排序策略

升级 `app/services/standards_search_service.py` 与 `app/services/s3_qa.py`：

1. **HNSW 向量召回查询契约（防索引失效与截断）**：
   * 向量召回子查询必须执行 **`SET LOCAL hnsw.ef_search = 100`**（或 `>= max(100, limit * 2)`，避免默认值 40 导致 `LIMIT 50` 召回截断）。
   * 向量召回子查询严格采用**单键排序 `ORDER BY emb <=> :query_vec LIMIT :k`**，确保 `EXPLAIN ANALYZE` 走原生 HNSW Index Scan；`edition_id`、`clause_no` 等并列 tie-breaker 统一放在外层融合排序或应用层处理。
2. **双模式检索契约（`citable_only: bool`）**：
   * **QA 辅助模式（`citable_only=False`，当前默认）**：全量召回标准条文与附表，返回结果显式透出 `citable`、版次状态及页码 locator，前端与回答层标注“待核验参考”。
   * **正式引用模式（`citable_only=True`）**：严格过滤仅返回已核验条文（当前核验台账为空时正常返回空集，绝不伪造正式引用）。
3. **版次状态三档软加权**：
   * **`现行 (1.0) > unknown (0.85) > 废止 (0.50)`**，只降权不过滤（兼顾老旧建筑溯源查旧规范需求）。
   * *并行数据治理项*：导出 40 个 `unknown` 版次清单批量核对状态并回写元数据表，无需重算向量。
4. **附表独立召回 + 正文关联召回**：
   * 既支持用户查询直接命中 `view='table'` chunk（覆盖 585 张未挂正文条的附表），也支持命中正文条文时按 `clause_id` / `parent_clause_no` 关联附带相关附表。

---

## 5. 四步推进路线图与验收标准

| 阶段 | 核心任务 | 关键验收指标 | 依赖关系 |
| :--- | :--- | :--- | :--- |
| **Step 1（当前）** | Plan v2.2 落盘 + M2.2 硬前置收尾（迁移 `0011`、在线 `EmbeddingClient` + `embedding_cache`、MPS `MAX_LEN=2048`） | `alembic current` 在 `0011` 且 `downgrade`/`upgrade` 可逆；`\d kb_embedding` 见 HNSW 索引；`pytest` 覆盖 Fail-Fast 与缓存 100% 命中；5 条真实中文（含 1,200 字长文）在线冒烟通过 | **无阻塞，立即执行** |
| **Step 2** | M2.3 首轮全量入库（`standards_chunk_ingest.py` + `import_batch` + `wave02-standards-v1` + 24,019 条/表向量化） | 全量 chunk 与向量无缺失；`SET LOCAL hnsw.ef_search = 100` + 单键 `ORDER BY emb <=> :q LIMIT 50` 的 `EXPLAIN ANALYZE` 确认走 `ix_kb_embedding_emb_hnsw`；超长表分片均含表头且页码 locator 完整 | 依赖 Step 1 验收；**不等 OCR 第二波** |
| **Step 3** | M2.4 混合检索改造（`standards_search_service.py` + `s3_qa.py` + `ef_search>=100` + 三档加权 + 双模式 `citable_only` + 附表召回） | 典型工程问答召回相关条文与附表；现行版次排在废止版次之前；`citable` 标志与页码 locator 透出正确 | 依赖 Step 2；可并行清洗 40 个 `unknown` 版次 |
| **Step 4** | OCR 第二波增量重刷（`wave02-standards-v2`）+ 核验台账单事务翻标 `citable=true` | 老条文全走 `embedding_cache` 零重算；新快照平滑切换；正式引用模式可返回已核验条文 | 等待 OCR 第二波与核验台账就绪 |