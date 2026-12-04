# Plan 2 完整开发方案（v2 定稿）：标准库落库、混合向量检索与问答动态选条

* **文档日期**：2026-12-03
* **适用仓库**：`knowledge-chy`（基于提交 `dfbca324`）
* **范围边界**：本方案聚焦**标准库（条文 + 表格）的混合向量检索、问答动态选条接线，以及明日外部 OCR 回灌合流**；8 万行 Excel 历史案例的向量化（涉及机构权限隔离与脱敏评估）独立拆至 **Plan 3**。

---

## 1. 当前基线与核心决策

### 1.1 已有基线（截至 `dfbca324`）

1. **PDF 拆分基线**：
   * 台账共盘点 **125 个版次**（覆盖 123 条 Excel 业务依据），本地在库 99 份主底本 + 2 份局部修订。
   * **70 份真文本层主底本**：**69 份已达 L2 并完成入库**（61 份 0 error），合计 **22,364 条条文**（正文 15,064 / 条文说明 5,411 / 附录 1,889）+ **1,655 张结构化表**；唯独被排除的 1 份为 **`GB/T 20621-2006`**（Excel 引用 0 次，且 PDF 原始文字层本身乱码）。
   * **46 份外发 OCR 队列**（`ocr_pack_full.zip`）：29 份整本扫描 + 2 份局部修订 + 15 份局部脏页（共 4,746 页），预计次日回传 `pages.json`。
2. **数据库与回链基线（M2.1 已完成）**：
   * Alembic `0010_standards_full_pipeline.py` 已扩展 `clauses`、放宽 `kb_chunk` 支持 `view IN ('clause', 'table')`，新增 `clause_tables`、`inspection_clause_citations`、`standard_version_diff`、`standard_topic_map`。
   * `pipeline/standards/ingest_v2.py` 已实现 69 份真文本层幂等入库与 `doc_sha256` 变更自动撤销旧核验台账。
   * `core/extract/clause_citations.py` 与 `pipeline/ingest/backlink_citations.py` 已实现 Excel ↔ PDF 双向回链。

### 1.2 三项核心架构拍板（P0 冲突消解）

1. **尊重现有快照生命周期，不原地改 `kb_chunk`**：
   * `kb_chunk` 外键绑定 `wave03_index`（先 `draft` 写入，完成后冻结为 `ready`）与 `governance_publish`，属于**不可变快照**。
   * 每次标准库内容更新（如明日 OCR 回灌），**新建一个 `index_version` 快照并冻结切换**，而非原地 update `kb_chunk`；算向量时复用现有 `pipeline/model_cache.py` 按内容摘要命中本地缓存，未变更条文零重复推理。
   * 表格切片的 `table_id` 写入 `kb_chunk` 现有的 `locator` JSONB 字段（不新增 `metadata` 列）；`kb_embedding` 保持现有 `(chunk_id, corpus, model, emb)` 结构，通过新增迁移 `0011` 补充 HNSW 索引。
2. **双轨隔离核验红线（不碰现有 G3-04 保护）**：
   * 现有 `app/services/standards_search_service.py` 的 `search_standards_clauses()`（供目录浏览 API 与 `test_review_standard_provenance.py` 使用）**保持原样，一行不改**，继续严格执行 G3-04（非 `transcription_verified` 或非“正文”一律置空 `text`）。
   * **新建 QA 专用检索入口 `search_standards_for_qa()`**：
     * **正式引用 / 报告冻结路径**：依然严格受 `transcription_verified = true AND text_part = '正文'` 及既有硬过滤约束，绝不放开；
     * **QA 辅助参考路径**：允许返回 `nav_only` 正文、条文说明与表格作为 AI 定位上下文，但结果强制携带 `verification_tier = 'nav_only'` 与 `citable = false`，严禁进入正式报告冻结引用清单。
3. **复用现有向量栈 + 明确 Fail-Fast 边界**：
   * 沿用 `.env` 现有的 `TEI_BASE_URL`（默认 `http://127.0.0.1:8081`）与 `TEI_MODEL_ID=BAAI/bge-m3`，**不另起一套 `EMBEDDING_*` 环境变量**；本机 Mac 用原生 Python + MPS 服务监听 `8081` 顶替 `docker-compose.yml` 里的 `tei` profile（开发机不启 Docker `tei`，零端口冲突）。
   * **Fail-Fast 边界**：纯精确标准号/条号/表号直达（走 SQL）不强依赖向量服务；**只要触发语义检索路，向量服务不可达、超时或维度不符一律直接报错（HTTP `503`），绝不静默降级**。

---

## 2. 运行时拓扑与迁移解耦

### 2.1 本机运行时拓扑（M1 Pro 16 GB）

* **Docker Desktop（保持现有栈，不新增容器）**：
  * 复用现有 `house-safety-db`（PG16，5432 端口，已内置 `pgvector`、`pg_jieba`、`pg_trgm`），**不新开 PostgreSQL 实例**。
  * 保持 `house-safety-report-worker` 与预览栈 `hskb-preview-*` 不变（预览应用停机须走 `python scripts/preview.py stop`）。
* **macOS 原生进程（不放 Docker）**：
  * 原生 Python 虚拟环境 + PyTorch MPS 启动 `scripts/local_tei_mps.py`，加载 `BAAI/bge-m3`（FP16，仅 1024 维 **dense** 向量，不加载 reranker，常驻内存控制在 3.5 GB 以内），监听 `127.0.0.1:8081`。

### 2.2 未来迁往内网 GPU 服务器的解耦保障

* **协议一致**：本地 MPS 服务兼容 `TEI` / OpenAI `/v1/embeddings`（及 `/embed`）接口，未来迁到内网 GPU 服务器只需修改 `.env` 中的 `TEI_BASE_URL`。
* **防向量漂移**：沿用 `wave03_index.model` 的指纹机制（记录 `model_sha256` 与实现标识）。将来从本地 `sentence-transformers` 迁往服务器 TEI 时，**必须先跑一次 50 条样本的向量余弦等价抽检（相似度 ≥ 0.999）**，确认 pooling/归一化一致后才可复用存量向量，否则开新 `index_version` 重刷。

---

## 3. 分阶段实施清单

### Milestone 2.1：Schema 扩展 + 69 份入库 + Excel 回链（✅ 已完成）

* `migrations/versions/0010_standards_full_pipeline.py`
* `pipeline/standards/ingest_v2.py`
* `core/extract/clause_citations.py` + `pipeline/ingest/backlink_citations.py`

### Milestone 2.2：迁移 `0011` + 原生 MPS `bge-m3` 服务

1. **新增 Alembic 迁移：`migrations/versions/0011_standards_retrieval_v2.py`**
   * `down_revision = "0010_standards_full_pipeline"`。
   * 为 `kb_embedding` 添加 `halfvec(1024)` 的 HNSW 索引（`USING hnsw ((emb::halfvec(1024)) halfvec_cosine_ops)` 或按现有列类型建 `halfvec_cosine_ops` 索引），提供完整 `upgrade` / `downgrade`。
2. **新增本地原生 MPS 服务：`scripts/local_tei_mps.py`**
   * 加载 `BAAI/bge-m3`（支持 `BGE_M3_LOCAL_PATH` 指定本地拷贝权重，零公网下载），自动启用 `device="mps"` + `float16` + `normalize_embeddings=True`。
   * 暴露 `GET /health`、`POST /v1/embeddings` 与 `POST /embed`（兼容现有 `pipeline/model_cache.py` / TEI 调用方）。
   * 推理按 `batch_size=32` 分块，**每 10 个 batch** 调用一次 `torch.mps.empty_cache()`（避免每批调用拖慢吞吐）。
3. **完善 `pipeline/model_cache.py` 的 Fail-Fast 行为**
   * 确保在在线语义检索模式下，连接拒绝、超时（冷启动超时与在线超时分开配置）或返回维度 `!= 1024` 时，直接抛出 `EmbeddingServiceUnavailable`，不静默吞错。

### Milestone 2.3：标准库快照灌库（复用 `wave03_index` + `model_cache`）

1. **新增快照构建 CLI：`pipeline/indexing/build_standards_index.py`**
   * 严格遵循 `wave03_store.py` 生命周期：创建 `governance_publish` + `wave03_index(status='draft')` → 批量写入 `kb_chunk` 与 `kb_embedding`（通过 `save_embedding`）→ 完成后冻结为 `status='ready'`。
   * **数据源**：直接读取 PostgreSQL 的 `clauses`、`clause_tables`、`standard_edition`。
   * **切片规则**：
     * 条文（`corpus='standard'`, `view='clause'`）：`[{edition_id} {standard_name}] [{text_part}] 第{clause_no}条 {section_title}\n{clause_text}`；超长（> 1,200 字）按自然段/款号切片。
     * 表格（`corpus='standard'`, `view='table'`）：`[{edition_id} {standard_name}] [{text_part}] 表{table_no} {title}\n{markdown}\n{footnotes}`；`table_id`、`parent_clause_no`、`table_no` 写入现有 `kb_chunk.locator` JSONB。
   * **缓存加速**：调用 `pipeline/model_cache.py` 算向量，命中本地内容摘要缓存的条文直接复用向量，极大缩短次日 OCR 回灌后重建快照的耗时。
   * 支持 `--index-version`、`--dry-run`、`--limit`（用于先跑小样本吞吐 spike）。

### Milestone 2.4：新建 QA 专用混合检索入口与 `s3_qa.py` 接线

1. **抽取公共 RRF 融合函数 + 新增 `search_standards_for_qa()`**
   * 从 `pipeline/wave03_store.py:465` 的 `search_persisted_chunks` 抽离公共 RRF 融合（`k=60`）与软加权范式（`sc *= 1 + 0.02 * _soft(...)`），避免两套融合代码分叉。
   * 在 `app/services/standards_search_service.py` 中**保留原 `search_standards_clauses()` 不动**，新增 `search_standards_for_qa()`：
     * **精确号直达通道**：复用现有 `q.number` / `q.standard_no` 解析，命中标准号/条号/表号时直接 SQL 精确置顶（此路径不强依赖向量服务）。
     * **双路并行召回（每路 `LIMIT 50`）**：字面路（`pg_jieba` + `pg_trgm`）+ 语义路（`bge-m3` dense 向量，Fail-Fast 报 `503`）。
     * **过滤与加权叠加策略**：
       * 正式可引用子集沿用 `wave03_store.py:591-602` 硬过滤（`applicability_status='confirmed'`、`se='现行'`、逐页可读审计通过、`transcription_verified=true`）；
       * 辅助参考子集放宽至 `nav_only` 正文、表格与条文说明，但通过 `_soft(...)` 保证现行版 > 废止版、`verified_citable` > `nav_only`、正文/表格 > 条文说明，且返回结构显式标记 `citable: bool`。
2. **改造 `app/services/s3_qa.py`（修复 `verified[:6]` 与 `cited_clause_nos` 遗漏）**
   * 修复 `app/services/s3_qa.py:946-949` 真实缺陷：非 272 号版次不再传 `clause_nos=None` 后盲截前 6 条，改为**先按 `cited_clause_nos` 精确拉取已引用条文**，确保该引条文 100% 进入证据包。
   * 接入 `search_standards_for_qa()` 动态补召回与当前问题高度相关的条文及关联附表（`clause_tables.parent_clause_no == clause_no`）。
   * API 层捕获 `EmbeddingServiceUnavailable` 并统一返回 HTTP `503`。

### Milestone 2.5：明日外部 OCR 回灌合流（独立转换层）

1. **新增 OCR 转换层：`pipeline/standards/v2/ocr_to_profile.py`**
   * 负责将外部回传的 `ocr_results/<slug>/pages.json` 转换为 `extract.py` 可消费的标准 `page_profile` 结构：
     * 校验 `source_pdf_sha256`、`page_count`、`physical_page` 连续性；
     * 处理阅读顺序、页眉/页脚剔除、无 `bbox` 兜底、双页合扫 `left/right` 拆分、以及跨页续表合并。
2. **分类型回灌（严禁混跑）**：
   * **29 份整本扫描件**（batch1 / batch2 / batch3 整本）：整本生成 `elements_v2/<slug>/` 并过 7 项机检。
   * **2 份局部修订**（`GB_50010-2010_rev2024`、`GB_50011-2010_rev2016`）与 **15 份局部脏页**（batch4，406 页）：走**局部页替换逻辑**，仅替换指定物理页，保留其余干净页。
3. **增量合流命令**（注意 `--only` 传 **`edition_id`** 而非 `slug`）：
   ```bash
   python -m pipeline.standards.ingest_v2 --include-scans --only <edition_id_1> --only <edition_id_2> ...
   python -m pipeline.indexing.build_standards_index --index-version standards-bge-m3-v2
   python -m pipeline.ingest.backlink_citations
   ```

---

## 4. 验收标准与测试规范

### 4.1 测试归口与库名规范

* 所有新增单测严格归口至仓库既有目录 **`tests/standards_v2/`** 与 **`tests/wave04/`**（不新建 `tests/retrieval/`、`tests/indexing/`），并遵守 `pipeline/indexing/postgres.py:31` 的 disposable 测试库命名约束。

| 测试项 | 核心验收点 |
|---|---|
| 迁移 `0011` 与快照灌库 | `upgrade`/`downgrade` 正常；`kb_embedding` HNSW 索引生效；二次跑快照命中 `model_cache` 零重复推理 |
| Fail-Fast 契约 | 语义检索时断开 `8081` 端口，API 明确返回 HTTP `503`；纯精确条号查询不受影响 |
| G3-04 红线回归 | `tests/wave04/test_review_standard_provenance.py` 100% 通过，`search_standards_clauses` 行为零漂移 |
| QA 接线回归 | `s3_qa.py` 非 272 版次优先命中 `cited_clause_nos` + 动态补召回条文与附表；端到端验证 `/c/166` |

### 4.2 性能与资源验收（先 Spike 后定线）

* **半天 Spike 实测**：M2.2 完成后先用 `--limit 500` 实测 M1 Pro 上 `bge-m3`（FP16 + MPS）的真实吞吐（chunk/s）、峰值常驻内存（目标 ≤ 3.8 GB）与稳态单次 Query 延迟（冷启动单独计时），确认无重度 swap 后再跑全量 2.4 万 chunk 快照。