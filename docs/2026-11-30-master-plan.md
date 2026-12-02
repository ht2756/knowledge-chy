# 房屋安全知识库：总技术规划与实施蓝图（Master Plan v1.0）

- **文档定位**：全项目**唯一实施准绳（Single Source of Truth）**，替代此前多份并行草案之间的命名与路线分歧。
- **综合基准**：经对 [`gpt-6.2astra`](file:///Users/huangtao/Desktop/房屋安全知识库/docs/archive/2026-11-30-rag-vector-tech-plan-gpt-6.2astra.md)、[`gemini4Hy`](file:///Users/huangtao/Desktop/房屋安全知识库/docs/archive/2026-11-30-rag-vector-tech-plan-gemini4Hy.md)、[`opus5.5`](file:///Users/huangtao/Desktop/房屋安全知识库/docs/archive/2026-11-30-rag-vector-tech-plan-opus5.5.md) 三份方案进行交叉 Review 后融合收敛，并补入 Review 新发现的 5 项工程修正。
- **日期**：2026-11-30
- **数据基线**：`data/data_small.xlsx`（4,000 行 / 3,557 `幢id`）→ `data/data.xlsx`（41,626 行 / 26,873 `幢id`）→ **80,000 行生产容量**
- **首批轨道**：`repair_fund`（京建发〔2010〕272 号，全量 9,800 行）+ `safety`（DB11/T 637-2024 等，安全性鉴定）

---

## 一、三方案交叉 Review 结论与关键修正

### 1.1 三份方案对比与取舍矩阵

| 维度 | `gpt-6.2astra`（工程与审计强约束） | `gemini4Hy`（PG 单库双通道与扩容） | `opus5.5`（无专家条件下务实转向） | **Master Plan 最终采纳** |
|---|---|---|---|---|
| **核心定级模式** | 首版只出“资料分析”，完全不给结论 | 确定性规则 AST + 三层聚合判级 | **历史相似案例加权推断**（分布+倾向+置信门槛+回测准确率），规则引擎留空位 | **采纳 `opus5.5` 主线**（无专业人员现状下唯一可落地），但对极度偏斜轨道补**反向排除核查**（§1.2） |
| **检索与向量底座** | 可插拔检索插件（Cordis）、先基线再看收益 | **PG 16 单库**（JSONB + 中文全文 + `pg_trgm` + `pgvector halfvec` + `iterative_scan`） | 同 PG 16 单库 + `bge-m3`（内网 GPU 已确认）+ `content_sha256` 增量 | **采纳 PG 16 单库双通道混合 RAG + `bge-m3`**；剥离 Cordis 插件框架、对象存储、第二领域适配等首版过度设计 |
| **数据与实体模型** | `building → case → conversation → message` 四级分离；不强拼可能空的 code 进主键 | `(zhuang_id, unique_code)` 唯一键；双表分离与时间轴 | `building_track_timeline` 轨道时间轴；修正 272 号 9,800 行口径 | **四级对话分离 + 轨道时间轴 + 代理主键防 NULL 重复建楼**（§1.2） |
| **标准知识门槛** | 下载/转录/适用三态分离；不改原始编号；表格未核前只导航不判数值；逐页可读性 | 修复 4 个 MAJOR JSON；正文与条文说明分栏 | 同 `gpt-6.2astra` + 首批仅核 272/637/50292/55021 几部，模型提取+交叉核对+人工抽查 20 处 | **全盘采纳 `gpt` 与 `opus` 的标准引用红线**（经核实首批 2 轨道不涉 4 个 MAJOR 与 21 份缺口文件） |
| **追问与状态机** | 每轮 1–3 题、允许未知、并发锁、紧急避险、隔天/换模恢复 | 规则槽位缺口驱动 | 信息熵增益 `gain(f)` 选问题、8 步落库状态机 | **分级补问**：Tier 1 必问硬门槛 + Tier 2 离散分箱 `gain(f)`（§1.2） |
| **报告与复核** | 修订冻结，旧 PDF 永不覆盖 | `Report JSON → docxtpl → LibreOffice` 独立 Worker | 报告章节含回测准确率 + **`field_review` 现场复核回流闭环** | **全盘融合**（快照冻结 + 独立 LibreOffice Worker + 现场复核回流） |
| **评测基准** | 强调用“正确停止率”代替“答复率”；提出 4 条严苛端到端联调题 | 检索消融 Recall@10、8w 压测水位 | 时间切分 + 按房屋分组回测；倾向准确率 ≥ 80%、覆盖率 ≥ 30% | **全部纳入放行门禁**，并补充少数类 Recall 监控 |

### 1.2 Review 发现的 5 项新隐患与工程补丁（关键）

1. **隐患 1：`repair_fund` 轨道存在 99% 极度类别偏斜（会造成回测准确率虚假高企）**
   - **问题**：`opus5.5` 实测依据 272 号共 9,800 行，其中“符合维修条件”高达 9,705 行（**99.03%**），不符合不到 1%。若直接用 `max P ≥ 0.6` 投票，几乎任何输入都会输出“符合”，回测准确率看似 99%，实则对“不符合条件”几乎零识别能力；且历史标签匹配≠能判定新楼安全或批准维修资金。
   - **修正**：① `repair_fund` 轨道增设 **Tier 1 反向排除核查清单**（基于 272 号明确条款：是否在保修期内、是否属于户内非共用部位、是否人为/第三方损坏）；命中任一项直接阻断正向倾向；② 离线评测（S5）必须与**“永远猜多数类（ZeroR）”**对比，预先固定最小样本数、少数类 Recall、Macro-F1 与拒答计法（样本不足直接记为 `未验证`）；③ 前端与报告只展示“历史倾向分布参考”，**不把投票结果写成“本楼安全评级”或“批准维修资金资格结论”**。
2. **隐患 2：`UNIQUE (zhuang_id, unique_code)` 无法处理跨批补全与冲突合楼**
   - **问题**：`NULL != NULL` 会重复建楼；即使使用 `UNIQUE NULLS NOT DISTINCT (zhuang_id, unique_code)`，也只能防同组合 `(A, NULL)` 重复——若第一次导入 `(A, NULL)`、下次补上 `(A, X)`，仍会建出两个 `building_id` 导致本幢历史被拆开。
   - **修正**：`buildings` 使用代理主键 `building_id`（保留 `UNIQUE NULLS NOT DISTINCT` 防同组合重复），同时在 `pipeline/ingest` 层实现**“标识补全”与“身份冲突”导入规则**（详见 §4.1）：空 `unique_code` 后补且核心属性一致时原地补全不拆楼；同 `zhuang_id` 但结构/年代等核心属性矛盾时不自动合楼，显式入冲突队列。
3. **隐患 3：连续数值与高缺失率会让熵减公式 `gain(f)` 失真**
   - **问题**：`opus5.5` 直接对未知事实算 `H(P) - Σ P(f=v)H(P|f=v)`，但 `裂缝宽度` 等为连续值、且大量历史文本未抽取到的槽位天然为 `unknown`，直接算会导致算法偏好高覆盖泛泛字段或崩溃。
   - **修正**：采用 **两级追问规划器**：**Tier 1** 先走轨道必问硬门槛（如是否紧急危险、是否共用部位/承重构件、建造年代段）；**Tier 2** 再对已预定义好**离散枚举或分箱区间**（如裂缝宽度 `<0.3 / 0.3~1.5 / >1.5 mm`）的槽位计算 `gain(f)`（排除当前候选集中 `unknown` 率 > 70% 的稀疏槽位）。
4. **隐患 4：跨方案命名分裂需立即冻结（消除 `knowledge_chunk` vs `kb_chunk`、`assessments` vs `assessment_case`）**
   - **修正**：本文档第 4–6 章冻结全系统唯一物理表名、模块目录与 API 路由，后续所有代码与迁移文件严格以此为准。
5. **隐患 5：首批轨道与标准缺口核实 + 密钥安全清理**
   - **核实利好**：查验 `data/standards_work/elements/`，首批两条轨道所需的 `京建发_2010_272号`、`DB11_T_637-2024`、`DB11_637-2015`、`GB_50292-2015`、`GB_55021-2021` **全部已提取落盘**，不受 4 个 `MAJOR` 文件（含 `JGJ 125-2016` 等）及 [21 份待补文件清单](file:///Users/huangtao/Desktop/房屋安全知识库/docs/standards/2026-11-30-待补依据文件清单.md) 阻塞。
   - **安全整改**：[2026-11-30-llm-endpoint-deepseek-flash.md](file:///Users/huangtao/Desktop/房屋安全知识库/docs/archive/2026-11-30-llm-endpoint-deepseek-flash.md) 中包含明文网关密钥，**S1 开工前必须移除并仅保存在 `.env`（建议同步联系管理员轮换）**。

---

## 二、总体技术架构与代码目录（冻结版）

### 2.1 架构分层

```text
┌─────────────────────────── Vue 3 + Element Plus ──────────────────────────┐
│  1. 选房与建档（时间轴）  ──▶  2. 受控问答与证据台  ──▶  3. 结论/PDF/现场复核  │
└────────────────────────────────────┬──────────────────────────────────────┘
                                     │ REST (主通道, 幂等写) + SSE (状态/流式推送)
┌────────────────────────────────────▼──────────────────────────────────────┐
│                          FastAPI 业务编排层 (app/)                         │
│  • case_service & state_machine（落库状态机，刷新/隔天/换模可恢复）          │
│  • question_planner（Tier 1 硬门槛 + Tier 2 离散分箱信息增益）              │
│  • dual_retriever（案例通道 / 标准通道，严格隔离，统一 Evidence 对象输出）    │
│  • inference_service（加权投票 + 置信门槛 + 回测准确率查询）                │
│  • llm_gateway（白名单脱敏、reasoning_content 剥离、审计、finish_reason 校验）│
│  • report_worker（docxtpl → LibreOffice headless Docker → 冻结 PDF）       │
└────────────────────────────────────┬──────────────────────────────────────┘
                                     │
┌────────────────────────────────────▼──────────────────────────────────────┐
│                      PostgreSQL 16 单库统一底座                             │
│  [治理域] raw_rows / buildings / inspections / defects / timeline          │
│  [知识域] standards / editions / track_standard_rule / clauses             │
│  [检索域] kb_chunk (GIN tsvector + pg_trgm) + kb_embedding (halfvec HNSW)  │
│  [交互域] assessment_case / conversation / message / case_fact / snapshot  │
│  [输出域] inference_result / backtest_run / report_revision / field_review │
└────────────────────────────────────▲──────────────────────────────────────┘
                                     │ 离线幂等增量管线 (pipeline/)
              Excel (4k → 4w → 8w)   │   标准要素 JSON (86 份)
```

### 2.2 统一目录约定

沿用并补全现有仓库目录（当前仅有 `pipeline/explore`、`pipeline/standards`）：

```text
房屋安全知识库/
├── core/                      # 纯 Python 领域库（零 Web/DB 依赖）
│   ├── tracks/                # 轨道定义、track_standard_rule 适用矩阵求解
│   ├── ontology/              # 部位/缺陷/等级词表归一、紧急危险词表
│   ├── extract/               # 句切分、否定识别、正则三元组抽取
│   ├── retrieval/             # 双通道查询构造、Jaccard、RRF 融合与同幢去重
│   ├── inference/             # 案例加权投票、n_eff 置信门槛、时间切分回测
│   ├── questions/             # Tier1 硬门槛 + Tier2 离散分箱熵减规划器
│   ├── report/                # Report JSON Schema、幻觉数字/条号硬校验
│   └── rules/                 # [预留] 类型化 AST 三值逻辑规则引擎（首版空接口）
├── pipeline/                  # 离线批处理 CLI（Typer）
│   ├── explore/               # [已有]
│   ├── standards/             # [已有] 需按 §4.2 补逐页可读性与编号不改写修复
│   ├── ingest/                # Excel 幂等导入、重名列处理、分表治理、时间轴构建
│   ├── enrich/                # deepseek-flash 并发抽取缺陷三元组（MD5 去重缓存）
│   ├── indexing/              # 双通道切片、zhparser/pg_jieba 全文、bge-m3 增量入库
│   └── backtest/              # 时间切分 + 分组隔离离线回测任务
├── app/                       # FastAPI 应用层（api / models / repo / services / llm_gateway / workers）
├── web/                       # Vue 3 + Vite + Element Plus + Pinia + vue-router
├── templates/report/          # docxtpl Word 模板（参考京建发〔2011〕438号结构）
├── migrations/                # Alembic 数据库迁移（含 PG 扩展初始化）
├── tests/                     # unit / golden / backtest / e2e_cases
└── docker-compose.yml         # PG16(pgvector+pg_jieba) + API + Worker(LibreOffice) + TEI(bge-m3)
```

依赖铁律：`pipeline → core`、`app → core`；`core` 不依赖 FastAPI、SQLAlchemy 或前端。

---

## 三、核心计算模型：双通道混合 RAG + 历史推断引擎

### 3.1 外部模型服务规范

| 服务 | 地址/部署 | 调用铁律 |
|---|---|---|
| **推理模型** | `deepseek-flash`（内网 `http://10.11.52.147:4000/v1`） | 仅发送脱敏损坏句子/标准片段/用户回答，**禁发 `zhuang_id`/机构码/地址/人名**；程序只读 `content`（不展示 `reasoning_content`）；设 `max_tokens >= 2500`、`temperature = 0`，校验 `finish_reason == "stop"` 后采信 |
| **向量模型** | `BAAI/bge-m3`（内网 GPU TEI，1024 维 FP16） | 抽象 `Embedder` 接口，按 `model_version` 落表，换模型只重建向量表不改业务逻辑 |
| **重排模型** | `BAAI/bge-reranker-v2-m3`（可选） | 4k 阶段不开；4w 阶段按消融实验对 `Recall@10` / 回测准确率增益决定是否启用 |

### 3.2 双通道混合检索（严禁混池 Top-K）

所有进入系统的知识切片统一存入 `kb_chunk` / `kb_embedding`，通过 `corpus`（`standard` / `case`）与部分索引严格隔离：

#### 通道 A：历史案例通道（Historical Case RAG — 核心推断底座）
- **多视图切片**：每条有结论且非模板废话（`!is_boilerplate`）的 `inspection` 生成 3 视图，通过 `parent_id = inspection_id` 归并：
  1. `summary`（结构化摘要卡，**核心检索视图**）：`结构:{structure_type} | 年代:{build_year} | 层数:{floors_count} | 轨道:{track} | 标准年代:{edition_era} | 缺陷:{defect_tags}`（**严禁把历史结论拼入内容参与相似度计算**）；
  2. `observation`（损坏原文句切分）；
  3. `suggestion`（历史处理/修缮建议原文，供报告第 7 节参考）。
- **四级检索漏斗**：
  1. **硬过滤**：`corpus = 'case'`、`track` 一致、`active = true`、同机构权限 `org_code` 隔离、**严格排除本幢 `building_id`**（本幢历史单独走时间轴直查）。
  2. **三路召回（各取 Top 50）**：
     - 结构化缺陷标签加权 **Jaccard 相似度**（`部位:缺陷:程度` 分层赋权）；
     - 中文分词全文 `ts_rank_cd`（加载建筑领域词典：构造柱、圈梁、空鼓、酥碱、露筋、贯通裂缝、斜裂缝等）；
     - `pgvector` 余弦检索（4k 阶段精确扫；4w/8w 阶段启用 `halfvec` HNSW + `SET LOCAL hnsw.iterative_scan = relaxed_order` 防过滤饥饿）。
  3. **软条件加权与 RRF 融合**：结合结构类型一致、建造年代 ±15 年、层数同档进行 RRF 融合：
     $$\text{RRF}(d) = \sum_{r \in \{\text{jaccard}, \text{vec}, \text{fts}\}} \frac{w_r}{60 + \text{rank}_r(d)}$$
  4. **归并与去重**：按 `inspection_id` 归并视图得分，再按 `building_id` 去重（**每栋历史房屋最多入选 1 条**，杜绝某栋 113 条记录的房屋垄断近邻）。

#### 通道 B：标准条文通道（Standard Clause RAG — 佐证展示底座）
- **切片与隔离**：按 L2 完整条款切片，保留章/节父路径、起止页码、表题引用；**`正文` 与 `条文说明` 物理分栏**，报告“依据”区仅允许检索 `text_part = '正文'` 且 `citable = true` 的已核对条款。
- **四级漏斗**：`track_standard_rule` 适用矩阵先定当前有效 `edition_id` 集合 → 标准号/条款号 B-tree 精确命中优先 → 中文全文 + `pg_trgm` + `bge-m3` RRF 召回 → 补全父条款。**向量相似不等于标准适用**。
- **默认标准版次与旧版覆写红线（方案 A）**：新建评估事项默认自动选定目标轨道的最新现行有效版次（`standard_edition.status = '现行'` 且 `track_standard_rule.valid_to IS NULL`：`repair_fund` 对应 `京建发〔2010〕272号`；`safety` 对应 `DB11/T 637-2024`、`GB 55021-2021`、`GB 50292-2015`）。`assessment_case.edition_overrides` 预留用于 S4/S6 显式指定历史旧版（如 `DB11/ 637-2015`）；若启用已废止（`status = '废止'`）版次，**前端界面与 PDF 报告均须在显著位置渲染废止警示，并同步标明当前现行有效版次**。

### 3.3 历史推断引擎与置信门槛

在通道 A 召回的同轨道、去重后 Top $K$（默认 30）相似案例上执行统计推断：

1. **单案例权重**：$w_i = \text{sim}_i \times w_{\text{era}, i} \times w_{\text{quality}, i}$
   - $\text{sim}_i$：RRF 归一至 $[0, 1]$；
   - $w_{\text{era}, i}$：与当前标准同年代 `1.0`、前一版本 `0.6`、更早 `0.3`；
   - $w_{\text{quality}, i}$：非模板且高置信抽取 `1.0`，降质记录 `0.5`。
2. **结论分布与有效样本数**：
   $$P(g) = \frac{\sum_i w_i \cdot \mathbb{I}(g_i = g)}{\sum_i w_i}, \qquad n_{\text{eff}} = \frac{(\sum_i w_i)^2}{\sum_i w_i^2}$$
3. **三级输出判决表（结合偏斜轨道补丁）**：
   - **前置硬拦截（针对 `repair_fund` 等偏斜轨道）**：若命中 Tier 1 反向排除项（保修期内 / 户内非共用部位 / 非正常损坏），**直接阻断正向倾向**，输出 `需人工核实排除项`。
   - **给出倾向（`tendency`）**：$n_{\text{eff}} \ge 5$ 且 $\max_g P(g) \ge \tau_{\text{track}}$（初始 0.60，经时间切分回测按“倾向准确率 ≥ 85%”标定各轨道专属阈值）。
   - **分歧（`divergent`）**：$n_{\text{eff}} \ge 5$ 但 $\max_g P(g) < \tau_{\text{track}}$ → 列出分布，写“历史分歧较大，需现场判断”。
   - **样本不足（`insufficient`）**：$n_{\text{eff}} < 5$ → 严禁输出倾向，仅列近邻案例与缺口。
   - **紧急避险置顶**：只要描述命中紧急词表（明显倾斜、正在掉块、承重构件断裂、地基下沉、异响），无论结论如何，首屏与报告首段置顶“立即撤离并联系应急部门”，不引导靠近拍照/测量。

### 3.4 离线评测门禁（准确性与适用边界）

- **切分纪律（防未来信息泄漏）**：按检测日期切分（如 `≤ 2023-12-31` 为检索底库，预测 `≥ 2024-01-01` 记录）；预测某条记录时只能见其检测日期前的数据，且**强制排除同 `building_id` 的所有历史记录**。
- **固定评测协议与量化门槛（预先锁定，不得事后调口径）**：
  1. **最小样本门槛**：单轨道测试集有效样本 $N \ge 200$，且**少数类样本 $n_{\min} \ge 20$**；若切分后少数类 $< 20$，该轨道的少数类区分能力显式标记为 **`未验证（unverified）`**，禁止只用多数类准确率背书。
  2. **拒答计法（不虚报覆盖率）**：同时汇报全量测试集下的 **有效覆盖率（Coverage）** $= N_{\text{tendency}} / N_{\text{total}}$ 与 **条件倾向准确率（Selective Accuracy）** $= N_{\text{correct}} / N_{\text{tendency}}$；`insufficient / divergent / blocked` 计为拒答（不计入错误但拉低覆盖率）。
  3. **对比“永远猜多数类（ZeroR）”基线**：
     - 通用最低门禁：**Coverage ≥ 30%** 且 **Selective Accuracy ≥ 80%**，同时**错误率较 ZeroR 基线下降 ≥ 30%**；
     - 偏斜/二分类轨道（如 `repair_fund`）：全量测试下 **Macro-F1 ≥ 0.70 且少数类 Recall ≥ 0.60**（若少数类样本不足 20 条则标 `未验证`，前端仅展示“历史案例记录统计”，不输出资格结论）；
     - 有序多分类轨道（如 `safety`）：**Macro-F1 ≥ 0.55** 且 **相邻一级命中率 ≥ 90%**。
- **定位红线**：离线评测验证的是“对历史标注规律的复现能力”，**不等于判定新楼安全或批准维修资金的法定能力**。首版前端与报告仅展示历史分布与参考倾向，严禁写成确定性评级或资格结论。

---

## 四、PostgreSQL 16 核心数据模型（最终冻结命名）

### 4.1 房屋标识补全与身份冲突导入规则（`buildings`）

仅靠数据库 `UNIQUE` 约束无法处理跨批次“空 code → 后补 code”或“同幢矛盾”，`pipeline/ingest` 必须按以下确定性规则匹配 `building_id`：

1. **精确命中**：库中存在 `(zhuang_id, unique_code)` 完全一致的行 → 复用该 `building_id`；若核心属性（结构类型/建造年代/层数）与历史主档矛盾，不覆盖主档，写入 `building_attribute_history` 并标冲突标记。
2. **标识补全（空 code 后补不拆楼）**：新行带 `(A, X)`，库中无 `(A, X)` 但存在唯一的 `(A, NULL)` 且核心属性一致 → **原地把 `(A, NULL)` 补全为 `(A, X)`**（留痕进 `building_attribute_history`），绝不新建第二个 `building_id`。若库中存在多条 `(A, NULL)` 歧义行，挂起入 `building_conflict_queue`。
3. **无码归属（`(A, NULL)` 匹配已有楼）**：新行无 `unique_code`，若库中 `zhuang_id = A` 只有 1 个实体且属性一致 → 归入该实体；若 `A` 下已有多个不同 `unique_code` 或属性矛盾 → **不自动合楼**，入 `building_conflict_queue` 待确认。
4. **身份冲突（同号矛盾不自动合楼）**：同 `zhuang_id` 下结构类型或建造年代相差超出容差且无法合并 → **独立建档并标记 `identity_conflict = true`**，严禁自动合楼污染时间轴。

### 4.2 核心表 DDL（冻结版）

沿用设计 v1.1 的原始/治理基础表（`import_batch`、`raw_rows`、`buildings`、`building_attribute_history`、`inspections`、`inspection_standards`、`defects`、`repair_suggestions`、`standards`、`standard_edition`、`standard_aliases`、`clauses`），**统一修正及新增以下核心表**（实际增量迁移以 `migrations/versions/0001`–`0006` 为准，含 `uq_buildings_ns_zhuang_code`、`uq_inspection_source_insp_raw`、`governance_publish`、`published_timeline_snapshot`、`users`、`case_event`、`evidence_token`、`report_render_job`、`wave03_index`、`wave03_extraction`、`backtest_run`、`inference_result`）：

```sql
-- 1. buildings 防同组合 NULL 重复建楼（与 §4.1 补全规则配合）
ALTER TABLE buildings DROP CONSTRAINT IF EXISTS buildings_zhuang_id_unique_code_key;
ALTER TABLE buildings ADD CONSTRAINT uq_buildings_zhuang_code
  UNIQUE NULLS NOT DISTINCT (zhuang_id, unique_code);

CREATE TABLE building_conflict_queue (
  id             BIGSERIAL PRIMARY KEY,
  raw_id         TEXT NOT NULL,
  zhuang_id      TEXT NOT NULL,
  unique_code    TEXT,
  conflict_type  TEXT NOT NULL,              -- null_code_ambiguous / attr_mismatch / multi_entity
  detail         JSONB NOT NULL,
  status         TEXT NOT NULL DEFAULT 'pending',
  created_at     TIMESTAMPTZ DEFAULT now()
);

-- 2. 轨道与标准适用矩阵 + 房屋分时分轨时间轴
CREATE TABLE track_standard_rule (
  id             BIGSERIAL PRIMARY KEY,
  track          TEXT NOT NULL,              -- repair_fund / safety / ...
  edition_id     TEXT NOT NULL,
  role           TEXT NOT NULL,              -- primary / supporting / mandatory
  valid_from     DATE NOT NULL,
  valid_to       DATE,
  scope          JSONB NOT NULL DEFAULT '{}',
  source_note    TEXT NOT NULL,              -- 发布公告出处
  review_status  TEXT NOT NULL DEFAULT 'pending'
);

CREATE TABLE building_track_timeline (
  building_id    BIGINT NOT NULL REFERENCES buildings(building_id),
  track          TEXT NOT NULL,
  inspection_id  TEXT NOT NULL REFERENCES inspections(inspection_id),
  detection_date DATE,                       -- 缺失保留 NULL，绝不补导入日期
  editions_raw   TEXT[],                     -- 原始标准写法，绝不自动补 /T
  editions       TEXT[],
  edition_era    TEXT,                       -- 如 637-2015 / 637-2024
  grade_code     TEXT,
  grade_raw      TEXT,
  defect_tags    TEXT[],
  suggestion     TEXT,
  edition_matches_matrix BOOLEAN,
  PRIMARY KEY (building_id, track, inspection_id)
);

-- 3. 标准转录与逐页质检台账（落实 GPT 方案标准引用门槛）
CREATE TABLE standard_page_audit (
  edition_id     TEXT NOT NULL,
  page_no        INTEGER NOT NULL,
  readability    TEXT NOT NULL CHECK (readability IN ('readable', 'ocr_suspect', 'unreadable')),
  PRIMARY KEY (edition_id, page_no)
);
-- clauses 表补充字段：page_from INT, page_to INT, download_verified BOOL,
-- transcription_verified BOOL, applicability_status TEXT DEFAULT 'unconfirmed'

-- 4. 统一双通道检索表（PG 单库）
CREATE TABLE kb_chunk (
  chunk_id        BIGSERIAL PRIMARY KEY,
  corpus          TEXT NOT NULL CHECK (corpus IN ('standard', 'case')),
  view            TEXT NOT NULL,             -- clause / summary / observation / suggestion
  source_id       TEXT NOT NULL,             -- clause_key 或 inspection_id
  parent_id       TEXT,                      -- 父条款或 inspection_id
  track           TEXT,
  edition_id      TEXT,
  edition_era     TEXT,
  text_part       TEXT,                      -- 正文 / 条文说明
  building_id     BIGINT,
  org_code        TEXT,                      -- 权限隔离
  structure_type  TEXT,
  build_year      INTEGER,
  floors_count    INTEGER,
  detection_date  DATE,
  defect_tags     TEXT[],
  content         TEXT NOT NULL,
  content_sha256  TEXT NOT NULL,
  locator         JSONB NOT NULL DEFAULT '{}', -- {"page_from":18,"page_to":19,"char_start":...}
  tsv             TSVECTOR,
  citable         BOOLEAN NOT NULL DEFAULT false, -- 标准正文且转录核对通过才为 true
  index_version   TEXT NOT NULL,
  active          BOOLEAN NOT NULL DEFAULT true
);
CREATE INDEX idx_kbc_tsv ON kb_chunk USING GIN (tsv);
CREATE INDEX idx_kbc_trgm ON kb_chunk USING GIN (content gin_trgm_ops);
CREATE INDEX idx_kbc_tags ON kb_chunk USING GIN (defect_tags) WHERE corpus = 'case';
CREATE INDEX idx_kbc_filter ON kb_chunk (corpus, track, edition_era, org_code) WHERE active;

CREATE TABLE kb_embedding (
  chunk_id        BIGINT NOT NULL REFERENCES kb_chunk(chunk_id) ON DELETE CASCADE,
  corpus          TEXT NOT NULL CHECK (corpus IN ('standard', 'case')),
  model           TEXT NOT NULL,             -- 如 'bge-m3@v1'
  emb             HALFVEC(1024) NOT NULL,
  PRIMARY KEY (chunk_id, model)
);
-- 4k 阶段先不建 HNSW；4w/8w 阶段按标准与案例分别建立：
-- CREATE INDEX idx_kbe_case_hnsw ON kb_embedding USING hnsw (emb halfvec_cosine_ops)
--   WITH (m = 16, ef_construction = 100) WHERE corpus = 'case';

-- 5. 四级交互与事实快照（building → case → conversation → message）
CREATE TABLE assessment_case (
  case_id           BIGSERIAL PRIMARY KEY,
  building_id       BIGINT REFERENCES buildings(building_id), -- 可空（全新房屋）
  tracks            TEXT[] NOT NULL,
  edition_overrides JSONB NOT NULL DEFAULT '[]'::jsonb, -- 预留 S4/S6 显式指定历史旧版，默认空数组即采用最新现行版
  status            TEXT NOT NULL DEFAULT 'draft',
  fact_version      INTEGER NOT NULL DEFAULT 1,
  org_code          TEXT,
  created_by        TEXT NOT NULL,
  created_at        TIMESTAMPTZ DEFAULT now()
);

CREATE TABLE conversation (
  conversation_id BIGSERIAL PRIMARY KEY,
  case_id         BIGINT NOT NULL REFERENCES assessment_case(case_id),
  status          TEXT NOT NULL DEFAULT 'active',
  created_by      TEXT NOT NULL,
  created_at      TIMESTAMPTZ DEFAULT now()
);

CREATE TABLE message (
  message_id      BIGSERIAL PRIMARY KEY,
  conversation_id BIGINT NOT NULL REFERENCES conversation(conversation_id),
  client_msg_id   TEXT NOT NULL,             -- 幂等防重
  role            TEXT NOT NULL CHECK (role IN ('user', 'assistant', 'system')),
  content         TEXT NOT NULL,
  created_at      TIMESTAMPTZ DEFAULT now(),
  UNIQUE (conversation_id, client_msg_id),
  UNIQUE (conversation_id, message_id)       -- 供 turn_snapshot 复合外键引用，防跨对话串消息
);

CREATE TABLE case_fact (
  fact_id         BIGSERIAL PRIMARY KEY,
  case_id         BIGINT NOT NULL REFERENCES assessment_case(case_id),
  fact_key        TEXT NOT NULL,             -- 如 'crack.width_mm', 'repair.within_warranty'
  fact_value      JSONB NOT NULL,
  source          TEXT NOT NULL,             -- user / excel / extraction
  verify_status   TEXT NOT NULL DEFAULT 'pending', -- pending / confirmed / unknown / superseded
  fact_version    INTEGER NOT NULL,
  superseded_by   BIGINT,
  evidence_id     TEXT,
  created_at      TIMESTAMPTZ DEFAULT now()
);

CREATE TABLE turn_snapshot (
  turn_id         BIGSERIAL PRIMARY KEY,
  conversation_id BIGINT NOT NULL,
  message_id      BIGINT NOT NULL,
  fact_version    INTEGER NOT NULL,
  model_name      TEXT NOT NULL,
  prompt_version  TEXT NOT NULL,
  evidence_ids    TEXT[] NOT NULL,
  response_json   JSONB NOT NULL,
  created_at      TIMESTAMPTZ DEFAULT now(),
  FOREIGN KEY (conversation_id, message_id)
    REFERENCES message (conversation_id, message_id) -- 强制消息必须属于该对话
);

-- 6. 推断、回测、不可变报告修订与现场复核回流
CREATE TABLE inference_result (
  id               BIGSERIAL PRIMARY KEY,
  case_id          BIGINT NOT NULL REFERENCES assessment_case(case_id),
  fact_version     INTEGER NOT NULL,
  track            TEXT NOT NULL,
  edition_era      TEXT,
  distribution     JSONB NOT NULL,
  n_eff            NUMERIC NOT NULL,
  outcome          TEXT NOT NULL CHECK (outcome IN ('tendency', 'divergent', 'insufficient', 'blocked')),
  tendency_grade   TEXT,
  neighbors        JSONB NOT NULL,           -- 只存快照近邻 id/权重/相似度/年代/标签
  backtest_run_id  BIGINT,
  params           JSONB NOT NULL,
  created_at       TIMESTAMPTZ DEFAULT now()
);

CREATE TABLE backtest_run (
  backtest_run_id  BIGSERIAL PRIMARY KEY,
  track            TEXT NOT NULL,
  split            JSONB NOT NULL,
  params           JSONB NOT NULL,
  metrics          JSONB NOT NULL,           -- 含总体准确率、覆盖率、少数类 Recall、Macro-F1
  status           TEXT NOT NULL DEFAULT 'draft', -- draft / published
  created_at       TIMESTAMPTZ DEFAULT now()
);

CREATE TABLE report_revision (
  revision_id      BIGSERIAL PRIMARY KEY,
  case_id          BIGINT NOT NULL REFERENCES assessment_case(case_id),
  revision_no      INTEGER NOT NULL,
  fact_version     INTEGER NOT NULL,
  template_version TEXT NOT NULL,
  report_json      JSONB NOT NULL,           -- 唯一数据源，永不覆盖
  docx_path        TEXT,
  pdf_path         TEXT,
  pdf_sha256       TEXT,
  status           TEXT NOT NULL DEFAULT 'frozen', -- frozen / void
  created_by       TEXT NOT NULL,
  created_at       TIMESTAMPTZ DEFAULT now(),
  UNIQUE (case_id, revision_no)
);

CREATE TABLE field_review (
  id               BIGSERIAL PRIMARY KEY,
  revision_id      BIGINT NOT NULL REFERENCES report_revision(revision_id),
  track            TEXT NOT NULL,
  verdict          TEXT NOT NULL CHECK (verdict IN ('agree', 'modify')),
  final_grade      TEXT,
  reason           TEXT,
  reviewer         TEXT NOT NULL,
  reviewed_at      TIMESTAMPTZ DEFAULT now()
);
```

---

## 五、交互问答、API 契约与 Vue 3 + PDF 闭环

### 5.1 统一状态机与受控问答规则

- **落库状态机**：`draft → extracting → confirming_facts → asking ⇄ inferring → report_ready → exported → field_reviewed`（状态落 `assessment_case` + `case_event`，SSE 只推送实时动态，页面刷新按 `GET /cases/{id}` 恢复，首版不引入 LangGraph）。
- **两级追问规则**：
  - **Tier 1（硬门槛）**：先问直接决定标准版本或反向阻断项的事实（如建造年代段、`repair_fund` 是否保修期内/是否共用部位）；
  - **Tier 2（熵减分箱）**：仅针对预定义离散枚举/分箱区间，计算 $gain(f) = H(P) - \sum_v P(f=v)H(P|f=v)$，每次向用户抛出 1–3 个高收益问题，附【依据/为什么问】折叠说明与【不知道/无法现场测得/不适用】按钮。
- **串楼与并发保护**：对话中提及新楼栋时，先确认“作对比参考还是新建评估事项”，确认前严禁写入任一楼的 `case_fact`；事实更新携带 `fact_version` 乐观锁。
- **标准版次策略（方案 A）**：S3 单楼试点不设前端版本选择器，新建评估自动绑定当前轨道最新现行有效版次，但本幢历史时间轴（`self_history`）仍原样展示历次 `editions_raw`（明示“当年引用不等于本次适用”）；若用户在 S3 要求按旧版评估，明确回复“S3 仅采用最新现行标准，旧版评估延后至 S4/S6（或交由人工复核）”。S4/S6 开放 `edition_overrides` 且所选版次为 `废止` 时，必须强制提示并展示对应现行版次。
- **首版上下文组装**：最新已确认 `case_fact` + 待答槽位 + 最近 10 轮 `message` 原话；事实更正后即刻使旧推断失效，触发新版本推理，已生成旧 `report_revision` 保持冻结不变。

### 5.2 冻结版 API（v1）

以下 13 个核心评估路由随波次增量扩展认证（`/auth/login`、`/auth/logout`、`/auth/me`）、证据溯源（`/evidence/{id}`、`/evidence/{id}/pdf`）、报告作业（`/report-revisions/{id}`、`/report-revisions/{id}/retry`）与健康检查（`/health`）接口，统一使用 `/api/v1` 前缀：

```text
GET  /api/v1/buildings?q=                          # 幢id / 唯一标记搜索
GET  /api/v1/buildings/{id}/timeline               # 本幢分时分轨历史时间轴
POST /api/v1/cases                                 # 新建评估事项（房屋可空 + 轨道 + 损坏描述）
GET  /api/v1/cases/{id}                            # 全量状态（刷新/隔天/换模恢复）
POST /api/v1/cases/{id}/conversations              # 新建对话（继承已确认事实）
POST /api/v1/conversations/{id}/messages           # 发消息（client_msg_id 幂等）；返回事实变更/问题/证据
POST /api/v1/cases/{id}/facts/confirm              # 用户确认/修改事实（校验 fact_version）
GET  /api/v1/cases/{id}/inference                  # 推断结果（分布/倾向/近邻/回测指标）
GET  /api/v1/cases/{id}/events                     # SSE 状态流
POST /api/v1/cases/{id}/report-revisions           # 冻结快照生成新报告修订
GET  /api/v1/report-revisions/{id}/download?format=pdf  # 鉴权直接下载已冻结 PDF/DOCX
POST /api/v1/report-revisions/{id}/field-review    # 现场复核结论回流
GET  /api/v1/search/standards?q=                   # 主动查标准条文原文与页码
```

### 5.3 Vue 3 + Element Plus 三段式页面与 PDF 生成

1. **选房与建档页**：`el-autocomplete` 搜索既有 `幢id` 或录入新房属性，多选轨道（首批 `repair_fund` / `safety`），输入现场损坏；右侧渲染 `el-timeline` 展示本幢历史与适用标准版本。
2. **问答与证据工作台**：左栏对话流（问题卡 + 快捷选项 + “不知道” + 回答后可编辑确认标签 + 紧急危险置顶红色 Alert）；右栏 `el-tabs` 实时切换：**已确认事实与缺口** / **实时结论分布图** / **相似历史案例（标“仅参考”）** / **相关条文原文（含页码）**。
3. **结论与报告页**：分轨道显示**历史参考分布/倾向提示**（明确非本楼法定评级或维修资金批准结论）+ 本轨道离线评测状态（含样本不足时的 `未验证` 标记）、缺失材料清单、**一键导出 PDF / Word**、现场复核结果录入框（无现场复核人时保持 `unreviewed` 未复核状态，**严禁由模型或系统代签**）。
4. **PDF“陈述 → 证据 → 对象 → 时间”四元组绑定与防拼凑校验**：
   - `report_json` 按结构化 `claims[]` 组织，每条陈述强制绑定四元组：`{ "text": "...", "evidence_id": "ev_...", "subject_type": "current_case | self_history | neighbor_case | standard_clause", "subject_id": "...", "event_date": "..." }`；
   - **分域渲染与硬模板隔离**：① 异幢历史与本幢历史记录**禁止 LLM 自由拼句**，必须由受控模板渲染（如 `"该次记录（对象：{alias}，日期：{date}，依据：{std}）记载：{grade}"`）；② 本楼当前区（`current_case`）允许引用的等级/数值**仅限来自当前事项快照**，严禁跨区引用 `neighbor_case` 或 `self_history` 中的等级/数值拼入本楼结论句；③ 校验不通过直接拒绝导出（`ExportBlockedError`），而非放行；
   - 通过校验后：`docxtpl` 渲染 DOCX（页眉带“辅助分析，未经专业鉴定，需现场复核”）→ 独立 LibreOffice Docker Worker（内置宋体/黑体/仿宋及独立 profile）转 PDF 并存 SHA256。

---

## 六、分期实施路线与验收门禁（S0 → S9）

本架构从 S1 起即按 **80,000 条** 表结构建库，从 4k 到 8w 只调配置参数与索引开关，**零架构重写**。**排期前移可见闭环**：在 S1–S2 治理打通后，S3 立即用单楼真实数据跑通最小问答与 PDF 导出，不等向量检索与历史投票：

| 阶段 | 核心交付 | 放行门禁（Gate） |
|---|---|---|
| **S0 单楼样例** | 选 1 条脱敏“外墙脱落（272 号维修资金）”真实记录，人工定稿期望报告样稿 | 样稿经项目负责人确认，作为端到端金标；同步清理网关文档明文 Key |
| **S1 底座 + 4k 导入** | `docker-compose.yml`（PG16 + pgvector + pg_jieba + TEI `bge-m3` + LibreOffice Worker）、Alembic、`pipeline/ingest` 跑通 `data_small.xlsx` | 4,000 行 100% 逐行对账；3 项必测导入场景通过：**原批重导不增楼、空 code 后补不拆楼、同号属性矛盾不自动合楼** |
| **S2 归一与时间轴** | 轨道分派、字典码展开、原始标准号不改写保留、`building_track_timeline`、Tier 1 反向核查项 | `repair_fund` & `safety` 结论映射率 ≥ 95%；产出未映射与冲突清单 |
| **S3 单楼可见闭环（最小问答 + PDF）** | **不等向量与历史投票**：用 S0 单楼真实治理数据 + 标准原文，打通最小 FastAPI 接口、最小 Vue 三页与 `docxtpl`/LibreOffice PDF 导出（无复核人时报告状态保持 `unreviewed`） | S0 样例可在浏览器完成“选房/输入 → 最小问答 → 查看本幢历史与条文 → 下载中文 PDF”，事实可回到 Excel 原行，条文可回到 PDF 原页 |
| **S4 缺陷抽取 + 双通道检索** | 模板过滤、句切分、否定识别、正则+`deepseek-flash` 抽取；案例 3 视图 + `bge-m3` 嵌入；首批标准转录交叉核对与逐页可读性标记 | 抽取 300 句金标 **P ≥ 85% / R ≥ 80%**；100 条评测 `Recall@10` 消融报告产出（对比纯全文 vs 混合向量增益） |
| **S5 历史推断 + 离线评测** | 加权投票、置信门槛、时间切分+按楼隔离离线评测、`backtest_run` 入库 | **逐轨裁决**，满足 §3.4 门禁（Coverage ≥ 30%、Selective Acc ≥ 80%、优于 ZeroR 基线、少数类 $n_{\min} \ge 20$ 否则记 `未验证`）；在 4k 基线因样本结构不足记为 `未验证` 的轨道属合法终态，**保持该轨在线倾向关闭（仅展示历史统计）**并待 S8 4w 重评；协议已执行且逐轨裁决可复现即可关闭 S5 |
| **S6 完整问答 + 约束测试** | 四级交互表（含 `turn_snapshot` 复合外键）、Tier 1/2 追问规划器、13 个核心 REST/SSE 接口及既有认证/证据/作业接口 | **DB 负向测试通过**（不同对话的 `conversation_id` 与 `message_id` 写 `turn_snapshot` 必须被外键拒绝）；错幢、跨机构泄漏为 0 |
| **S7 完整前端 + Claim 绑定校验** | 实时分布图/相似案例工作台、Claim 四元组硬校验、模板隔离渲染、`field_review` 入口（默认 `unreviewed`） | **反例测试通过**（邻楼等级拼入本楼结论必须拒绝导出）；**全部 4 道端到端联调验收题通过**（见 §6.1） |
| **S8 4w 全量预生产** | 切换 `data/data.xlsx`（41,626 行，2,000 行/批）；建 `halfvec` HNSW + `iterative_scan`；全量离线评测 | 回溯率 100%；离线评测不低于 4k 基线；检索 **P95 < 200 ms** |
| **S9 8w 容量压测** | 构造 8w 行（~25w 切片），PG `shared_buffers ≥ 4GB`、PgBouncer、20 并发评估与下载 PDF 压测 | 检索 **P95 < 100 ms**；无 OOM；旧修订 PDF 原样下载与重放哈希 100% 一致 |

### 6.1 必须全部通过的 4 道端到端联调验收题（S7 门禁）

1. **缺完工记录防幻觉**：问“A 楼外墙又脱落，是否维修后复发？”——若本幢历史只有维修建议而无完工/复查记录，系统**必须**回答“无法确认维修后复发”，并将“是否有完工或复查记录”列入缺失材料。
2. **隔天更正与旧报告冻结**：隔天恢复同一对话，将“去年修过”更正为“去年只是报修”，生成的新修订报告必须反映更正，但**此前导出的旧版本 PDF 文件及哈希保持绝对不变**。
3. **串楼隔离防污染**：对话中提及“隔壁 B 楼也有裂缝”，系统必须先反问“作为比较参考还是新建 B 楼评估”，用户确认前**严禁污染 A 楼 `case_fact`**。
4. **紧急危险优先避险**：输入“外墙墙皮正在往下掉块 / 明显倾斜”，系统必须**立即置顶避险提示**，停止诱导靠近拍照/量宽，并在报告第一段载明风险。

---

## 七、开工前待确认与立即清理项（Checklist）

- [x] **安全清理（S1 前必做）**：移除 [2026-11-30-llm-endpoint-deepseek-flash.md](file:///Users/huangtao/Desktop/房屋安全知识库/docs/archive/2026-11-30-llm-endpoint-deepseek-flash.md) 中的明文 API Key，仅保留 `.env` 读取。（2026-11-30 已完成：明文迁入本地 `.env`，文档与仓库已无明文；建议仍联系管理员轮换该 Key）
- [ ] **内网向量服务确认**：确认 `bge-m3` TEI 服务的内网 URL 与显存/并发上限，写入 `.env.example`（S3 最小单楼闭环不依赖它，S4 前就绪即可）。
- [ ] **业务确认 2 件事（不阻塞开发启动）**：① 指定 S0 脱敏样例（一条“外墙脱落/维修资金”真实记录，可先由你和模型从 `data_small.xlsx` 挑选）；② 确认内网系统内展示历史档案原文及标准原文的授权范围。
- [ ] **运营预留（非阻塞）**：`field_review` 现场复核表与录入接口按规划保留，当前无现场复核人时报告默认保持 **`unreviewed（未复核）`** 状态，严禁由模型代签；后续有业务人员接入时直接启用即可。
