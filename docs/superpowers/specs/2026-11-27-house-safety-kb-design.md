# 房屋安全知识库系统 —— 设计文档

- 版本：v1.0
- 日期：2026-11-27
- 状态：待评审
- 数据依据：`data/data.xlsx` 实测（41,626 行 × 78 列）

---

## 1. 背景与目标

### 1.1 背景

已有约 4.16 万条房屋鉴定与维修历史记录，覆盖 2.69 万栋房屋，时间跨度 2011–2026 年。当前这些数据以 Excel 形式存在，字段自由、标准写法不统一、结论混合了四套等级体系，无法直接用于分析或辅助决策。

### 1.2 目标

构建一个**内部 Web 系统**，实现三件事：

1. **数据治理**：把 Excel 治理成结构化、可查询、可追溯的房屋档案与历史记录。
2. **知识化**：把鉴定依据的国家/地方标准拆成「缺陷 → 条款 → 等级」的结构化规则库。
3. **新房屋评估**：输入一栋新房屋的基础信息与损坏情况，系统依据标准规则给出等级结论，输出可追溯的分析报告。

### 1.3 成功标准

- 任意一条治理后的记录，都能回溯到 Excel 原始行。
- 报告中每个结论都能点回具体条款与原始记录。
- 同一输入重复评估，结论完全一致（确定性）。
- 数据质量报告可量化：字段缺失率、重复率、等级分布。

### 1.4 非目标

- 不做自动出具法律效力鉴定报告；系统定位为**辅助**，报告需人工确认。
- 不做现场图像识别（本期不接照片 AI 分析）。
- 不做对外 SaaS、不做移动端。
- 不替代注册结构工程师的签章责任。

---

## 2. 数据现状（实测）

| 项 | 实测值 |
|---|---|
| 记录数 | 41,626 |
| 字段数 | 78 |
| 唯一房屋（幢id） | 26,873 |
| 每栋记录数 | 中位数 1，均值 1.55，最大 113 |
| 检测日期范围 | 2011-07-14 ~ 2026-11-25 |
| 有检测日期 | 34,911（83.9%） |
| 房屋唯一编号 | `幢id` 已存在，无需实体消解 |

### 2.1 两大家族

| 家族 | 约占比 | 判定特征 | 记录内容 |
|---|---|---|---|
| 鉴定类 | 82% | 有结构类型、建造年代、损坏描述、评级 | 安全性/抗震/危房/完损鉴定 |
| 维修类 | 16% | 结构类字段整块为空（6,745 行） | 维修资金审核、大中修定案、修缮验收 |

**结论：治理必须分家族建模，不能合并成一张表。**

### 2.2 四套并行等级体系

| 体系 | 原始字段 | 取值 | 示例数量 |
|---|---|---|---|
| 安全性 | `房屋安全鉴定结论名称` | Asu / Bsu / Csu / Dsu | Bsu 3071、Asu 1047、Dsu 856、Csu 680 |
| 抗震 | `鉴定结论-鉴定结论名称` | Ase / Bse / Cse / Dse | Dse 2786、Bse 1145、Ase 716、Cse 609 |
| 综合安全性 | `房屋综合安全鉴定名称` | Aeu / Beu / Ceu / Deu | Deu 2830、Beu 1473、Ceu 601、Aeu 402 |
| 危房 | `危房鉴定结论名称` | A / B / C / D 级 | B 1699、A 704、C 165、D 133 |
| 完损/修缮 | `鉴定结论-鉴定结论名称` | 符合维修条件 / 大修 / 中修 … | 9547 / 4080 / 2816 |

**结论：需要统一等级本体（Grade Ontology），同时保留原始值。**

### 2.3 标准字段现状

- `房屋安全鉴定依据名称` 有 **1,236 种写法**，含同一标准的不同拼写。
- 只有标准名称，**没有条款号**。
- 高频标准：DB11/T 637（综合安全性）、JGJ 125（危房）、GB 50023（抗震）、GB 50292（可靠性）、DB11/T 509（修缮验收）、DB11/T 882（安全评估）。

**结论：建标准字典做归一；条款映射单独建表并人工复核。**

### 2.4 自由文本

`鉴定结论-现场检查检测情况及主要损坏` 为数百字自然语言，需抽取为「部位 / 缺陷类型 / 程度」。

### 2.5 数据质量基线

- 核心字段缺失率 ~16%，成因是维修类记录无此字段，**非脏数据**。
- `鉴定结论-鉴定结论` 缺失 28%。
- `房屋安全鉴定结论名称` 缺失 85%（该列本身低频使用）。
- 无地址字段，房屋定位依赖 `幢id` + 坐标（`x_coordbj2` / `y_coordbj2`）。

---

## 3. 总体架构

```
┌──────────────────────────────────────────────────────────────┐
│ 接入层   Excel 导入 → raw 原样落库（带 raw_id / 行号）        │
├──────────────────────────────────────────────────────────────┤
│ 治理层   buildings / inspections / defects / repairs          │
├──────────────────────────────────────────────────────────────┤
│ 知识层   standards / clauses / clause_mappings / rules        │
│          defect_vocab / grade_ontology                        │
├──────────────────────────────────────────────────────────────┤
│ 推理层   规则引擎（定级） / 问答引擎（补信息） / 相似检索     │
├──────────────────────────────────────────────────────────────┤
│ 应用层   Web：房屋档案 / 历史时间轴 / 评估向导 / 报告导出     │
└──────────────────────────────────────────────────────────────┘
```

### 3.1 核心原则

1. **可追溯**：每条治理记录保留 `raw_id`；每个结论保留 `rule_id + clause_id`。
2. **确定性**：等级由规则引擎产生，相同输入相同输出。
3. **大模型只做辅助**：文本抽取、追问组织、报告撰写；不直接决定等级。
4. **分层可重跑**：raw 层永久保留，治理管线可重复执行、可增量。

---

## 4. 数据模型

### 4.1 原始层

```sql
CREATE TABLE raw_rows (
    raw_id        TEXT PRIMARY KEY,      -- sha1(文件+行号+内容)
    source_file   TEXT NOT NULL,
    sheet         TEXT NOT NULL,
    row_no        INTEGER NOT NULL,
    payload       JSONB NOT NULL,        -- 整行原始数据
    imported_at   TIMESTAMPTZ NOT NULL
);
```

### 4.2 治理层

```sql
CREATE TABLE buildings (
    building_id      TEXT PRIMARY KEY,   -- 幢id
    unique_code      TEXT,               -- 唯一标记code
    org_code         TEXT,               -- 机构编码
    structure_type   TEXT,               -- 钢筋混凝土/砖混/钢结构/砖木/木/其他
    build_year       INTEGER,            -- 由"1992年"解析
    floors_raw       TEXT,               -- 原文，如"地下一层，地上三层"
    floors_count     INTEGER,            -- 解析后的地上层数
    building_category TEXT,              -- 单层/多层/高层
    building_area    NUMERIC,            -- 房屋建筑面积（房屋固有属性）
    design_use       TEXT,
    actual_use       TEXT,
    design_life      INTEGER,            -- 年
    seismic_intensity TEXT,              -- 设防烈度
    seismic_category TEXT,               -- 设防类别
    history_status   TEXT,               -- 历史状况
    x_coord          NUMERIC,
    y_coord          NUMERIC,
    props            JSONB,              -- 其余低频房屋属性
    first_seen_at    DATE,
    last_seen_at     DATE,
    created_at       TIMESTAMPTZ DEFAULT now(),
    updated_at       TIMESTAMPTZ DEFAULT now()
);

CREATE TABLE inspections (
    inspection_id     TEXT PRIMARY KEY,  -- 原 id
    building_id       TEXT REFERENCES buildings(building_id),
    detection_date    DATE,
    detection_end     DATE,
    appraisal_type    TEXT,              -- anquan/kangzhen/weixian/wan sun/...
    appraisal_name    TEXT,              -- 安全性/抗震/危房/完损...
    project_type      TEXT,              -- 项目类型名称
    appraisal_area    NUMERIC,           -- 房屋鉴定面积（按次记录）
    standard_raw      TEXT,              -- 依据原文
    damage_desc       TEXT,              -- 现场检查检测情况及主要损坏
    conclusion_raw    TEXT,              -- 鉴定结论原文
    grade_safety      TEXT,              -- Asu/Bsu/Csu/Dsu
    grade_seismic     TEXT,              -- Ase/Bse/Cse/Dse
    grade_comprehensive TEXT,            -- Aeu/Beu/Ceu/Deu
    grade_dangerous   TEXT,              -- A/B/C/D
    grade_repair      TEXT,              -- 符合维修条件/大修/中修
    raw_id            TEXT REFERENCES raw_rows(raw_id),
    created_at        TIMESTAMPTZ DEFAULT now()
);

CREATE TABLE defects (
    defect_id      BIGSERIAL PRIMARY KEY,
    inspection_id  TEXT REFERENCES inspections(inspection_id),
    part           TEXT,                 -- 墙/梁/柱/板/屋面/外墙饰面...
    defect_type    TEXT,                 -- 裂缝/脱落/渗漏/沉降/倾斜...
    severity       TEXT,                 -- 轻微/一般/严重
    description    TEXT,                 -- 原文片段
    extracted_by   TEXT,                 -- rule / llm / manual
    confidence     NUMERIC,
    created_at     TIMESTAMPTZ DEFAULT now()
);

CREATE TABLE repairs (
    repair_id      BIGSERIAL PRIMARY KEY,
    building_id    TEXT REFERENCES buildings(building_id),
    record_date    DATE,
    project_type   TEXT,
    standard_raw   TEXT,
    suggestion     TEXT,                 -- 处理建议
    repair_level   TEXT,                 -- 大修/中修/小修/符合维修条件
    raw_id         TEXT REFERENCES raw_rows(raw_id),
    created_at     TIMESTAMPTZ DEFAULT now()
);
```

### 4.3 知识层

```sql
CREATE TABLE standards (
    standard_id   TEXT PRIMARY KEY,      -- 归一编码，如 GB50023-2009
    code          TEXT NOT NULL,         -- GB 50023
    name          TEXT NOT NULL,         -- 建筑抗震鉴定标准
    version       TEXT,                  -- 2009
    level         TEXT,                  -- 国标/行标/地标
    status        TEXT,                  -- 现行/废止
    scope         TEXT,
    doc_path      TEXT
);

CREATE TABLE standard_aliases (
    alias         TEXT PRIMARY KEY,      -- 原文写法
    standard_id   TEXT REFERENCES standards(standard_id)
);

CREATE TABLE clauses (
    clause_id     TEXT PRIMARY KEY,      -- GB50023-2009#5.1.1
    standard_id   TEXT REFERENCES standards(standard_id),
    clause_no     TEXT NOT NULL,
    text          TEXT NOT NULL,
    applies_to    TEXT,
    condition     JSONB,                 -- 结构化判定条件
    grade         TEXT,
    parent_id     TEXT
);

CREATE TABLE clause_mappings (
    mapping_id    BIGSERIAL PRIMARY KEY,
    clause_id     TEXT REFERENCES clauses(clause_id),
    part          TEXT,
    defect_type   TEXT,
    severity      TEXT,
    confidence    NUMERIC NOT NULL,      -- 0~1
    review_status TEXT NOT NULL,         -- pending/approved/rejected
    reviewed_by   TEXT,
    reviewed_at   TIMESTAMPTZ,
    note          TEXT
);

CREATE TABLE rules (
    rule_id       TEXT PRIMARY KEY,
    standard_id   TEXT REFERENCES standards(standard_id),
    clause_ids    TEXT[] NOT NULL,
    condition     JSONB NOT NULL,        -- 规则 DSL
    conclusion    TEXT NOT NULL,         -- 输出等级
    category      TEXT NOT NULL,         -- safety/seismic/dangerous/repair
    priority      INTEGER NOT NULL,      -- 冲突时取高
    version       INTEGER DEFAULT 1,
    status        TEXT DEFAULT 'active'
);

CREATE TABLE defect_vocab (
    vocab_id   TEXT PRIMARY KEY,
    dimension  TEXT NOT NULL,            -- part/type/severity
    name       TEXT NOT NULL,
    synonyms   TEXT[],
    parent_id  TEXT
);

CREATE TABLE grade_ontology (
    grade_id    TEXT PRIMARY KEY,
    system      TEXT NOT NULL,           -- safety/seismic/comprehensive/dangerous/repair
    code        TEXT NOT NULL,           -- Bsu
    name        TEXT NOT NULL,
    level_rank  INTEGER NOT NULL,        -- 数值越大越危险
    definition  TEXT,
    standard_ref TEXT
);

CREATE TABLE grade_alias (
    raw_value   TEXT PRIMARY KEY,
    grade_id    TEXT REFERENCES grade_ontology(grade_id)
);
```

### 4.4 评估层

```sql
CREATE TABLE assessments (
    assessment_id BIGSERIAL PRIMARY KEY,
    building_id   TEXT,                  -- 可为空（新房屋）
    input         JSONB NOT NULL,
    status        TEXT NOT NULL,         -- draft/collecting/done
    created_by    TEXT,
    created_at    TIMESTAMPTZ DEFAULT now()
);

CREATE TABLE assessment_defects (
    id            BIGSERIAL PRIMARY KEY,
    assessment_id BIGINT REFERENCES assessments(assessment_id),
    part          TEXT,
    defect_type   TEXT,
    severity      TEXT,
    description   TEXT,
    source        TEXT                   -- user/llm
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
    grade         TEXT NOT NULL,
    rule_ids      TEXT[],
    clause_ids    TEXT[],
    conflicts     JSONB
);

CREATE TABLE reports (
    report_id     BIGSERIAL PRIMARY KEY,
    assessment_id BIGINT REFERENCES assessments(assessment_id),
    version       INTEGER NOT NULL,
    file_path     TEXT,
    generated_at  TIMESTAMPTZ DEFAULT now()
);
```

---

## 5. 数据治理管线

### 5.1 流程

```
Step 1 导入          Excel → raw_rows（原样，含行号）
Step 2 分家族         按"结构字段是否为空 + 鉴定类型"分到 inspections / repairs
Step 3 标准化         日期、年份、层数、面积、类别
Step 4 标准归一       1,236 种写法 → standards + standard_aliases
Step 5 等级映射       原始等级值 → grade_ontology
Step 6 缺陷抽取       自由文本 → defects（规则优先，LLM 兜底，词表约束）
Step 7 质量报告       缺失率、重复率、等级分布、标准覆盖率、异常值
Step 8 增量校验       再次导入时按 raw_id 幂等，不重复
```

### 5.2 质量规则（示例）

| 规则 | 处理 |
|---|---|
| 幢id 为空 | 拒绝入库，进异常清单 |
| 检测日期 > 今天 | 标记异常，保留原值 |
| 建造年代不在 1800–2030 | 标记异常 |
| 结构类型不在词表 | 归入「其他」，记录原值 |
| 标准名称为「其他」或空 | 标准归因为 NULL，进待补清单 |
| 同一幢id 同一日期同一鉴定类型重复 | 保留最新，旧记录标记 superseded |

### 5.3 交付物

- `buildings` 约 2.69 万行
- `inspections` 约 3.4 万行
- `repairs` 约 0.7 万行
- `defects` 目标 ≥ 1.5 万条
- `docs/data-quality-report.md`（自动生成）

---

## 6. 标准知识库设计

### 6.1 录入流程

```
标准原文 → 条款切分 → 条款结构化(condition JSONB) → 规则编写 → 人工复核 → 发布
```

### 6.2 条款结构化格式

```json
{
  "clause_id": "JGJ125-2016#5.2.3",
  "standard_id": "JGJ125-2016",
  "clause_no": "5.2.3",
  "text": "……",
  "condition": {
    "all": [
      {"defect": {"part": "承重墙", "type": "裂缝", "severity": "严重"}},
      {"fact": {"structure_type": "砖混"}}
    ]
  },
  "grade": "C"
}
```

### 6.3 规则 DSL

规则由条件 + 结论组成，条件支持 `all` / `any` / `not` / 比较 / 事实查询：

```json
{
  "all": [
    {"defect": {"part": "外墙饰面", "type": "脱落", "severity": "严重"}},
    {"any": [
      {"fact": {"building_category": "高层房屋"}},
      {"fact": {"floors_count": {">=": 7}}}
    ]}
  ]
}
```

### 6.4 映射复核

- LLM/向量检索生成候选映射，`confidence` 初始值。
- `review_status = pending` 的映射**不参与自动判级**。
- 复核界面按置信度升序展示，专家逐条确认。
- 每次确认记录 `reviewed_by / reviewed_at`，形成审计链。

### 6.5 首批范围（决策）

先做两部标准的完整结构化，验证可行性：

1. **DB11/T 637-2024《房屋结构综合安全性鉴定标准》**——北京地方主标准，覆盖安全性 + 抗震 + 综合。
2. **JGJ 125-2016《危险房屋鉴定标准》**——危房 A/B/C/D 等级。

其余标准（GB 50023、GB 50292、DB11/T 509、DB11/T 882）按同一模板后续扩展。

---

## 7. 等级本体

### 7.1 语义统一

| system | 等级（危险度递增） | 定义 |
|---|---|---|
| safety | Asu < Bsu < Csu < Dsu | 结构安全性 |
| seismic | Ase < Bse < Cse < Dse | 抗震能力 |
| comprehensive | Aeu < Beu < Ceu < Deu | 综合安全性 |
| dangerous | A < B < C < D | 危房等级 |
| repair | 符合维修条件 < 小修 < 中修 < 大修 | 修缮需求 |

`level_rank` 用于跨体系比较与趋势判断；**不同体系不直接等同**，报告中并列展示。

### 7.2 原始值清洗

`房屋安全鉴定结论名称` 中存在 `安全性鉴定评级：Bsu级`、`安全评为Bsu`、`安全性Bsu` 等写法，经 `grade_alias` 映射到规范值；无法映射的进待人工清单。

---

## 8. 评估推理设计

### 8.1 输入

**基础信息**（必填）：结构类型、建造年代、层数、建筑类别、用途、面积、抗震设防烈度/类别、评估类别（安全/抗震/危房/完损）。

**损坏情况**：结构化选项（部位 × 缺陷类型 × 程度）+ 可选自由文本描述。

### 8.2 流程

```
1. 文本抽取     自由文本 → 结构化缺陷（词表约束 + LLM），严重程度缺失时标 unknown
2. 信息完整性   按评估类别计算必填字段集合，缺口生成追问
3. 问答         追问由规则模板生成，LLM 只负责措辞；答案落 assessment_qa
4. 规则匹配     按类别加载 active 规则，逐条求值，记录命中 rule_id / clause_id
5. 冲突处理     多条规则命中不同等级 → 取 level_rank 最高；记录 conflicts
6. 无命中       输出「规则库未覆盖」，不臆造等级，提示转人工
7. 历史参考     按结构类型 + 年代区间 + 缺陷组合检索相似房屋，展示历史等级分布
8. 输出         每类别的等级 + 依据条款 + 参考历史
```

### 8.3 问答引擎

- 问题来源：必填字段缺失 + 规则求值所需事实缺失。
- 问题模板由规则元数据定义，例如：
  - `floors_count` 缺失 → 「该房屋地上几层？」
  - `defect.severity` 缺失 → 「裂缝宽度大约多少？（<0.2mm / 0.2–1mm / >1mm）」
- 不允许 LLM 自行发明问题；LLM 只做自然语言改写。
- 每个回答写入 `assessment_qa`，可回放。

### 8.4 相似历史检索

- 过滤条件：结构类型相同、建造年代 ±10 年、建筑类别相同。
- 排序：缺陷组合 Jaccard 相似度。
- 输出：Top 20 相似房屋的历史等级分布与典型结论。
- **明确标注为参考，不参与判级。**

### 8.5 确定性保证

- 规则求值纯函数，无随机性。
- 同一 `assessments.input + assessment_qa` 重跑结果一致。
- 规则版本固定：评估时快照 `rule version`，后续规则更新不影响历史报告。

---

## 9. 报告设计

### 9.1 结构

```
一、房屋基本情况
二、评估依据（标准清单 + 版本）
三、现场损坏情况（结构化缺陷表）
四、评估过程与问答记录
五、评估结论
    5.1 安全性：Bsu 级
    5.2 抗震：Bse 级
    5.3 综合：Beu 级
六、评判依据（逐条：缺陷 → 条款号 → 条款原文 → 判定）
七、历史参考（相似房屋情况，明确非判级依据）
八、处理建议
九、风险提示与免责声明
```

### 9.2 可追溯标注

- 每个结论后附 `[DB11/T 637-2024 §5.2.3]`。
- 每个缺陷后附来源：`用户录入` / `原文抽取（记录 ID）`。
- 报告末尾附「规则与条款版本清单」。

### 9.3 输出格式

- Word（`docxtpl` 模板渲染）
- PDF（LibreOffice headless 转换）
- 报告模板路径：`templates/report/default.docx`（首版通用模板，用户提供正式模板后替换）

---

## 10. 技术栈

| 层 | 选型 | 理由 |
|---|---|---|
| 语言 | Python 3.13 | 数据 + Web 统一 |
| Web | FastAPI + Pydantic v2 | 轻量、自动文档 |
| ORM | SQLAlchemy 2.0 | 成熟 |
| 数据库 | PostgreSQL 16 + pgvector | JSONB、数组、向量一体 |
| 数据管线 | pandas + Typer CLI | 治理脚本可单独运行 |
| 前端 | Vue 3 + Element Plus + Vite | 国内后台系统生态成熟 |
| LLM | OpenAI 兼容接口（可配置 DeepSeek 等） | 不锁定厂商 |
| 报告 | docxtpl + LibreOffice | Word/PDF |
| 部署 | Docker Compose（内网） | 简单可控 |

### 10.1 目录结构（规划）

```
房屋安全知识库/
├── data/                     # 原始数据（不进 git）
├── docs/                     # 设计、质量报告
├── pipeline/                 # 数据治理 CLI
│   ├── ingest.py
│   ├── normalize.py
│   ├── extract_defects.py
│   └── quality_report.py
├── app/
│   ├── api/                  # FastAPI 路由
│   ├── engine/               # 规则引擎、问答、检索
│   ├── models/               # SQLAlchemy
│   ├── services/             # 业务逻辑
│   └── report/               # 报告生成
├── templates/report/
├── web/                      # Vue 前端
├── tests/
└── docker-compose.yml
```

---

## 11. 实施里程碑

### P0 数据治理（预计 1–2 周）

**交付**
- 治理管线 CLI：导入 → 分家族 → 标准化 → 等级映射 → 质量报告
- 三张核心表 + repairs 表入库
- `docs/data-quality-report.md`

**验收**
- 41,626 行全部可回溯 raw_id
- 幢id 去重后 26,873
- 等级映射覆盖率 ≥ 90%（未覆盖进清单）
- 标准归一覆盖率 ≥ 95%
- 管线幂等：重复执行结果一致

### P1 标准知识库（预计 2–3 周）

**交付**
- 标准/条款/映射/规则表结构 + 录入 CLI
- DB11/T 637-2024、JGJ 125-2016 两部标准结构化
- 条款复核界面（最简表格页）

**验收**
- 两部标准条款覆盖率 100%
- 危房 A/B/C/D 判定规则可跑通 10 个样例
- 映射复核状态机可用

### P2 评估引擎 + 离线报告（预计 2–3 周）

**交付**
- 规则引擎（DSL 求值、冲突处理、版本快照）
- 问答引擎（模板驱动）
- 相似历史检索
- CLI：`assess --input x.json --out report.docx`

**验收**
- 10 栋历史房屋回测：系统等级与历史等级一致率 ≥ 80%
- 同一输入重复运行结果一致
- 报告每个结论可追溯

### P3 Web 系统（预计 3–4 周）

**交付**
- 房屋档案页、历史时间轴、评估向导、报告列表/下载
- 用户登录（统一权限，不分角色）

**验收**
- 完整走通：录入新房屋 → 问答 → 报告下载
- 页面可查询 2.69 万栋房屋

---

## 12. 风险与对策

| 风险 | 影响 | 对策 |
|---|---|---|
| 标准数字化人力大 | 进度 | 先做 2 部样板，工具化录入，LLM 辅助切分 |
| 条款映射不准 | 结论错误 | 置信度 + 人工复核门禁；未复核不参与判级 |
| 自由文本抽取漏项 | 信息缺失 | 词表约束 + 抽取结果人工可改 + 覆盖率监控 |
| 四套等级语义混淆 | 报告误导 | 并列展示、不跨体系等同、加说明 |
| 规则覆盖不足 | 给不出结论 | 明确输出「未覆盖」，不臆造 |
| 责任边界 | 法务风险 | 报告声明辅助性质、需人工确认 |

---

## 13. 明确假设

1. **标准文件由用户提供**，首版以 DB11/T 637-2024 与 JGJ 125-2016 为样板；文件到位前不阻塞 P0。
2. **报告模板由用户提供**；首版用通用模板，字段可替换。
3. **部署在内网**，无公网依赖；LLM 通过内网可访问的 OpenAI 兼容接口调用。
4. **不分角色权限**，所有登录用户权限一致。
5. **历史结论仅作参考标签**，不作为训练/判级的唯一真值，条款映射必须人工复核。
6. **照片/图像分析不在本期范围**。

---

## 14. 开放问题（需业务方确认）

1. 报告是否需要固定模板、盖章位、编号规则？
2. 历史数据中「条款大概对」的具体来源是什么（人工填写/系统生成）？影响复核优先级。
3. 是否有更多批次数据会持续导入？增量频率？
4. 评估结论与历史结论不一致时，业务上如何处理？
