# Plan 3 (v4.0) — M1b 独立复核修复施工单（v2.0 终稿）

- **日期**：2026-12-04
- **分支**：`feat/plan3-case-5d-m1`
- **依据**：`docs/2026-12-04-plan3-m1b-independent-review.md` 及代码级可行性复核（已修正 P0-1 最小化改动、P0-2 真实 schema、P1-3 `load_excel` 事务注入、P1-4 双处覆盖、P1-6 目录标题收窄、P1-5 实测锁数、P1-1 独立清理脚本）
- **目标**：清零 2 项 P0、7 项 P1 及 2 项低成本 P2，在克隆库实测锁定冲突组数并全量通过复核门禁后，正式放行进入 M2。

---

## 一、P0 修复（阻塞 M2，最高优先级）

### P0-1：收紧 `TAG_CONTRAST_RE`，消除否定句假缺陷标签（最小修复）
- **定位**：`core/cases_5d/chunker.py:251`（`TAG_CONTRAST_RE`）、`:252`（`TAG_CLAUSE_SPLIT_RE`）、`:766-780`（`_term_is_negated`）
- **根因**：`TAG_CLAUSE_SPLIT_RE` 已按 `[。；;！？!?，,\n]+` 切分，否定作用域天然不跨逗号；但 `TAG_CONTRAST_RE` 把裸 `存在|发现|有|出现` 当作转折信号，导致「未见上部承重结构存在因沉降引起的裂缝和倾斜」被翻回阳性。
- **修复要求**：
  1. 仅修改 `TAG_CONTRAST_RE`：删除其中的裸 `存在|发现|有|出现`，只保留真正的转折/限定对比词（`但|但是|然而|却|不过|唯独|仅见|仅局部|只是`）；**不新增**“逗号后新主语”正则规则。
  2. 在 `tests/cases_5d/test_chunker_and_cleaning.py` 补齐正反回归用例（含 `未见上部承重结构存在因沉降引起的裂缝和倾斜` -> `[]`、`未见裂缝但存在渗漏` -> `['渗漏']`、`地基无不均匀沉降，外墙存在空鼓脱落` -> `['空鼓', '脱落']`）。
- **精确验收 SQL**：
  1. 指定样例 `legacy:2c90cef696cea73901973856548a140c` 的 `defect_tags = '{}'` 且 `profile` 不含“主要病害包括”；
  2. 全库按 **clause 级**复算：对每条 active `damage_desc` 用 `TAG_CLAUSE_SPLIT_RE` 切分；若 clause 含 `TAG_NEGATION_RE` 且其后的 `TAG_CONTRAST_RE` 未翻正、`extract_defect_tags(clause)` 非空，则计为假标签，结果必须为 **0**。**不要**使用整行 `damage_desc !~ '(…|，|,)'` 的 SQL：它会把真阳性 `legacy:2c90cef69f5af50001a0a8ed01af5bc8`（「仅发现…钢筋锈蚀」）误判为失败；
  3. 同步复查原 108 行 `未见…存在…` 样本的标签变化，确认仅保留真正跨分句/转折后的阳性病害。

---

### P0-2：按真实 schema 修复跨 identity 同日冲突漏隔离 + `building_id IS NULL` 全量禁投
- **定位**：`pipeline/cases_5d_ingest.py:161-166`（`_building_key`）、`:1022-1031`（`_detect_conflicts`）
- **真实 Schema 约束**：
  - `building_conflict_queue.detail` 的候选键为整数 `candidate_building_id`（无 `building_id` 键）；
  - 同一 `raw_id` 在 `building_conflict_queue` 中可能同时存在 `attr_mismatch` 与 `multi_entity`（唯一约束为 `(raw_id, conflict_type)`），JOIN 必须限定 `conflict_type = 'attr_mismatch'` 并取唯一候选，严防行数放大；
  - `inspections` 无 `reconcile_status` 列，pending 判据为 `building_id IS NULL`。
- **修复要求**：
  1. **冲突分组归并至物理楼栋键**：
     - 在 `_detect_conflicts` 中通过子查询/CTE 从 `building_conflict_queue` 取 `conflict_type = 'attr_mismatch'` 且 `(detail->>'candidate_building_id') IS NOT NULL` 的唯一候选 `candidate_building_id`（按 `raw_id` 去重）；
     - 构造 `conflict_building_key`：优先 `bldg:{building_id}`；若 `building_id IS NULL` 且命中唯一 `candidate_building_id`，归并至 `bldg:{candidate_building_id}`；其余回退 `zhuang:{zhuang_id}`；
     - 按 `(conflict_building_key, detection_date, axis)` 检测同日冲突，将所有冲突组写入 `case_conflict_audit(conflict_type='same_day_axis_conflict')`，且**组内全部成员（含已识别楼栋侧与 NULL 侧）的对应冲突轴均置 `vote_eligible = false` 与 `conflict_group_id`**（不误杀同日一致的其他轴）。
  2. **全部 `building_id IS NULL` 的 active 行一律禁投**：
     - 对所有 `ingest_status = 'active' AND building_id IS NULL` 的行（小样 71 条，含 69 条有候选及 2 条无候选），无论是否命中同日冲突，其全部结论轴一律置 `vote_eligible = false`（未挂 `same_day_axis_conflict` 者落 `case_conflict_audit(conflict_type='identity_conflict')` 并绑定 `conflict_group_id`），彻底杜绝 M2 双计投票。
- **双边验收 SQL（不能只查两侧均 true）**：
  1. 跨 identity 冲突双侧可投数（原复核 SQL）= **0**；
  2. **已识别楼栋侧禁投断言**：针对全部 `(zhuang_id, detection_date, axis)` 存在 `building_id IS NULL` 与 `building_id IS NOT NULL` 且 `grade_code` 不同的跨 identity 冲突组，断言**已识别楼栋侧的 `vote_eligible = false`**，且 `case_conflict_audit` 中存在对应的 `same_day_axis_conflict` 审计组；
  3. 全部 `building_id IS NULL` 的 active 行在 `inspection_conclusions` 中 `vote_eligible = true` 的行数 = **0**。

---

## 二、P1 修复（必须全部完成）

### P1-1：消除重跑对 `building_attribute_history` 与 `buildings.updated_at` 的污染
- **代码修复**（`pipeline/ingest/reconciler.py:379-398`、`pipeline/cases_5d_ingest.py:1599-1612`）：
  1. `_record_attr_history` 增加存在性幂等检查：若同 `(building_id, field, change_type, observed_at, source_raw_id)` 且 `old_value IS NOT DISTINCT FROM :old_value`、`value IS NOT DISTINCT FROM :value` 已存在，直接跳过 INSERT；
  2. `UPDATE buildings SET identity_conflict = true, updated_at = now() WHERE building_id = :bid` 增加 `AND identity_conflict = false`；其他无实质变更的 `UPDATE` 不得空刷 `updated_at = now()`。
- **主库历史重复数据清理（独立脚本，不塞进代码修复提交）**：
  1. 编写独立一次性清理脚本（如 `scripts/cleanup_dup_building_attr_history.py`）：先全库扫描所有楼栋（不只 1228）的重复行，按 `(building_id, field, change_type, observed_at, source_raw_id, old_value, value)` 分组；
  2. 先导出待删行备份（JSON/CSV）再在单事务内保留每组最小 `id` 删除其余重复行；
  3. 清理后连续重跑 2 遍入库，断言 `building_attribute_history` 行数与 `buildings.updated_at` 100% 零变动。

### P1-2：发布写入严格 Fail-Closed
- **定位**：`pipeline/cases_5d_ingest.py:452-463`、`:1733`
- **修复要求**：
  1. 启动时校验 `--index-version` 必须匹配 `^case-5d-[a-z0-9._-]+$`，否则立即非 0 退出（直接拦截 `wave02-standards-v1` 等非案例版本）；
  2. `_ensure_case_publish` 命中既有 `wave03_index` 时强制校验 4 项 fail-closed 断言，任一失败抛 `ValueError`：
     - `wave03_index.status == 'draft'`（**流程约定**：M2 将某版本置为 `ready` 后，后续重跑或新批入库必须升版本号如 `case-5d-v2`，严禁覆写 `ready`/`retired` 版本）；
     - 对应 `governance_publish` 关联的 `import_batch.source_namespace == 'case_5d_index'`；
     - `kb_chunk` 不存在 `index_version = :v AND corpus = 'standard'`；
     - `published_timeline_snapshot` 不存在 `publish_id = :p`。

### P1-3：重构 `load_excel` 实现真正整批单事务原子回滚
- **定位**：`pipeline/ingest/loader.py:144`、`pipeline/cases_5d_ingest.py:1553, 1581-1650`
- **修复要求**：
  1. 给 `load_excel` 增加可选外部连接参数（如 `conn: Connection | None = None`）：传入 `conn` 时复用外部事务不自行 `begin()`/`commit()`，未传时保持原有行为（零破坏既有调用方）；
  2. `cases_5d_ingest.py` 将 `load_excel`（`import_batch` + `raw_rows`）+ `inspections` Upsert + `reconciler` + `inspection_conclusions` + `kb_chunk` + `_detect_conflicts` + `case_conflict_audit` + `import_batch` 状态更新全部包在**单一 `with engine.begin() as conn:` 事务**内（事务内仍可按 500 行分批执行以控内存）；
  3. 仅在事务成功提交后落盘 `--report` 文件。
- **架构取舍说明（同步写入 Plan v4.0）**：4,000 行全量单事务在本地开发库耗时可控、可保证严格原子性；未来生产环境放量至 4w～8w 行时，需评估长事务持锁时间并视情况切为“Staging 批次表 + 原子切换”。

### P1-4：恢复 `inspections.has_conclusion` 的 Wave-01 原生语义（改两处 + 同步验收口径）
- **定位**：`pipeline/cases_5d_ingest.py:587` 及 `:1642`（非 active 分支）
- **修复要求**：
  1. **两处同时修复**：无论是 `active` 分支（`:587`）还是非 `active` 分支（`:1642`），`inspections.has_conclusion` 均按 Wave-01 原生语义重算——基于 `ConclusionInput` 的 `conclusion_name (AF)` / `conclusion_code (AE)` / `safety_conclusion_name (BH)` / `safety_conclusion_code (BL)` 任一非空即为 `true`（与 `reconciler.py:953` 一致，小样含 266 条 `excluded_inactive` 在内应为 `true`）；
  2. `inspections.has_mapped_conclusion` 专用于五维 8 轴映射口径（至少 1 轴 `status = 'mapped'`）；
  3. **同步更新文档与复核清单**：修正 Plan v4.0 及原 M1b 复核清单第 4 项，明确两列职责独立，不再要求“两列相等”，分别核对各自计数。

### P1-5：克隆库实测锁定冲突组数，同步文档口径
- **要求**：不预设 `10 + 9 = 19` 组（合并 `candidate_building_id` 后原 4 个 all-null 组与 6 个部分覆盖组会重组）。先在克隆库运行修复后的 `cases_5d_ingest.py`，实测锁定 `identity_conflict` 组数、`same_day_axis_conflict` 组数、总组数与覆盖行数后，同步更新 `docs/2026-12-04-plan3-v4-case-5d-final.md` 对应门禁数字。

### P1-6：收窄 `_is_directory_title`，修复 5 条完全误杀 + 1 条部分误杀（共 6 块/6 行）且不放回真标题
- **定位**：`core/cases_5d/chunker.py:345-354`
- **修复要求**：
  1. 收窄 `_is_directory_title`：
     - **仍判目录标题**：带章节编号（如 `一、`、`1、`、`（1）`）+ 短名词性短语 + 无否定/叙述谓语（例如「一、现场检查」「二、检测结果」必须继续判为目录标题，不打破 `rule_self_check`）；
     - **保留为真实内容**：含叙述/否定谓语（`未见|未发现|无明显|经现场检查` 等）或含句中标点（`[，,。；;！？!?]`）且长度 `> 20` 的句段，绝不判为目录标题。
  2. **测试与逐条断言**：
     - 在 `tests/cases_5d/test_chunker_and_cleaning.py` 补齐「一、现场检查」「二、检测结果」反例测试（断言仍判目录标题）及 14 条 `rule_self_check` 全绿；
     - 列出并逐条断言全部 5 条完全误杀的 `inspection_id`（含 `legacy:2c90cef695adf6100195f50b03ae0d7a`）在重跑后均正常生成 `observation` chunk；第 6 条部分误杀 `legacy:2c90cef68c6d554c018ccd0d85951751` 的 observation 由 1 块恢复为 2 块。全部保持 0 评级泄露、0 纯指针残留。

### P1-7：补齐 7 项自动化测试
在 `tests/cases_5d/test_chunker_and_cleaning.py` 与 `tests/cases_5d/test_ingest_5d.py` 补齐：
1. P0-1 否定句假标签回归（纯否定、转折、多从句）；
2. P0-2 跨 identity 同日冲突（双边禁投 + 审计落库）与独立 `building_id IS NULL` 禁投；
3. P1-1 全局重跑幂等（连续 2 遍断言 `building_attribute_history` 行数、`buildings.updated_at` 与核心五表 100% 不变）；
4. P1-2 发布 Fail-Closed（非法 `--index-version`、`wave02-standards-v1`、`ready` 状态版本均抛错且 0 写入）；
5. P1-3 中途失败整批回滚（基于重构后的 `load_excel`，在第 200+ 行注入异常，断言 `import_batch`、`raw_rows`、`inspections`、`inspection_conclusions`、`kb_chunk`、`case_conflict_audit` 100% 回滚）；
6. `--dry-run` 零写入测试；
7. `--exclude-returned-status3` 端到端翻转与回流测试（翻转行数由 `gates` 动态推导，不硬编码 `149`）。

---

## 三、顺手清理的低成本 P2

1. `pipeline/cases_5d_ingest.py:443`：`governance_publish.stats` 使用实际传入的 `index_version`，不再硬编码 `'case-5d-v1'`。
2. `pipeline/cases_5d_ingest.py` 的 `main()`：捕获异常时通过 `logger.exception(...)` / `traceback.print_exc(file=sys.stderr)` 完整保留日志与堆栈，并返回非 0 退出码（严禁吞栈或失败返回 0）。

---

## 四、执行顺序与 M2 放行门禁

1. **代码修复与单测**：完成上述 P0/P1/P2 修改，`pytest tests/cases_5d/ -q` 全绿，全量回归相比基线 **0 新增失败**；
2. **克隆库实测锁数**：在克隆库跑修复版 4,000 条（连跑 2 遍），实测锁定 P1-5 冲突组数，验证 P0-1 clause 级复算 = 0、P0-2 双边验收 SQL 全部通过、P1-6 全部 5 条完全误杀 + 1 条部分误杀（共 6 块）恢复、P1-1 两遍重跑历史表零增长；
3. **主库清理与正式重跑**：运行独立清理脚本备份并去重主库 `building_attribute_history` → 主库重跑 2 遍 `data/data_small.xlsx` → 输出更新后的 `data/reports/m1b_4k_ingest_summary.md`；
4. **同步文档与提交**：同步更新 Plan v4.0 与复核清单口径，确认 `kb_chunk(corpus='standard') = 25,040` 与 `resolve_active_publish_id = 1` 零触碰后，提交 git，正式放行 **M2（本地 MPS 向量灌库 + 标准不回退验证 + 按 `幢id` 切分的离线结论回测）**。

---

## 附录：复核备注（开工前钉死的 4 个实现细节，不改变终稿主体）

1. **P0-2 identity 组的分组键**：施工单未明确“未命中 same-day 的 pending 行”按什么键落 `identity_conflict`。建议按 `conflict_building_key` 归组（预计约 43 组），`detection_date`/`axis` 保持 `NULL`，并在 `_detect_conflicts` 中去重，避免同一 pending 行同时挂两个 `conflict_group_id`。
2. **P0-1 验收 SQL 的逗号口径**：当前 SQL 用 `damage_desc !~ '…|，|,'` 把所有含逗号的行排除在外，无法覆盖「未见裂缝，未见倾斜」这类含逗号的纯否定。建议验收时按 clause 复算（或直接调用修复后的 `extract_defect_tags`），并保留 108 行样本的正向对照，避免“通过但漏检”。
3. **P1-6 的 6 块清单**：5 条完全误杀 + 1 条部分误杀（`legacy:2c90cef68c6d554c018ccd0d85951751`）已写入测试夹具；重跑后 case chunks 6607→6613、observation 3463→3469。
4. **P1-4 的字段透传**：`_upsert_inspection` 当前只拿到 `computed.fields`，需要给 `ComputedRow`/`compute_row` 增加 Wave-01 口径字段（AF/AE/BH/BL 任一非空），否则 `:587` 与 `:1642` 两处没有数据源。建议在 `ComputedRow` 上显式命名 `has_conclusion_wave01`，避免与 `has_mapped_conclusion` 混淆。

---

## 执行结果（2026-12-04）

### 代码与测试

- 修改文件：`core/cases_5d/chunker.py`、`pipeline/cases_5d_ingest.py`、`pipeline/ingest/loader.py`、`pipeline/ingest/reconciler.py`、`scripts/cleanup_dup_building_attr_history.py`、`tests/cases_5d/test_ingest_5d.py`、`tests/cases_5d/test_chunker_and_cleaning.py`、`tests/cases_5d/test_real_data_contract.py`。
- `pytest tests/cases_5d/ -q`：**142 passed in 296.09s**。
- 独立复核：无 P0；P1 仅为本文验收 SQL 口径（已改为 clause 级复算）；P2 见独立复核报告第 7.3 节。

### 克隆库实测

- 分区 `304 / 552 / 3,144`，`inspections=4,000`、`conclusions=6,552`、case chunks `6,613`（profile 3,144 + observation 3,469）。
- `case_conflict_audit`：`same_day_axis_conflict 19 组/53 行`、`identity_conflict 47 组/73 行`（known 2 + pending 45）。
- 跨 identity 15 组：15/15 双侧入审计；known 侧冲突轴 0 可投；known 侧非冲突轴 11 条仍可投；71 条 NULL active 行 147 条结论全轴禁投；orphan votes 0。
- 第三轮重跑快照前后完全一致：`4000|4000|6552|6613|66|3862|79|68f081…|4149`。
- `has_conclusion=3,410`、`has_mapped_conclusion=2,915`；`has_conclusion` 与 Wave-01 独立复算 diff=0。

### 主库清理与重跑

- 清理脚本 dry-run：`1 组 / 11 行`，保留 `id=3404`，删除 `3850-3859`；`--apply` 后 history `3,857 → 3,847`，重复组 0；备份 JSON 已写入 `data/reports/`。
- 全量备份：`data/reports/house_safety_kb_before_m1b_fix_20261204.dump`（238MB）。
- 两轮重跑快照：

```text
BEFORE=4000|4000|6552|6607|13|3847|79|2bc423…|4255|2915|2915|25040
AFTER1=4000|4000|6552|6613|66|3847|79|2bc423…|4149|3410|2915|25040
AFTER2=4000|4000|6552|6613|66|3847|79|2bc423…|4149|3410|2915|25040
```

- 最终复扫：假标签 clause 级 0、真阳性 `{锈蚀}` 保留；6 块 observation 恢复；评级泄露 0、纯指针 0、>450 字 0、display 缺失 0；`kb_chunk(corpus='standard')=25,040`、`resolve_active_publish_id=1` 零触碰。

**结论：M1b 复测通过，可放行 M2；遗留 P2 记入 M2 前修复。**
