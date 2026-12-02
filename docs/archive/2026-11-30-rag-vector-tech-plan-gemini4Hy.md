# 房屋安全知识库：核心 RAG、向量检索与工程落地技术方案

- **方案标识**：`gemini4Hy`
- **编制日期**：2026-11-30
- **适用阶段**：4,000 条开发样例（`data/data_small.xlsx`） → 41,626 条全量数据（`data/data.xlsx`） → 80,000 条生产容量
- **核心技术栈**：PostgreSQL 16（JSONB + 中文全文 + pg_trgm + pgvector） + FastAPI（Python 3.12） + Vue 3 + Element Plus + `deepseek-flash`（内网 OpenAI 兼容网关） + `docxtpl` + LibreOffice

---

## 1. 核心架构定调：为什么不是“纯向量 RAG”？

房屋安全鉴定与普通文档问答有本质差异。直接把 4–8 万条 Excel 与 86 本标准 PDF 切块丢进向量数据库做 Cosine 检索，在工程上必然遇到三个致命问题：

1. **年份与标准版本强绑定，向量区分不了效力**：`DB11/637-2015` 与 `DB11/T 637-2024` 语义向量相似度极高，纯向量极易把已废止旧条文召回给新建评估。
2. **数值阈值与专业编号向量不敏感**：“裂缝宽度 ≥ 1.5 mm”与“≤ 0.5 mm”、“`JGJ 125-2016` §6.3.3”与“§6.3.2”、“`Csu`”与“`Dsu`”，向量空间距离极近但定级结论截然相反。
3. **结论必须确定、可解释、可追溯**：鉴定结论涉及安全责任，不能由大模型看几段相似向量后“猜一个等级”。

因此，**`gemini4Hy` 方案采用「治理后结构化推理为主、双通道混合 RAG 为辅」的四层耦合架构**：

1. **治理层（Governance）**：将混杂的 Excel 清洗为「房屋主档 + 时间轴检测档案 + 修缮建议 + 结构化缺陷三元组」。
2. **知识层（Knowledge & Rules）**：标准条款（正文/条文说明分离）+ 标准适用矩阵（类别 × 年份 × 结构）+ 类型化规则引擎（AST 确定性求值）。
3. **双通道混合 RAG 层（Dual-Channel Hybrid RAG）**：**全部收口在 PostgreSQL 16 单库内**（B-tree 过滤 + 中文全文 `tsvector` + `pg_trgm` + `pgvector` HNSW + RRF 融合），彻底避免维护“PG + Milvus + ES”三套存储的同步灾难。
4. **交互与报告层（UI & Snapshot PDF）**：Vue 3 + Element Plus 三段式闭环（录入建档 → 槽位驱动受控问答 → 不可变快照结论与 PDF 下载）。

```text
┌──────────────────────────────────────────────────────────────────────┐
│                   Vue 3 + Element Plus（第一版最小闭环）                │
│   [1.房屋录入与历史匹配] ──▶ [2.受控问答工作台] ──▶ [3.结论与PDF下载]      │
└───────────────────────────────┬──────────────────────────────────────┘
                                │ REST / SSE
┌───────────────────────────────▼──────────────────────────────────────┐
│                        FastAPI 编排与服务层                             │
│  ┌──────────────┐  ┌──────────────────┐  ┌────────────────────────┐  │
│  │ 状态机与追问  │  │ 双通道混合检索服务 │  │ 确定性规则引擎 (core)   │  │
│  │ (槽位缺口驱动)│  │ (标准通道/案例通道)│  │ (三值逻辑 + 三层聚合)   │  │
│  └──────┬───────┘  └────────┬─────────┘  └───────────┬────────────┘  │
│         │                   │                        │               │
│  ┌──────▼───────────────────▼────────────────────────▼────────────┐  │
│  │ LLM 网关（仅抽取/问句改写/报告润色；严禁直接定级；敏感字段脱敏）    │  │
│  │ 接入：http://10.11.52.147:4000/v1 (deepseek-flash)              │  │
│  └────────────────────────────────────────────────────────────────┘  │
└───────────────────────────────┬──────────────────────────────────────┘
                                │
┌───────────────────────────────▼──────────────────────────────────────┐
│                     PostgreSQL 16（单库统一底座）                       │
│  [治理域] buildings / building_timeline / inspections / defects       │
│  [知识域] standards / editions / clauses / rules / applicability      │
│  [检索域] knowledge_chunk (GIN tsvector + pg_trgm) + halfvec (HNSW)  │
│  [评估域] assessments / qa / rule_trace / evidence_snapshot / reports │
└───────────────────────────────▲──────────────────────────────────────┘
                                │
┌───────────────────────────────┴──────────────────────────────────────┐
│              离线 ETL 与索引管线（4k → 4w → 8w 幂等增量）                │
│  Excel (4k/4w/8w) ──▶ 清洗分表 + 缺陷三元组抽取 ──▶ 全文 & 向量增量入库  │
│  标准 PDF (86+)   ──▶ 要素JSON修复 + L5限值表审核 ──▶ 条款切片 & 向量入库 │
└──────────────────────────────────────────────────────────────────────┘
```

---

## 2. 数据基线与治理方案（4,000 → 41,626 → 80,000 条）

基于仓库已有盘点结果（`docs/archive/README-deepseek.md`、`docs/archive/2026-11-27-house-safety-kb-design-deepseek.md`、`docs/standards/standards-audit-2026-11-30.md`），数据治理必须先解决 5 个真实数据陷阱，否则 RAG 必然“垃圾进、垃圾出”：

### 2.1 实测数据基线与关键修正

| 维度 | 实测事实（`data_small.xlsx` / `data.xlsx`） | `gemini4Hy` 治理策略 |
|---|---|---|
| 数据规模 | 样例 4,000 行（3,557 个 `幢id`）；全量 41,626 行 × 78 列（26,873 个 `幢id`）；目标 80,000 行 | 统一表结构与幂等批次号（`batch_id` + `raw_id`），通过配置切分批大小扩容 |
| 房屋主键冲突 | 同 `幢id` 存在结构/年代/层数/面积冲突（如结构冲突 864 个）；`x_coordbj2`/`y_coordbj2` 全空 | 采用代理主键 `building_id` + 业务唯一键 `(zhuang_id, unique_code)`；属性冲突按最新检测日期取值，旧值进 `building_attribute_history` |
| 记录家族混杂 | 并非“安全/维修各半”，有约 6,715 行为 `*_pingfang` 无结论平房鉴定任务；修缮建议与鉴定同行 | 统一落 `inspections`（`has_conclusion` 区分），修缮意见拆分到 `repair_suggestions` 子表 |
| 标准写法不统一 | `房屋安全鉴定依据名称` 存在 1,236 种写法且可多值拼接（`,《`），`房屋抗震鉴定依据` 混有旧系统字典码（注意 `999999` 为 DB11/T 637-2024，`9999991` 才是“其他”） | 入库前先用 `pipeline/standards/basis_codes.py` 展开字典码，再按《》切分落 `inspection_standards` 多对多表，映射至标准化的 `edition_id` |
| 等级体系混杂 | 安全性（`Asu~Dsu`）、抗震（`Ase~Dse`）、综合（`Aeu~Deu`）、危房（`A~D`）、完损、修缮类别（大/中/小修）混列 | 按 `appraisal_name` 分派等级轴 `grade_ontology(system, level, code)`，严禁跨体系直接比大小 |

### 2.2 自由文本「结构化治理」流水线（核心前置）

Excel 中 `鉴定结论-现场检查检测情况及主要损坏`（平均 173 字）是后续做“历史相似匹配”和“标准条款命中”的关键矿藏。治理分为两步：

1. **模板过滤（去噪）**：长度 < 10 字、仅写“无”、或“详见报告 x.x 节”模板文本（约占 18.2%+）标记 `is_boilerplate = true`，不送 LLM，不污染语义索引。
2. **两段式缺陷三元组抽取（规则优先 + `deepseek-flash` 批量并发兜底）**：
   - 目标输出结构：`{ "part": "外墙/梁/柱/板/基础/屋面...", "defect_type": "裂缝/脱落/渗水/露筋/倾斜/沉降...", "quant": { "width_mm": 1.2, "length_m": null, "tilt_rate": null }, "is_through": true, "is_load_bearing": false, "severity_hint": "严重/一般/轻微", "raw_span": "原文片段" }`。
   - **第一段（零成本规则正则）**：高频结构化句式先用正则词典抽取，命中置信度高且不消耗 token。
   - **第二段（`deepseek-flash` 并发抽取）**：注意 `deepseek-flash` 为推理型模型（`reasoning_content` 计入 `max_tokens`），调用务必设 `max_tokens >= 2500`、`temperature = 0`、`response_format={"type": "json_object"}`，校验 `finish_reason == "stop"` 后入库 `defects`，并用 `defect_vocab` 词表做同义词归一（例如“外墙面砖空鼓掉块” → `part=外墙饰面, defect_type=空鼓/脱落`）。
   - **成本与耗时控制**：4,000 条先全量跑通校验（约 3,000 条有效文本，20 并发约 5–10 分钟）；4w/8w 条按文本 MD5 去重后抽取，相同文本直接复用抽取缓存。

### 2.3 房屋「分时 × 分类」画像构建

针对“**一个房屋在不同类别（安全、抗震、危房、修缮/日常）下、不同年份时间段，对应不同依据与结论**”的需求，治理后构建物化/聚合视图 `building_timeline`：

- **时间轴聚合键**：`(building_id, detection_year, category_axis)`
- **每个节点存储**：`detection_date`、`category_axis`（safety / seismic / dangerous / repair_check）、`standard_editions[]`（当时依据的国家/地方标准版本）、`defects_summary`（结构化缺陷数组）、`conclusion_grade_id`、`repair_suggestion`、`raw_id`。
- **价值**：新房输入时，若能匹配到既有 `zhuang_id`，立即拉出该房从 2011–2026 年的演变轨迹（例如 2015 年按 `DB11/637-2015` 评定为 `Bsu`，2024 年外墙裂缝加重、标准切换为 `DB11/T 637-2024`），形成对比参考。

---

## 3. 标准知识库治理前置条件（基于 2026-11-30 复核现状）

目前 `data/standards_work/elements/` 已有 86 个标准 JSON（27,925 条条文），**严禁直接把全部 27,925 条盲目向量化入库**。必须执行以下门禁：

1. **修复 4 个 `MAJOR` 级缺陷标准**：`JGJ 125-2016`（第 5 章漏抽）、`JGJ 125-99`、`JGJ/T 139-2020`、`DB11/T 689-2009`（条款号错位），以及修复 `GB 50108-2008`、`JGJ/T 152-2008` 中条文说明误标为正文的问题。
2. **优先落盘核心标准 + L5 限值表**：第一版先打通 P0 核心标准集（`GB 55021-2021` 全文强制、`DB11/T 637-2024`、`DB11/637-2015`、`JGJ 125-2016`、`GB 50023-2009`、`GB 50292-2015`），补齐 `pdfplumber` 抽取的限值表格与人工复核标记（`review_status = 'approved'`）。
3. **正文与条文说明物理隔离**：向量与全文索引写入 `part` 字段（`正文` / `条文说明`）。规则判定与正式依据引用**默认只检索 `part = '正文'`**，`条文说明` 仅作问答解释补充。
4. **废止与补充件标注**：如北京市人民政府令第 229 号已废止、`GB 50010-2010` 需配对 2024 局部修订补充件，均在 `standard_edition.status` 和 `applicability_matrix` 中显式标记，不允许在现行评估中静默混用。

---

## 4. 核心 RAG 与向量检索设计（PostgreSQL 16 单库方案）

### 4.1 向量数据库与模型选型决策

- **向量存储选型**：**PostgreSQL 16 + `pgvector`（>= 0.8.0）+ `pg_trgm` + 中文分词插件（`pg_jieba` 或 `zhparser`）**。
  - **为什么不上独立向量库（Milvus / Qdrant）？**
    - 我们的数据量在 8w 条上线阶段，总切片数约 **22 万–28 万条**（历史案例 20–24 万 chunk + 标准条文约 3 万 chunk）。
    - 采用 `halfvec(1024)`（FP16 半精度向量），每条向量仅占 ~2 KB，28 万条原始向量约 **560 MB**，HNSW 索引约 **1 GB**，完全可以常驻 PG 内存缓冲池，查询延迟控制在 **15–40 ms**。
    - 房屋安全检索需要大量复杂标量条件过滤（类别、结构类型、建造年代范围、标准生效日期、审核状态、`building_id` 去重），在 PG 单库内一次 SQL 事务即可完成 `标量过滤 + 全文 BM25 + 向量 HNSW + 原文回查`，零分布式同步延迟。
- **Embedding 与 Reranker 选型（待补充内网服务）**：
  - 当前内网网关（`http://10.11.52.147:4000/v1`）仅部署了推理模型 `deepseek-flash`，尚无 Embedding 模型。
  - **推荐部署**：内网以 TEI（Text Embeddings Inference）或 Ollama/vLLM 起一个轻量向量服务：
    - **Embedding 模型**：`BAAI/bge-m3`（1024 维，原生支持中文专业长文本 + 稀疏词权重，抗口语化能力强）或更轻量的 `BAAI/bge-large-zh-v1.5`（1024 维，CPU/单卡极快）。
    - **Reranker 模型（可选增强）**：`BAAI/bge-reranker-v2-m3`（仅对 RRF 融合后的 Top 30 做精排，每次耗时 ~80–150 ms）。
  - **零向量降级保底**：在 Embedding 服务尚未部署前，系统直接以 **SQL 硬过滤 + `pg_jieba` 中文 `tsvector` + `pg_trgm` + 缺陷词表 Jaccard** 作为 Phase 1 基线运行，代码接口抽象为 `HybridRetriever`，后续无痛打开向量通道。

### 4.2 双通道分流架构（严禁混池检索）

标准规范和历史案例在语义风格、权威性、更新频率上完全不同，**必须物理/逻辑分通道索引、独立配额、互不串台**：

#### 通道 A：标准条款通道（Standard RAG）
- **切片策略（Clause-Atomic Chunking）**：
  - 最小单元为**完整 L2 条款**（如 `DB11/T 637-2024 §5.2.3`），绝不按固定字数（如 500 字）截断。
  - **上下文拼接模板（用于生成 `search_tsv` 与 `embedding`）**：
    `[标准] {standard_id} {name_zh} | [章节] {chapter_title} > {section_title} | [条款] {clause_no} | [正文] {clause_text} | [关联表头/表注] {table_headers_and_notes}`
  - 表格保留完整 Markdown/JSON 结构作为父节点附件，不拆散单元格。
- **四级检索漏斗**：
  1. **适用性硬过滤（Deterministic Pre-filter）**：依据评估目的（安全/抗震/危房）、评估时点（默认当前，回测历史用当时日期）、结构类型、地区（北京优先 DB11 + 强制 GB 55021），筛选出允许的 `edition_id` 集合，且仅限 `part = '正文'`、`active = true`。
  2. **精确号命中**：正则识别输入中的标准号/条款号（如 `6.3.3`、`JGJ 125`），直接走 B-tree 精确召回（权重最高）。
  3. **词法与模糊召回**：中文 `tsvector`（加载建筑结构领域自定义词典：构造柱、圈梁、受力裂缝、贯通裂缝、风化酥碱、碳化深度、剥落露筋、挠度等）召回 Top 30 + `pg_trgm` 模糊匹配。
  4. **向量语义召回（pgvector）**：将用户口语化症状（如“外墙墙皮鼓起来一块块往下掉”）编码后做 `halfvec` HNSW 检索 Top 30（配合 PG `hnsw.iterative_scan = relaxed_order` 确保过滤后候选数充足）。
  5. **RRF 融合与父上下文扩展**：
     $$\text{RRF\_Score}(d) = \sum_{r \in \{\text{exact}, \text{fts}, \text{vec}\}} \frac{w_r}{k + \text{rank}_r(d)}, \quad k = 60$$
     命中子条款（如 `5.2.3.2`）时，自动补全其父条款（`5.2.3`）和关联限值表，供规则引擎或用户核查。

#### 通道 B：历史房屋与案例通道（Historical Case RAG）
- **多视角切片（Multi-View per Inspection）**：
  每条有效鉴定记录（`has_conclusion = true`）拆成 3 个互补语义视图存入 `knowledge_chunk`，通过 `parent_id = inspection_id` 归并：
  1. `summary_card`（结构化摘要卡，**核心向量检索对象**）：`结构:{structure_type} | 年代:{build_year} | 层数:{floors_count} | 类别:{appraisal_name} | 缺陷:{part+defect_type+quant} | 结论:{grade_code}`
  2. `observation`（现场损坏原文）：保留原汁原味的检测描述（去除 boilerplate）。
  3. `suggestion`（修缮与处理建议）：用于给新房屋提供“历史类似情况怎么修”的参考。
- **四级检索漏斗**：
  1. **本栋历史直查**：若新房提供了 `zhuang_id` / `unique_code`，直接按 `(building_id, detection_date)` 返回完整历史时间轴（不走向量）。
  2. **可解释硬/软过滤**：优先同 `structure_type`、同 `appraisal_category`、建造年代 ±15 年区间。
  3. **三路并行召回**：
     - 结构化缺陷集 **Jaccard 相似度**（精确比对 `[part, defect_type]` 集合重叠度）；
     - 中文 `tsvector` 关键词召回 Top 50；
     - `pgvector` HNSW 语义召回 Top 50（解决“外墙空鼓起皮” vs “外墙饰面脱落”的同义鸿沟）。
  4. **RRF 融合 + 同幢防垄断去重**：按 `inspection_id` 归并得分后，再按 `building_id` 做 Window Function 去重（每栋历史房屋最多保留 1–2 条最相关记录），避免单栋有 113 条记录的房屋霸占全部 Top 10。
  5. **防越界输出**：每条历史案例强制附带 **相似点、关键差异（年代/结构/当时依据标准）、历史日期与原结论**，并打上硬标签：`[历史参考，不作为本次判级依据]`。

### 4.3 PostgreSQL 16 核心表结构扩展（DDL 设计）

沿用现有 `v1.1` 的 `buildings`、`inspections`、`defects`、`standards`、`clauses`、`rules` 等业务主表，新增/对齐核心检索与追踪表：

```sql
-- 启用必要扩展
CREATE EXTENSION IF NOT EXISTS pg_trgm;
CREATE EXTENSION IF NOT EXISTS vector;     -- pgvector >= 0.8.0
-- 中文分词扩展（二选一，按部署镜像选择，推荐 pg_jieba）
-- CREATE EXTENSION IF NOT EXISTS pg_jieba;

-- 1. 统一知识切片表（通过 corpus + 分区/索引隔离标准与案例）
CREATE TABLE knowledge_chunk (
    chunk_id         BIGSERIAL PRIMARY KEY,
    corpus           TEXT NOT NULL CHECK (corpus IN ('STANDARD', 'CASE')),
    source_id        TEXT NOT NULL,        -- 标准为 clause_id；案例为 inspection_id
    parent_id        TEXT,                 -- 父条款 ID 或 inspection_id
    section_type     TEXT NOT NULL,        -- clause / table / summary_card / observation / suggestion
    
    -- 结构化过滤高频列（下推索引，避免扫描 JSONB）
    edition_id       TEXT,                 -- STANDARD 必填
    standard_part    TEXT,                 -- 正文 / 条文说明
    category_axis    TEXT,                 -- safety / seismic / dangerous / repair
    effective_from   DATE,
    effective_to     DATE,
    review_status    TEXT DEFAULT 'approved',
    
    building_id      BIGINT,               -- CASE 必填
    structure_type   TEXT,
    build_year       INTEGER,
    detection_date   DATE,
    defect_tags      TEXT[],               -- 归一后的 ["外墙:脱落", "梁:斜裂缝"]，用于 GIN/Jaccard
    
    -- 文本与溯源
    content          TEXT NOT NULL,
    content_sha256   TEXT NOT NULL,
    source_page      INTEGER,
    raw_start        INTEGER,
    raw_end          INTEGER,
    search_tsv       TSVECTOR,             -- 中文分词后的全文向量
    metadata         JSONB NOT NULL DEFAULT '{}',
    active           BOOLEAN NOT NULL DEFAULT true,
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 标准通道索引
CREATE INDEX idx_kc_std_filter ON knowledge_chunk (corpus, edition_id, standard_part, category_axis)
    WHERE corpus = 'STANDARD' AND active = true;
-- 案例通道索引
CREATE INDEX idx_kc_case_filter ON knowledge_chunk (corpus, category_axis, structure_type, build_year)
    WHERE corpus = 'CASE' AND active = true;
CREATE INDEX idx_kc_defect_tags ON knowledge_chunk USING GIN (defect_tags) WHERE corpus = 'CASE';
CREATE INDEX idx_kc_tsv ON knowledge_chunk USING GIN (search_tsv);
CREATE INDEX idx_kc_trgm ON knowledge_chunk USING GIN (content gin_trgm_ops);

-- 2. 向量表（FP16 halfvec 节省 50% 内存与磁盘，支持多模型版本平滑切换）
CREATE TABLE knowledge_embedding (
    chunk_id         BIGINT NOT NULL REFERENCES knowledge_chunk(chunk_id) ON DELETE CASCADE,
    corpus           TEXT NOT NULL CHECK (corpus IN ('STANDARD', 'CASE')),
    embedding_model  TEXT NOT NULL,        -- 如 'bge-m3'
    model_version    TEXT NOT NULL,
    embedding        HALFVEC(1024) NOT NULL,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (chunk_id, embedding_model, model_version)
);

-- 标准与案例分别建 HNSW 索引（余弦距离，8w 规模下内存完全可容纳）
CREATE INDEX idx_ke_std_hnsw ON knowledge_embedding
    USING hnsw (embedding halfvec_cosine_ops)
    WITH (m = 16, ef_construction = 64)
    WHERE corpus = 'STANDARD';

CREATE INDEX idx_ke_case_hnsw ON knowledge_embedding
    USING hnsw (embedding halfvec_cosine_ops)
    WITH (m = 16, ef_construction = 100)
    WHERE corpus = 'CASE';
```

> **关键 SQL 性能技巧**：在 PG 查询执行带 `WHERE` 过滤的向量检索时，Session 级启用 `SET LOCAL hnsw.iterative_scan = relaxed_order;`（`pgvector 0.8+` 特性），防止先查 Top 50 再按 `structure_type`/`build_year` 过滤后只剩 2 条结果的“过滤饥饿问题”。

---

## 5. 新房屋交互式评估与受控问答（Q&A 状态机）

用户需求：“*给出一个新的房子，参考历史情况和这个房子的损坏情况给出评判标准，中间可能根据标准需要一些对于情况的问答过程，最后推导出一份分析报告*”。

为了防止大模型“自由聊天问偏”或“幻觉编造阈值”，问答过程采用 **「规则槽位缺口驱动（Slot-Driven）+ LLM 辅助语义翻译」** 的有限状态机：

### 5.1 评估状态机流转

```text
[1. 录入建档] 输入房屋基础属性 + 口语化损坏描述 (+ 可选历史幢id)
      │
      ▼
[2. 初始解析与双通道检索]
   ├─ LLM (`deepseek-flash`) 抽取候选事实 & 缺陷三元组（展示给用户一键确认）
   ├─ 标准适用矩阵筛选候选标准（如 2026年+北京+砌体+安全+抗震 → DB11/T 637-2024 + GB 55021-2021）
   └─ 同步召回：关联标准条款 + 本栋历史时间轴 + Top 10 相似历史案例
      │
      ▼
[3. 规则引擎预求值（三值逻辑：true / false / unknown）]
   ├─ 若所有关键槽位齐备 ──────────────────────────────────────┐
   └─ 若存在关键未知槽位导致规则处于 indeterminate ───────────┐  │
      │                                                     │  │
      ▼                                                     │  │
[4. 受控追问循环 (Waiting for Q&A)] ◀────────────────────────┘  │
   │  • 追问规划器按“信息增益”选下一个问题：                        │
   │    ① 先问能区分标准版本的事实（建造年代/设防类别/结构体系）    │
   │    ② 再问决定等级分界线的核心指标（裂缝宽度mm/是否贯通/是否承重/倾斜率）│
   │  • LLM 仅把缺口槽位改写为清晰中文提问，附带“为什么问 + 对应条款依据”│
   │  • 用户可输入自然语言 / 选快捷选项 / 点【不知道/无法现场测得】   │
   │  • 用户回答经 LLM 结构化后，前端展示确认片，确认后更新 facts 快照 │
   └─ 回到步骤 3 重算，直至全部落定或用户终止测量（输出 partial 结论） │
      │                                                        │
      ▼◀───────────────────────────────────────────────────────┘
[5. 确定性定级 + 证据校验 + 报告生成]
   ├─ 三层聚合求值（构件 → 楼层/子单元 → 鉴定单元）+ 综合派生
   ├─ 固化不可变 `assessment_snapshot`（事实 + 问答 + 条款版本 + 历史参考）
   ├─ LLM (`deepseek-flash`) 严格基于快照 JSON 撰写分析文字与建议
   └─ 生成 Report JSON → `docxtpl` 渲染 DOCX → LibreOffice 转 PDF 下载
```

### 5.2 防幻觉与受控边界

| 组件 | 职责（允许） | 禁止边界（红线） |
|---|---|---|
| **确定性规则引擎 (`core/engine`)** | 标准适用性、三值逻辑求值、三层聚合、`cap/floor/veto` | 严禁调用任何 LLM 或非确定性逻辑 |
| **混合 RAG 引擎** | 召回正式条款原文+页码、召回相似历史案例+差异 | 严禁“按向量相似度最高直接套用旧标准” |
| **LLM 网关 (`deepseek-flash`)** | 自由文本→候选三元组、问题措辞友好化、自然语言回答→结构化槽位、报告文字润色 | **严禁直接输出等级（如禁止直接判 `Csu` 或 `D级`）**；严禁编造未在快照出现的条款号或数值 |
| **人工确认机制** | 对话中抽取的量化事实、未知项标记、报告导出前复核 | 未经确认的 LLM 推断事实不写入最终定级事实表 |

---

## 6. 第一版最小交互界面（Vue 3 + Element Plus）与 PDF 导出

第一版聚焦“**输入 → 问答 → 结论 + 下载 PDF**”三段式闭环，不建设复杂的“知识库大屏”：

### 6.1 三个核心视图

1. **房屋建档与历史检索页（Step 1）**
   - 表单录入：建筑基本信息（结构类型、建造年代、层数、建筑面积、用途、鉴定类别：安全/抗震/危房/日常巡检）+ 现场损坏情况描述文本区；可选输入历史 `幢id` 联想匹配既有档案。
   - 点击“开始评估”后，右侧实时展示：匹配到的本栋历史时间轴（如有）+ 初步命中的适用国家/地方标准清单。
2. **智能问答与证据工作台（Step 2，双栏布局）**
   - **左栏（受控问答区）**：流式/气泡式展示系统追问；每道问题附带折叠标签【依据条款：`DB11/T 637-2024 §5.3.2`】，提供输入框 + 快捷结构化选项 + 【不确定 / 无法提供】按钮；用户回答后展示可编辑的结构化确认标签（如 `裂缝宽度: 1.8 mm`，`是否受力构件: 是`）。
   - **右栏（实时透明面板，三个 Tab）**：
     - Tab 1 `已确认事实与缺口`：展示规则计算所需的必填事实完成度进度条；
     - Tab 2 `依据标准与条款`：展示检索到的相关条款原文、页码、版本状态；
     - Tab 3 `相似历史案例`：展示 Top 5–10 相似房屋的缺陷对比、当时年份/标准与结论（醒目提示“仅参考，不参与判级”）。
3. **结论展示与 PDF 下载页（Step 3）**
   - 顶部结论卡片：分体系展示结论等级（安全性 / 抗震 / 综合 / 危房）+ 完整性状态（完整 / 部分信息缺失）+ 醒目合规声明（《房屋安全技术分析意见书》，非法定鉴定报告）。
   - 中部可折叠追溯树：`构件判定 → 子单元比例计算 → 鉴定单元定级` 逐层明细，每条结论可点击查看对应标准条款原文与页码。
   - 底部相似历史参考对比表 & 处理建议。
   - 操作按钮：**预览意见书 / 导出 Word (.docx) / 导出 PDF (.pdf)**。

### 6.2 报告与 PDF 生成管线

沿用“**Report JSON 为唯一数据源 + `docxtpl` 生成 Word + LibreOffice Worker 转 PDF**”方案（比前端 `html2pdf` 或浏览器打印更符合工程报告排版与公章/页眉页脚/表格跨页规范）：

1. 评估完成后固化 `assessment_snapshot` 与 `report_json`（参考《京建发〔2011〕438 号》附录章节结构）。
2. `docxtpl` 基于标准 `.docx` 模板渲染生成权威 Word 文件（加盖“技术分析意见书，非鉴定报告”页眉水印）。
3. 后台独立 LibreOffice 无头 Worker（预设独立的 `HOME/UserInstallation` 隔离目录与中文字体：宋体/黑体/仿宋）执行 `soffice --headless --convert-to pdf` 生成 PDF 副本并计算 SHA256 存档。
4. 下载接口 `/api/v1/reports/{id}/download?format=pdf` 直接读取已固化的文件快照，**不重新触发 RAG 或 LLM**，确保百次下载内容 100% 一致。

---

## 7. 4,000 → 41,626 → 80,000 条平滑扩容与技术参数

本方案在架构与数据库层面**一次按 8w 条上限设计，绝不在扩容时推倒重写**，仅通过配置开关与索引参数平滑演进：

| 阶段 | 数据规模 | 检索与索引策略 | 批处理与性能指标 | 阶段验收门禁 |
|---|---|---|---|---|
| **Phase 1：开发闭环** | **4,000 条** (`data_small.xlsx`) + 核心 6 本标准 | `SQL精确 + 中文全文 + pg_trgm + Jaccard` 为基线；向量字段预留，可做全量精确暴力比对（无 HNSW）进行消融对比 | 单机 Docker（PG 16 + FastAPI + Vue）；ETL 导入 < 30s；单次查询 < 50ms | 1. 数据清洗 100% 可回溯 `raw_id`；<br>2. 至少 1 个窄切片（如砌体/框架安全性+危房）跑通录入→追问→结论→PDF 下载；<br>3. 对比“无向量 vs 有向量”在 100 条人工标定案例上的 `Recall@10` 增益 |
| **Phase 2：全量预生产** | **41,626 条** (`data.xlsx`) + 86 本修复后标准 | 开启 `pgvector` `halfvec(1024)` + HNSW 索引（`m=16, ef_construction=64`）；启用 `hnsw.iterative_scan`；启用文本 MD5 增量切片 | 分批（2,000 行/批）+ asyncio 并发调用 `deepseek-flash` 抽三元组（去重后 ~2.8w 条文本）；全量入库 + Embedding 约 20–60 分钟 | 1. 26,873 个 `幢id` 时间轴无错位；<br>2. 6,715 条平房无结论任务、字典码 `999999` 全部回归通过；<br>3. 标准引用 0 跨版本错误、历史案例 0 越界定级 |
| **Phase 3：生产扩容** | **80,000+ 条**（约 25–30 万总切片） | PG 表按 `corpus` 分区或独立部分索引；HNSW 调优至 `ef_construction=100, ef_search=64`；PG `shared_buffers` ≥ 4 GB（确保 1.5 GB HNSW 索引常驻内存） | 异步 Worker 队列（ARQ/Celery）处理批量增量导入与 LibreOffice PDF 转换（独立 Worker 池防止 PDF 阻塞 API）；FastAPI + PgBouncer 连接池 | 1. 8w 条压测：检索 P95 < 100 ms，问答首字延迟 < 1.5 s；<br>2. 并发 20 用户评估与下载 PDF 无 OOM/死锁；<br>3. 黄金测试集回归一致率 100% |

---

## 8. 近期落地实施顺序（1–4 周冲刺路径）

建议按以下 4 个可验证里程碑推进，每一步都有可演示产物：

1. **Week 1：底座与 4,000 条治理入库**
   - 启动 Docker Compose（PostgreSQL 16 + pgvector + pg_jieba）；执行 Alembic 建表。
   - 跑通 `pipeline/ingest` 针对 `data/data_small.xlsx`（4,000 条）的治理脚本（含标准切分、字典码展开、平房任务分离、`deepseek-flash` 缺陷三元组抽取）。
   - 修复 `elements/` 中 P0 核心标准的抽取问题并完成 L5 核心限值表导入。
2. **Week 2：双通道检索 + 规则引擎闭环（CLI 可测）**
   - 实现 `core/retrieval/`（通道 A 标准检索 + 通道 B 历史案例检索 + RRF 融合）。
   - 跑通 `core/engine/` 对首切片（如 `DB11/T 637-2024` 安全性与 `JGJ 125-2016` 危房）的三值逻辑求值与追问槽位生成。
   - 部署或接入内网 Embedding 模型，完成 4,000 条数据的“全文基线 vs 混合向量”消融评测。
3. **Week 3：FastAPI 编排 + Vue 3 / Element Plus 三页联调**
   - 完成评估状态机 API（建档、提交回答、触发计算、拉取证据/历史案例）与 SSE 状态推送。
   - 完成 Vue 3 + Element Plus 三个页面联调，跑通“输入房屋与损坏 → 问答追问 → 查看结论与条款依据”。
4. **Week 4：报告模板、PDF 导出与 4w/8w 扩容压测**
   - 对接《京建发〔2011〕438 号》骨架制作 `docxtpl` 模板 + LibreOffice Worker，打通一键 PDF 下载与水印固化。
   - 切换输入源至 `data/data.xlsx`（41,626 条）全量治理入库，并构造 80,000 条合成压测集验证 PG + pgvector 性能与内存水位。
