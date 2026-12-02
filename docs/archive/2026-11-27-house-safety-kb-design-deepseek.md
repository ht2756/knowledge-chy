# 房屋安全知识库系统 —— 设计文档

- 版本：v1.1
- 日期：2026-11-27
- 状态：待评审
- 修订依据：`docs/archive/2026-11-27-multi-agent-review-deepseek.md`（5 视角评审）
- 数据依据：`data/data.xlsx` 实测（41,626 行 × 78 列）

## v1.0 → v1.1 主要修订

1. 纠正记录族划分：「16% 维修类」实为平房/无结论鉴定。
2. 删除坐标定位设计（字段全空）；房屋主键改为代理主键 + `(幢id, 唯一标记code)`。
3. 标准支持多值；等级别名按体系区分。
4. 规则 DSL 升级为类型化 AST，支持构件集、比例、加权、表格、分层聚合。
5. 冲突处理改为分层聚合 + 取低 + cap/floor/veto；综合等级改为派生。
6. 补齐 unknown 三值逻辑与不可变快照。
7. 首批标准增加 GB 55021-2021 强制性规范。
8. 报告定位改为「房屋安全技术分析意见书」，补齐责任链与签认状态机。
9. 新增用户、权限、审计、LLM 网关。
10. 里程碑改为分步推进，每步设验证门与可度量指标。

---

## 1. 背景与目标

### 1.1 背景

已有约 4.16 万条房屋鉴定与修缮建议记录，覆盖 2.69 万个幢id，时间跨度 2011–2026 年。数据以 Excel 形式存在，字段自由、标准写法不统一、结论混合多套等级体系，且不含地址与坐标。

### 1.2 目标（最终形态）

构建一个**内部 Web 系统**：

1. **数据治理**：把 Excel 治理成可查询、可追溯的房屋档案与历史记录。
2. **知识化**：把鉴定依据标准拆成「构件 → 子单元 → 鉴定单元」可执行的规则库。
3. **新房屋评估**：输入基础信息与损坏情况，系统按标准规则定级，输出报告：
   - **结论等级**
   - **评判依据（具体条款）**
   - **历史参考**
   - **处理建议**

### 1.3 成功标准（可度量）

| 指标 | 目标 | 测量方法 |
|---|---|---|
| 原始记录可回溯率 | 100% | 每条治理记录可追至 `raw_id` + 源文件 sha256 |
| 记录族判定准确率 | ≥ 98% | 200 条分层人工标注 |
| 等级别名映射（按行） | ≥ 95% | 未映射进人工清单 |
| 标准归一（按切分片段） | ≥ 95% | 片段级统计 |
| 缺陷抽取 precision / recall | ≥ 85% / ≥ 80% | 300 条分层金标 |
| 必填字段问答完成率 | ≥ 90% | 评估会话统计 |
| 报告字段人工修改率 | ≤ 10% | 签发前 diff |
| 规则覆盖率 | 按类别分别统计 | 命中率 + 未覆盖原因分布 |
| 回测一致率 | 完全一致 ≥ 70%，相邻一级 ≥ 90% | n ≥ 50 分层样本 |
| 同输入重跑一致性 | 100% | 快照哈希比对 |

### 1.4 非目标

- **本系统输出不是法定鉴定报告**，不得用于行政认定、交易、诉讼。
- 不做现场图像识别。
- 不做对外 SaaS、不做移动端。
- 不替代注册结构工程师签章责任。
- 一期不做既有建筑的加固设计。

---

## 2. 数据现状（修正）

### 2.1 记录族（修正）

原文档「鉴定类 82% / 维修类 16%」不成立。实测为：

| 记录族 | 判定特征 | 约数量 |
|---|---|---|
| **有结论鉴定** | 四套等级至少一个非空 | 约 34,911 |
| **无结论平房鉴定任务** | 结构类字段整块为空（6,715 行）、四套等级全空、损坏描述全空、鉴定类型为 `*_pingfang` | 6,715 |
| **修缮建议** | `处理建议结论` 非空（34,907 行），含大修 2,148、中修 1,706 | 作为子表，不是独立记录族 |

真实维修口径（专项维修 / 一般修缮 / 公维基金）仅 **18 行**，不足以单独建模。

**结论**：`inspections` 统一承载两类鉴定任务，用 `has_conclusion` 区分；修缮建议落 `repair_suggestions` 子表，关联 `inspection_id`。

### 2.2 房屋标识（修正）

- `幢id` 26,873 个，但**不是可靠的房屋主键**：
  - 结构类型冲突 864 个
  - 建造年代冲突 3,037 个
  - 层数冲突 1,536 个
  - 建筑面积冲突 3,109 个
  - 82 个幢id 有 ≥3 种结构类型
- 3,977 个幢id（14.8%）含 `X` 掩码，长度 16/23/24/25 混杂。
- 改用 `(幢id, 唯一标记code)` 后结构冲突降至 27 个（0.08%）。

**结论**：`buildings` 用代理主键；`(幢id, unique_code)` 唯一；幢id 降级为分组键；属性取值默认按最近检测日期，冲突进 `building_attribute_history`。

### 2.3 无地址、无坐标（修正）

`x_coordbj2` / `y_coordbj2` 全量扫描非空 **0**。本数据集**不具备任何空间定位能力**。

**结论**：删除坐标相关设计；相似检索改为「结构类型 + 建造年代 + 建筑类别 + 缺陷组合」。

### 2.4 等级体系（修正）

| 体系 | 来源字段 | 取值 | 备注 |
|---|---|---|---|
| 安全性 | `房屋安全鉴定结论名称`、`鉴定结论-鉴定结论名称` | Asu / Bsu / Csu / Dsu | |
| 抗震 | 同上 | Ase / Bse / Cse / Dse | |
| 综合安全性 | `房屋综合安全鉴定名称` | Aeu / Beu / Ceu / Deu | **派生量 = min(安全, 抗震)** |
| 危房 | `危房鉴定结论名称` | A / B / C / D | 非空 23,272 中 20,571 为「不适用」 |
| 完损 | 完损等级评定 | 完好 / 基本完好 / 一般损坏 / 严重损坏 | 独立体系，一期不开放入口 |
| 修缮工程类别 | `鉴定结论-鉴定结论名称` | 小修 / 中修 / 大修 | **不是等级轴** |
| 维修资金条件 | `处理建议结论` | 符合 / 不符合 | **布尔判断，不是等级** |

已知问题：`鉴定结论-鉴定结论名称` 有 4,182 个不同值，精确可映射仅 70.9%；同一列被混用于抗震、完损、修缮三种语义。

### 2.5 标准字段（修正）

- `房屋安全鉴定依据名称` 1,236 种写法。
- 6,156 行（14.8%）含 ≥2 个标准；3,804 行用 `,《` 拼接。
- 无条款号。
- 高频标准：DB11/T 637、JGJ 125、GB 50023、GB 50292、DB11/T 509、DB11/T 882、GB 55021。

**结论**：入库前按《》切分，落 `inspection_standards` 关联表；标准名归一按**片段**度量，不按整行。

### 2.6 自由文本

`鉴定结论-现场检查检测情况及主要损坏` 非空 34,886 行，平均 173 字。

| 情况 | 数量 |
|---|---|
| 不含任何缺陷关键词 | 6,343（18.2%） |
| < 10 字 | 733 |
| 仅写「无」 | 248 |
| > 500 字且为「详见报告 x.x 节」模板 | 3,429 |

**结论**：抽取前先做 `is_boilerplate` 标记并从覆盖率分母剔除。

### 2.7 数据质量基线

| 问题 | 实测 |
|---|---|
| 鉴定面积 ≤ 0 | 1,852 行（5.3%），最大 1,511,682㎡ |
| 建筑面积 > 100,000㎡ | 364 行；≤ 0 有 140 行 |
| 鉴定面积 < 0.95 × 建筑面积 | 17,925 行（51.5%），两者口径不同需明确 |
| 建造年代 | 656 种写法，4 位年份可解析 89.7%；3,581 行为「上世纪80年代」等；1242/2206/8352 等笔误 |
| 层数 | 1,032 种写法，9.8% 非纯数字；最大 63 层 |
| 机构编码 | 5,761 行空（13.8%）；66 个值为浮点 |
| 检测日期晚于今天 | 0 行 |
| 源表重名列 | 两个 `房屋综合安全鉴定名称`，第二列实为编码（5 个值） |

---

## 3. 总体架构

```
接入层    Excel → raw_rows（源文件 sha256 + 行号，原样）
   ↓
治理层    buildings / inspections / inspection_standards / defects /
          repair_suggestions / import_batch
   ↓
知识层    standards / standard_edition / clauses / clause_revision /
          clause_mappings / rules / ruleset / defect_vocab / grade_ontology
   ↓
推理层    构件级规则 → 楼层/子单元聚合 → 鉴定单元定级 →
          跨体系派生 → 问答补全 → 相似检索
   ↓
应用层    Web：房屋档案 / 历史时间轴 / 评估向导 / 条款复核 / 报告签发
   ↓
支撑层    users / audit_log / llm_gateway / report_worker
```

### 3.1 核心原则

1. **可回溯**：每条治理记录保留 `raw_id` 与源文件哈希。
2. **可复现**：评估只读不可变快照，不重跑抽取。
3. **可解释**：每个结论挂 `rule_id + clause_id + 中间聚合结果`。
4. **确定性**：规则求值纯函数；三值逻辑；无随机。
5. **大模型不判级**：只做抽取、追问措辞、报告撰写。
6. **合规优先**：输出定位为技术分析意见书，非鉴定报告。

---

## 4. 数据模型（修正）

### 4.1 原始层

```sql
CREATE TABLE import_batch (
    batch_id      BIGSERIAL PRIMARY KEY,
    source_file   TEXT NOT NULL,
    source_sha256 TEXT NOT NULL,
    source_size   BIGINT,
    row_count     INTEGER,
    imported_by   TEXT,
    imported_at   TIMESTAMPTZ DEFAULT now(),
    UNIQUE (source_sha256)
);

CREATE TABLE raw_rows (
    raw_id        TEXT PRIMARY KEY,      -- sha1(source_sha256 + sheet + row_no)
    batch_id      BIGINT REFERENCES import_batch(batch_id),
    sheet         TEXT NOT NULL,
    row_no        INTEGER NOT NULL,
    payload       JSONB NOT NULL,
    UNIQUE (batch_id, sheet, row_no)
);
```

### 4.2 治理层

```sql
CREATE TABLE buildings (
    building_id       BIGSERIAL PRIMARY KEY,   -- 代理主键
    zhuang_id         TEXT NOT NULL,           -- 幢id
    unique_code       TEXT,                    -- 唯一标记code
    org_code          TEXT,
    structure_type    TEXT,
    build_year        INTEGER,
    build_year_raw    TEXT,
    floors_count      INTEGER,
    floors_raw        TEXT,
    building_category TEXT,
    building_area     NUMERIC,
    design_use        TEXT,
    actual_use        TEXT,
    seismic_intensity TEXT,
    seismic_category  TEXT,
    props             JSONB,
    first_seen_at     DATE,
    last_seen_at      DATE,
    created_at        TIMESTAMPTZ DEFAULT now(),
    updated_at        TIMESTAMPTZ DEFAULT now(),
    deleted_at        TIMESTAMPTZ,
    UNIQUE (zhuang_id, unique_code)
);
CREATE INDEX ON buildings (zhuang_id);
CREATE INDEX ON buildings (structure_type, build_year);

CREATE TABLE building_attribute_history (
    id            BIGSERIAL PRIMARY KEY,
    building_id   BIGINT REFERENCES buildings(building_id),
    field         TEXT NOT NULL,
    value         TEXT,
    observed_at   DATE,
    source_raw_id TEXT REFERENCES raw_rows(raw_id)
);

CREATE TABLE inspections (
    inspection_id   TEXT PRIMARY KEY,          -- 原 id（41,626 行全唯一）
    building_id     BIGINT REFERENCES buildings(building_id),
    detection_date  DATE,
    detection_end   DATE,
    appraisal_type  TEXT,                      -- anquan_pingfang / kangzhen_pingfang / ...
    appraisal_name  TEXT,                      -- 安全性 / 抗震 / 危房 / 完损 / 可靠性
    project_type    TEXT,
    appraisal_area  NUMERIC,                   -- 鉴定面积，按次
    damage_desc     TEXT,
    damage_boilerplate BOOLEAN DEFAULT false,
    conclusion_raw  TEXT,
    has_conclusion  BOOLEAN NOT NULL,
    status          TEXT NOT NULL DEFAULT 'active',  -- active/superseded/void
    superseded_by   TEXT,
    supersede_reason TEXT,
    org_code        TEXT,
    raw_id          TEXT REFERENCES raw_rows(raw_id),
    created_at      TIMESTAMPTZ DEFAULT now(),
    updated_at      TIMESTAMPTZ DEFAULT now()
);
CREATE INDEX ON inspections (building_id);
CREATE INDEX ON inspections (detection_date);
CREATE INDEX ON inspections (appraisal_name, detection_date);

CREATE TABLE inspection_standards (
    id            BIGSERIAL PRIMARY KEY,
    inspection_id TEXT REFERENCES inspections(inspection_id),
    standard_id   TEXT REFERENCES standards(standard_id),
    role          TEXT,                        -- primary/supporting
    raw_segment   TEXT,                        -- 切分后的原文片段
    UNIQUE (inspection_id, standard_id, raw_segment)
);

CREATE TABLE defects (
    defect_id      BIGSERIAL PRIMARY KEY,
    inspection_id  TEXT REFERENCES inspections(inspection_id),
    component_id   BIGINT,                     -- 可空，关联构件实例
    part           TEXT,
    defect_type    TEXT,
    severity       TEXT,                       -- 由量化值推导
    width_mm       NUMERIC,
    length_m       NUMERIC,
    tilt_rate      NUMERIC,
    settlement_rate_mm_months NUMERIC,
    is_through     BOOLEAN,
    is_load_bearing BOOLEAN,
    description    TEXT,
    raw_start      INTEGER,
    raw_end        INTEGER,
    extracted_by   TEXT,                       -- rule/llm/manual
    extractor_version TEXT,
    confidence     NUMERIC CHECK (confidence BETWEEN 0 AND 1),
    dedupe_key     TEXT GENERATED ALWAYS AS
        (md5(inspection_id || '|' || coalesce(part,'') || '|' ||
             coalesce(defect_type,'') || '|' || coalesce(description,''))) STORED,
    UNIQUE (dedupe_key)
);

CREATE TABLE repair_suggestions (
    id            BIGSERIAL PRIMARY KEY,
    inspection_id TEXT REFERENCES inspections(inspection_id),
    conclusion    TEXT,                        -- 处理建议结论
    suggestion    TEXT,                        -- 处理建议
    repair_category TEXT,                      -- 小修/中修/大修（工程类别，非等级）
    is_fund_eligible BOOLEAN,                  -- 是否符合维修资金条件
    raw_id        TEXT REFERENCES raw_rows(raw_id)
);
```

### 4.3 知识层

```sql
CREATE TABLE standards (
    standard_id   TEXT PRIMARY KEY,            -- GB55021-2021
    code          TEXT NOT NULL,               -- GB 55021
    name          TEXT NOT NULL,
    level         TEXT,                        -- 国标/行标/地标
    mandatory     BOOLEAN DEFAULT false,       -- 全文强制
    scope         TEXT,
    doc_path      TEXT
);

CREATE TABLE standard_edition (
    edition_id    TEXT PRIMARY KEY,
    standard_id   TEXT REFERENCES standards(standard_id),
    version       TEXT NOT NULL,
    effective_from DATE,
    effective_to  DATE,
    status        TEXT NOT NULL,               -- 现行/废止
    supersedes    TEXT
);

CREATE TABLE standard_aliases (
    alias         TEXT PRIMARY KEY,
    standard_id   TEXT REFERENCES standards(standard_id)
);

CREATE TABLE clauses (
    clause_id     TEXT PRIMARY KEY,            -- GB50023-2009#5.1.1
    edition_id    TEXT REFERENCES standard_edition(edition_id),
    clause_no     TEXT NOT NULL,
    parent_id     TEXT,
    level         TEXT,                        -- component/story/subunit/unit
    text          TEXT NOT NULL,
    applies_to    TEXT,
    normativity   TEXT,                        -- 应/不应/宜/不宜/可
    mandatory     BOOLEAN DEFAULT false,
    condition     JSONB,
    grade_id      TEXT REFERENCES grade_ontology(grade_id)
);

CREATE TABLE clause_revision (
    revision_id   BIGSERIAL PRIMARY KEY,
    clause_id     TEXT REFERENCES clauses(clause_id),
    text          TEXT NOT NULL,
    text_sha256   TEXT NOT NULL,
    note          TEXT,
    created_at    TIMESTAMPTZ DEFAULT now()
);

CREATE TABLE clause_mappings (
    mapping_id    BIGSERIAL PRIMARY KEY,
    clause_id     TEXT REFERENCES clauses(clause_id),
    part          TEXT,
    defect_type   TEXT,
    severity      TEXT,
    confidence    NUMERIC NOT NULL CHECK (confidence BETWEEN 0 AND 1),
    review_status TEXT NOT NULL DEFAULT 'pending',
    reviewed_by   TEXT,
    reviewed_at   TIMESTAMPTZ,
    note          TEXT
);

CREATE TABLE ruleset (
    ruleset_id    TEXT PRIMARY KEY,
    version       INTEGER NOT NULL,
    status        TEXT NOT NULL,               -- draft/active/archived
    created_at    TIMESTAMPTZ DEFAULT now(),
    published_at  TIMESTAMPTZ
);

CREATE TABLE rules (
    rule_id       TEXT NOT NULL,
    ruleset_id    TEXT REFERENCES ruleset(ruleset_id),
    clause_id     TEXT REFERENCES clauses(clause_id),
    level         TEXT NOT NULL,               -- component/story/subunit/unit
    category      TEXT NOT NULL,               -- safety/seismic/dangerous/repair
    condition     JSONB NOT NULL,              -- 类型化 AST
    effect        TEXT NOT NULL,               -- set/cap/floor/veto
    conclusion_grade_id TEXT NOT NULL REFERENCES grade_ontology(grade_id),
    mandatory     BOOLEAN DEFAULT false,
    schema_version INTEGER NOT NULL,
    PRIMARY KEY (rule_id, ruleset_id)
);

CREATE TABLE defect_vocab (
    vocab_id   TEXT PRIMARY KEY,
    dimension  TEXT NOT NULL,
    name       TEXT NOT NULL,
    synonyms   TEXT[],
    parent_id  TEXT
);

CREATE TABLE grade_ontology (
    grade_id    TEXT PRIMARY KEY,
    system      TEXT NOT NULL,                 -- safety/seismic/comprehensive/dangerous/repair
    level       TEXT NOT NULL,                 -- component/story/subunit/unit
    code        TEXT NOT NULL,
    name        TEXT NOT NULL,
    level_rank  INTEGER,                       -- 仅同体系内排序
    definition  TEXT,
    standard_ref TEXT,
    UNIQUE (system, level, code)
);

CREATE TABLE grade_alias (
    system      TEXT NOT NULL,
    raw_value   TEXT NOT NULL,
    grade_id    TEXT REFERENCES grade_ontology(grade_id),
    PRIMARY KEY (system, raw_value)
);
```

### 4.4 评估层

```sql
CREATE TABLE assessments (
    assessment_id  BIGSERIAL PRIMARY KEY,
    building_id    BIGINT REFERENCES buildings(building_id),  -- 可为空
    status         TEXT NOT NULL DEFAULT 'draft',
    facts          JSONB NOT NULL,             -- 汇总视图，明细见 assessment_facts
    input_hash     TEXT NOT NULL,
    ruleset_id     TEXT REFERENCES ruleset(ruleset_id),
    engine_version TEXT NOT NULL,
    standard_selection JSONB,                  -- 标准适用决策与理由
    created_by     TEXT,
    created_at     TIMESTAMPTZ DEFAULT now(),
    updated_at     TIMESTAMPTZ DEFAULT now()
);

CREATE TABLE assessment_snapshot (
    snapshot_id    BIGSERIAL PRIMARY KEY,
    assessment_id  BIGINT REFERENCES assessments(assessment_id),
    raw_text_hash  TEXT,
    extractor_model TEXT,
    extractor_prompt_hash TEXT,
    extractor_version TEXT,
    extracted_defects JSONB NOT NULL,
    ruleset_snapshot  JSONB NOT NULL,
    clause_revisions  JSONB NOT NULL,
    created_at     TIMESTAMPTZ DEFAULT now()
);

CREATE TABLE assessment_facts (
    id            BIGSERIAL PRIMARY KEY,
    assessment_id BIGINT REFERENCES assessments(assessment_id),
    fact_key      TEXT NOT NULL,
    value         TEXT,
    unit          TEXT,
    value_type    TEXT,                        -- enum/number/boolean/range/text
    source        TEXT,                        -- user/derived/inferred
    confidence    NUMERIC,
    UNIQUE (assessment_id, fact_key)
);

CREATE TABLE assessment_defects (
    id            BIGSERIAL PRIMARY KEY,
    assessment_id BIGINT REFERENCES assessments(assessment_id),
    part          TEXT,
    defect_type   TEXT,
    severity      TEXT,
    width_mm      NUMERIC,
    description   TEXT,
    source        TEXT                         -- user/snapshot
);

CREATE TABLE assessment_qa (
    id            BIGSERIAL PRIMARY KEY,
    assessment_id BIGINT REFERENCES assessments(assessment_id),
    question      TEXT,
    answer        TEXT,
    field_key     TEXT,
    asked_at      TIMESTAMPTZ DEFAULT now()
);

CREATE TABLE assessment_results (
    id            BIGSERIAL PRIMARY KEY,
    assessment_id BIGINT REFERENCES assessments(assessment_id),
    category      TEXT NOT NULL,
    level         TEXT NOT NULL,
    grade_id      TEXT REFERENCES grade_ontology(grade_id),
    completeness  TEXT NOT NULL,               -- complete/partial
    missing_facts TEXT[],
    aggregate_detail JSONB,                    -- 构件清单/比例/中间结果
    conflicts     JSONB,
    manual_override BOOLEAN DEFAULT false
);

CREATE TABLE manual_override (
    id            BIGSERIAL PRIMARY KEY,
    result_id     BIGINT REFERENCES assessment_results(id),
    old_grade     TEXT,
    new_grade     TEXT,
    reason        TEXT,
    operator      TEXT,
    created_at    TIMESTAMPTZ DEFAULT now()
);

CREATE TABLE reports (
    report_id     BIGSERIAL PRIMARY KEY,
    assessment_id BIGINT REFERENCES assessments(assessment_id),
    version       INTEGER NOT NULL,
    template_version TEXT NOT NULL,
    input_snapshot JSONB NOT NULL,
    docx_path     TEXT,
    docx_sha256   TEXT,
    pdf_path      TEXT,
    generated_by  TEXT,
    generated_at  TIMESTAMPTZ DEFAULT now(),
    status        TEXT NOT NULL DEFAULT 'draft'  -- draft/reviewed/signed/void
);
```

### 4.5 支撑层

```sql
CREATE TABLE users (
    user_id    TEXT PRIMARY KEY,
    name       TEXT NOT NULL,
    role       TEXT,                           -- 预留，当前不启用权限校验
    source     TEXT,                           -- local/ldap
    active     BOOLEAN DEFAULT true
);

CREATE TABLE audit_log (
    id         BIGSERIAL PRIMARY KEY,
    actor      TEXT NOT NULL,
    action     TEXT NOT NULL,
    object_type TEXT NOT NULL,
    object_id  TEXT,
    before     JSONB,
    after      JSONB,
    ip         TEXT,
    created_at TIMESTAMPTZ DEFAULT now()
);
```

---

## 5. 数据治理管线（修正）

### 5.1 流程

```
Step 1 导入        Excel → import_batch + raw_rows（源文件 sha256 + 行号）
Step 2 重名列处理   按列序号+表头双校验；`房屋综合安全鉴定名称.1` 识别为编码列
Step 3 记录族判定   有结论 / 无结论平房鉴定；修缮建议子表
Step 4 标准化      日期、年代（含年代型区间）、层数（中文数字/地上地下）、面积、类别
Step 5 标准切分     按《》切分 → inspection_standards → standard_aliases 归一
Step 6 等级映射     按 appraisal_name 分派体系 → grade_alias(system, raw_value)
Step 7 缺陷抽取     规则优先 → LLM 兜底 → 词表约束 → 标记 is_boilerplate
Step 8 质量报告     指标见 5.3
Step 9 幂等校验     按 (batch, sheet, row_no) 与 dedupe_key 幂等
```

### 5.2 关键规则

| 规则 | 处理 |
|---|---|
| 幢id 为空 | 拒绝入库，进异常清单 |
| 同一幢id 属性冲突 | 按最近检测日期取值，历史进 `building_attribute_history` |
| 重复记录判定 | 仅当 `(幢id, unique_code, 检测日期, 鉴定类型, 机构编码)` 完全一致才标记 superseded；其余进人工清单 |
| 年代「上世纪80年代」 | 解析为区间 [1980, 1989]，字段记 `build_year_raw` |
| 层数「地上十三层，地下二层」 | 中文数字转阿拉伯，拆地上/地下，取地上层数 |
| 面积 ≤ 0 或异常 | 标记，不删除 |
| 鉴定面积 vs 建筑面积 | 语义分离，不做比例校验 |
| 标准为「其他」 | standard_id 为空，进待补清单 |
| 等级「不适用/无/—」 | 映射为 NULL |
| 等级值域与 appraisal_name 不符 | 进人工清单，不写入 |

### 5.3 质量报告指标

- 记录族分布与判定置信度
- 字段缺失率（按记录族分别统计）
- 幢id 冲突数与消解结果
- 标准切分片段数、归一覆盖率
- 等级映射覆盖率（按体系）
- 缺陷抽取基线：可抽取行覆盖率、部位×类型命中矩阵、每行缺陷数分布、boilerplate 比例
- 异常值清单（面积、年代、层数、机构编码）

---

## 6. 标准知识库（修正）

### 6.1 标准范围（三部）

| 层级 | 标准 | 作用 |
|---|---|---|
| **第 0 层（强制）** | GB 55021-2021《既有建筑鉴定与加固通用规范》 | 全文强制，不可关闭，冲突优先 |
| 第 1 层 | JGJ 125-2016《危险房屋鉴定标准》 | 危房 A/B/C/D |
| 第 1 层 | DB11/T 637-2024《房屋结构综合安全性鉴定标准》 | 安全性 + 抗震 + 综合 |

其余标准（GB 50023、GB 50292、DB11/T 509、DB11/T 882）按同一模板后续扩展。

### 6.2 条款结构

```json
{
  "clause_id": "JGJ125-2016#6.3.3",
  "level": "unit",
  "clause_no": "6.3.3",
  "normativity": "应",
  "mandatory": false,
  "condition": { "...类型化 AST..." },
  "grade_id": "dangerous.unit.C"
}
```

### 6.3 类型化 DSL

原 `all/any/not` 不足。新 AST 节点：

| 节点 | 含义 |
|---|---|
| `component_set` | 按部位 / 材料 / 是否承重 / 楼层筛选构件实例 |
| `count` | 计数 |
| `ratio` | 比例，显式分子/分母 |
| `weighted_ratio` | 加权比例（如中柱/边柱/角柱权重） |
| `max` / `min` | 极值 |
| `threshold` | 数值阈值，显式单位与开闭区间 |
| `table` | 查表型条款，行级绑定条款号与表号 |
| `all` / `any` / `not` | 布尔组合，三值逻辑 |
| `fact` | 类型化事实引用 |

示例（JGJ 125 危险构件综合比例）：

```json
{
  "threshold": {
    "value": {"ratio": {
      "numerator": {"weighted_ratio": {
        "set": {"component_set": {"grade": "du"}},
        "weights": {"中柱": 1.0, "边柱": 0.8, "角柱": 0.6}
      }},
      "denominator": {"count": {"component_set": {"all": true}}}
    }},
    "op": ">=",
    "threshold": 0.25,
    "unit": "ratio"
  }
}
```

### 6.4 分层求值

```
构件级规则（component）
   ↓ 聚合
楼层/子单元规则（story / subunit，比例阈值）
   ↓ 聚合
鉴定单元规则（unit，取最不利 + cap/floor/veto）
   ↓ 跨体系派生
综合 = min(安全性, 抗震)
```

每层中间结果（构件清单、各自等级、R 值、比例）写入 `assessment_results.aggregate_detail`，报告可复现计算过程。

### 6.5 标准适用矩阵

同一房屋可能适用多部标准，必须显式决策：

| 维度 | 取值 |
|---|---|
| 评估目的 | 安全性 / 抗震 / 危房 / 完损 |
| 结构类型 | 钢筋混凝土 / 砖混 / 钢结构 / 砖木 / 木 |
| 建造年代 | 按 edition 的生效期匹配 |
| 地区 | 北京（DB11）/ 其他（GB） |
| 后续工作年限 | A / B / C_A / C_B |

效力规则：强制 > 推荐；地标严于国标时从严；专用 > 通用；新版 > 旧版。无法判定时要求用户选择并记录理由，不自动合并。

### 6.6 复核流程

```
候选生成（向量/trgm 检索）→ confidence 初值 → 人工复核 → approved 才参与判级
```

- `review_status = pending` 不参与自动判级。
- 复核界面需支持：待办队列、按置信度排序、条款原文对照、批量通过/驳回、审计留痕。
- 冷启动按历史高频条款排序，未覆盖清单驱动 backlog。

---

## 7. 等级本体（修正）

### 7.1 三元组

`grade_id = (system, level, code)`

| system | level | code |
|---|---|---|
| safety | component / story / subunit / unit | au/Au/Asu 等 |
| seismic | component / story / subunit / unit | ae/Ae/Ase 等 |
| comprehensive | unit | Aeu/Beu/Ceu/Deu |
| dangerous | story / unit | Au–Du（楼层）/ A–D（房屋） |
| repair | — | 完好/基本完好/一般损坏/严重损坏 |

### 7.2 三条硬规则

1. **综合等级是派生量**：`comprehensive = min(safety, seismic)`，不设独立规则集。
2. **`level_rank` 只在同体系同层内有意义**，禁止跨体系比较。
3. **修缮工程类别（小/中/大修）和维修资金条件（布尔）不是等级**，不进 grade_ontology。

### 7.3 原始值清洗

`grade_alias(system, raw_value)` 按 `appraisal_name` 分派体系映射；无法映射进人工清单；报告中并列展示原始值与规范值。

---

## 8. 评估推理（修正）

### 8.1 输入

**基础信息**：结构类型、建造年代、层数、建筑类别、用途、面积、抗震设防烈度/类别、场地类别、后续工作年限类别、结构体系细分、评估目的。

**构件与缺陷**：部位、材料、是否承重、楼层、缺陷类型、量化值（宽/长/倾斜率/沉降速率）、是否贯通、是否受力裂缝。

**抗震措施核查表**：圈梁构造柱、墙体局部尺寸、女儿墙、连接构造、规则性等，符合/不符合/不适用。

### 8.2 流程

```
1. 事实归一      输入 → 类型化 facts；未知标记 unknown，不默认推定
2. 文本抽取      自由文本 → 结构化缺陷（词表约束 + LLM），落快照
3. 完整性检查    按评估目的计算必填事实，缺口生成追问
4. 问答          模板驱动，LLM 只改写措辞；答案落 assessment_qa
5. 标准选择      按适用矩阵确定标准版本与 ruleset
6. 分层求值      构件 → 楼层/子单元 → 鉴定单元；三值逻辑
7. 跨体系派生    综合 = min(安全, 抗震)
8. 冲突与裁决    cap/floor/veto；indeterminate 转人工
9. 历史参考      结构 + 年代 + 类别 + 缺陷组合检索，仅展示
10. 快照落库     结果 + 中间过程 + 版本信息
```

### 8.3 三值逻辑

- 规则状态：`matched / not_matched / indeterminate`
- `unknown` 参与 `not` 仍为 `unknown`
- `indeterminate` 触发针对性追问，而不是报「未覆盖」
- 结论附 `completeness` 与 `missing_facts`

### 8.4 冲突与裁决

- 规则 effect：`set`（直接定级）/ `cap`（封顶）/ `floor`（保底）/ `veto`（否决）
- 解析顺序：分层聚合 → 取最不利 → cap/floor → 派生 → 一致性校验
- 需综合判断的条款输出 `indeterminate`，转人工裁决，记录 `manual_override`
- 不设通用 priority 整数

### 8.5 不可复现性防线

- `assessment_snapshot` 固化：原始文本哈希、抽取模型/提示词哈希/参数、抽取结果、ruleset 快照、条款修订快照、引擎版本
- 求值只读快照，不调用 LLM
- 回放 = 重放快照；`temperature=0` 不作为可复现依据
- 报告渲染只读 `input_snapshot`

### 8.6 相似历史检索

- 过滤：结构类型相同、年代 ±10 年、建筑类别相同
- 排序：缺陷组合 Jaccard 相似度
- 输出：Top 20 历史等级分布与典型结论
- 标注「仅参考，不参与判级」
- 无坐标，不做空间检索

---

## 9. 报告（修正）

### 9.1 定位

输出物名称：**《房屋安全技术分析意见书》**

全文水印/页眉：**「本意见书基于历史数据与标准规则自动生成，非房屋安全鉴定报告，不得用于行政认定、产权交易、司法诉讼。」**

### 9.2 报告要素

```
一、委托与房屋基本情况
    委托方 / 产权人 / 工程地址（用户录入，数据本身无地址）
二、评估依据
    标准清单（含版本、生效日期）、强制性规范符合性
三、现场损坏情况
    结构化缺陷表（部位/类型/量化值/来源）
四、检测与核查记录
    用户录入的实测数据、抗震措施核查表
五、评估过程与问答记录
六、评估结论
    安全性 / 抗震 / 综合（派生）
七、评判依据
    逐条：缺陷 → 条款号 → 条款原文 → 判定 → 中间聚合结果
八、历史参考（明确非判级依据）
九、处理建议
十、适用范围、有效期与免责声明
十一、签署
    鉴定人 / 审核人 / 技术负责人 / 注册结构工程师（签认栏）
```

### 9.3 签认状态机

```
draft → reviewed → signed → issued
                ↘ void
```

- 危房级结论（C/D 或危险房）必须经过 `reviewed` 才能导出。
- `signed` 后报告不可修改，只能作废重出。

### 9.4 可追溯标注

- 每个结论附 `[DB11/T 637-2024 §5.2.3]`
- 每个缺陷附来源：用户录入 / 原文抽取（`inspection_id` + 字符区间）
- 附「规则集版本 + 条款修订版本 + 引擎版本」清单

### 9.5 输出与管控

- Word（docxtpl）为权威件，PDF 为副本；PDF 转换失败降级为仅 Word
- 导出需记录操作人 + 水印 + 审计日志（当前不分角色，不做审批拦截）
- 报告默认不含精确坐标（本数据也无坐标）

---

## 10. 技术栈（修正）

| 层 | 选型 | 说明 |
|---|---|---|
| 语言 | Python 3.12 | 3.13 生态偏激进 |
| Web | FastAPI + Pydantic v2 | |
| ORM / 迁移 | SQLAlchemy 2 + Alembic | 迁移纳入 P0 |
| 数据库 | PostgreSQL 16 | JSONB、数组、pg_trgm |
| 检索 | pg_trgm + 中文分词 | 首版不用 pgvector |
| 数据管线 | pandas + Typer CLI | |
| 前端 | **Vue 3 + Element Plus**（已确认） | 内网后台系统 |
| LLM | **私有化部署**，OpenAI 兼容 | 数据不出内网 |
| LLM 网关 | 独立模块 | 字段白名单、脱敏、出网审计、prompt/响应留痕 |
| 报告 | docxtpl + LibreOffice（独立 worker） | 内置中文字体，独立 profile |
| 部署 | Docker Compose + 内网 | |
| 监控 | 结构化日志 + request_id + /healthz | |

### 10.1 目录结构

```
房屋安全知识库/
├── core/                  # 不依赖 Web 的共享库
│   ├── models/            # SQLAlchemy
│   ├── schemas/           # Pydantic
│   ├── engine/            # 规则引擎（纯函数、零 IO）
│   ├── aggregation/       # 分层聚合
│   └── report/            # 报告渲染
├── pipeline/              # 治理 CLI、评估 CLI
├── app/                   # FastAPI + services
├── web/                   # Vue
├── templates/report/
├── alembic/
├── tests/
├── data/
└── docker-compose.yml
```

依赖方向：`pipeline → core`，`app → core`，`core` 不依赖二者。

> **项目重点在中段核心**：`core/engine`（规则 DSL 求值）+ `core/aggregation`（三层聚合）是整个系统的价值所在，优先级高于界面与外围功能。界面只做「录入 → 看结论 → 下报告」三段，不做过度设计。

---

## 11. 实施路线（分步，每步有验证门）

目标形态不变：**报告给出结论等级 + 条款依据 + 历史参考**。但按步骤推进，每步验证通过再进入下一步。

### S0 可行性验证（2 周）

**做什么**
- 选 1 栋历史记录丰富的房屋
- 选 JGJ 125-2016 §6.3 与 DB11/T 637 综合评级各 3–5 条核心条款
- 用原型 DSL 跑通：构件集 → 比例/加权 → 分层聚合 → 取低 → 人工裁决
- 输出一份 docx 报告样张

**验证门**
- 4 类节点（component_set / ratio / weighted / threshold）可表达
- 结果可与标准手算结果对齐
- 报告样张能显示结论 + 条款 + 中间过程

**不通过则**：退回「缺陷—条款匹配 + 检测项提示」定位，重新评估范围。

### S1 数据地基（3–4 周）

**做什么**
- 记录族重建、代理主键、多值标准切分、等级别名（按体系）
- 标准化（年代/层数/面积）、质量规则、质量报告
- raw 层批次与哈希

**验证门**
- 全部 41,626 行可回溯
- 记录族判定准确率 ≥ 98%
- 等级映射按行 ≥ 95%
- 标准归一按片段 ≥ 95%
- 管线幂等

### S2 标准知识库（6–8 周，含专家投入）

**做什么**
- GB 55021 第 0 层强制规则
- JGJ 125-2016 + DB11/T 637-2024 核心判级条款结构化
- 录入 / 切分 / 复核工具
- 标准适用矩阵

**验证门**
- 核心判级条款覆盖率 100%（按"可判定条款"口径）
- 10 个危房样例可跑通
- 复核状态机可用、审计留痕

### S3 评估引擎（4–5 周）

**做什么**
- 分层聚合引擎、三值逻辑、cap/floor/veto
- 快照与回放
- 问答引擎
- 相似检索

**验证门**
- 专家金标准 n ≥ 50：完全一致 ≥ 70%，相邻一级 ≥ 90%
- 同输入重跑 100% 一致
- 未覆盖原因可解释

### S4 报告（2–3 周）

**做什么**
- 意见书模板、签认状态机、导出管控
- Word/PDF 双通道

**验证门**
- 报告字段人工修改率 ≤ 10%
- 每个结论可追溯
- 危房结论必须复核后才能导出

### S5 Web 系统（4–5 周）

**做什么**
- 房屋档案、历史时间轴、评估向导、条款复核、报告签发

**验证门**
- 完整走通：录入新房屋 → 问答 → 报告 → 签认 → 导出
- UAT 通过

### 人力假设

- 后端 1–2 人、前端 1 人（可从 S2 起并行）、结构专业专家 1 人（按条款计工时）、产品/测试 0.5 人。
- 总工期约 21–27 周，已含 10% 缓冲。
- 专家条款复核按 15–30 分钟/条估算，是 S2 的关键路径。

---

## 12. 风险与对策

| 风险 | 影响 | 对策 |
|---|---|---|
| DSL 表达不了标准算法 | 定级不可用 | S0 先验证，不通过即缩范围 |
| 专家复核人力不足 | S2 延期 | 按条款计工时、排优先级、工具化切分 |
| 历史标签质量差 | 回测无意义 | 专家重新判定作金标准，历史仅参考 |
| 标准版本混杂 | 回测偏差 | 按检测日期匹配当时有效版本 |
| 文本抽取质量 | 信息缺失 | 金标评测 + 人工可改 + 覆盖率监控 |
| LLM 数据外发 | 合规风险 | 私有化部署 + 网关白名单 + 出网审计 |
| 报告被当鉴定报告 | 法律风险 | 更名 + 水印 + 签认状态机 + 免责声明 |
| 规则变更影响历史 | 不可复现 | 不可变快照 + ruleset 冻结 |

---

## 13. 明确假设

1. 标准文件由用户提供；S2 以 GB 55021、JGJ 125-2016、DB11/T 637-2024 为范围。
2. 报告模板由用户提供；首版用通用模板。
3. 部署在内网；LLM 私有化部署。
4. 用户**不分角色**，所有登录用户功能权限一致；但保留用户身份与全量审计（评审建议引入角色，见开放问题 Q8）。
5. 历史结论仅作参考标签，不作判级真值。
6. 图像分析不在本期范围。
7. 本数据无地址、无坐标；地址由评估时用户录入。

---

## 14. 开放问题（标注阻塞）

| # | 问题 | 阻塞 | 需在何时关闭 |
|---|---|---|---|
| Q1 | 报告模板、编号规则、盖章要求 | S4 | S2 结束前 |
| Q2 | 历史条款"大概对"的来源（人工/系统） | S2 | S1 结束前 |
| Q3 | 是否还有后续批次数据、增量频率 | S1 | **S1 开始前** |
| Q4 | 评估结论与历史结论不一致时的业务处理 | S3 | **S1 结束前** |
| Q5 | 北京 2026 年房屋使用安全条例的具体要求与罚则 | S4 | S2 结束前 |
| Q6 | 是否需要接入全市统一赋码系统 | S4 | S3 结束前 |
| Q7 | 专家复核人力与档期 | S2 | **S0 结束前** |
| Q8 | 是否引入角色权限（评审建议、当前按不分角色设计） | S5 | S3 结束前 |

---

## 15. 安全与合规

### 15.1 数据分级

| 级别 | 数据 | 管控 |
|---|---|---|
| 高 | 房屋结构弱点、鉴定结论、机构信息 | 登录可见、导出记录操作人、水印 |
| 中 | 历史记录、统计结果 | 登录可见 |
| 低 | 标准条文、词表 | 全员可见 |

> 当前按"不分角色"设计：不做权限拦截，但所有查看与导出均记录操作人。

### 15.2 LLM 网关

- 只允许发送：缺陷描述文本、标准条文片段
- 禁止发送：幢id、机构编码、坐标、结论、个人信息
- 出网审计：每次调用记录时间、字段、token 数
- 私有化部署时网关可直通，但仍保留留痕

### 15.3 审计

- 规则、条款、映射、评估、报告的所有写操作进 `audit_log`
- 复核记录只追加，不可修改
- 报告签发后不可变

### 15.4 部署

- Alembic 迁移在启动前执行
- 数据库每日备份 + 报告文件目录快照，季度恢复演练
- 健康检查 `/healthz`、结构化日志、request_id
