# Plan 3 v4.0 — M1b 独立复核报告

- **日期**：2026-12-04
- **分支**：`feat/plan3-case-5d-m1`
- **复核对象**：`pipeline/cases_5d_ingest.py`、`tests/cases_5d/test_ingest_5d.py`
- **复核方式**：独立代码审计 + 主库只读 SQL 复算 + 两个完整克隆库（`m1b_review_a` / `m1b_review_e`）写库实测
- **改动声明**：本轮**未修改任何业务代码或测试**；主库 `house_safety_kb` 全程只读
- **主库结束态**：`inspections=4000`、`inspection_conclusions=6552`、`kb_chunk(case)=6607`、`kb_chunk(standard)=25040`、`case_conflict_audit=13`，与复核开始时一致

## 0. 结论

**暂不可放行 M2。**

基础落库质量是达标的：原地 Upsert 幂等、去重、孤儿清理、发布快照隔离、`--dry-run` 零写入、`--exclude-returned-status3` 开关均通过；集成测试 7/7 通过（164.29s）。

但有 **2 个 P0** 会直接影响 M2 的检索证据正确性与「同楼一票」语义，必须先修；另有 7 项 P1。

---

## 1. P0（阻塞 M2）

### P0-1 否定句产生假缺陷标签（违反计划门禁 7）

计划 `docs/2026-12-04-plan3-v4-case-5d-final.md:109` 明确要求「否定句不产生假标签」。

**真实落库证据**：

```sql
SELECT inspection_id, damage_desc, defect_tags
FROM inspections
WHERE inspection_id = 'legacy:2c90cef696cea73901973856548a140c';
```

结果：

| 字段 | 值 |
|---|---|
| `damage_desc` | 未见上部承重结构存在因沉降引起的裂缝和倾斜。 |
| `defect_tags` | `{沉降,裂缝,倾斜}` |

该行 `profile` chunk 进一步写成：

> 现场记录的主要病害包括：沉降、裂缝、倾斜。

**根因**：

- `core/cases_5d/chunker.py:251` 的 `TAG_CONTRAST_RE` 把「存在/发现/有」当作否定后的转折信号；
- `core/cases_5d/chunker.py:766-780` 的 `_term_is_negated` 因此把「未见…存在…裂缝」整体翻回阳性；
- `core/cases_5d/profile.py:256` 直接拼接标签，形成「主要病害包括」。

**影响面**：

- 简单前缀口径（`damage_desc LIKE '未见%'/'未发现%'` 且无「但/却」）：**26/31 行**命中；
- 全库 `未见…存在…` 且带标签的 active 行：**108 行**；
- 含缺陷词的 `view='observation'` chunk：**248 个**（其中含正向从句者不应计入，agent 按纯否定从句口径复算为 **94 行 / 140 块**）。

这些文本会进入 M2 检索上下文，制造不存在的病害证据。

**修复建议**：否定作用域内的「存在」不得触发翻转；只有跨分句转折（如「未见裂缝但存在渗漏」）才翻正。补回归用例后重跑 tags/profile。

### P0-2 同日冲突跨 identity 漏隔离：9 组冲突两侧仍可投票

`_building_key`（`pipeline/cases_5d_ingest.py:161-166`）对 `building_id IS NULL` 回退 `zhuang:` 键；`_detect_conflicts`（`:1022-1031`）只按相同键分组。但 NULL 行来自 reconciler 的 pending_review，`building_conflict_queue.detail.candidate_building_id` 指向同幢已识别楼栋。

**独立 SQL 复算**（同幢、同日、同轴、两侧 `vote_eligible=true` 且等级不同）：

```sql
WITH mapped AS (
  SELECT i.zhuang_id, i.detection_date, c.axis, c.grade_code,
         i.building_id, i.inspection_id, c.vote_eligible
  FROM inspections i
  JOIN inspection_conclusions c ON c.inspection_id = i.inspection_id
  WHERE i.source_namespace = 'legacy'
    AND i.ingest_status = 'active'
    AND c.status = 'mapped'
    AND i.detection_date IS NOT NULL
    AND i.zhuang_id IS NOT NULL
)
SELECT a.zhuang_id, a.detection_date, a.axis,
       b.building_id AS known_bid, b.grade_code AS known_g,
       a.grade_code AS null_g, a.inspection_id AS null_i
FROM mapped a
JOIN mapped b
  ON b.zhuang_id = a.zhuang_id
 AND b.detection_date = a.detection_date
 AND b.axis = a.axis
 AND a.building_id IS NULL
 AND b.building_id IS NOT NULL
 AND a.grade_code <> b.grade_code
WHERE a.vote_eligible AND b.vote_eligible;
```

输出 **9 组 / 10 对**。典型：

| 幢 id | 日期 | 轴 | 已识别楼栋 | NULL 行 |
|---|---|---|---|---|
| `1101150012004001700000X` | 2022-08-13 | seismic | `bldg 84 = Dse` | 两条 `不满足抗震要求` |
| `110102003XXXX0007000003` | 2022-06-15 | safety | `bldg 1507 = Dsu` | `Bsu` |
| `1101080061960000500000X` | 2024-03-27 | safety | `bldg 1325 = Bsu` | `Asu` |

以 84 号为例，审计只落了这两条 NULL 行之间的 `safety` 冲突；`seismic` 轴没有审计行，两侧 `vote_eligible` 均为 true。

**更大范围复算**：按 `(幢id, detection_date, axis)` 共 **32 组 / 79 行**；审计仅 **10 组 / 26 行**。32 组构成：

| 分组 | 组数 | 说明 |
|---|---:|---|
| 全部为 NULL 行 | 4 | 已按 `zhuang:` 键审计 |
| 同一已识别楼栋 | 13 | 已审计 |
| NULL + 已识别楼栋 | 15 | 其中 **9 组两侧可投票**，6 组 NULL 侧已被同键冲突禁投 |

当前 71 条 active 且 `building_id IS NULL` 的行中，**69 条**带 `candidate_building_id`，涉及 **43 个**候选楼栋。

**影响**：计划第 72 行的「同一 `building_key` 同一轴只计 1 票」在 M2 会把 `bldg:84` 与 `zhuang:…` 视为两个楼栋，对同一物理幢投出相反两票。

**修复建议（二选一）**：

1. pending_review 行 `vote_eligible=false`（最小、最安全）；
2. 冲突分组时按 `candidate_building_id` 归键，并补审计。

若团队正式认定 pending 行属于不同单体，可降为 P1，但必须在验收口径中写明，并确保 M2 不双计。

---

## 2. P1（必须修）

### P1-1 重跑污染 `building_attribute_history`

- 代码：`pipeline/cases_5d_ingest.py:1599-1612`；`pipeline/ingest/reconciler.py:379-398`
- 71 条 active 且 `building_id IS NULL` 的行每次重跑都会再次触发 `_reconcile_one_building`；exact-hit 冲突分支无条件 INSERT，该表无唯一键。
- 实测：每次重跑 **+1 条**；楼栋 1228 在主库已累积 **12 条历史记录，其中 11 条为同源重复**（2026-12-04 07:21–07:43），`buildings.updated_at` 也被 `now()` 每次覆盖。
- 核心五表幂等不受影响，但「全局重跑幂等」不成立；历史表只增不减不可接受。

### P1-2 发布写入未 fail-closed

- 代码：`pipeline/cases_5d_ingest.py:452-463`、`:1733`
- `_ensure_case_publish` 命中既有 `wave03_index` 即原样返回其 `publish_id`，不校验 status/归属；`--index-version` 无枚举校验。
- 若误传 `--index-version wave02-standards-v1`，会把 `corpus='case'` 写进标准 publish 43。
- 当前库未被污染，但 M2 前应加白名单/归属断言。

### P1-3 事务非整批原子，失败态不可见

- 代码：`pipeline/cases_5d_ingest.py:1581-1648` 每 200 行一个独立 `begin()` 提交；`:1650` 才写 batch 状态与冲突审计。
- 克隆库实测：在第 2 批首行（row_no=202）抛错后，第 1 批 200 行已提交（318 条 conclusions、157 个 chunk），第 2 批零新增，`case_conflict_audit` 仍是旧 13 组，`import_batch` 仍为 `governed`。
- 重跑可收敛，但失败后查询端无法识别半成品。
- 若 M2/生产要求「整批回滚」，此项升 P0。

### P1-4 `has_conclusion` 旧列被覆盖

- 代码：`pipeline/cases_5d_ingest.py:587` 直接把 `has_conclusion` 写成 `has_mapped_conclusion`。
- 两列当前 0 不一致（均 2915 true），但按 Wave-01 语义（`pipeline/ingest/reconciler.py:953`：AF/BH/AE/BL 任一非空）应有 **495 行**为 true（active 229 + excluded_inactive 266）。
- 计划第 76 行明确「旧列 `has_conclusion` 零改动」，与本轮评审项「两列一致」存在口径冲突；仓库内暂未发现消费方。
- 建议团队先定口径，再决定修代码还是改计划。

### P1-5 验收口径与落库不符

- 计划第 116 行写「87 组同日冲突轴 100% 入审计表且不投票」；
- 实际按 `building_key` 只有 10 组，32 组中 22 组未入审计（13 组不同单体 + 9 组 P0-2）；
- 计划第 132 行已改口径为 10 组，需正式同步门禁与文档。

### P1-6 观察块被目录标题规则误杀

- 代码：`core/cases_5d/chunker.py:345-354`（`_is_directory_title`）
- 例：`legacy:2c90cef695adf6100195f50b03ae0d7a` 的 AD 原文「经现场检查，未发现…存在缺陷与损伤」存在，但只剩 1 个 profile 块，observation 被当目录标题丢弃。
- 共 **5 块 / 5 行**真实 observation 丢失。

### P1-7 测试缺口

现有 7 个测试未覆盖：

- `--dry-run` 零写入；
- `--exclude-returned-status3` 端到端效果；
- 中途失败事务边界；
- 跨 identity 同日冲突（P0-2）。

后三者正是本轮发现问题所在，建议补齐后再签收。

---

## 3. P2（可后置）

- `buildings.identity_conflict` 只置 true、从不清除（`pipeline/ingest/reconciler.py:382-387`）；identity 组允许单成员，存在粘滞挂账。
- identity 冲突键覆盖不完整：同 zhuang 但挂在未标记 `building_id` 的行会漏禁（当前 0 行）。
- `DELETE inspection_conclusions` 仅按 `inspection_id`（`:670`、`:839`），未来多 `mapping_version` 会连带删除。
- `governance_publish.stats` 硬编码 `case-5d-v1`（`:443`）；`wave03_store.create_index` 要求 published，与 M1b 的 superseded+draft 生命周期不兼容。
- 8 行 AF 明写现行版次仍判 unknown（edition 仅取 H∪T）；34 处 A/B 级、Q355B、Ⅱa/Ⅱb 等技术等级词未被泄露正则捕获。
- 197 组 observation `display_content` 跨记录重复（多 583 份）、76 份 profile 重复；1 行 display 覆盖率 50.8%。
- `detection_date` / `grade_code` 为 NULL 时静默跳过（当前 0 行）；`main` 恒 `return 0`；工作簿删行/改 ID 无全量对账。
- `case_conflict_audit` 按稳定 `batch_id` 全量删建，`conflict_group_id` 每次重跑翻新；下游若引用 group_id 会失效。`review_status` 每次重置为 pending，人工复核状态不保留。

---

## 4. 五项高危边界逐项结论

| # | 核验项 | 结论 |
|---|---|---|
| 1 | Upsert 幂等与孤儿清理 | **通过**：run1/2/3 十二表严格一致；6 项去重全 0；6 项孤儿全 0；active↔excluded 翻转/回流逐 id 差集完全相等，无残留。分区严格 `304 / 552 / 3144`，总行数 4000，未与旧 legacy 形成双份。**但** history 表每次 +1（P1-1）。 |
| 2 | 发布快照隔离 | **通过**：`resolve_active_publish_id` 实测返回 **1**（快照 2239 行）；publish 43 无快照、publish 88 为 `superseded` 且无快照；`case-5d-v1` 在 `wave03_index` 为 `draft`；标准 25,040 条零触碰；`case_5d_index` batch 与标准 batch 完全隔离。 |
| 3 | 同日冲突与身份冲突 | **部分通过**：分组确实使用 K 列 `detection_date`、限定 legacy + active；10/10 审计组逐条复算不多不少，非冲突轴未被误杀（如 `11011100120060051000006` safety 4/4、`110117108197X000300000X` 8/8）；3 个 identity 楼栋 8 条结论全部 `vote_eligible=false` 且全覆盖。**但 9 组跨 identity 冲突漏检（P0-2）。** |
| 4 | 字段契约与双清洗 | **泄露项全部通过**：6607 块 rating leakage=0、纯指针=0、>450 字=0、display 为空=0、profile 结论/建议泄露=0、content/display 无解释不一致=0；S/J 4000/4000 无写反；seismic unknown 44/743=5.92%，T-only 3 行均 mapped，H∪T 解析正确。**但**否定句假标签（P0-1）、observation 误杀（P1-6）、has_conclusion 口径（P1-4）。 |
| 5 | 回滚、dry-run、开关 | **dry-run 与开关通过，回滚不通过**：16 张表校验和前后完全一致，dry-run 不建连、不写 report；开关真实翻转 149 行（conclusions −342、chunks −312、审计 13→11），回流全恢复。中途失败非整批回滚，留前 200 行已提交 + 旧审计（P1-3）。 |

### 已通过的量化证据

- `inspections=4000`；分区 `active=3144 / excluded_shell=552 / excluded_inactive=304`；
- `inspection_source=4000`；`inspection_conclusions=6552`；
- `kb_chunk(case)=6607`（`profile=3144 / observation=3463`）；`kb_chunk(standard)=25040`；
- `case_conflict_audit=13`（identity 3 + same_day 10/26 行）；
- 去重 6 项全 0：inspection_id、source、conclusion、case chunk、audit non-identity、audit identity；
- 孤儿 6 项全 0：chunk/conclusion 指向不存在或非 active 行、audit 引用非 active、chunk 与 wave03_index/publish 不一致等；
- 翻转/回流：149 行、conclusions −342/+342、chunks −312/+312，逐 id 集合差集完全相等；
- `--dry-run`：16 张表计数+校验和前后一致；即使 `--database-url` 不可达也返回 0，证明建连前已 return；
- 集成测试：`7 passed in 164.29s`。

---

## 5. 放行条件

修完 **P0-1、P0-2** 及 **P1-1 ~ P1-7**（其中 P1-3 若要求原子性则按 P0 处理），重跑 4,000 行并重新执行本清单，即可放行 M2。

基础数据管线本身（Upsert/清理/发布隔离/零泄露）质量是达标的；阻塞点集中在证据语义（否定句标签、跨 identity 冲突）与重跑副作用，不在主数据通路。

---

## 6. 复现说明

- 主库：`docker exec house-safety-db psql -U house_safety -d house_safety_kb`（只读）
- 克隆库：`m1b_review_a`（幂等/翻转/孤儿）、`m1b_review_e`（dry-run/回滚/开关），由主库 `pg_dump | pg_restore` 完整克隆
- CLI：
  ```sh
  .venv/bin/python -m pipeline.cases_5d_ingest \
    --input data/data_small.xlsx --namespace legacy --index-version case-5d-v1 \
    --database-url 'postgresql+psycopg://<user>:<pass>@localhost:5432/m1b_review_a' \
    --report /tmp/m1b_review_a.md --quiet
  ```
- 集成测试：
  ```sh
  .venv/bin/python -m pytest tests/cases_5d/test_ingest_5d.py -q
  ```

## 7. 修复后更新（2026-12-04）

已按 `docs/2026-12-04-plan3-m1b-remediation-plan-v2.md` 完成修复并在主库重跑两遍。

### 7.1 代码与测试

- P0-1：`TAG_CONTRAST_RE` 仅保留真正转折词；样例 `legacy:2c90cef696cea73901973856548a140c` 的 `defect_tags='{}'`、profile 不含“主要病害包括”；clause 级复算 **0**，真阳性 `legacy:2c90cef69f5af50001a0a8ed01af5bc8` 的 `{锈蚀}` 保留。
- P0-2：`conflict_building_key`（`building_id` → `candidate_building_id` → `zhuang_id`）分组；15/15 跨 identity 组两侧入审计、known 侧冲突轴 0 可投、非冲突轴 11 条仍可投；71 条 `building_id IS NULL` active 行 147 条结论全轴禁投；orphan votes 0。
- P1-1：history 幂等 + `identity_conflict` 条件更新；主库 1228 楼 11 行重复中删除 10 行（备份 JSON 已导出），两轮重跑 `building_attribute_history=3,847`、`buildings.updated_at` 校验和均零变动。
- P1-2：`--index-version` 正则 + draft/namespace/standard/snapshot 四项 fail-closed；非法版本退出码 1。
- P1-3：`run_ingest` 全流程单事务；第 201 行注入异常的回滚测试通过（8 张表归零）。
- P1-4：`has_conclusion` 恢复 Wave-01 语义 **3,410**（active 3,144 + excluded_inactive 266），`has_mapped_conclusion` 保持 **2,915**；原复核第 4 项“两列一致”口径作废，改为分别核对。
- P1-5：锁定 `same_day 19 组/53 行`、`identity 47 组/73 行`（known 2 + pending 45）。
- P1-6：5 条完全误杀 + 1 条部分误杀（`legacy:2c90cef68c6d554c018ccd0d85951751`）恢复；case chunks **6,613**（profile 3,144 + observation 3,469）。
- 测试：`pytest tests/cases_5d/ -q` → **142 passed**。

### 7.2 主库重跑快照

```text
BEFORE=4000|4000|6552|6607|13|3847|79|2bc423…|4255|2915|2915|25040
AFTER1=4000|4000|6552|6613|66|3847|79|2bc423…|4149|3410|2915|25040
AFTER2=4000|4000|6552|6613|66|3847|79|2bc423…|4149|3410|2915|25040
```

字段顺序：`inspections | inspection_source | conclusions | case_chunks | audits | history | queue | buildings_updated_at_md5 | vote_eligible | has_conclusion | has_mapped_conclusion | standard_chunks`。

### 7.3 遗留 P2（M2 前处理，不阻塞本轮）

1. `reconciler.py` 的 exact_hit 冲突 detail 用 `building_id`，`cases_5d_ingest.py` 只读 `candidate_building_id`；1 条 active NULL 行归键为 `zhuang:` 而非 `bldg:1228`（该楼 `identity_conflict=true`，不漏禁投，仅审计键不精确）。
2. fail-closed 仅在 `wave03_index` 已存在时校验；若该行被删但 `governance_publish` 仍有快照，会新建 draft 并复用旧 publish，建议对既有 publish 也校验。
3. 测试缺口：namespace/standard-chunk/snapshot 三项 fail-closed 无独立断言；P1-4 的 `has_conclusion` 无单测；清理脚本无自动化测试。
4. `computed_rows` 只写不读；`_write_report` 在 commit 后失败会返回 1（数据已提交）。
