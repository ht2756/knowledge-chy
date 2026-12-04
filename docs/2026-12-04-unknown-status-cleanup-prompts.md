# 2026-12-04 unknown 状态清洗与词法排序修复：对话提示词记录

* **日期**：2026-12-04
* **分支**：`main`
* **相关提交**：
  - `04a548b` `fix: 修复标准词法召回无序采样并完成 40 条版次状态清洗`
  - 本文档提交（见 `git log`）
* **范围**：40 条已入库 `unknown` 版次状态清洗、`kb_chunk.locator` 快照同步、词法召回确定性修复、M2.4 验收文档更新。

> 说明：以下按时间顺序原文记录本次会话中的用户提示词。提示词中的任务清单是当时的执行依据；执行结果摘要见文末。

---

## 1. 前置盘点（只读，暂不改库）

~~~text
# 任务：导出 40 个 unknown 标准版次清单并核查状态字段口径（只读排查，暂不改库）

本次目标是为清洗现有 69 个已入库版次中的 `unknown` 状态做前置盘点。**本步严格只读，不要修改数据库任何数据。**

## 执行清单

1. **核查表结构与代码读取口径**：
   - 查看 `standard_edition.status` 的列类型与 CHECK 约束，确认允许的精确枚举值（例如中文 `现行`/`废止` 还是英文枚举）。
   - 检查 `app/services/standards_search_service.py` 在三档软加权与返回字段时，读取的是 `standard_edition.status` 还是 `kb_chunk.locator->>'edition_status'`（或两者都有读），明确后续刷库是否需要同步更新 `kb_chunk.locator`。
   - 检查 `pipeline/standards_chunk_ingest.py` 的 `corpus_fingerprint` / `manifest_fingerprint` 是否包含 `edition_status`（确认纯刷状态是否会影响后续 `wave02-standards-v1` 幂等校验）。

2. **导出全部 `unknown` 版次清单**：
   - 查询数据库，列出所有 `status = 'unknown'` 的版次，字段包括：
     * `edition_id`
     * `standard_id`
     * `standards.name`（标准全称）
     * `clauses` 条文数、`clause_tables` 表格数
     * 同 `standard_id`（或同标准号前缀）在库内是否已存在其他年份版次及其当前 `status`（方便一眼识别库内已有新版替代的旧版）
   - 将该清单同时保存为 `data/standards_work/unknown_editions_review.csv`（列：`edition_id,standard_id,name,clause_count,table_count,sibling_editions,proposed_status,evidence_note`，后两列先留空，**严禁自行猜测填写现行/废止**）。

3. **汇报输出**：
   - 输出第 1 步查到的精确枚举值、代码读取点、以及对指纹的影响结论。
   - 直接在回复中以 Markdown 表格贴出全部 40 条清单，停在这里等待我核定现行/废止后再执行刷库。
~~~

---

## 2. 40 条已入库 unknown 版次状态清洗

~~~text
# 任务：执行 40 个已入库 unknown 版次状态清洗（仅元数据刷库，不重算向量）

请按以下已核定口径，完成前 40 个已入库 `unknown` 版次的状态清洗与持久化同步。**本轮不处理后 40 条空壳版次，严禁重算任何向量或修改 `kb_embedding`。**

## 已核定状态清单（仅限这 40 个已入库 edition_id）

### 标为 `废止`（2 条）
- `GB 50165-1992`（已被 GB/T 50165-2020 替代）
- `京建发〔2011〕316号`（2011 年老导则，已有现行京标 DB11/T 882-2023 / DB11/T 1004-2023 替代）

### 标为 `现行`（38 条）
- `CECS 148-2003`, `CECS 161-2004`
- `DB11/T 1004-2023`, `DB11/T 1087-2014`, `DB11/T 1100-2014`, `DB11/T 1190.1-2015`, `DB11/T 1446-2017`, `DB11/T 1689-2019`, `DB11/T 1812-2020`, `DB11/T 214-2016`, `DB11/T 2294-2024`, `DB11/T 365-2016`, `DB11/T 512-2024`, `DB11/T 849-2021`
- `GB 50003-2011`, `GB 50009-2012`, `GB 50017-2017`, `GB 50096-2011`, `GB 50207-2012`, `GB 50300-2013`, `GB 50345-2012`, `GB 50924-2014`, `GB 55001-2021`, `GB 55022-2021`, `GB/T 21431-2023`, `GB/T 50315-2011`, `GB/T 50621-2010`, `GB/T 709-2019`
- `JGJ 102-2003`, `JGJ 133-2001`, `JGJ 145-2013`, `JGJ 18-2012`, `JGJ/T 110-2017`, `JGJ/T 324-2014`, `JGJ/T 372-2016`, `JGJ/T 384-2016`
- `北京市建设工程质量条例`, `建村函〔2019〕200号`

## 执行清单

1. **回填审查表**：将上述核定结果写入 `data/standards_work/unknown_editions_review.csv` 的 `proposed_status` 与 `evidence_note` 列（后 40 条空壳保持留空）。
2. **同步持久化清单**：更新 `data/standards_work/inventory/standards_inventory.json` 中对应这 40 个版次的状态字段（`现行` → `current`，`废止` → `superseded`，严格遵循 `pipeline/standards/ingest_v2.py:152-160` 的映射口径），防止后续 `ingest_v2` 重跑覆盖回 `unknown`。
3. **单事务刷新数据库**：
   - 在同一个数据库事务内：
     * 按上述清单精确 `UPDATE standard_edition SET status = ... WHERE edition_id = ...`（校验受影响行数严格等于 40，其中 38 条变为 `现行`，2 条变为 `废止`）；
     * 同步刷新 `kb_chunk.locator` 中的快照字段：`UPDATE kb_chunk c SET locator = jsonb_set(c.locator, '{edition_status}', to_jsonb(se.status)) FROM standard_edition se WHERE c.edition_id = se.edition_id AND c.corpus = 'standard' AND c.locator->>'edition_status' IS DISTINCT FROM se.status;`。
   - **严禁改动 `kb_embedding`、`wave03_index` 或任何 `citable` 字段**。

## 验收与汇报要求
1. **数据库核对（psql 实证）**：
   - 输出 69 个已入库版次最新的 `status` 分布（预期：`现行 56` / `废止 13` / `unknown 0`）；
   - 确认 `kb_chunk` 中 `corpus='standard'` 且 `locator->>'edition_status' != se.status` 的不一致行数为 **0**；
   - 确认 `kb_chunk` 与 `kb_embedding` 总行数仍为 25,040 且 `wave02-standards-v1` 仍为 `ready`。
2. **重跑 M2.4 的 3 条真实业务查询 Top-5 冒烟**：
   - `建筑结构荷载规范中雪荷载准永久值系数分区和基本雪压取值是多少？`
   - `现浇钢筋混凝土楼板出现贯穿裂缝时应如何评定？`
   - `上世纪八十年代建造的砖混结构老旧房屋承重墙开裂，安全性鉴定应执行什么标准？`
   贴出更新后的 Top-5（重点观察 `GB 50009-2012`、`DB11/T 1004-2023` 等已变为 `现行`，且 `GB 50165-1992` 已降权为 `废止`）。
3. **回归测试**：运行 `pytest tests/standards_v2/ -q` 确认全部通过。
~~~

---

## 3. 执行方式

~~~text
多agent执行
~~~

---

## 4. 继续

~~~text
继续
~~~

---

## 5. 收口要求

~~~text
不调 Q3 词法权重，也不要回退 ORDER BY 修复。
按当前实测结果更新 M2.4 验收文档（补上本次 40 条 unknown 状态清洗 + 词法排序确定性修复记录），确认 pytest 全部通过后，把这批改动打成一个干净的 commit 即可收口。
~~~

---

## 6. 本次记录要求

~~~text
将对话提示词记录到md main提交推送
~~~

---

## 7. 执行结果摘要

- **状态清洗**：40 条已入库 `unknown` 版次核定为 **38 条 `现行` / 2 条 `废止`**；40 条空壳版次保持 `unknown`。
- **持久化**：`standard_edition.status` 单事务更新；`data/standards_work/inventory/standards_inventory.json` 同步为 38 条 `current` + 2 条 `superseded`。
- **快照**：`kb_chunk.locator.edition_status` 刷新 **12,143** 条；`kb_chunk` / `kb_embedding` 仍为 **25,040**；未重算向量、未改 `citable`、`wave02-standards-v1` 仍为 `ready`。
- **词法修复**：`fts_hits` 内层 `LIMIT` 补 `ORDER BY ts_rank_cd(...)`，Top-5 不再受 `kb_chunk` 堆序或并发写影响；修复记录见 `docs/2026-12-04-m24-hybrid-search-acceptance.md` §9。
- **回归**：`pytest tests/standards_v2/ -q` → `176 passed, 6 warnings`。
- **提交**：`04a548b` 包含 `app/services/standards_search_service.py`、`data/standards_work/inventory/standards_inventory.json`、`docs/2026-12-04-m24-hybrid-search-acceptance.md`。
- **未提交的本地工作产物**：`data/standards_work/unknown_editions_review.csv`、`data/standards_work/_ops/` 下的决策文件与执行脚本（该目录被 gitignore）。
