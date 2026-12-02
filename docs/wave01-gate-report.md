# Wave-01（S0–S2）G0 / G1 / G2 门禁独立核验报告

- **核验日期**：2026-11-30
- **核验角色**：独立 Gate Verifier（G0 / G1 / G2）
- **基线数据**：`data/data_small.xlsx`（SHA-256: `4a6ec02bc43fe483f20a44c4b8666e604dfdd17d52cb968758226541ef50aff0`，`Sheet1`，4,000 行，78 列）
- **自动化验证**：`PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m pytest -p no:cacheprovider -q tests/wave01 --tb=line` → **27 passed, 12 warnings in 6.06s**（含 [test_gates_e2e.py](file:///Users/huangtao/Desktop/房屋安全知识库/tests/wave01/test_gates_e2e.py) 及 P1-1/P1-2/P2-1 反例测试）

---

## 一、G0 门禁核验（S0 单楼金标与密钥卫生）

| 核查项 | 核查证据与结果 | 状态 |
|---|---|---|
| 金标夹具与指纹 | [s0_fixture.json](file:///Users/huangtao/Desktop/房屋安全知识库/tests/wave01/golden/s0_fixture.json) 登记 `data/data_small.xlsx` SHA-256、`Sheet1` 第 9 行及 `K9/AD9/H9/AH9/AO9/W9/AF9/C9` 原值与表头，与 Excel 逐格一致 | PASS |
| 脱敏隔离 | 公开样稿 [s0_report_samples.md](file:///Users/huangtao/Desktop/房屋安全知识库/tests/wave01/golden/s0_report_samples.md) 与夹具统一使用别名 `A 楼`，经核查未泄露 `A9/B9/AM9/AT9/BG9` 敏感标识 | PASS |
| S0-A / S0-B 样稿边界 | 具备完整四段骨架（`历史事实回放` / `风险与缺证判断` / `依据条文定位` / `建议与免责边界`）；S0-B 明确禁止把 `AF9`（`符合维修条件`）作为本次答案、列出缺失材料并预留 `emergency_warning_slot`；默认 `unreviewed` | PASS |
| 密钥卫生与 `.env.example` | [docs/archive/2026-11-30-llm-endpoint-deepseek-flash.md](file:///Users/huangtao/Desktop/房屋安全知识库/docs/archive/2026-11-30-llm-endpoint-deepseek-flash.md) 无明文 `sk-...` 密钥；[`.env.example`](file:///Users/huangtao/Desktop/房屋安全知识库/.env.example) 已补齐 `DATABASE_URL`、`POSTGRES_*`、`TEI_*`、`REPORT_OUTPUT_DIR` 且 `DEEPSEEK_API_KEY` 留空 | PASS |
| 项目负责人签认与密钥确认 | `project_owner` 于 `2026-11-30` 确认 S0-A/S0-B 金标样稿与四段骨架（`sign_off_status: "approved"`，不代表专业鉴定），并明确决定不轮换 DeepSeek 网关密钥、继续沿用本地 `.env` 保存的现有密钥（`key_rotation_decision: "no_rotation_continue_local_env"`） | PASS |

---

## 二、G1 门禁核验（S1 PG16 底座与 4,000 行幂等导入对账）

| 核查项 | 核查证据与结果 | 状态 |
|---|---|---|
| Compose 与 PG16 扩展 | `docker compose up -d db` 健康运行（`house-safety-db` healthy）；已安装 `vector 0.8.7`、`pg_trgm 1.6`、`pg_jieba 1.1.1`；`SELECT to_tsvector('jiebacfg', '外墙饰面砖脱落')` → `'外墙':1 '砖':3 '脱落':4 '饰面':2` | PASS |
| Alembic 迁移与冻结表结构 | `alembic current` → `0002_wave01_review_fixes (head)`；[0001_wave01_schema.py](file:///Users/huangtao/Desktop/房屋安全知识库/migrations/versions/0001_wave01_schema.py) 与 [0002_wave01_review_fixes.py](file:///Users/huangtao/Desktop/房屋安全知识库/migrations/versions/0002_wave01_review_fixes.py) 覆盖全部 S1/S2 冻结表与 `uq_buildings_ns_zhuang_code`、`uq_inspection_source_insp_raw`、`governance_publish`、`published_building_track_timeline` | PASS |
| 同名列保留（`BK` / `BM`） | `raw_rows.payload` 按 78 列顺序对象数组落库；核验第 63 列 `BK` 与第 65 列 `BM`（均表头 `房屋综合安全鉴定名称`）独立保存互不覆盖 | PASS |
| 4,000 行全批对账 | `import_batch` (`batch_id=1`, `legacy`, `status='governed'`, `error_count=0`)：`4000 = 3922 (linked) + 78 (pending_review) + 0 (rejected)`（含 3 条 `exact_hit_attr_conflict` 已隔离至 `pending_review`），0 条无故拒绝；`buildings=3798`（`identity_conflict=3`）；`building_conflict_queue=78`（`attr_mismatch=74`, `multi_entity=4`）；`inspections=4000`（`assigned=3256`, `unassigned=744`）；`pending_review` 写入 `building_track_timeline` 为 `0` | PASS |
| 幂等重跑与中断恢复 | 二次执行 `load` 返回 `already_loaded=true, inserted_rows=0`；二次 `reconcile` 处理 `0` 行（新增楼幢 0、新增事件 0）；单测覆盖空 code 后补、先 `(A,X)` 后 `(A,NULL)` 逆序归属、多空码冲突、中断恢复一致性 | PASS |

---

## 三、G2 门禁核验（S2 分轨治理、标准归一与时间轴隔离）

| 核查项 | 核查证据与结果 | 状态 |
|---|---|---|
| `core/tracks/` 纯净度与体系隔离 | 零 `fastapi`/`sqlalchemy`/`starlette` 导入；`safety` 严格仅映射 `安全性`（`Asu..Dsu` / `Au..Du` / `au..du` / 637-2009 单位安全码），`Ase..Dse`、`Aeu..Deu`、`JGJ 125 A..D` 与维修条件严格隔离 | PASS |
| 标准与 `Tier 1` 清单诚实标记 | `track_standard_rule` 共 6 条规则全部保持 `review_status='pending'`；[tier1_checklist.yaml](file:///Users/huangtao/Desktop/房屋安全知识库/core/tracks/tier1_checklist.yaml) 共 7 项全部保持 `verification_status='pending'`，条款与页码与 `data/standards_work/elements/` 逐一匹配；`editions_raw` 保留原格写法且不自动补 `/T` | PASS |
| 双轨道独立映射率（≥95%） | `govern --batch 1 --mapping-version wave01-v1`（`publish_id=1`, `unassigned_track_inspections=1712`, `timeline_rows_written=2239`）：<br>• **`repair_fund`**：**1181 / 1186 = 99.58%**（`unmapped=5`, `conflict=0`, `missing=0`, `timeline_rows=1183`）<br>• **`safety`**：**1018 / 1068 = 95.32%**（`unmapped=29`, `conflict=21`, `missing=34`, `timeline_rows=1056`；分母含占位文本） | PASS |
| S0 时间轴溯源与缺日期规则 | `timeline --case-fixture S0-外墙-001 --track repair_fund --org 01029` 返回 1 条脱敏事件（`A 楼`, `Sheet1` 第 9 行, `2023-11-16`, `eligible`, `defect_tags=[]`, `edition_matches_matrix=null`），精准回溯 `K9/AD9/H9/AH9/AO9/W9/AF9/C9` 且脱敏 `A9/B9/AM9/AT9/BG9`；`building_track_timeline` 中 34 条缺日期 `safety` 事件保持 `detection_date IS NULL` | PASS |
| `org_code` 与 `unassigned` 隔离 | 跨机构查询返回 `0` 条；缺 `--org` 或 `--org unassigned` 均以退出码 `2` 拒绝（`PermissionError`）；仅显式 `--audit-role` 可查看 `unassigned`（`org_code IS NULL`）事件；原子回滚单测保留前一已发布版本 | PASS |

---

## 四、Wave-01 实施评审整改关闭核验（P1-1 / P1-2 / P2-1）

| 评审项 | 整改落盘与反例实测证据 | 关闭状态 |
|---|---|---|
| **P1-1**：身份冲突与命名空间隔离 | [0002_wave01_review_fixes.py](file:///Users/huangtao/Desktop/房屋安全知识库/migrations/versions/0002_wave01_review_fixes.py) 将 `buildings` 唯一约束更新为 `uq_buildings_ns_zhuang_code (source_namespace, zhuang_id, unique_code)`；[reconciler.py](file:///Users/huangtao/Desktop/房屋安全知识库/pipeline/ingest/reconciler.py) Step 1/Step 3 按 `source_namespace` 隔离，`exact_hit_attr_conflict` 标 `building.identity_conflict=true` 并入冲突队列同时返回 `building_id=NULL / pending_review`；实库 3 条 `exact_hit_attr_conflict` 事件 0 条进入 `building_track_timeline`，单测 `test_p1_1_namespace_isolation_and_no_cross_ns_merge`、`test_p1_1_exact_conflict_excluded_from_published_timeline` 通过 | **CLOSED** |
| **P1-2**：低分试跑不覆盖已发布版本 | [governor.py](file:///Users/huangtao/Desktop/房屋安全知识库/pipeline/ingest/governor.py) 与 [cli.py](file:///Users/huangtao/Desktop/房屋安全知识库/pipeline/ingest/cli.py) 在 `--allow-below-threshold` / `enforce_min_rate=False` 或任意轨道 `< 95%` / `denom=0` 时进入试算模式（`status='trial'`, `published=False`, `timeline_rows_written=0`），不改写 `building_track_timeline`、`governance_publish` 与 `import_batch`；单测 `test_p1_2_below_threshold_trial_preserves_published_timeline` 验证原 `publish_id` 与已发布时间轴完好不变 | **CLOSED** |
| **P2-1**：跨文件重复事件多出处溯源 | [0002_wave01_review_fixes.py](file:///Users/huangtao/Desktop/房屋安全知识库/migrations/versions/0002_wave01_review_fixes.py) 将 `inspection_source` 唯一约束替换为 `uq_inspection_source_insp_raw (inspection_id, raw_id)`；[reconciler.py](file:///Users/huangtao/Desktop/房屋安全知识库/pipeline/ingest/reconciler.py) 在内容哈希未变提前返回前写入 `inspection_source ... ON CONFLICT (inspection_id, raw_id) DO NOTHING`；单测 `test_p2_1_multi_file_provenance_for_unchanged_duplicate_event` 验证两文件同事件生成 1 条 `inspections` 与 2 条 `inspection_source`，重导第二份文件新增 0 行 | **CLOSED** |
