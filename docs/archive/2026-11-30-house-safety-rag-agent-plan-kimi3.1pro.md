# 房屋安全知识库：RAG、多 Agent 与核心 Web 实施计划

- **方案标识：kimi3.1pro**
- 日期：2026-11-30
- 状态：补充实施方案，待与现有 v1.1 设计合并评审
- 数据基线：4000 条开发样例；现有全量 41,626 条；架构按未来 80,000 条设计
- 核心目标：录入新房屋与损坏情况，经受控问答、标准检索、确定性规则评估和历史案例参考，生成可追溯的《房屋安全技术分析意见书》并导出 PDF

## 0. 参考材料与方案定位

本方案阅读并参考：

1. `docs/archive/README-deepseek.md`
2. `docs/archive/2026-11-27-house-safety-kb-design-deepseek.md` v1.1
3. `docs/archive/2026-11-27-multi-agent-review-deepseek.md`
4. `docs/archive/2026-11-27-demo-plan-deepseek.md`
5. `docs/standards/standards-element-schema.md`
6. `data/standards_work/依据文件清单.md`
7. `data/standards_work/AGENT_PROTOCOL.md`
8. 现有 `pipeline/standards/` 与 `data/standards_work/elements/` 资产

**本方案不替换现有 v1.1 设计。**沿用其中已经由全量数据验证的数据治理、规则 DSL、三层聚合、快照、签认和合规设计，重点补充：

- 标准与历史案例的双通道混合 RAG；
- pgvector 的合理启用边界，而不是“为了向量而向量”；
- 在线多 Agent 状态机与受控追问；
- FastAPI + Vue 3 + Element Plus 的最小交互闭环；
- 4000 → 41,626 → 80,000 条的同一架构扩容路径；
- 检索、问答、引用和报告的端到端评测。

## 1. 已确认的数据事实与修正

### 1.1 全量数据

现有 `data/data.xlsx` 实测为 **41,626 行 × 78 列**，包含 26,873 个不同 `幢id`。这些数字不能被解释为 41,626 幢或 26,873 个已确认房屋实体。

必须沿用以下修正：

1. `幢id` 不是可靠房屋主键，存在结构、年代、层数、面积冲突；采用代理主键，并以 `(幢id, 唯一标记code)` 作为当前业务唯一约束，保留属性历史和冲突审核。
2. `x_coordbj2`、`y_coordbj2` 全量为空，不设计坐标定位或空间相似检索。
3. 结构字段整块为空的 6,715 行是 `*_pingfang` 无结论平房鉴定任务，不是维修记录。
4. 修缮建议作为 `repair_suggestions` 子表，不把整张表粗暴拆成“鉴定 82% / 维修 16%”。
5. 标准字段可多值，必须拆分后关联；标准名称只是引用线索，不等于条款依据。
6. 两套 `房屋综合安全鉴定名称` 源列按列位置处理，第二列实为编码，不能按同名字段覆盖。
7. 安全性、抗震、综合、危房、完损、修缮类别和维修资金条件属于不同语义轴；跨体系映射必须有正式依据。
8. 历史结论是参考标签，不是当前判级真值。

### 1.2 4000 条开发样例

另对 `/Users/huangtao/Desktop/data_small.xlsx` 只读检查：4000 行、78 列、4000 个唯一记录 `id`、3557 个不同 `幢id`；305 个 `幢id` 有多条记录，单 `幢id` 最多 11 条；标准依据字段有 284 种原始取值。

4000 条只用于快速开发和回归，不推翻全量数据结论。开发子集应按记录族、鉴定类型、结构、年代和等级分层抽样，不能简单取前 4000 行。

### 1.3 已有标准资产

现有标准治理已将原始写法归一为 **112 个带编号标准版本 + 13 个政策/导则文件**，并已有部分 PDF、条款要素 JSON、版本对比与提取脚本。

实施时应复用：

- `pipeline/standards/extract_elements.py`：L0–L6 要素提取；
- `docs/standards/standards-element-schema.md`：条款、术语、指标、表格与条文说明的存储约定；
- `data/standards_work/`：别名、清单、配对和版本资料；
- 已核验原文及其 SHA256、页码和来源信息。

不能把所有已有 JSON 默认视为已审核规则。`pending`、OCR 存疑、页码不可回查、表格缺失或强制性未确认的条款，不进入自动判级。

## 2. 核心技术决策

### 2.1 采用“规则为核、检索为证、模型为辅”

- **规则引擎**：标准适用性、必填事实检查、三值逻辑、构件/子单元/鉴定单元聚合、评级和中间结果。
- **标准 RAG**：寻找正式条款、表注和版本证据，不直接决定适用性。
- **案例检索**：查找相似历史，展示相似点、差异和当时结论，不参与判级。
- **LLM**：候选事实抽取、标准别名候选、问题措辞、冲突说明和报告表达。
- **人工**：条款审批、规则审批、专业冲突裁决、报告复核和签发。

禁止多个 LLM 自由讨论后“投票定级”。

### 2.2 检索采用“词法优先、向量增强、实测启用”

现有评审指出首版标准条款数量有限，pgvector 并非必选项。本方案对此作如下折中：

- 标准编号、条款号、版本、日期、地域和对象：SQL 精确检索，永远优先。
- 标准正文：中文全文 + pg_trgm 为基线；条款规模小且基线足够时，可不启用向量。
- 历史自由文本：先建立结构化条件 + Jaccard/中文全文基线，再引入 pgvector 做语义补充。
- 只有当领域验证集证明向量通道提升 `Recall@K` 或 nDCG，且增益覆盖索引和运维成本时，才在生产查询中启用。
- PostgreSQL 预留 pgvector，标准与案例分别建索引，不共享 top-k。

因此，完整技术是 **SQL + 中文全文 + 可选 pgvector + RRF + 分通道重排**，而不是纯向量 RAG。

### 2.3 规则沿用类型化 AST 与分层求值

沿用现有设计中的 `component_set`、`count`、`ratio`、`weighted_ratio`、`max/min`、`threshold`、`table`、`all/any/not`、`fact`，以及 `set/cap/floor/veto`。

- 三值逻辑：`true / false / unknown`；`not unknown = unknown`。
- 规则状态：`matched / not_matched / indeterminate`。
- 分层：构件 → 楼层/子单元 → 鉴定单元。
- 中间构件清单、分子分母、权重、比例和 cap/floor 过程全部落轨迹。
- 综合等级派生、取低等规则只在对应标准和已审批规则集内生效，不作为跨标准通用公式。
- “强制优先、专用优先、版本关系”等适用性决策必须来自登记的决策表和专家审批，不把“最新版永远优先”写成全局硬编码。

## 3. 总体架构与目录约定

```text
Vue 3 + Element Plus
        │ REST / SSE
        ▼
FastAPI ──────────────── LLM 网关
        │
        ▼
持久化评估状态机
  ├─ 事实与追问 Agent
  ├─ 标准检索 Agent
  ├─ 历史案例 Agent
  ├─ 确定性规则引擎（core，无 LLM、无 IO）
  ├─ 证据校验 Agent
  └─ 报告 Agent
        │
        ▼
PostgreSQL + 报告 Worker + 文件存储
        ▲
        │
Excel/标准 PDF → pipeline → raw/治理/知识/检索数据
```

沿用现有仓库目录，不另起一套竞争结构：

```text
core/
  engine/              # 规则 AST、三值逻辑、纯函数求值
  aggregation/         # 三层聚合
  retrieval/           # 检索接口与融合算法，不依赖 Web
  assessment/          # 事实、问题计划、结果与快照协议
  report/              # 报告 JSON 和渲染输入
pipeline/
  ingest/              # Excel 导入、治理、质量报告
  standards/           # 复用现有提取和对比脚本
  indexing/            # 切片、全文与向量增量任务
app/
  api/                 # FastAPI 路由
  orchestration/       # 状态机、多 Agent、暂停恢复
  services/            # 应用服务、事务、权限
  llm_gateway/         # 白名单、脱敏、调用留痕
web/
  src/views/           # 档案、评估问答、结果报告
alembic/
tests/
  golden/              # 专家确认的规则和端到端案例
  evaluation/          # 检索、抽取、重放评测
```

依赖方向保持：`pipeline → core`、`app → core`，`core` 不依赖 FastAPI、Celery 或 Vue。

## 4. 在现有数据模型上增加的模块

不重复定义 v1.1 已有的 `buildings`、`inspections`、`defects`、`standards`、`clauses`、`rules`、`assessments`、`reports` 等表，只补充以下能力。

### 4.1 检索表

```sql
CREATE TABLE knowledge_chunk (
    chunk_id          BIGSERIAL PRIMARY KEY,
    corpus            TEXT NOT NULL,       -- STANDARD / CASE
    source_id         TEXT NOT NULL,       -- clause_id 或 inspection_id
    parent_id         TEXT,
    section_type      TEXT NOT NULL,       -- clause/observation/diagnosis/suggestion/summary
    content           TEXT NOT NULL,
    content_sha256    TEXT NOT NULL,
    source_page       INTEGER,
    source_field      TEXT,
    raw_start         INTEGER,
    raw_end           INTEGER,
    building_id       BIGINT,
    appraisal_name    TEXT,
    structure_type    TEXT,
    build_year        INTEGER,
    detection_date    DATE,
    edition_id        TEXT,
    part              TEXT,                -- 正文 / 条文说明
    parser_version    TEXT NOT NULL,
    metadata          JSONB NOT NULL DEFAULT '{}',
    search_tsv        TSVECTOR,
    active            BOOLEAN NOT NULL DEFAULT true
);

CREATE TABLE knowledge_embedding (
    chunk_id          BIGINT REFERENCES knowledge_chunk(chunk_id),
    embedding_model   TEXT NOT NULL,
    model_version     TEXT NOT NULL,
    dimensions        INTEGER NOT NULL,
    embedding         VECTOR(1024),         -- 示例维度，以实际模型为准
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (chunk_id, embedding_model, model_version)
);
```

实际迁移中明确向量维度并按模型分索引；不同模型或维度的向量不得混算。标准与案例分别建立 GIN/HNSW 索引和检索函数。

### 4.2 检索与评估轨迹

- `retrieval_run`：查询构造、硬过滤、各通道候选、RRF、重排、父记录归并、耗时、索引版本。
- `assessment_run`：一次不可变运行，关联事实、标准库、规则集、问题策略、抽取器、检索索引和模型版本。
- `question_definition`：问题 ID、事实字段、触发条件、格式、单位、未知选项、问题策略版本。
- `case_answer`：原始回答、结构化值、用户确认状态、证据和修改历史。
- `rule_trace`：规则版本、输入事实、AST 各节点结果、未知来源、聚合中间结果。
- `evidence_snapshot`：条款、历史案例、引用原文、页码/字符区间和内容哈希。
- `report_revision`：报告 JSON、模板版本、PDF/DOCX 哈希、复核、签发、作废和替代关系。

## 5. 双通道混合 RAG

### 5.1 标准通道

标准切片以完整条款为最小单元：

- 保存章、节、条、款、父标题和页码；
- 条件、例外、公式、单位、表格行、表头和表注不可拆散；
- 正文与条文说明分开，默认只用正文作判级依据；
- 命中子条款后补父条款、关联表格和必要相邻条款；
- 文本原文不改写，LLM 只做候选标签和结构化辅助。

检索顺序：

1. 规则适用性筛选器先给出候选 `edition_id` 和适用范围；
2. 标准号/条款号精确查询；
3. 中文全文与 `pg_trgm` 召回；
4. 可选向量召回；
5. 标准通道内部 RRF、重排和父条款补全；
6. 保存入选与排除理由。

**向量相似不代表标准适用，reranker 也不判断效力和版本。**

### 5.2 历史案例通道

每条鉴定记录形成：

- `observation`：现场损坏；
- `diagnosis`：结论与解释；
- `suggestion`：处理建议；
- `summary`：由结构化字段和原文生成的摘要卡；
- 父节点：完整 `inspection` 和原始行。

检索基线：

1. 本幢历史使用 `(building_id, detection_date)` 精确查询，返回完整时间轴。
2. 相似案例先按结构、年代、建筑类别、鉴定目的做可解释的硬/软条件处理。
3. 缺陷组合 Jaccard 和中文全文作为基线；向量用于补充同义描述。
4. 分别召回后 RRF 融合，必要时重排，最后按 `inspection_id` 归并。
5. 按房屋适度去重，避免同一房屋的大量记录垄断结果。
6. 输出相似点、关键差异、历史日期和当时标准版本；无合适结果就显示“无可比案例”。

历史案例引用的旧标准不得自动进入当前标准依据区。

### 5.3 融合与索引原则

- RRF 初始形式：`score(d) = Σ 1 / (60 + rank_i(d))`，不把全文分数与 cosine 任意线性相加。
- 标准和案例各自确定候选数、重排数和结果配额。
- 4000 条阶段保留精确检索基线；扩容后测量 HNSW 相对精确检索的召回损失。
- 使用 `EXPLAIN (ANALYZE, BUFFERS)` 检查过滤发生在 ANN 前还是后，防止过滤后候选不足。
- 只有文本或解析器变化的记录才重新切片/Embedding；新版本就绪后原子切换，旧版本保留。
- 中文全文使用同一固定版本的分词与领域词典； PostgreSQL 默认配置不能直接当中文分词器。

## 6. 在线多 Agent 与受控问答

### 6.1 状态机

```text
DRAFT
→ FACT_COLLECTION
→ STANDARD_SCREENING
→ INFORMATION_CHECK
   ├─ WAITING_FOR_INFORMATION → 用户回答 → FACT_COLLECTION
   ├─ NO_APPLICABLE_STANDARD → REVIEW_REQUIRED
   └─ READY_FOR_ASSESSMENT
→ RULE_EVALUATION
   ├─ INSUFFICIENT_EVIDENCE → WAITING_FOR_INFORMATION / REVIEW_REQUIRED
   ├─ RULE_NOT_COVERED / CONFLICT → REVIEW_REQUIRED
   └─ ASSESSED
→ HISTORY_ENRICHMENT
→ EVIDENCE_VALIDATION
→ REPORT_DRAFT
→ REVIEWED
→ SIGNED
→ ISSUED
```

可用 LangGraph 实现持久化图和暂停恢复，但专业状态及迁移必须落入业务数据库。LangGraph 不是规则引擎，也不替代 `assessment_run`。

### 6.2 Agent 权限边界

| 组件 | 允许 | 禁止 |
|---|---|---|
| 编排器 | 状态迁移、工具调用、暂停恢复、留痕 | 修改规则和专业结论 |
| 事实 Agent | 生成候选事实、原文定位、确认回答 | 猜测未知值、直接定级 |
| 追问规划器 | 根据规则所需事实选择下一问题 | 随意新增必填条件 |
| 标准 Agent | 调用适用性筛选与标准检索 | 按相似度强选标准 |
| 历史 Agent | 返回相似案例及差异 | 参与评级投票 |
| 规则引擎 | 确定性求值、输出轨迹 | 调用 LLM 判断条件 |
| 证据校验 | 校验引用、数值、覆盖和状态 | 用语义相似替代规则 |
| 报告 Agent | 依据校验后的 JSON 撰写 | 添加无依据事实或建议 |

### 6.3 追问策略

1. 优先询问能区分候选标准或版本的事实。
2. 再询问阻塞适用性或规则执行的关键事实。
3. 一次只问一个主题，说明用途、格式、单位和证据要求。
4. 每个问题提供“不知道 / 不适用 / 无法提供”。
5. 已回答问题去重，结构化值经用户确认后进入事实快照。
6. 未知导致 `indeterminate`，不能解释为规则不命中或安全。
7. 用户无法提供时形成部分结果或转人工，不无限追问。
8. 新证据到达后创建新运行；已签发报告只能作废/修订，不原地改变。

## 7. 最小 Web 与报告闭环

### 7.1 三个主页面

1. **房屋与评估新建**
   - 业务键、结构、年代、用途、鉴定目的、设防信息、损坏描述；
   - 显示匹配房屋、属性冲突和历史时间轴；
   - 地址由用户录入，不使用空坐标字段推断。

2. **评估问答工作台**
   - 左侧问答，右侧已确认事实、缺失项、候选标准和进度；
   - 支持修改回答、查看原文证据、标记未知；
   - 展示“为什么问”和当前无法结论的原因。

3. **结论与报告**
   - 分体系展示结论、完整性、条款依据、规则中间结果；
   - 历史相似案例独立区域并标记“仅参考”；
   - 显示限制、复核状态、报告版本和 PDF 下载。

管理端优先复用现有条款复核需求，提供数据问题、标准映射、规则审批和审计队列，不建设泛化“知识库运营大屏”。

### 7.2 API

```text
POST /api/v1/assessments
GET  /api/v1/assessments/{id}
POST /api/v1/assessments/{id}/answers/{question_id}
POST /api/v1/assessments/{id}/run
GET  /api/v1/assessments/{id}/timeline
GET  /api/v1/assessments/{id}/evidence
GET  /api/v1/assessments/{id}/history-cases
POST /api/v1/assessments/{id}/report
POST /api/v1/reports/{id}/review
POST /api/v1/reports/{id}/sign
GET  /api/v1/reports/{id}/download
```

核心写接口幂等；SSE 只用于状态推送，不作为唯一数据通道。

### 7.3 报告

沿用现有定位：**《房屋安全技术分析意见书》而非房屋安全鉴定报告**。

报告 JSON 是内容唯一来源，包含：

- 房屋与委托信息、评估目的、范围和日期；
- 标准版本、适用/排除理由和条款原文；
- 用户事实、问答、未知、冲突和证据；
- 各体系结论、规则轨迹和分层聚合过程；
- 历史参考及相似点/差异；
- 建议、限制、免责声明和签认记录；
- 运行 ID、规则集、条款修订、抽取器、检索索引和模板版本。

沿用现有 `docxtpl + LibreOffice worker` 决策：DOCX 可作为权威件，PDF 为副本；独立 worker、中文字体和独立用户配置。下载只读证据快照，不重新运行 RAG 或 LLM。

## 8. 4000 → 41,626 → 80,000 条扩展

### 阶段 A：4000 条开发闭环

- 分层构造开发集，保留多记录房屋和困难样例。
- 跑通一个窄业务切片：标准适用、受控问答、规则求值、历史参考和报告。
- 建立精确检索基线、规则金标准和证据快照。
- 向量通道做消融实验，不作为必过依赖。

### 阶段 B：41,626 条全量预生产

- 复用全量治理修正，验证所有原始行可回溯、管线幂等。
- 检查 `(幢id, unique_code)`、属性历史、无结论平房任务和多值标准关联。
- 复用现有标准资产，但只有审核通过的条款和规则可判级。
- 测量中文全文、Jaccard、向量、混合和重排的增益。
- 完成增量导入、故障恢复、权限、审计和报告一致性测试。

### 阶段 C：80,000 条生产容量

- 数据增加只改变批次、Worker 和索引配置，不改变 API、规则和会话协议。
- 按实际切片量、索引体积、内存和 QPS 压测；预计数十万切片仍可先以 PostgreSQL 为统一基线。
- 仅在实测需要时调 HNSW、分区、连接池和 Worker 并发，不预设独立向量数据库。
- 未通过规则金标准的业务类别不得因数据扩容自动开放。

## 9. 测试与验收门禁

### 9.1 数据与标准

- 原始记录可回溯率 100%，重复导入不产生重复记录。
- 房屋业务键、属性历史、重名列、多值标准和无结论平房任务回归通过。
- 标准引用可按页码/字符区间回查，正文与条文说明不混用。
- 未审核映射和规则不参与自动判级。

### 9.2 检索

- 标准：条款级 `Recall@K`、父上下文完整率、错误版本/地域/效力引用数。
- 案例：父记录级 `Recall@K`、MRR/nDCG、跨房屋污染和结果多样性。
- 比较精确、全文、Jaccard、向量、混合、重排的消融结果。
- 评测集按房屋业务键分组，并按时间做额外切分，避免同房屋历史泄漏。

### 9.3 规则与问答

- 每条发布规则都有专家金标准；同时验证必问问题、状态迁移、中间结果和最终结论。
- 未知、冲突、无标准、未覆盖均不得产生无依据定级。
- 同一不可变快照重放，规范化结果和聚合轨迹完全一致。
- 否定描述、单位、时间区间和“不适用”进入专项测试。

### 9.4 报告与安全

- 关键结论证据覆盖率目标 100%；编造条款、案例、数值的目标为 0。
- 历史案例被作为规范依据的目标为 0。
- PDF/DOCX 与报告 JSON 和快照一致。
- 至少区分录入、复核、签发、管理员权限；导出、人工改级和签认全量审计。
- LLM 默认私有化；如使用外部接口，必须经字段白名单、脱敏和出网审计网关。

## 10. 多 Agent 开发执行顺序

开发 Agent 与运行时 Agent 分离。共享 Schema 和 Alembic 迁移由集成负责人统一管理，避免并行 Agent 冲突。

### Wave 0：合并契约

- 确认本方案与 v1.1 的术语、表名和状态一致。
- 选定首个窄业务切片和 5—10 个专家确认案例。
- 冻结 API JSON Schema、事实 Schema、检索结果 Schema 和报告 JSON Schema。

### Wave 1：三个独立模块并行

**数据与标准 Agent**

- 负责 `pipeline/ingest/`、`pipeline/indexing/`；
- 复用 `pipeline/standards/` 和现有 L0–L6 资产；
- 验收：原始行回溯、幂等、标准条款定位和增量切片。

**检索 Agent**

- 负责 `core/retrieval/` 和对应只读服务；
- 完成标准/案例双通道、全文/Jaccard 基线、可选向量、RRF 和轨迹；
- 验收：标准与案例不串用，引用真实，检索评测可复现。

**规则与工作流 Agent**

- 负责 `core/assessment/`、`app/orchestration/`；
- 对接现有 `core/engine` 和 `core/aggregation`，不重写求值器；
- 验收：未知追问、状态恢复、冲突转人工、快照重放。

### Wave 2：交互与报告并行

**前端/API Agent**

- 负责 `app/api/` 和 `web/src/views/`；
- 先用固定 Mock 跑通三个页面，再接真实状态机。

**报告 Agent**

- 负责 `core/report/`、报告 Worker 和证据校验；
- 验收：报告内容可复现，未审核结论不能签发，PDF 与快照一致。

### Wave 3：集成评测与扩容

- 全量规则回归、检索消融、端到端 UAT、安全和恢复测试。
- 先影子运行，再开放辅助分析；每次新增规则类别都走相同门禁。
- 4000 条通过后进入 41,626 条；全量验收后再以 80,000 条做容量验证。

## 11. 与现有方案合并时需要明确的三个口径

1. **pgvector**：不是首版判级前置条件；先以精确/全文/Jaccard 为基线，向量经领域消融验证后启用，重点服务历史自由文本。
2. **标准适用性**：不能只靠“新版 > 旧版、地标 > 国标”等通用口号；按评估时点、地域、对象、过渡条款和已审批决策表执行。
3. **报告**：沿用现有技术分析意见书、签认状态机与 DOCX/PDF 通道；本方案补充统一报告 JSON 和不可变检索证据快照。

---

**最终推荐链路：**

`原始数据可追溯 → 房屋主档与历史时间轴 → 标准版本与条款治理 → 规则需求驱动问答 → 标准/案例双通道检索 → 三层确定性规则求值 → 证据校验 → 人工复核签发 → 快照化 DOCX/PDF`
