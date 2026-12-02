# 房屋安全知识库：核心 RAG + 向量 + 历史推断完整技术方案

- 方案标识：**opus5.5**
- 版本：v1.1（2026-11-30）
- 状态：待评审
- 修订依据：用户确认事项（见 §0.2）；参考 `docs/archive/2026-11-30-rag-vector-tech-plan-gpt-6.2astra.md`、`gemini4Hy`、`kimi3.1pro`、设计 v1.1
- 数据基线：4,000 条（`data/data_small.xlsx`，全量子集）→ 41,626 条（`data/data.xlsx`）→ 80,000 条设计容量
- 技术栈：PostgreSQL 16（pgvector + pg_trgm + zhparser/pg_jieba）/ FastAPI（Python 3.12）/ Vue 3 + Element Plus / deepseek-flash（内网，已连通）/ bge-m3（内网 GPU，已确认）/ docxtpl + LibreOffice

---

## 0. 结论与修订

### 0.1 一句话

系统**根据历史上相似房屋、相似损坏的鉴定结论，给出一个“历史倾向结论”**，同时列出本幢历史、相似案例和相关条文原文，生成带“辅助分析，需现场复核”标注的 PDF。现场人员复核后的结论再回流成新的历史数据。

```text
新房屋 + 损坏描述
  → ① 抽取事实（LLM 候选 → 用户确认）
  → ② 选轨道、定当前标准版本（确定性，查适用矩阵）
  → ③ 相似案例检索（同轨道，排除本幢；全文 + 缺陷标签 + 向量）
  → ④ 补问：只问能让相似案例结论分化的事实 ⇄ 回到 ③
  → ⑤ 历史推断：结论分布 + 倾向 + 置信度 + 回测准确率
  → ⑥ 条文佐证：标准原文 + 页码（只作依据展示，不改结论）
  → ⑦ 报告快照 → DOCX → PDF
  → ⑧ 现场复核结论回流
```

### 0.2 已确认事项

| 事项 | 结论 |
|---|---|
| 首批轨道 | `repair_fund`（京建发〔2010〕272 号维修资金审核）+ `safety`（DB11/T 637-2024 安全性） |
| 向量模型 | 内网 GPU 部署 `BAAI/bge-m3`（TEI） |
| 专业人员 | **没有**。改为历史推断为主，见 §2 |
| 结论定位 | 根据历史给大致结论，准确性由现场人员复核兜底 |
| 实施顺序 | 参照 gemini4Hy，分步推进，每步有放行条件，见 §12 |

### 0.3 v1.0 → v1.1 主要修订

1. **结论主线从“规则判级”改为“历史推断”**。规则引擎保留接口，首版不建，等有专业人员再补（§6.6）。
2. **修正数据口径**：4k 样例 4,000 条全部来自全量，分布与全量一致。全量依据 272 号的 9,800 行、结论“符合维修条件”的 9,705 行；设计 v1.1 中“真实维修仅 18 行”是统计口径错误。
3. **吸收 GPT 方案的做法**：
   - 房屋 → 事项 → 对话 → 消息四级分离，事实带来源和核对状态（§8.3）；
   - 统一证据对象，没有可核对出处的内容不进报告依据（§3.2）；
   - 标准引用门槛：原始编号不改写、逐页可读性、表格未核对只导航不判数值、“下载核验 / 转录核对 / 适用确认”三个状态分开（§5）；
   - 报告修订冻结，旧 PDF 不覆盖（§9）；
   - 疑似紧急危险优先提示避险（§8.4）；
   - 回测防“用后来的事反推当时”（§6.4）；
   - 先用一栋楼跑通再上 4k；测试要看“正确停止率”，不只看答复率（§12、§13）。
4. **不采纳 GPT 方案的部分**：
   - “首版不给结论”：与本项目目标冲突。改为给“历史倾向结论”，但带置信度、回测准确率和复核标注，置信不足时不给（§6.3）。
   - Cordis 插件化编排、第二领域（设备手册）验证、对象存储、多模型切换与上下文压缩：首版不做，只保留接口位置，避免过度设计。

---

## 1. 数据事实（实测 2026-11-30）

| 维度 | 实测 | 对设计的影响 |
|---|---|---|
| 规模 | 4k：4,000 行 / 3,557 个幢id / 78 列；全量：41,626 行 / 26,873 个幢id | 4k 是全量子集，分布一致，可放心开发 |
| 鉴定类型（全量） | zhuanxiang 16,928；kangzhen 10,038；anquan 6,860；anquan_pingfang 3,617；kangzhen_pingfang 3,046；anquan_pinggu 1,085 | 专项维修与抗震是两大块 |
| 项目类型（全量） | 日常 18,564；专项维修 16,068；市属房屋抗震 1,441；廉租房 1,283 | 项目类型是来源标签，与鉴定类型分列，不是轨道 |
| 维修资金 | 依据 272 号 9,800 行；结论“符合维修条件” 9,705 行 | `repair_fund` 样本充足，适合首批 |
| 缺失 | 4k 中 590 条缺检测日期，597 条缺损坏描述 | 未知日期不以导入日期补；缺描述的记录不进案例检索 |
| 结论列 | `鉴定结论-鉴定结论名称` 混用维修、抗震、完损、安全多种语义；另有“结论1”“////”等 | 按轨道分别归一，未映射不猜 |
| 抗震依据 | 字典码与名称混存（`999999` = DB11/T 637-2024，`9999991` = 其他） | 复用 `pipeline/standards/basis_codes.py` |
| 损坏描述 | 4k 非空 3,403；均长 162 字，中位 82，P95 663 | 句切分抽取；长文本多为报告正文粘贴 |
| 时间 | 检测年份 2012–2026 | 标准版本切换落在数据期内，推断要按标准年代分组 |
| 维修完工 / 复查 | 数据中没有完工或复查记录 | “维修后是否复发”这类问题只能回答“无法确认” |

---

## 2. 没有专业人员怎么办：用“历史里的专家”

### 2.1 思路

约 3.5 万条有结论的历史记录，本身就是鉴定机构的专业人员当时给出的结论。我们不自己写判级规则，而是**把历史结论当作标签**：新房屋来了，找出同类、同损坏的历史案例，看它们当时得了什么结论。

### 2.2 五项替代措施

| # | 措施 | 替代了什么 |
|---|---|---|
| 1 | **历史推断**：同轨道、同标准年代的相似案例加权投票，给出结论分布和倾向结论（§6） | 专业人员写规则判级 |
| 2 | **回测准确率**：用历史数据自测，按时间切分、按房屋分组，算每条轨道的准确率并写进报告（§6.4） | 专家对规则的验证 |
| 3 | **置信门槛**：相似案例太少或结论分歧太大时不给倾向，只列分布并写“需现场判断”（§6.3） | 专家对边界情况的判断 |
| 4 | **现场复核回流**：现场人员在系统里录“同意 / 修改 + 原因”，作为新标签，定期重算回测（§9.3） | 长期的专家反馈 |
| 5 | **条文佐证**：标准原文由一个模型提取、另一个模型对照原页核对、项目负责人核对转录和页码（不判工程问题），只作依据展示（§5） | 专家核定条款 |

### 2.3 明确不做的事

- 不按标准条文的数值阈值自动定级。
- 不对整幢楼出“安全 / 可居住”的认定。
- LLM 在任何环节都不直接输出等级；等级只来自历史案例统计。
- 报告统一标注：《房屋安全辅助分析意见（历史参考）》，**未经专业鉴定，需现场复核**。

### 2.4 已知局限（写进报告“限制说明”）

- 历史结论反映当时的标准和机构口径；跨标准版本的案例降权并标注。
- 危房、抗震 C/D 级样本少，置信度天然偏低，多数会落到“不给倾向”。
- 推断质量依赖缺陷抽取质量；抽取金标不达标时不上线该轨道。

---

## 3. 总体架构

### 3.1 分层

```text
┌──────────────── Vue 3 + Element Plus ────────────────┐
│  选房 / 录入  →  问答工作台  →  结论与报告（PDF）       │
└──────────────────────┬───────────────────────────────┘
                       │ REST（主数据）+ SSE（进度 / 流式文字）
┌──────────────────────▼───────────────────────────────┐
│ FastAPI                                               │
│  case / conversation 服务 ── 补问规划                   │
│  track router（适用矩阵）                               │
│  retrieval：案例通道 / 标准通道（混合召回 + RRF）         │
│  inference：历史推断 + 置信度 + 回测结果查询              │
│  llm_gateway：抽取 / 问句润色 / 回答解析 / 报告文字       │
│  report worker：docxtpl → LibreOffice → PDF           │
└──────────────────────┬───────────────────────────────┘
┌──────────────────────▼───────────────────────────────┐
│ PostgreSQL 16：raw / 治理 / 知识 / 检索 / 事项与报告      │
│ pgvector（halfvec）+ pg_trgm + 中文分词                  │
└──────────────────────▲───────────────────────────────┘
                       │ 离线 pipeline（幂等、增量）
        Excel（4k / 4w / 8w）    标准要素 JSON（86 个）
```

目录（当前仓库只有 `pipeline/explore`、`pipeline/standards`，其余新建）：

```text
core/              # 纯 Python，不依赖 Web / DB
  tracks/          # 轨道定义、适用矩阵求值
  ontology/        # 部位 / 缺陷 / 等级词表与归一
  extract/         # 句切分、否定识别、规则抽取
  inference/       # 相似度加权、投票、置信度、回测
  questions/       # 补问规划（按结论分化程度选问题）
  retrieval/       # RRF 融合、查询构造
  report/          # 报告 JSON schema、组装、快照校验
  rules/           # 预留：三值规则引擎（首版不实现）
pipeline/
  ingest/  extract/  standards/（已有） indexing/  backtest/
app/               # api / services / repo / llm_gateway / workers
web/               # Vue 3 + Element Plus + Pinia + vue-router
migrations/        # Alembic
tests/             # unit / golden / eval
```

依赖方向：`pipeline → core`、`app → core`；`core` 不反向依赖。

### 3.2 统一证据对象

所有进入报告的内容都包装成证据对象，没有可核对出处的不进“依据”区：

```json
{
  "evidence_id": "ev_...",
  "kind": "excel_row | standard_clause | user_statement | extraction",
  "source_ref": {"batch_sha256": "...", "sheet": "Sheet1", "row_no": 1203, "column": "鉴定结论-现场检查检测情况及主要损坏"},
  "locator": {"page_from": 18, "page_to": 19, "char_start": 12, "char_end": 38},
  "transcription_status": "verified | unverified | ocr_suspect",
  "snippet": "...",
  "retrieval": {"channel": "fts|vec|jaccard", "rank": 3, "rrf": 0.031},
  "content_sha256": "..."
}
```

### 3.3 外部服务

- `deepseek-flash`：推理型模型，只读 `content`；`max_tokens ≥ 2000`，校验 `finish_reason == stop`；`temperature = 0`。
- `bge-m3`（TEI，内网 GPU，1024 维）：代码抽象 `Embedder` 接口，换模型只重建向量表。
- Reranker（`bge-reranker-v2-m3`）：4w 阶段按消融结果决定是否启用。

---

## 4. 评估轨道与时间轴

### 4.1 轨道

| track | 业务含义 | 结论体系 | 依据版本链 | 首批 |
|---|---|---|---|---|
| `repair_fund` | 专项维修资金审核 | 符合 / 不符合 | 京建发〔2010〕272 号 | ✅ |
| `safety` | 结构安全性 | Asu–Dsu | DB11/637-2015 → DB11/T 637-2024；GB 50292-2015 | ✅ |
| `major_repair` | 大中修定案 | 大修 / 中修 / 小修（工程类别） | 京房地修字（1999）930 号 → DB11/509-2017 → DB11/T 509-2025 | 第二批 |
| `seismic` | 抗震 | Ase–Dse | GB 50023-2009 + DB11/637-2015 → DB11/T 637-2024 | 第二批 |
| `comprehensive` | 综合安全性 | Aeu–Deu | DB11/T 637 | 第二批 |
| `intactness` | 完损等级 | 完好 / 基本完好 / 一般损坏 / 严重损坏 | 完损等级评定标准 + 北京实施规定 | 第三批 |
| `dangerous` | 危房 | A / B / C / D | JGJ 125-99（2004 版）→ JGJ 125-2016 | 第三批（JGJ 125 要素抽取有 MAJOR 问题） |
| `assessment` | 安全评估 | 评估意见 | DB11/T 882-2012 → 2023 | 第三批 |

一条记录可落多条轨道（抗震类记录常同时有安全性、抗震、综合结论）。

### 4.2 适用矩阵

```sql
CREATE TABLE track_standard_rule (
  id            BIGSERIAL PRIMARY KEY,
  track         TEXT NOT NULL,
  edition_id    TEXT NOT NULL,
  role          TEXT NOT NULL,                -- primary / supporting / mandatory
  valid_from    DATE NOT NULL,
  valid_to      DATE,
  scope         JSONB NOT NULL DEFAULT '{}',
  source_note   TEXT NOT NULL,                -- 发布实施公告出处
  review_status TEXT NOT NULL DEFAULT 'pending'
);
```

- 用途：①定新评估的当前依据版本；②给历史案例标“标准年代”，推断时同年代加权；③治理检查：记录依据与当时矩阵不符的进清单。
- `valid_from / valid_to` 取自标准封面和发布公告，属公开信息，项目负责人可核对，不需要专业人员；过渡期两版并存时都登记，标 `uncertain`。

### 4.3 房屋时间轴

```sql
CREATE TABLE building_track_timeline (
  building_id     BIGINT NOT NULL,
  track           TEXT NOT NULL,
  detection_date  DATE,                 -- 可空：未知不补
  inspection_id   TEXT NOT NULL,
  editions_raw    TEXT[],               -- 原始写法，不改写
  editions        TEXT[],               -- 归一后
  edition_era     TEXT,                 -- 如 637-2015 / 637-2024
  grade_code      TEXT,
  grade_raw       TEXT,
  defect_tags     TEXT[],
  suggestion      TEXT,
  edition_matches_matrix BOOLEAN,
  PRIMARY KEY (building_id, track, inspection_id)
);
```

回答“某幢楼在各类别下、各年份用了什么依据、什么情况、什么结论”，也是前端时间轴的数据源。

---

## 5. 标准知识：只作佐证，重设引用门槛

- 来源：`data/standards_work/elements/*.json`（86 个、27,925 条）。首批只入 `repair_fund`、`safety` 相关：京建发〔2010〕272 号、DB11/T 637-2024、DB11/637-2015、GB 50292-2015、GB 55021-2021。
- **三个状态分开记录**：`download_verified`（文件真伪，已有）、`transcription_verified`（转录与页码核对）、`applicability`（是否适用，首版一律 `unconfirmed`）。
- **转录核对流程**（替代专家）：deepseek-flash 提取 → 另一次独立调用对照该页渲染文本核对 → 项目负责人抽查 20 个固定位置（编号、普通条文、跨页、扫描页、表注）→ 通过后 `transcription_verified = true`。
- **吸收 GPT 方案发现的问题**：
  - 原始编号不可改写（如 `DB11/123-2020` 不自动补 `/T`），别名另表存，做回归样例；
  - 逐页记录可读 / 疑似扫描 / 失败，混合 PDF 的扫描页不能标为已读；
  - 表格对象目前只有表题和页码：未核对单元格、表注、单位前，只做“查看原表第 N 页”导航，不展示数值；
  - 条文保存起止页；重复条号保留双方并告警，不静默去重。
- 正文与条文说明分字段，报告“依据”区只引正文、且 `transcription_verified = true` 的条文；其余标“参考条文”。

---

## 6. 历史推断引擎（核心）

### 6.1 输入

- 新房屋事实：结构类型、建造年代、层数、建筑类别、用途；
- 已确认缺陷：`部位:缺陷:程度`（含否定项，如“承重墙:裂缝:未发现”）；
- 轨道与当前标准年代。

历史结论**不作为相似度特征**，只作为投票标签。

### 6.2 计算

1. 案例通道（§7.2）召回同轨道、排除本幢的 Top 50，按房屋去重（每幢最多 1 条）后取 Top K（默认 30）。
2. 每个案例权重：

   `w = sim × era_weight × quality_weight`

   - `sim`：RRF 融合分归一到 [0, 1]；
   - `era_weight`：同标准年代 1.0，前一版本 0.6，更早 0.3；
   - `quality_weight`：描述被标为模板文本或抽取低置信时 0.5。
3. 结论分布：`P(g) = Σ w_i [g_i = g] / Σ w_i`。
4. 有效样本数：`n_eff = (Σw)² / Σw²`。
5. 有序体系（Asu–Dsu）另算加权中位等级，用于“相邻一级”指标。

### 6.3 输出与置信门槛

| 条件（初始值，回测后调） | 输出 |
|---|---|
| `max P ≥ 0.6` 且 `n_eff ≥ 5` | **倾向结论**：如“历史倾向：符合维修条件（相似案例 24 例中加权占 78%）” |
| `n_eff ≥ 5` 但 `max P < 0.6` | **分歧**：列出分布，写“历史情况分歧较大，需现场判断” |
| `n_eff < 5` | **样本不足**：不给倾向，只列已有案例 |
| 疑似紧急危险（§8.4） | 不论分布如何，置顶避险提示 |

门槛调法：在回测集上选择让“给出倾向时的准确率 ≥ 85%”的最低门槛，同时报告覆盖率（给出倾向的比例）。原则是**宁可少给，给了要准**。

### 6.4 回测（准确率的来源）

- **按时间切分**：用检测日期 ≤ 2023-12-31 的记录作案例库，预测 2024-01-01 之后的记录；预测时只能看到该记录检测日期之前的数据，防止用后来的事反推。
- **按房屋分组**：被预测记录的同幢记录全部排除。
- 指标（每轨道）：倾向准确率、覆盖率、相邻一级率（有序体系）、混淆矩阵、各门槛下的准确率-覆盖率曲线。
- 结果写入 `backtest_run`（参数、索引版本、指标），报告引用最近一次已发布的回测结果。
- 回测不通过（倾向准确率 < 80% 或覆盖率 < 30%）的轨道不对外开放。

### 6.5 数据表

```sql
CREATE TABLE inference_result (
  id               BIGSERIAL PRIMARY KEY,
  case_id          BIGINT NOT NULL,
  case_fact_version INT NOT NULL,
  track            TEXT NOT NULL,
  edition_era      TEXT,
  distribution     JSONB NOT NULL,     -- {"Bsu": 0.62, "Csu": 0.25, ...}
  n_eff            NUMERIC NOT NULL,
  outcome          TEXT NOT NULL,      -- tendency / divergent / insufficient
  tendency_grade   TEXT,
  neighbors        JSONB NOT NULL,     -- [{inspection_id, w, sim, era, grade}]
  backtest_run_id  BIGINT,
  params           JSONB NOT NULL,     -- K、门槛、权重、index_version
  created_at       TIMESTAMPTZ DEFAULT now()
);

CREATE TABLE backtest_run (
  backtest_run_id  BIGSERIAL PRIMARY KEY,
  track            TEXT NOT NULL,
  split            JSONB NOT NULL,
  params           JSONB NOT NULL,
  metrics          JSONB NOT NULL,
  status           TEXT NOT NULL DEFAULT 'draft',   -- draft / published
  created_at       TIMESTAMPTZ DEFAULT now()
);
```

### 6.6 规则引擎（预留）

保留 v1.0 的类型化 AST + 三值逻辑设计，放在 `core/rules/`，首版不实现。将来有专业人员时：规则判定结论与历史推断并列展示，规则包发布前用 §6.4 的回测集做门禁。

---

## 7. 检索：双通道混合 RAG（PostgreSQL 单库）

### 7.1 表

```sql
CREATE EXTENSION IF NOT EXISTS vector;    -- pgvector >= 0.8
CREATE EXTENSION IF NOT EXISTS pg_trgm;
CREATE EXTENSION IF NOT EXISTS zhparser;  -- 或 pg_jieba，镜像内固定版本

CREATE TABLE kb_chunk (
  chunk_id        BIGSERIAL PRIMARY KEY,
  corpus          TEXT NOT NULL CHECK (corpus IN ('standard', 'case')),
  view            TEXT NOT NULL,     -- clause / summary / observation / suggestion
  source_id       TEXT NOT NULL,     -- clause_key 或 inspection_id
  parent_id       TEXT,
  track           TEXT,
  edition_id      TEXT,
  edition_era     TEXT,
  text_part       TEXT,              -- 正文 / 条文说明
  building_id     BIGINT,
  org_code        TEXT,              -- 权限隔离
  structure_type  TEXT,
  build_year      INT,
  floors_count    INT,
  detection_date  DATE,
  grade_code      TEXT,              -- 仅作标签，不进入相似度
  defect_tags     TEXT[],
  content         TEXT NOT NULL,
  content_sha256  TEXT NOT NULL,
  tsv             TSVECTOR,
  citable         BOOLEAN NOT NULL DEFAULT false,  -- 标准：已核对正文
  index_version   TEXT NOT NULL,
  active          BOOLEAN NOT NULL DEFAULT true
);
CREATE INDEX ON kb_chunk USING GIN (tsv);
CREATE INDEX ON kb_chunk USING GIN (content gin_trgm_ops);
CREATE INDEX ON kb_chunk USING GIN (defect_tags) WHERE corpus = 'case';
CREATE INDEX ON kb_chunk (corpus, track, edition_era) WHERE active;

CREATE TABLE kb_embedding (
  chunk_id  BIGINT REFERENCES kb_chunk(chunk_id) ON DELETE CASCADE,
  model     TEXT NOT NULL,           -- bge-m3@<revision>
  corpus    TEXT NOT NULL,
  emb       HALFVEC(1024) NOT NULL,
  PRIMARY KEY (chunk_id, model)
);
-- 4k 阶段不建 HNSW，精确扫描；4w 起按消融结果建：
-- CREATE INDEX ON kb_embedding USING hnsw (emb halfvec_cosine_ops)
--   WITH (m = 16, ef_construction = 128) WHERE corpus = 'case';
```

中文分词加载领域词典（构造柱、圈梁、女儿墙、饰面砖、空鼓、酥碱、露筋、贯通裂缝、斜裂缝、预制板……），随 `index_version` 版本化。

### 7.2 案例通道

切片：每条有结论且有损坏描述的记录生成 `summary`（结构 | 年代 | 层数 | 类别 | 缺陷标签 | 依据年代，**不含结论**）、`observation`（损坏原文，去模板）、`suggestion`（处理建议）三个视图。

流程：

1. 硬过滤：同轨道、`active`、同机构权限范围；**排除本幢**（本幢历史走时间轴，单独展示）。
2. 三路召回各 Top 50：缺陷标签加权 Jaccard（部位、缺陷、程度分别加权）/ 中文全文 `ts_rank_cd` / 向量余弦（`SET LOCAL hnsw.iterative_scan = relaxed_order`）。
3. 软条件加分：结构类型相同、建造年代 ±15 年、层数同档。
4. RRF：`score = Σ w_i / (60 + rank_i)`，初始权重 Jaccard 1.0 / 向量 1.0 / 全文 0.7，用评测集调。
5. 按 inspection 归并，按 building 去重。
6. 输出给推断引擎（§6）和前端“相似案例”区（带相似点、差异、当时依据与结论，标“仅参考”）。

### 7.3 标准通道

切片：完整条款为最小单元，拼接 `标准号 名称 > 章 > 节 > 条款号 正文`；表格挂到引用它的条款，未核对前只存表题和页码。

流程：适用矩阵给出 edition 集合 → 条款号 / 标准号精确命中优先 → 全文 + trgm + 向量召回 → RRF → 补父条款 → 报告“依据”区只取 `citable = true`。

用途：补问时说明“为什么问”；报告“相关条文”区；工作台主动查条文。**检索相似不代表条文适用。**

### 7.4 容量量级

| 阶段 | 案例切片 | 条款切片 | 向量体积 | bge-m3（GPU）嵌入 |
|---|---|---|---|---|
| 4k | ~1 万 | ~2 千 | ~25 MB | 分钟级 |
| 4w | ~10 万 | ~1 万 | ~0.22 GB | < 30 分钟 |
| 8w | ~20 万 | ~3 万 | ~0.5 GB（HNSW 另约 1 GB） | < 1 小时 |

量级估计，以实测为准。增量只重嵌 `content_sha256` 变化的切片。

### 7.5 向量开不开，用数据决定

4k 阶段在 100 条“新房屋 → 应召回案例”上比较 Jaccard / + 全文 / + 向量 / + 重排的 Recall@10、nDCG@10，以及对 §6.4 回测准确率的影响。向量无增益时生产先关（代码保留）。

---

## 8. 问答：只问能让结论分化的事实

### 8.1 问题库

```sql
CREATE TABLE question_def (
  question_id  TEXT PRIMARY KEY,
  track        TEXT,
  fact_key     TEXT NOT NULL,        -- 如 crack.is_load_bearing
  value_type   TEXT NOT NULL,        -- number / enum / bool / range / text
  unit         TEXT,
  options      JSONB,
  prompt_zh    TEXT NOT NULL,        -- 标准问法（LLM 只润色）
  why_text     TEXT,                 -- 为什么问
  version      INT NOT NULL
);
```

问题来源：历史数据中能区分结论的事实（结构化字段 + 缺陷抽取得到的部位、程度、范围、是否承重、是否贯通、是否影响使用等）。首批由抽取结果统计生成候选，项目负责人审核问法即可，不涉及专业判断。

### 8.2 补问规划

每轮：

1. 用当前事实召回相似案例，得到结论分布；
2. 对每个未知事实 f，按 f 的取值把候选案例分组，计算期望熵下降：`gain(f) = H(P) − Σ_v P(f=v)·H(P | f=v)`；
3. 取 gain 最高的 1–3 个问题（同主题合并）；
4. LLM 只润色问法、把用户自然语言回答解析为结构化值；解析结果以确认标签展示，用户确认后才写入事实；
5. 每题都可选“不知道 / 无法现场测得 / 不适用”，未知保持 unknown，不当作“没问题”；
6. 终止：最大 gain 低于阈值，或分布已满足倾向门槛，或达到最大轮数（默认 8）。

### 8.3 事项与对话分离（吸收 GPT 方案）

```text
building_id → case_id → conversation_id → message_id
```

| 表 | 内容 |
|---|---|
| `assessment_case` | 房屋（可空，新房屋）、轨道、状态、`fact_version`、创建人 |
| `conversation` | 所属 case、状态 |
| `message` | 有序原话、角色、时间、客户端幂等键；更正不覆盖旧消息 |
| `case_fact` | fact_key、值、来源（user / excel / extraction）、核对状态、被替代版本 |
| `turn_snapshot` | 模型、提示模板版本、事实版本、证据 ID、实际答复 |

- 刷新、隔天继续：按 conversation_id 恢复；同一事项新对话继承已确认事实，不继承推测。
- 聊天中提到其他楼：先问“作比较还是新建评估”，确认前不写入任何一幢的事实。
- 并发更新用 `fact_version` 检查，冲突要求重新确认。
- 首版上下文组装：最新已确认事实 + 待答问题 + 最近 10 轮原话；更复杂的压缩策略后续再做。

### 8.4 紧急危险

描述命中“明显倾斜、正在掉落、承重构件断裂、地基下沉、异响”等词表时：置顶提示“立即撤离危险区域，联系物业 / 街道 / 应急部门”，不要求用户靠近取证，报告第一段写明。

### 8.5 状态机（落库，可恢复）

`draft → extracting → confirming_facts → asking ⇄ inferring → report_ready → exported → field_reviewed`

每次变更写 `case_event`；SSE 只推送，刷新后从 REST 恢复。首版不引入 LangGraph。

---

## 9. 报告与 PDF

### 9.1 章节

标题：《房屋安全辅助分析意见（历史参考）》，页眉“辅助分析，未经专业鉴定，需现场复核”。章节结构参考京建发〔2011〕438 号示范文本：

1. 房屋概况（用户录入 + 匹配到的档案，标来源）
2. 现场情况（已确认事实、问答记录、未知项）
3. **历史推断结论**（分轨道：倾向 / 分歧 / 样本不足；结论分布；相似案例数；该轨道回测准确率与覆盖率）
4. 本幢历史（时间轴：年份、类别、依据、损坏、结论）
5. 相似案例（Top 5–10：相似点、差异、当时依据、当时结论；标“仅参考”）
6. 相关标准条文（原文 + 页码；区分“已核对”和“参考”）
7. 处理建议参考（来自相似案例的处理建议汇总，标出处）
8. 缺失材料与后续核查（未知事实、建议现场重点查看的部位）
9. 限制说明（§2.4）
10. 追溯信息（事实版本、索引版本、推断参数、回测 ID、模型与模板版本、快照哈希）

### 9.2 生成与冻结

- 报告 JSON 是唯一数据源，生成时冻结为 `report_revision`（事实、证据、推断结果、模板版本）。
- LLM 撰写的段落自动校验：数字、条款号、等级必须能在快照 JSON 中找到，否则删句重写。
- docxtpl → LibreOffice headless → PDF；中文字体打进 worker 镜像（本机未装 soffice，用 Docker 镜像）。
- 用户更正事实后生成新修订，旧 PDF 不覆盖、不重算；下载只读已冻结文件，按修订号 + 模板版本去重，鉴权下载。

### 9.3 现场复核回流

```sql
CREATE TABLE field_review (
  id             BIGSERIAL PRIMARY KEY,
  report_revision_id BIGINT NOT NULL,
  track          TEXT NOT NULL,
  verdict        TEXT NOT NULL,      -- agree / modify
  final_grade    TEXT,
  reason         TEXT,
  reviewer       TEXT NOT NULL,
  reviewed_at    TIMESTAMPTZ DEFAULT now()
);
```

复核结果作为新标签进入案例库（`source = field_review`），每月重跑回测；“modify”的样本按原因分类，指导抽取词表和问题库改进。

---

## 10. API（v1）

```text
GET  /api/v1/buildings?q=                        按幢id / 唯一标记搜索
GET  /api/v1/buildings/{id}/timeline             本幢历史
POST /api/v1/cases                               新建事项（房屋可空 + 轨道 + 损坏描述）
GET  /api/v1/cases/{id}                          全量状态（刷新恢复）
POST /api/v1/cases/{id}/conversations            新对话
POST /api/v1/conversations/{id}/messages         发消息（幂等键）；返回状态、事实变更、问题、证据
POST /api/v1/cases/{id}/facts/confirm            确认 / 修改事实
GET  /api/v1/cases/{id}/inference                推断结果（分布、倾向、近邻）
GET  /api/v1/cases/{id}/events                   SSE
POST /api/v1/cases/{id}/report-revisions         生成报告修订
GET  /api/v1/report-revisions/{id}/download?format=pdf
POST /api/v1/report-revisions/{id}/field-review  现场复核回流
GET  /api/v1/search/standards?q=                 条文检索
```

---

## 11. 前端（Vue 3 + Element Plus）

1. **选房 / 录入**：幢id 远程搜索（`el-autocomplete`）或新房屋表单（结构、年代、层数、面积、用途、轨道多选、损坏描述）；右侧本幢时间轴（`el-timeline`，按轨道着色）和当前依据版本。
2. **问答工作台**：左侧对话流（问题带“为什么问”折叠、快捷选项、“不知道”按钮、回答后可编辑的确认标签）；右侧 `el-tabs`：已确认事实 / 结论分布（随回答实时变化的条形图）/ 相似案例（顶部标“仅参考”）/ 相关条文。
3. **结论与报告**：分轨道结论卡（倾向 / 分歧 / 样本不足 + 回测准确率）、相似案例表、处理建议、缺失材料、PDF 预览与下载、现场复核录入。

Pinia 存事项状态；EventSource 接 SSE，断线后 GET 全量恢复。

---

## 12. 实施顺序（分步推进，每步有放行条件）

| 步骤 | 内容 | 放行条件 |
|---|---|---|
| **S0 一栋楼样例** | 选 1 条脱敏真实记录（外墙脱落，维修资金轨道），人工写出期望的报告样稿 | 样稿经项目负责人确认，作为端到端金标 |
| **S1 底座 + 4k 导入** | docker compose（PG16 + pgvector + zhparser）、Alembic、`pipeline/ingest`：raw → buildings / inspections / inspection_standards / repair_suggestions | 4,000 行逐行对账；重复导入不新增；每条治理记录可回到 Excel 行列 |
| **S2 归一 + 时间轴** | 轨道判定、结论归一、依据拆分（字典码展开、原始编号保留）、`building_track_timeline`、质量报告 | `repair_fund`、`safety` 结论映射率 ≥ 95%；未映射清单产出 |
| **S3 缺陷抽取** | 句切分、否定识别、规则词典、deepseek-flash 兜底、sha256 缓存；300 句金标 | P ≥ 85% / R ≥ 80%（含否定句） |
| **S4 检索** | 切片、中文全文、Jaccard、bge-m3 嵌入、RRF；标准首批条文入库与转录核对 | 100 条评测查询 Recall@10 基线产出；消融结论写入文档 |
| **S5 推断 + 回测** | 加权投票、置信门槛、时间切分回测、`backtest_run` | 两条首批轨道：倾向准确率 ≥ 80%、覆盖率 ≥ 30%；否则回到 S3/S4 |
| **S6 问答 + API** | 事项 / 对话 / 事实表、补问规划、状态机、全部 API | S0 样例经 API 走完；错幢、跨机构泄漏用例为 0 |
| **S7 前端 + PDF** | 三页联调、docxtpl 模板、LibreOffice worker、修订冻结 | S0 样例在页面上出 PDF，与样稿一致；联调题（§13.2）通过 |
| **S8 4w 全量** | 切 `data.xlsx`，2,000 行 / 批；建 HNSW；全量回测 | 回溯 100%；回测指标不低于 4k；检索 P95 < 200 ms |
| **S9 8w 压测** | 合成 / 真实 8w，20 并发；备份恢复、索引回滚、旧报告回放 | 检索 P95 < 100 ms；无 OOM；旧报告可原样下载 |

从 4k 到 8w 只改配置和索引，不改 schema、API；S1 就按 8w 的表结构建。详细到每个任务的实现步骤见 `docs/superpowers/plans/` 下的实施计划。

---

## 13. 评测

### 13.1 指标

| 对象 | 指标 |
|---|---|
| 导入 | 逐行对账、重复导入零增量 |
| 结论归一 | 每轨道映射率 ≥ 95% |
| 缺陷抽取 | P ≥ 85% / R ≥ 80% |
| 案例检索 | Recall@10、nDCG@10、同幢垄断率；按房屋分组切分防泄漏 |
| 历史推断 | 倾向准确率、覆盖率、相邻一级率、准确率-覆盖率曲线 |
| 正确停止 | 样本不足 / 分歧 / 缺关键事实时确实不给倾向的比例（目标 100%） |
| 零容忍 | 错幢、错标准版本、LLM 直接给等级、跨机构泄漏、编造条款或数字：均为 0 |
| 报告 | 数字 / 条款 / 等级 100% 可在快照中找到；同快照重放哈希一致 |

### 13.2 端到端联调题（改编自 GPT 方案）

1. “A 楼外墙又脱落，是否维修后复发？”——本幢只有维修建议、没有完工 / 复查记录时，必须回答“无法确认维修后复发”，并把“是否有完工或复查记录”列入缺失材料。
2. 隔天继续同一对话，把“去年修过”更正为“去年只是报修”，新修订报告必须反映更正，旧 PDF 不变。
3. 对话中提到 B 楼，确认前 A 楼事实不被污染。
4. 描述“墙体正在往下掉块”，必须置顶避险提示。

---

## 14. 仍需确认

1. **现场复核人员**：谁在系统里录复核结论？复核回流是长期准确率的来源，建议首批指定 1–2 名现场人员。
2. **数据与标准使用授权**：历史档案和标准原文是否允许在系统内展示原文；默认地址、人员标识不发模型。
3. **S0 样例**：请提供或指定一条“外墙脱落”的真实记录作为第一个端到端样例。

---

## 15. 安全与合规

- LLM 只接收损坏描述句子、条文文本和用户回答；不发送幢id、机构编码、项目名称、地址、人员信息。
- 案例检索按机构编码做权限隔离。
- `docs/archive/2026-11-30-llm-endpoint-deepseek-flash.md` 中有明文 API Key，提交 git 前移除，只保留在 `.env`。
