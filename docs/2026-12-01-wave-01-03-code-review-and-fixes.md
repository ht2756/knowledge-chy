# Wave 01–03 现行代码总纲对照 Review 与修复记录（2026-12-01）

- **对照总纲**：[`docs/2026-11-30-master-plan.md`](2026-11-30-master-plan.md)
- **参考基线**：[Wave 01 开发文档](2026-11-30-wave-01-s0-s2-dev-plan-gpt-6.2astra.md)、[Wave 02 开发文档](2026-11-30-wave-02-s3-dev-plan-gpt-6.2astra.md)、[Wave 03 开发文档](2026-12-01-wave-03-s4-s5-dev-plan.md)、[G0–G2 门禁报告](wave01-gate-report.md)、[G3 门禁报告](wave02-gate-report.md)、[Wave 03 执行记录](wave03-execution.md)
- **说明**：本记录仅覆盖现行代码工程实现、约束校验、文档对齐与已执行修复；**不替代 G4（300 句 / 100 题金标与真实模型消融）及 G5（逐轨盲测）的正式放行签认**。

---

## 一、总纲对照总览

| 波次 | 对应阶段 | 架构与核心约束落盘情况 | 本轮前遗留问题 | 修复后状态 |
|---|---|---|---|---|
| **Wave 1** | S0–S2（底座、4k 治理、时间轴） | `core/tracks/` 零 DB/Web 依赖；`BK`/`BM` 同名列独立保存；四步身份解析 + `source_namespace` 隔离；`exact_hit_attr_conflict` 不入时间轴；试算不覆盖已发布版本 | 跨批次发布时仅按 `batch_id` 置 `superseded`；Wave 1 文档命令行未同步 `--publish-mode`/`--source-manifest` | **已修复并对齐文档** |
| **Wave 2** | S3（单楼问答、Vue 三页、PDF） | S3 复核 5 项 P1 + P2-01 已闭环（险情时态/引号隔离、事务推进 `fact_version`、原格引用边界、不可变 `published_timeline_snapshot`、PDF 实盘 SHA-256 校验）；`unreviewed` 数据库约束锁死 | 缺失 `APP_ENV` / 强 `SESSION_SECRET` 启动拦截与登录限速；`0003` 确定性试点口令未在非开发态拦截；`evidence_repo` 未联合校验 `standard_page_audit` 与 `text_part`；Wave 2 文档状态过期 | **P1 安全与校验问题已修复；S7 Claim 全校验按规划留待 S7** |
| **Wave 3** | S4–S5（抽取、双通道检索、离线推断） | `core/extract`、`core/retrieval`、`core/inference` 零 DB/Web 依赖；时间切分 + 按楼全历史隔离 + `ZeroR` 对比 + 拒答计入分母 + `repair_fund` 反向阻断 | `wave03_store` / `wave03_persist` 无可执行的 PG16 入库与检索 CLI；`core/extract/model.py` 校验过严使大模型无法解决部位/极性歧义；标签路由缺层级 `部位:缺陷` 支持；4k 下 `repair_fund` 存在 G5 门禁死锁 | **工程断链、模型消歧、层级标签及总纲逐轨裁决口径已修复；G4/G5 正式人工金标与真机评测待执行** |

---

## 二、发现的问题与已实施修复明细

### 1. Wave 1：跨批次发布状态作用域与文档契约漂移

- **问题 1.1（P2）：`governance_publish` 跨批次发布未把同命名空间前序发布置为 `superseded`**
  - **原代码定位**：[`pipeline/ingest/governor.py`](../pipeline/ingest/governor.py) 原更新条件为 `WHERE batch_id = :bid AND status = 'published'`。当同 `source_namespace` 先后导入 `batch 1` 与 `batch 2` 并通过 `carry_snapshot` 合并生成新 `publish_id` 时，`batch 1` 的旧 `publish_id` 仍保留 `status = 'published'`，易使下游校验 `status = 'published'` 的离线脚本（如 `wave03_preflight`、`wave03_export`）继续采信已过期版本。
  - **修复措施**：在 [`pipeline/ingest/governor.py`](../pipeline/ingest/governor.py#L598-L608) 将更新范围调整为同 `source_namespace` 下所有 `'published'` 记录（`WHERE status = 'published' AND batch_id IN (SELECT batch_id FROM import_batch WHERE source_namespace = :ns)`），既保证同源最新快照唯一有效，又保留多命名空间测试隔离。
  - **回归验证**：[`tests/wave03/test_r0_ingest.py`](../tests/wave03/test_r0_ingest.py) 断言多批次连续发布后 `governance_publish` 中仅最新 `publish_id` 处于 `'published'`。

- **问题 1.2（P2）：Wave 1 交接命令与 `0002`/R0 后实际代码脱节**
  - **原文档定位**：[Wave 1 开发文档](2026-11-30-wave-01-s0-s2-dev-plan-gpt-6.2astra.md) 仍引用旧 `uq_buildings_zhuang_code`，且 `govern` 命令行未包含 R0 强制要求的 `--publish-mode` 与 `--source-manifest`。
  - **修复措施**：在 Wave 1 文档增补 `0002` 与 R0 后契约修订块，更新 `govern` 命令示例，并注明 `tier1_checklist.yaml` 第 1.2 条“或第三方”为业务延伸解释。

---

### 2. Wave 2：认证安全加固、条文页级可读性校验与文档同步

- **问题 2.1（P1 安全）：默认会话密钥静默回退、迁移硬编码试点口令、缺少登录限速**
  - **原代码定位**：[`app/config.py`](../app/config.py) 在未设置 `SESSION_SECRET` 时固定回退到公开字符串；[`0003_wave02_s3_schema.py`](../migrations/versions/0003_wave02_s3_schema.py) 预置 `org01029` / `org01047` 确定性盐哈希账号；[`app/api/auth.py`](../app/api/auth.py) 无登录失败限速。
  - **修复措施**：
    1. [`app/config.py`](../app/config.py) 与 [`app/main.py`](../app/main.py)：新增 `APP_ENV`（默认 `dev`），在 `create_app()` 与 `get_settings()` 启动阶段校验：当 `APP_ENV` 非 `dev`/`development`/`test` 时，缺失、`len < 32` 或等于开发默认值的 `SESSION_SECRET` 直接抛出 `RuntimeError` 阻断启动。
    2. [`app/services/auth.py`](../app/services/auth.py)、[`app/api/auth.py`](../app/api/auth.py)、[`app/api/deps.py`](../app/api/deps.py) 与 [`app/repo/auth_repo.py`](../app/repo/auth_repo.py)：新增滑动窗口登录失败限速（60s 内同客户端+用户名失败 5 次返回 `429`）；非 `dev/test` 环境下同时在登录与 Cookie 鉴权层拒绝 `wave02-s3-pilot:` 确定性盐哈希账号。
    3. [`.env.example`](../.env.example)：补齐 `APP_ENV=dev`、`SESSION_SECRET=`、`SESSION_COOKIE_SECURE=false`。
    4. [`migrations/versions/0006_wave03_fixes.py`](../migrations/versions/0006_wave03_fixes.py)：在非 `dev/test` 环境执行迁移时自动将仍使用 `wave02-s3-pilot:` 确定性盐的账号置为 `active = false`。
  - **回归验证**：[`tests/wave03/test_r0_app.py`](../tests/wave03/test_r0_app.py) `test_non_dev_env_blocks_default_session_secret_and_pilot_credentials` 验证生产配置缺/弱/默认密钥阻断启动、确定性试点哈希被拒与连续失败 `429`。

- **问题 2.2（P2）：`evidence_repo` 未联合校验 `standard_page_audit` 与 `text_part`**
  - **原代码定位**：[`app/repo/evidence_repo.py`](../app/repo/evidence_repo.py) 此前仅核验 `transcription_verified`、`download_verified` 与 PDF SHA-256，未检查条文 `text_part = '正文'` 及所涉页码在 `standard_page_audit` 中是否全部为 `'readable'`。
  - **修复措施**：在 [`app/repo/evidence_repo.py`](../app/repo/evidence_repo.py) 的 `evaluate_clause_row`、`get_verified_clauses_for_edition`、`resolve_evidence_detail` 与 `resolve_evidence_pdf_bytes` 统一强制校验 `c.text_part = '正文'` 及 `standard_page_audit.readability = 'readable'`，不满足时置 `pdf_available = false`、页码置 `None` 且 `/pdf` 返回 `404`。
  - **回归验证**：[`tests/wave03/test_r0_app.py`](../tests/wave03/test_r0_app.py) `test_clause_requires_readable_page_audit_and_main_text_part` 通过。

- **问题 2.3（P2）：Wave 2 文档状态与读取源过期**
  - **修复措施**：更新 [Wave 2 开发文档](2026-11-30-wave-02-s3-dev-plan-gpt-6.2astra.md) 头部与尾段状态为 `G3 PASS（38/38，含 5 项 P1 + P2-01 闭环）`，并将业务读取源统一修正为按事项 `publish_id` 读取 `published_timeline_snapshot`（缺失返回 `409`）。

---

### 3. Wave 3：抽取消歧、层级标签、PG16 入库检索 CLI 与门禁口径对齐

- **问题 3.1（P1）：PG16 持久化表缺乏入库与检索 CLI 入口**
  - **原代码定位**：`0005_wave03_store` 已建立 `wave03_index`、`wave03_extraction`、`kb_chunk`、`kb_embedding`、`backtest_run`、`inference_result`，但仅有底层函数而无端到端 CLI 将 S4 快照与 `enrich` 输出写入 PG16 并执行持久化表检索。
  - **修复措施**：
    1. [`pipeline/wave03_store.py`](../pipeline/wave03_store.py)：新增 `ingest_snapshot`（校验快照摘要、幂等写入 `wave03_index` / `wave03_extraction` / `kb_chunk`（含 `summary`、`observation`、`suggestion`、`clause` 四视图）与 `kb_embedding` 并原子置 `ready`）及 `search_persisted_chunks`（直接查询 PG16 `kb_chunk` + `kb_embedding`，支持 `pg_jieba` 全文、`pg_trgm`、向量余弦、标签 RRF 融合，按 `inspection_id` 归并视图得分后再按 `building_id` 去重，B 通道严格过滤 `confirmed` 规则、`正文` 与 `readable` 页审计）。
    2. [`pipeline/wave03_persist.py`](../pipeline/wave03_persist.py)：新增 CLI 入口 `python -m pipeline.wave03_persist {ingest-s4,persist-s5,query-s4}`。
    3. [`migrations/versions/0006_wave03_fixes.py`](../migrations/versions/0006_wave03_fixes.py)：为 `inference_result` 补齐 `edition_era TEXT` 列。
  - **回归验证**：[`tests/wave03/test_store.py`](../tests/wave03/test_store.py) `test_ingest_snapshot_and_persisted_search` 在 `public` 与 `wave01_isolated` 双 schema 均验证 `0004 -> 0006` 升级、`ingest-s4` 幂等重跑与 `query-s4` 三路融合命中。

- **问题 3.2（P1 门禁死锁）：4k 基线下 `repair_fund` 的 G5 结构性不可达**
  - **依据**：[Wave 3 执行记录](wave03-execution.md) 实测 2024-01-01 后 `repair_fund` 全机构可映射上限仅 `eligible=117, ineligible=0`，`N < 200` 且少数类 `n_min = 0 < 20`。
  - **修复措施**：在 [Master Plan](2026-11-30-master-plan.md) §6 与 [Wave 3 开发文档](2026-12-01-wave-03-s4-s5-dev-plan.md) 正式确立**逐轨裁决**口径：4k 基线因样本结构不足记 `未验证` 的轨道属合法终态，须保持该轨在线倾向功能关闭（仅展示历史统计）并待 S8 4w 重评；协议已执行且逐轨裁决可复现即可关闭 S5。同步登记 `0001`–`0006` 表增量与 `/auth/*`、`/evidence/*`、`/report-revisions/*` 增量路由。

- **问题 3.3（P2）：`core/extract/model.py` 校验退化为规则复述、`tags` 路由缺少 `部位:缺陷` 绑定**
  - **修复措施**：
    1. [`core/extract/rules.py`](../core/extract/rules.py) 扩展通用建筑构件/病害词表；[`core/extract/model.py`](../core/extract/model.py) 在严守 `SAFE` 脱敏白名单与“不编造 span/病害/数值、不篡改已知极性”前提下，允许 `validate()` 采信模型对规则未定部位（限于句内出现的 `PART`）和 `unknown` 极性的消歧输出。
    2. [`core/retrieval/contracts.py`](../core/retrieval/contracts.py)、[`core/retrieval/offline.py`](../core/retrieval/offline.py) 与 [`pipeline/indexing/offline.py`](../pipeline/indexing/offline.py)：`Tags` 新增可选 `triples`（`部位:缺陷:程度`），支持层级标签 Jaccard 并兼容既有扁平字段。
  - **回归验证**：[`tests/wave03/test_extract.py`](../tests/wave03/test_extract.py) 与 [`tests/wave03/test_retrieval_offline.py`](../tests/wave03/test_retrieval_offline.py) 新增对应单测全部通过。

---

## 三、修复后全量验证结果

在独立隔离 PG16 容器、独立报告渲染 Worker 与临时报告卷下执行全量回归：

```sh
bash scripts/full-regression.sh
```

- **测试通过统计**：**`216 passed, 0 failed, 0 skipped`（79.67s）**
  - `tests/wave01/`：27 项通过（`golden`、`gates_e2e`、`unit`）
  - `tests/wave02/`：16 项通过（`test_g3_api.py` 15 项 + `test_g3_browser.py` Chromium 三页 E2E 1 项）
  - `tests/wave03/`：173 项通过（含 `test_store.py` 10 项双 schema 迁移与 PG16 持久化检索、`test_backtest_retrieve.py` 24 项含 `S4_TEST_PG16=1`、`test_r0_app.py` 22 项、`test_r0_ingest.py` 1 项等）
- **资源清理**：脚本退出 `exit=0`，`remaining_project_resources=none`。
- **`core/` 依赖纯净性**：确认无任何 `fastapi`、`sqlalchemy`、`starlette`、`httpx` 导入。

---

## 四、后续待推进项（按总纲分期边界）

1. **R0 人工签认与标准扩展**：完成 272 号之外其余核心标准（`DB11/T 637-2024`、`GB 55021-2021`、`GB 50292-2015`）的逐页可读性审计（`standard_page_audit`）与转录核验，将 `track_standard_rule` 由 `pending` 核定为 `confirmed`。
2. **G4 / G5 正式真机评测（当前仍为 `未验证`）**：冻结人工双标裁决的 300 句抽取金标与 100 题检索相关性清单，接入内网 `deepseek-flash` 与 `BAAI/bge-m3` TEI 产出正式消融与 `safety` 盲测报告（`repair_fund` 保持 `未验证` 关闭倾向功能至 S8）。
3. **S6–S7 收口**：将原型问答逻辑（两级追问与 `ontology`）收口回 `core/`，并按总纲 §5.3 在 [`app/services/report_freeze.py`](../app/services/report_freeze.py) 落地 `claims[]` 跨区防拼凑硬校验（`ExportBlockedError`）与 `field_review` 入口。
