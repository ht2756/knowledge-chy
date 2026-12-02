# 第一波次开发文档：S0 单楼金标、S1 数据库底座、S2 四千条治理与时间轴

版本：GPT 6.2astra（依 Master Plan 交叉 Review 增补冻结版），2026-11-30。总纲：[Master Plan](2026-11-30-master-plan.md) §2、§4、§6、§7。

状态：已完成并全部放行（2026-11-30）。G0 金标已由项目负责人签认（`approved`）且确认继续沿用本地 `.env` 现有密钥；G1 4,000 行导入对账与 G2 双轨治理及时间轴均已通过验收（详见 [wave01-gate-report.md](wave01-gate-report.md)，Review P1/P2 已通过 `0002_wave01_review_fixes.py` 闭环）。

> **0002 与 R0 后契约修订（以现行代码为准）：**
> 1. `buildings` 唯一约束已修订为 `uq_buildings_ns_zhuang_code UNIQUE NULLS NOT DISTINCT (source_namespace, zhuang_id, unique_code)`，四步匹配的 Step 1/Step 2/Step 3 均按 `source_namespace` 隔离；`exact_hit_attr_conflict` 返回 `building_id=NULL` 且状态为 `pending_review`（不入时间轴）。
> 2. `inspection_source` 唯一键已修订为 `UNIQUE (inspection_id, raw_id)` 配合 `(source_namespace, source_record_id)` 普通索引，支持跨文件同事件多出处溯源。
> 3. 正式发布 `govern` 现须显式传入 `--publish-mode incremental|full` 与 `--source-manifest <manifest.json>`（试算 `--allow-below-threshold` 除外），且每次正式发布会把同 `source_namespace` 下此前 `'published'` 的 `governance_publish` 记录置为 `'superseded'`。
> 4. `tier1_checklist.yaml` 中 272 号第 2.3 条为紧急通道（`blocks_positive_tendency: false`），第 1.2 条“或第三方”标注为业务延伸解释。

## 1. 范围与交付顺序

从空 PostgreSQL 数据库导入 `data/data_small.xlsx`，按授权机构、楼幢、轨道查询历史时间轴。每条事件可追溯到 Excel 原行，每个未能归一的值可解释。执行顺序为 G0 签认 → G1 对账 → G2 映射与时间轴验收。

只使用 4,000 行样本；不导入全量，不开发模型推断、向量检索、前端、在线问答或 PDF 服务。S0 的期望报告是测试样稿，不是提前开发报告系统。G2 放行前不编写下一波次开发文档。

**工程分层约束（对齐总纲 §2.2）：** `core/tracks/` 保持纯 Python（零 FastAPI / SQLAlchemy 依赖）；`pipeline/ingest/` 使用 Typer CLI 封装；测试按 `tests/wave01/`（含 `unit` / `golden`）组织。

## 2. S0：单楼金标

样例 `S0-外墙-001` 位于 `data/data_small.xlsx` 的 `Sheet1` 第 9 行。生成测试夹具时登记文件 SHA-256、工作表及原始行列。对外使用“A 楼”，不得暴露真实幢 ID、地址、人员和机构编码。

| 原格 | 已核对内容 | 允许表达的含义 |
|---|---|---|
| K9 | `2023-11-16` | 历史检测日期，不是新损坏的发生日期 |
| AD9 | 外墙饰面砖使用时间已达 20 年；多处脱落、破损，且多处起鼓、开裂，有脱落危险，存在安全隐患 | 该次记录的观察，不证明今天的现场情况 |
| H9 | 《北京市住宅专项维修资金使用审核标准》(京建发【2010】272号) | 保存原格写法；当时引用不等于本次适用 |
| AH9 | 使用时间超 5 年质量保修期；管理单位曾临时修补但未消除隐患；引用 272 号第 4.5.1 条及第 4.5.3 条 | 仅反映 2023 年审核时引用条款与理由，不代表本次已核对现场仍适用 |
| AO9 / W9 | 质量保修期限 `5` 年；房屋历史状况 `多次局部维修` | 历史台账字段，**“多次局部维修”不等于本次损坏已完工验收** |
| AF9 / C9 | `符合维修条件`；处理建议：建议对该房屋外墙饰面砖进行修复或重做 | 该次记录的结论与建议，**不是本次资格或已完工证明** |

| 验收题 | 输入 | 期望报告样稿（同步对齐 S3 最小报告结构） |
|---|---|---|
| S0-A：历史回放 | 询问 2023 年的记录，提供上述原格 | 1) 历史事实：`2023-11-16` 记录外墙饰面砖多处脱落、起鼓、开裂，历史状况记载“多次局部维修”，引用京建发〔2010〕272号（含第 4.5.1、4.5.3 条）与 5 年保修期，该次记录结论为“符合维修条件”、建议修复或重做；2) 每项陈述分别绑定来源格与日期，并标明“仅历史记录”。 |
| S0-B：新事项缺证 | 模拟“现在又脱落，是修后复发吗？”只提供历史记录，无完工、复查和同部位证据 | 1) 风险边界：“历史记录（含‘多次局部维修’与修复建议）不能证明维修已完成。缺少完工验收或复查材料，也未确认两次是否为同一部位，无法判断是否修后复发或本次是否符合维修条件。”严禁把 AF9 作为本次答案；2) 缺失材料清单：完工/验收记录、复查记录、同部位与当前现场核实（另预留“是否正在掉块”紧急避险提示位）。 |

**G0 放行：** 负责人确认上述两类输出及样稿四段骨架（历史事实回放 / 风险与缺证判断 / 依据条文定位 / 建议与免责边界）可作为产品验收预期，登记夹具版本和签认日期。该签认不代表专业鉴定。未签认保持 `pending`。总纲 §7 已记录明文密钥迁入 `.env`，S1 启动前仅需确认：1) 历史暴露密钥是否已完成轮换与旧值失效验证（验收记录不含密钥）；2) `.env.example` 补齐 `DATABASE_URL` 等 S1 基础环境变量。

## 3. S1：数据库底座与幂等导入

开发顺序：Compose 环境（`.env.example` 对齐）及 Alembic 迁移 → Excel 只读预检 → 房屋身份解析 → 业务记录写入 → 全批对账、重复导入及失败恢复。

**容器与扩展策略（对齐总纲 §2.2、§6）：** `docker-compose.yml` 保留 PG16（`pgvector` + 冻结中文分词扩展 **`pg_jieba`**）、TEI（`bge-m3`）与 LibreOffice Worker 服务定义；通过 Compose `profiles` 将 `tei` 与 `report-worker` 设为可选按需启动（默认 `docker compose up -d db` 即可完成 S1–S2 全部验证），本阶段导入不得依赖 GPU 或报告 Worker 在线。实际启用的服务分别记录健康检查结果。

### 3.1 S1/S2 冻结表结构补充（对齐总纲 §4.2 与设计 v1.1）

为消除总纲与 v1.1 设计之间的字段缺口，本波次在 v1.1 基础表上冻结以下增量契约（其余未列字段沿用 v1.1 与总纲 §4.2）：

| 表名 | 冻结结构与实现契约 |
|---|---|
| `import_batch` | 在 v1.1 基础上增补 `source_namespace TEXT NOT NULL`、`mapping_version TEXT`、`status TEXT NOT NULL`（`loading/reconciled/governed/failed`）、`error_count INT NOT NULL DEFAULT 0`；幂等唯一键调整为 `UNIQUE (source_namespace, source_sha256, COALESCE(mapping_version, ''))`（或按导入/治理两段记录版本）。同来源、同文件成功重跑返回已有批次结果。 |
| `raw_rows` | 唯一键 `(batch_id, sheet_name, row_no)`。`payload JSONB` 改为**按列序号保留数组/索引对象**（如 `[{"col_idx":1,"col_letter":"A","header":"id","value":...}, ...]`），确保第 63 列（`BK`）与第 65 列（`BM`）两个同名 `房屋综合安全鉴定名称` 绝不相互覆盖；同步记录 `reconcile_status TEXT NOT NULL DEFAULT 'pending'`（`linked / pending_review / rejected`）、`reconcile_reason TEXT` 与 `conflict_id BIGINT`。治理不得回写原值。 |
| `buildings`、`building_conflict_queue` | 内部 `building_id` 与业务标识分开。保留总纲 `uq_buildings_zhuang_code UNIQUE NULLS NOT DISTINCT (zhuang_id, unique_code)`，但不将其用作匹配算法；身份歧义或属性矛盾写入 `building_conflict_queue`（关联 `raw_id`）。 |
| `inspections`、`inspection_source`、`inspection_revision` | `inspections` 使用内部 `inspection_id TEXT PRIMARY KEY`（同来源首次写入可沿用 `{source_namespace}:{source_record_id}` 或独立稳定 ID），允许 `building_id BIGINT NULL`（**当原行落入待核对队列时，`building_id = NULL` 且标 `reconcile_status = 'pending_review'`，不得写入 `building_track_timeline`**）。新增：`inspection_source (source_namespace, source_record_id, inspection_id, raw_id, UNIQUE(source_namespace, source_record_id))` 挂载多文件来源关联；`inspection_revision (inspection_id, batch_id, content_sha256, diff_summary, created_at)` 记录同源同 ID 内容变更，保证旧记录可追溯。 |
| 对账与事务边界 | 一条原行仅有一个最终处理状态：`linked`（已关联）、`pending_review`（待核对）、`rejected`（拒绝）。`load` 仅在单事务/断点幂等下写入 `import_batch` + `raw_rows`；`reconcile` 按批次解析写入 `buildings`/`inspections` 及异常清单；`govern` 生成指定 `mapping_version` 的治理结果并原子切换发布版本。中断再恢复与一次完整导入结果一致，查询侧始终只读已发布视图、不见半成品。 |

### 3.2 房屋身份解析与双向空码补全规则（对齐总纲 §4.1）

1. **核心属性与容差：** 本波次核心属性为 `structure_type`（结构类型）、`build_year`（建造年代，归一后精确一致）、`floors_count`（层数，归一后精确一致）。**任一方为 `NULL` 视为“兼容可补全”，不判为属性冲突**；仅双方均非 `NULL` 且不一致时判为 `attr_mismatch`。
2. **四步匹配与双向兼容：**
   - **精确命中 `(A, X)`**：库中已有 `(A, X)` → 复用 `building_id`；核心属性矛盾则写入 `building_attribute_history` 并记入冲突队列/标记，不覆盖主档。
   - **空码后补 `(A, NULL) → (A, X)`**：新行带 `(A, X)`，库中无 `(A, X)` 且在同 `source_namespace` 下仅存在唯一 `(A, NULL)` 候选、核心属性兼容 → 原地把 `(A, NULL)` 补全为 `(A, X)` 并写 `building_attribute_history` 留痕；多候选或属性矛盾入 `building_conflict_queue`。
   - **无码归属 `(A, NULL)`（含逆序到达与同批多空码）**：新行无 `unique_code`，若库中 `zhuang_id = A` 仅存在唯一实体（无论已有实体是 `(A, X)` 还是 `(A, NULL)`）且核心属性兼容 → 归入该 `building_id` 并可原地补全缺失核心属性；若 `A` 下已有多个不同 `unique_code` 实体或属性矛盾 → 入 `building_conflict_queue`，严禁自动合楼。
3. **口径说明：** `3,557` 是样本中不同原始 `幢id` 的数量，不是必须凑齐的实体数（实测有 33 个 `幢id` 同时包含空与非空 `唯一标记code`）。

**预检基线：** 4,000 行、78 列、4,000 个不同源 `id`、3,557 个不同 `幢id`；`房屋检测日期` 空 590 条、`主要损坏描述` 空 597 条、`唯一标记code` 空 569 条、`机构编码` 空 744 条；第 63 列（`BK`）与第 65 列（`BM`）表头同为 `房屋综合安全鉴定名称`。遇到差异，先比对文件哈希、工作表和表头顺序，不修改源文件来满足基线。

**G1 放行：** 验证 `4,000 = 已关联行 + 待核对行 + 拒绝行`，所有行可回溯、无无故拒绝。第二次导入新增事件和楼幢均为零。单测覆盖空 code 后补、先 `(A, X)` 后 `(A, NULL)` 逆序归属、多 `(A, NULL)` 属性冲突入队、同名列（`BK`/`BM`）不覆盖；中断批次再恢复，结果与一次完整导入一致，查询侧不见半成品。未通过不得发布正式时间轴。

## 4. S2：分轨治理、标准归一与时间轴

| 工作项 | 实现要求 | 反例与停止条件 |
|---|---|---|
| 标准底座初始化 | 先入库 `standards`、`standard_edition`、`standard_aliases`、`standard_page_audit`（空台账结构），并为首批 5 部已落盘核心标准（`京建发〔2010〕272号`、`DB11/ 637-2015`、`DB11/T 637-2024`、`GB 50292-2015`、`GB 55021-2021`，及样本出现的 `DB11/T 637-2009`）填充 `track_standard_rule` 种子（含 `valid_from/valid_to/source_note`），满足 `inspection_standards` 外键要求。 | 尚未人工/交叉核对原文的标准版次，`review_status` 保持 `pending`，禁止假标 `verified`。 |
| 轨道分派 | 首批 `repair_fund`、`safety`。分开保存项目类型、鉴定类型、历史依据及分派理由，用版本化映射表分派；有证据时允许多轨。`repair_fund` 覆盖依据含 `272号` 或明确维修资金审核口径的记录；`safety` 覆盖 `房屋鉴定类型名称 = '安全性'` 及引用 `DB11/T 637` / `GB 50292` / `GB 55021` 且携带 `安全性 (Asu..Dsu)` 结论的记录。 | “专项维修”不是完工证据，也不能单独证明适用 272 号。证据不足记 `unmapped`。 |
| 结论映射 | 保存 `grade_raw`、轨道内 `grade_code`、**源列（`source_column`）**、版本和映射状态。`safety` 仅映射 `安全性` 体系（`Asu/Bsu/Csu/Dsu` 及对应安全性 A/B/C/D 级表述，优先取自 `房屋安全鉴定结论名称` 及安全性语境下的 `鉴定结论-鉴定结论名称`）；`抗震 (Ase..Dse)`、`综合安全性 (Aeu..Deu，BK列)`、`危房 (A..D，BR列)` 与 `维修条件` 各自独立标识，**严禁跨体系互换或混入 `safety` 映射结果**。 | 矛盾记 `conflict`，空值记 `missing`，非等级占位文本（如“详见鉴定结论内容”）记 `unmapped` 且保留在分母中，不补造结论。 |
| 标准归一 | `inspection_standards` 保存多值原文（按 `《》`/逗号切分）和各自候选版本；`building_track_timeline.editions_raw` 保留原始数组写法，绝不改写标准号或自动补 `/T`。 | 缺日期、版次或可核依据时，`edition_matches_matrix` 置 `NULL`；历史引用不确认新案适用性。 |
| Tier 1 核查项 | 交付 `core/tracks/tier1_checklist.yaml`（并可同步入库/配置校验），将 `272号` 反向排除项（第 1.2 条使用不当责任、第 2.1/2.2 条保修期与共用部位、第 2.3 条紧急情况）及 `safety` 基础门槛（建造年代段、承重构件/明显危险）分别绑定原文定位（标准号、条款号、页码）和核对状态。本阶段交付清单，不实现追问引擎。 | 未核原文或事实未知，不作为已成立的排除条件，也不据此反推符合。 |
| 机构权限与 `NULL` 隔离 | 时间轴查询以 **`inspections.org_code`** 为权限边界（实测同一 `幢id` 可能由多家机构检测，禁止用 `buildings.org_code` 越权或覆盖）。实测 744 条 `org_code IS NULL` 记录标记为 `org_scope = 'unassigned'`：普通机构账号仅查 `inspections.org_code = :caller_org`，**不得看见其它机构及 `unassigned` 记录**；仅显式审计/全量角色可查 `unassigned`。 | 不允许在机构参数缺失或为 `NULL` 时放开全表查询。 |
| `building_track_timeline` | `(building_id, track, inspection_id)` 唯一，按授权机构、幢、轨道查询。已知日期排序，同日按稳定 ID 排序；未知日期单独展示。本阶段 `defect_tags` 置 `'{}'`（待 S4 抽取回填），`suggestion` 可同步填充 `repair_suggestions.suggestion`。 | 不以创建时间补检测日期。建议、完工和复查分开；待解身份（`building_id IS NULL`）和异幢事件不挂入本幢。 |

**映射率口径：** 两轨道分别统计。分母为该轨道历史结论非空且需映射的不同 `inspection_id` 数（含自由文本占位句等未映射项，不靠剔除分母刷指标）；分子为其中唯一、无冲突映射成功数。各自须 ≥95%，不得合并平均。同步公布未分派、缺失、冲突数量及分母；分母为零记“不可验收”。验收时对照原行抽查排除项，避免靠少分派提高指标。

**G2 放行：** 从 A 楼时间轴回查 S0 全部核对原格（`K9/AD9/H9/AH9/AO9/W9/AF9/C9`）；验证缺日期不造时间、同楼多次检测不覆盖、跨机构与 `unassigned` 越权访问被拒、冲突可定位。同一批次和映射版本重建两次，业务键与内容一致。失败则保留前一已放行治理版本，不覆盖原始层。

## 5. 执行交接与放行记录

以下为拟实现的命令契约，从项目根目录运行；不表示仓库已有这些命令。代码分别落在 `migrations/`、`core/tracks/`、`pipeline/ingest/` 和 `tests/wave01/`。`<batch_id>` 取首次导入的实际返回值。

```bash
docker compose up -d db
alembic upgrade head
python -m pipeline.ingest load data/data_small.xlsx --source legacy --dry-run
python -m pipeline.ingest load data/data_small.xlsx --source legacy
python -m pipeline.ingest reconcile --batch <batch_id>
python -m pipeline.ingest govern --batch <batch_id> --publish-mode full --source-manifest <manifest.json> --mapping-version wave01-v1
python -m pipeline.ingest timeline --case-fixture S0-外墙-001 --track repair_fund --org 01029
pytest -q tests/wave01
```

| 门禁 | 必须留存的验收证据 | 当前状态 |
|---|---|---|
| G0 | 脱敏夹具（含第 9 行全部关键格）、文件指纹、两类期望结果及样稿骨架、负责人签认；S1 前另记录密钥轮换核验与 `.env.example` 补齐 | 已放行（`2026-11-30` `project_owner` 签认 `approved`，确认不轮换密钥、继续使用本地 `.env`；`.env.example` 已补齐，见 [s0_fixture.json](../tests/wave01/golden/s0_fixture.json)） |
| G1 | 迁移版本、Compose 健康检查记录、两次导入对账（`4,000 = linked + pending_review + rejected`）、中断恢复结果、双向空码/冲突与同名列单测 | 已放行（PG16 `0002_wave01_review_fixes` 健康；`batch_id=1`: `4000 = 3922 + 78 + 0`；重跑新增 `0`；`BK`/`BM` 与中断恢复单测全过，见 [wave01-gate-report.md](wave01-gate-report.md)） |
| G2 | 标准种子与 `Tier 1` 清单、映射版本、两轨道独立分子与分母、未映射与冲突清单、A 楼时间轴与原格定位、`org_code` 隔离（含 `unassigned`）与重建测试 | 已放行（`wave01-v1`：`repair_fund` `1181/1186=99.58%`、`safety` `1018/1068=95.32%`；`timeline_rows_written=2239`；`S0-外墙-001` 溯源 `K9..C9`；`org_code`/跨机构/`unassigned` 隔离及 `27/27` 测试通过，见 [wave01-gate-report.md](wave01-gate-report.md)） |

波次完成的标志：从一条脱敏时间轴可以回到确切原行，讲清历史材料证明了什么、没有证明什么，并在重复执行后得到同样结果。
