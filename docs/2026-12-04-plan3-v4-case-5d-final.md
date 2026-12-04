# Plan 3 (v4.0 最终执行稿)：五维案例、8 轴结论与双口径研判

- **文档版本**：v4.0-final（M1a 落地版）
- **日期**：2026-12-04
- **适用仓库**：`knowledge-chy`（迁移基线 `0011_standards_retrieval_v2`）
- **上位文档**：`docs/2026-12-04-plan3-v4.0-five-dim-case-redesign.md`（方案全文）、`docs/2026-12-04-plan3-v4.0-review.md`（复核记录）
- **本稿作用**：锁定 v4.0 复核后的 6 条最终修订，并作为 `0012` / `core/cases_5d/` / 后续 M1b–M4 的唯一口径依据。

## 0. 数据基线（不变）

| 数据集 | 行数 | 互斥分区 |
|---|---|---|
| `data/data_small.xlsx` 小样 | 4,000 | 失效 `304` / 空壳 `552` / 有效 `3,144` |
| `data/data.xlsx` 全量 | 41,626 | 有效 `31,631` / 独立幢 `23,475` |
| 容量压测 | 80,000 | 仅用于存储与索引性能基准 |

## 1. 六条最终修订（锁定，不再讨论）

1. **同日冲突分组键 = `detection_date`（K 列）**。87 组同日同幢冲突是按 `(幢id, 房屋检测日期)` 实测的；`effective_date = COALESCE(detection_end, detection_date)` 只用于「最新日期」排序与年份权重，**不得**作为同日冲突的分组键，否则结束日期不同的同日组会被拆开。
2. **`0012` 建完两个分语料 Partial HNSW 后 `DROP ix_kb_embedding_emb_hnsw`**。迁移顺序必须是「先建 `ix_kb_embedding_case_hnsw` / `ix_kb_embedding_standard_hnsw`，再删全局索引」，避免检索空窗；`downgrade()` 反向执行：先删两个 partial，再重建全局索引。
3. **抗震依据联合解析 `H ∪ T`**。`seismic` 轴的版次取「房屋安全鉴定依据名称（H）」与「房屋抗震鉴定依据（T）」的并集；T 命中已知版次时以 T 的版次主导该轴 freshness，否则回退到 H 的解析结果。行级 `inspections.standard_edition_ids` 同样取 `H ∪ T`。
4. **双口径显式输出 `现行 / 旧标 / 未知` 占比**。每个结论轴分别输出三档计数与占比；`unknown` **绝不并入 legacy**。抗震依据 T 在小样有效池缺失约 82%，该轴的 `unknown` 必须如实展示。
5. **`n_eff,new >= 5` 是检索态阈值，`30` 是全库厚度警示线**。二者语义不同：`5` 回答「现行版次样本是否足以支撑概率主判」；`30` 回答「全库样本是否厚到分布不是噪声」。全库不足 30 只触发警示，不单独降级主判。
6. **`content` 供索引，`display_content` 供展示溯源**。`content` 必须完成评级词剥离与纯指针句剥离后才进入向量/全文；`display_content` 保留原始切片，只在前端高亮与溯源时使用。LLM 只读 `content` + 结构化 grade，绝不读 `display_content`，避免评级词重新进入 prompt。

## 2. 分阶段迁移（不变）

| 阶段 | 动作 |
|---|---|
| 保留不动 | `import_batch`、`raw_rows`、`buildings`、`building_conflict_queue`、102 本标准表与 `corpus='standard'` 链路 |
| **`0012`（M1a）** | 原地扩展 `inspections`；新建 `inspection_conclusions` / `case_conflict_audit`；升级 `kb_chunk` 并切换分语料 HNSW；旧读路径与发布指针保持可读 |
| `0013`（M3 切换后） | 12 个读路径全部切到新模型并通过全回归后，旧双轨表统一 `RENAME` 为 `legacy_*` |

## 3. 入库安检门（互斥、按字段）

优先级严格如下，四区之和必须等于总行数：

1. `使用状态（AL） = 0` → `excluded_inactive`（含 38 条同时空壳者，优先归入失效）
2. 否则 `K + AD + AF` 三列全空 → `excluded_shell`（按**字段**判定，不按 `*_pingfang` 名称写死）
3. 可选开关 `exclude_returned_status3`（默认 `False`）且 `AL = 3` 且 `BO` 非空 → `excluded_returned`
4. 其余 → `active`

有效池中机构编码为空（581 条）允许入库：`org_code=NULL, org_scope='unassigned'`；全区视角可召回，单机构视角隔离。

## 4. 五维字段契约（编码列 vs 名称列，面积列不混用）

| 维度 | 字段 | Excel 列位 | 落库 |
|---|---|---|---|
| ① 房子画像 | 结构类型 | 码 `N` / 名 `O` | `structure_type`（归一化枚举） |
| | 建造年代 / 层数 | `P` / `I` | `build_year` / `build_year_era` / `floors_count` |
| | 建筑类别 / 历史状况 | 码 `Q` / 名 `R`；`W` | `building_category` / `history_status` |
| | **整幢建筑面积** | **`S`** | `building_area`（严禁与 `J` 混用） |
| | 使用性质 / 设计用途 | 码 `Y` / 名 `Z`；`AA` | `actual_use` / `design_use` |
| ② 鉴定类别 | 鉴定类型 slug | `AI` | `appraisal_slug` |
| | 鉴定类型 / 项目类型 | 码 `L` / 名 `M`；码 `AJ` / 名 `AK` | `appraisal_type` / `appraisal_name` / `project_type` |
| | **本次鉴定面积** | **`J`** | `appraisal_area`（归鉴定事件） |
| ③ 检测时间 | 开始 / 结束 | `K` / `BS` | `detection_date` / `detection_end`；`effective_date = COALESCE(end, start)` |
| ④ 规范依据 | 安全依据 / 抗震依据 | `H`（码 `G`）/ `T` | `basis_raw` / `seismic_basis_raw` / `standard_edition_ids` / `edition_era` |
| ⑤ 现场现状 | 检查检测及主要损坏 | `AD` | 唯一进入检索的主干；生成 `profile` + `observation` |
| 展示层（严禁检索） | 处理建议 / 结论解释 / 验算评级 | `C/D/E`、`AG/BI/BJ`、`AH` | 仅展示列，召回后回填，绝不进向量/全文 |

`BK` 与 `BM` 同名「房屋综合安全鉴定名称」：`BK` 是名称、`BM` 是编码，**必须按列位消歧**，不得按表头文本解析。

## 5. 8 轴结论与多值单元格

8 轴固定为：`safety` / `seismic` / `comprehensive` / `dangerous` / `repair_fund` / `repair_scope` / `safety_assessment` / `condition_grade`。

- **单格混装不同轴**：如 `Csu级、Dse级、Deu级` → 分别映射进 `safety=Csu`、`seismic=Dse`、`comprehensive=Deu`，三轴均为 `mapped`。
- **同轴多等级 / 跨来源矛盾**：如 `Bsu vs Csu`、BR=不适用但 AF 有危房等级 → 该轴 `status='conflict'`，`vote_eligible=false`，绝不参与投票。
- **定义性提及**：`对Asu级的规定` 等定义句不产生等级；`《标准名称》` 先剥离再审计。
- **同日冲突隔离**：治理完成后按 `(building_key, detection_date, axis)` 分组；同组 ≥2 条 `mapped` 且 `grade_code` 不一致 → 写 `case_conflict_audit`，并在 `inspection_conclusions` 上置 `conflict_group_id` 与 `vote_eligible=false`。同日但该轴一致者不受影响。
- **同楼一票**：同一 `building_key` 同一轴只计 1 票；优先级 `mapped+vote_eligible` → 现行版次 → 最新 `effective_date` → 最高检索相似度。

## 6. `0012_case_5d_upgrade.py` 交付契约

1. **`inspections` 原地扩列**（旧列 `status` / `has_conclusion` / `appraisal_type` / `appraisal_name` 零改动）：安检门 3 列、五维画像 11 列、类别/时间/依据 8 列、清洗/展示 7 列；索引 `(ingest_status, org_scope, org_code)`、`(zhuang_id, detection_date)`、`GIN(defect_tags)`。
2. **`case_conflict_audit`**：分组键使用 `detection_date`；`conflict_type` 仅 `same_day_axis_conflict` / `identity_conflict`；`review_status` 三态。
3. **`inspection_conclusions`**：主键 `(inspection_id, axis)`；`status` 四态；`edition_freshness` 三态；`vote_eligible` 默认 false；索引 `(axis, status, vote_eligible, edition_freshness, grade_code)`。
4. **松绑 `track` CHECK**：`backtest_run` / `case_inference_diagnostic` / `ai_crosscheck_run` / `field_review` 动态发现旧约束并替换为 8 轴 + `unified`；不硬编码匿名约束名。
5. **`kb_chunk`**：保留 `publish_id NOT NULL` 与 `wave03_index`；解除 `published_timeline_snapshot` 外键，改挂 `inspections(inspection_id) ON DELETE CASCADE`；新增 `org_scope/effective_date/detection_year/appraisal_slug/display_content`；case 分支允许 `view IN ('summary','observation','suggestion','profile')`、`track/building_id/org_code` 为空、`org_scope` 三态；standard 分支与 `0010/0011` 完全一致。
6. **分语料 HNSW**：两个 partial index（`WHERE corpus='case'/'standard'`，`m=16, ef_construction=64`，动态 `__VECTOR__.halfvec_cosine_ops`），建完后删全局索引。
7. **级联链完整**：`kb_embedding → kb_chunk` 外键同步改为 `ON DELETE CASCADE`；否则 `inspections → kb_chunk` 的级联会被 embedding 的 no-action 外键阻断。`downgrade()` 恢复为无级联的 0011 版本。
8. **标准检索必须显式限定 `b.corpus = 'standard'`**：`kb_chunk.corpus` 上的过滤谓词无法让 planner 推导出 `kb_embedding` 的 partial-index 条件；缺少该谓词时删全局 HNSW 会退化为 `kb_embedding_pkey` + sort。案例检索同理需带 `b.corpus = 'case'`。
9. **downgrade 的新 track 行处理**：恢复 0011 窄 CHECK 前，删除 `track NOT IN ('safety','repair_fund')` 的行（先删依赖 `backtest_run` 的 `inference_result` 行），与 kb_chunk 的“只删旧约束拒绝的行”策略一致；否则一条 `seismic` 回测行会让整个 downgrade 回滚。
10. **列位校验必须严格**：`validate_headers` 要求每个必填表头位于冻结列位；`cell_value`/`row_to_dict` 始终按 `ColumnSpec.index` 读取，接受“唯一表头漂移”会造成静默错列。

`downgrade()` 必须无损回到 `0011`：重建全局 HNSW、恢复 0010 版 `chk_kb_chunk_corpus_view` 与旧 `track` CHECK、恢复 `published_timeline_snapshot` 外键、删除新表和 `inspections` 新列。仅删除「旧约束本就拒绝」的行及其 embedding。

## 7. `core/cases_5d/` 模块边界

| 模块 | 职责 |
|---|---|
| `columns.py` | 冻结列位契约；区分 code/name；`S` vs `J`；`BK/BM` 按列位消歧；展示列清单 |
| `gates.py` | 互斥 `ingest_status`；优先级；四区求和断言 |
| `conclusions.py` | 8 轴严格隔离；单格多值；同轴冲突；`H ∪ T` 版次解析；`current/legacy/unknown`；双口径占比；`5/30` 样本护栏 |
| `chunker.py` | 14 条空壳防误杀；双清洗（`content` vs `display_content`）；语义切块 120–450 字；块首房子头；肯定态缺陷标签 |
| `profile.py` | 自然语言五维画像；严禁评级结论与处理建议 |

## 8. M1a 验收（全部满足才算完成）

| # | 验收项 | 门禁 |
|---|---|---|
| 1 | 迁移可逆 | `alembic upgrade 0012` → `downgrade 0011` → `upgrade 0012` 双向无损；public 与隔离 search_path 两种环境；embedding 级联与 track 回滚策略均覆盖 |
| 2 | 迁移对象 | 新表/新列/两个 partial HNSW 存在，全局 HNSW 已删；downgrade 后全部反向恢复 |
| 3 | 安检门/列位 | 304 / 552 / 3,144 互斥分区；`BK/BM`、`S/J`、`N/O`、`Q/R`、`L/M`、`AJ/AK` 不混用 |
| 4 | 8 轴隔离 | 47 个多值/多轴单元格样例；单格三轴分别映射；同轴冲突不投票；BR=不适用判 conflict |
| 5 | 版次双口径 | `H ∪ T`；`current/legacy/unknown` 显式占比；`unknown` 不并入旧标 |
| 6 | 清洗与切块 | 14 条防误杀；`content` 0 评级泄露、0 纯指针；`display_content` 原文完整；>450 字无超长、无 <120 碎尾 |
| 7 | 缺陷标签 | 否定句不产生假标签；查询文本同样做极性识别；`profile` 0 结论泄露 |
| 8 | 零回归 | 仓库既有全量测试相对基线无新增失败 |

## 9. 后续阶段（不变）

| 阶段 | 交付 | 关键门禁 |
|---|---|---|
| M1b | `pipeline/cases_5d_ingest.py` 跑 4,000 行 | 分区精确对齐；同日冲突按 `conflict_building_key` 19 组/53 行 100% 入审计且不投票；跨 identity 15 组两侧冲突轴全禁投；所有 `building_id IS NULL` pending 行全轴禁投；字段可用率如实输出 |
| M2 | 6,613 Chunk MPS 灌库 + 离线回测 | 缓存二遍 100% 命中；`EXPLAIN` 命中各自 partial HNSW；标准检索 Recall@10 零下降；按幢分组防泄露 |
| M3 | 在线混合检索 + 12 读路径切换 + `0013` | P95 < 200ms；同楼一票/同日隔离/权限隔离/双口径全绿 |
| M4 | 追问与领导报告闭环 | 5 个典型问询可溯源；272 三项门禁与近票护栏生效；再导入全量 41,626 行 |

## 10. 安全与口径红线
- 本方案输出定位为**历史案例统计与规范溯源**，不是对具体房屋的诊断结论；最终结论必须由持证鉴定机构与现行标准原文复核。
- `repair_fund` 必须叠加 272 号三项反向排除（保修期 / 专有部位 / 人为破坏）：**可计算则硬门禁，不可计算则显式提示覆盖率**。
- 任何轴出现 `conflict`、样本不足 `n_eff,new < 5` 或全库厚度 `< 30` 时，报告必须显示警示与样本量，不得给出确定性口吻。

## 11. M1b 实跑结果（2026-12-04，`data/data_small.xlsx`）

- 互斥分区：`active 3,144 / excluded_shell 552 / excluded_inactive 304 / excluded_returned 0`；`inspections` 仍为 4,000 行，无重复。
- 8 轴结论 6,552 行；mapped：`safety 921 / seismic 716 / comprehensive 573 / dangerous 214 / repair_fund 1112 / repair_scope 663 / safety_assessment 58 / condition_grade 30`；`vote_eligible` 已扣除同日/身份冲突。
- case chunks 6,613（profile 3,144 + observation 3,469）；`kb_embedding(corpus='case') = 0`（M2 再灌）。
- 双清洗复扫：评级泄露 0、纯指针残留 0、>450 字源块 0、`display_content` 缺失 0。
- 同日冲突：同幢同日全部组 87 组 / 198 行；满足“≥2 条 mapped 且 grade 不一致”的按幢id 32 组、按 `conflict_building_key`（`building_id` → `building_conflict_queue.candidate_building_id` → `zhuang_id`）19 组 / 53 行，全部入审计且不投票；其中跨 identity 15 组，known 侧冲突轴全禁投、非冲突轴仍可投（11 条）。
- 身份冲突：`identity_conflict` 47 组 / 73 行（known 2 组 + pending 45 组）；71 条 `building_id IS NULL` active 行的 147 条结论全轴 `vote_eligible=false`。
- `has_conclusion` 恢复 Wave-01 语义（3,410 = active 3,144 + excluded_inactive 266），`has_mapped_conclusion` 保持 2,915；两列口径独立，不再要求相等。
- 字段双口径（active 分母 3,144）：建造年代 canonical 90.36% / 方案四位数口径 91.25%；层数 canonical 98.73% / 纯数字口径 90.39%；结构 100%；S 99.59%；J 94.66%；BS 53.28%。
- 幂等：连续重跑 `inspections / inspection_conclusions / kb_chunk(case) / case_conflict_audit / inspection_source` 行数完全不变；`building_attribute_history` 与 `buildings.updated_at` 两轮重跑零增长；空壳补齐 `K/AD/AF` 后重跑自动翻 `active` 并补结论与 profile。
- 案例发布：专属 `import_batch` + `governance_publish(status='superseded')` + `wave03_index(status='draft')`；`resolve_active_publish_id` 指针未被改变。
