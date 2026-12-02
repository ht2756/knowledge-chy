# 第一波次 S0–S2 实施评审

2026-11-30 | GPT 6.2astra | 对照[开发文档](2026-11-30-wave-01-s0-s2-dev-plan-gpt-6.2astra.md)与[原门禁报告](wave01-gate-report.md)。本文记录独立评审意见，不修改原签认或门禁记录。

**结论：G0 已签认，G1/G2 的 4,000 行样本主流程通过；暂不建议将整波次标为全部完成。** 下列两个 P1 应在 S3 正式读取已发布时间轴前关闭。页面骨架和 PDF 模板可以并行开发。

| 级别 | 代码证据与影响 | 关闭条件 |
|---|---|---|
| P1：身份冲突未隔离 | `pipeline/ingest/reconciler.py:354` 的精确匹配未限定来源命名空间；第 409 行在属性冲突入队后仍返回 `linked` 和已有楼幢 ID。存在将待判定事件挂到本幢时间轴的风险，不代表已确认 A 楼串楼。 | 用不同来源但相同幢 ID/code 的记录验证不自动合并；用同来源、相同标识但关键属性冲突的记录验证原行可查、冲突已入队、该事件不进入已发布视图。 |
| P1：低分试跑仍可正式发布 | `pipeline/ingest/cli.py:89` 可关闭门槛检查；`pipeline/ingest/governor.py:535` 跳过检查后，第 552 行起仍替换原发布版本。当前样本达标不能保证下一次低分运行不会替换它。 | 在已有合格版本的批次上，以低于 95% 的映射运行试算；应能查看试算指标，同时原 `publish_id`、发布状态及对外时间轴内容均不变。 |
| P2：跨文件重复收录少一份出处 | `pipeline/ingest/reconciler.py:712` 在已有业务事件内容哈希不变时直接返回，未新增本次原行到该事件的来源关联。原行留存不等于能从事件找到两个出处。 | 两个不同文件各收录同一事件：检测事件只计一次，从事件可查两份文件及各自原行；重复导入第二份文件不增加关联。建议扩至 4 万条前关闭。 |

## 已验证的范围

- 上次评审实跑 `PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m pytest -p no:cacheprovider -q tests/wave01 --tb=line`：23 passed，4.92 秒；8 条 Alembic 配置弃用警告，无测试失败。
- G0：夹具记录负责人已签认 S0-A/S0-B 的产品预期，不代表专业鉴定。
- G1：原门禁报告记录 4,000 行 = 3,925 已关联 + 75 待核对 + 0 拒绝；现有重复导入、空标识补全及中断恢复测试通过。
- G2：原门禁报告记录维修资金轨道 1,181/1,186（99.58%）、安全轨道 1,018/1,068（95.32%）；现有测试覆盖 A 楼原格回溯、机构隔离及失败回滚。

三项发现来自代码审查，关闭条件是待补验收，不是已运行的反例测试。整改后应保留上述反例的测试结果，重跑 Wave-01 回归，再登记关闭状态。

---

## 整改关闭核验状态（2026-11-30）

> 核验方：独立 Gate Verifier；最新回归：`PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m pytest -p no:cacheprovider -q tests/wave01 --tb=line` → **27 passed, 12 warnings in 6.06s**（数据库迁移：`0002_wave01_review_fixes (head)`）。

| 评审项 | 整改与反例验收关闭证据 | 当前状态 |
|---|---|---|
| **P1：身份冲突未隔离** | `0002_wave01_review_fixes.py` 将 `buildings` 唯一键改为 `uq_buildings_ns_zhuang_code (source_namespace, zhuang_id, unique_code)`；`reconciler.py` Step 1/Step 3 按 `source_namespace` 隔离，`exact_hit_attr_conflict` 返回 `building_id=NULL / pending_review`；实库 `batch_id=1` 3 条 `exact_hit_attr_conflict` 均已隔离（`0` 条入时间轴，`4000 = 3922 + 78 + 0`，`timeline_rows_written=2239`）；反例单测 `test_p1_1_namespace_isolation_and_no_cross_ns_merge`、`test_p1_1_exact_conflict_excluded_from_published_timeline` 通过 | **CLOSED** |
| **P1：低分试跑仍可正式发布** | `governor.py` / `cli.py` 在 `--allow-below-threshold` / `enforce_min_rate=False` 或任意轨道 `< 95%` / `denom=0` 时走试算分支（`status='trial'`, `published=False`, `timeline_rows_written=0`），不触碰 `building_track_timeline`、`governance_publish` 与 `import_batch`；反例单测 `test_p1_2_below_threshold_trial_preserves_published_timeline` 通过 | **CLOSED** |
| **P2：跨文件重复收录少一份出处** | `0002_wave01_review_fixes.py` 将 `inspection_source` 唯一键改为 `uq_inspection_source_insp_raw (inspection_id, raw_id)`；`reconciler.py` 在内容哈希未变提前返回前执行 `INSERT INTO inspection_source ... ON CONFLICT (inspection_id, raw_id) DO NOTHING`；反例单测 `test_p2_1_multi_file_provenance_for_unchanged_duplicate_event` 通过 | **CLOSED** |
