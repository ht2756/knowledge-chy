# Wave-02（S3）G3 门禁独立核验报告（含复核与联合复审整改闭环）

- **核验日期**：2026-12-02
- **核验角色**：独立 Gate G3 Verifier（`verifier`）
- **门禁裁决**：**`G3 PASS`（含 [Wave-02 S3 复核](2026-12-01-wave-02-s3-review.md) 与 Wave 1+2 联合复审全部 P1/P2 整改闭环通过）**
- **代码基线与运行拓扑**：
  - Git 提交基线：`6285847`（含 `0004_wave02_s3_review_fixes` 及联合复审 3 项 P1 + 1 项 P2 修复）
  - 独立回归环境：通过 [full-regression.sh](file:///Users/huangtao/Desktop/房屋安全知识库/scripts/full-regression.sh) 在全新隔离容器组（`db` `wave03_disposable` + `report-worker` + `APP_ENV=test`）上运行 Alembic 迁移至 `0008_wave04_review_fixes (head)`，基线快照 `publish_id=1`（`batch_id=1`，`mapping_version='wave01-v1'`，`published_timeline_snapshot` 2,239 行）。
  - 渲染引擎：`house-safety-kb-report-worker`（Docker LibreOffice Headless + `Noto Sans CJK SC` / `WenQuanYi Zen Hei`，`healthy`），模板 `s3_repair_fund_v1`（[build_template.py](file:///Users/huangtao/Desktop/房屋安全知识库/templates/report/build_template.py)）。
  - 标准原件：`京建发〔2010〕272号`（[PDF](file:///Users/huangtao/Desktop/房屋安全知识库/data/standards/pdfs/京建发〔2010〕272号_北京市住宅专项维修资金使用审核标准.pdf)，6 页，SHA-256：`02349cefbf094389cf5d754d000402c3df730c5c572d40170445d54edd6051dc`）。

---

## 一、执行命令与总通过统计

```sh
bash scripts/full-regression.sh
```

- **全仓回归总计**：**561 passed, 0 failed, 0 skipped in 198.76s (0:03:18)**（`exit=0, remaining_project_resources=none`）
  - **Wave-01 回归（`tests/wave01`）**：**27 / 27 passed**（`test_s0_golden.py` 6 项、`test_gates_e2e.py` 3 项、`test_govern_timeline.py` 5 项、`test_ingest_reconcile.py` 6 项、`test_tracks_core.py` 7 项）。
  - **Wave-02 API、P1/P2 反例与联合复审回归（[test_g3_api.py](file:///Users/huangtao/Desktop/房屋安全知识库/tests/wave02/test_g3_api.py)）**：**15 / 15 passed**（`G3-01..G3-05` 5 项 + S3 复核 `P1-01..P1-05` 5 项 + 联合复审 3 项 P1 / 1 项双参数 P2 共 5 项）。
  - **Wave-02 真实浏览器三页全链路 E2E（[test_g3_browser.py](file:///Users/huangtao/Desktop/房屋安全知识库/tests/wave02/test_g3_browser.py) + [browser_e2e.mjs](file:///Users/huangtao/Desktop/房屋安全知识库/tests/wave02/browser_e2e.mjs)）**：**1 / 1 passed**（Chromium 1248 实测 FastAPI `uvicorn` + Vite + PostgreSQL + Docker `report-worker`，分别完成 **Case A 浏览器冻结+下载** 与 **Case B 缺证+刷新恢复+更正+应急+失败重试**，零 JS 异常、零未预期 HTTP 4xx/5xx、9 张脱敏截图与 3 份导出 PDF）。
  - **Wave-03 / Wave-04 回归**：**518 / 518 passed**（零倒退）。

---

## 二、G3-01 ~ G3-05 分项核验结果

| 门禁用例 | 核验内容与实测证据 | 裁决 |
|---|---|---|
| **G3-01 历史回放与 272 原页定位** | `org01029` 登录命中 S0 `试点 A 楼`（`building_id=8`），时间轴展示 `2023-11-16` 记录及脱敏原格 `K9/AD9/W9/AO9/H9/AH9/AF9/C9`（严禁 `A9/B9/AM9/AT9/BG9`）；S0-A 问答与冻结 PDF 明确标示“仅历史记录”，不将 `AF9` 写成当前资格；272 号条款 `1.2`（第 1 页）、`2.1`（第 1 页）、`2.2`（第 1 页）、`2.3`（第 2 页）、`4.5.1`（第 4 页，当年引用）、`4.5.3`（第 4 页，当年引用）均绑定规范页码且 `GET /api/v1/evidence/{id}/pdf` 返回 `%PDF-` 字节流（SHA-256：`02349cef...6051dc`）。 | **PASS** |
| **G3-02 缺证与紧急分支隔离** | S0-B 对 `q_completion_or_review_record`、`q_same_part_confirmed`、`q_within_warranty` 回答“不知道”后正常导出中文 PDF，明确声明不能证明维修已完成及无法判断是否修后复发，未复用 `AF9`；回放含“有脱落危险”的 `AD9` 及否定句（`“目前外墙没有正在掉块，也未发现楼体倾斜”`）均**未误触发**红色应急提示；输入 `“现在正在掉块，外墙饰面砖持续往下掉”` 后立即在页面顶部与报告首页置顶红色应急避险提示（含撤离与警戒指引），不要求用户近距离拍照或测量裂缝宽度；旧版标准请求与超范围请求正确拒答。 | **PASS** |
| **G3-03 可恢复、幂等、乐观锁与冻结修订** | `GET /api/v1/cases/{id}` 与浏览器刷新均完整恢复对话消息、`fact_version`、已确认/未知事实、待答问题与修订状态；`client_msg_id` 与 `idempotency_key` 同键同载重放返回原 `turn_id` / `revision_id`，同键异载返回 `409`；过期 `expected_fact_version` 在 `facts/confirm` 与 `report-revisions` 均返回 `409`；更正事实后 `case_fact` 原记录标 `superseded` 并关联 `superseded_by`，生成第 2 次修订时第 1 次修订 PDF 字节与 SHA-256 保持绝对不变。 | **PASS** |
| **G3-04 跨机构隔离与零泄漏** | 未认证访问返回 `401`；`org01047` 访问 `org01029` 的楼幢、时间轴、事项、对话、消息、事实确认、证据详情、272 PDF 流、报告修订、重试及下载全部返回 `404`；逐项校验 API JSON 与提取 PDF 文本，确认真实 `zhuang_id`、`unique_code`、`raw_id`、`jianwei_user_id`、`01029` 机构码及地址字段零泄漏；未核验条款 `4.3.2` 返回 `available=false, pdf_available=false, page_from=null, pdf_url=null` 且 `/pdf` 返回 `404`，绝不伪造页码。 | **PASS** |
| **G3-05 PDF Worker 失败重试与无模型降级** | 停止 `report-worker` 后冻结报告，`GET /download` 在 `pending` 与模拟渲染 `failed` 态均返回 `409`；`POST /report-revisions/{id}/retry`（及浏览器点击“重试渲染”）复用原 `revision_id` 且完全保持原 `report_json` 不变，重启 Worker 后由容器内 LibreOffice 渲染至 `ready`；在移除 `DEEPSEEK_API_KEY` 并将 `LLM_BASE_URL` / `TEI_BASE_URL` 指向不可达端口条件下，全流程（含 API 与浏览器 E2E）100% 正常跑通。 | **PASS** |

---

## 三、Wave-02 S3 复核与 Wave 1+2 联合复审整改闭环核验

| 复核项 | 实测方法与通过证据 | 关闭状态 |
|---|---|---|
| **S3 P1-01 ~ P1-05 & P2-01** | `test_p1_01..05`（引语/修好否定隔离、双快照旧轮次冻结 `409`、仅原格可抽条号标“当年引用”、`publish_id` 快照隔离与缺失 `409`、实盘 PDF SHA-256 篡改阻断）及 `test_g3_browser.py`（Case A 浏览器下载先于 Case B 并验证 4 段 / 8 原格 / 1,2,4 页）全部通过。 | **CLOSED** |
| **联合复审 P1（紧急引语与时序清除）** | `test_p1_joint_emergency_eyewitness_quote_and_temporal_clear`：`“现场人员刚刚说：“外墙正在掉块”，电梯已恢复正常”` 触发 `emergency_active=True`、写入 `case_fact` 并在 PDF 首页置顶避险提示；`“2023年记录写着楼体倾斜，现在已无此现象”` 返回 `emergency_active=False`、不写 `case_fact`、PDF 首页无避险提示；`“目前没有掉块，但楼体明显倾斜”` 保持 `emergency_active=True`。 | **CLOSED** |
| **联合复审 P1（仅改 H 列生成新修订）** | `test_p1_joint_column_h_only_change_creates_revision_and_isolates_p1`：同一 `source_record_id` 两版导入仅变更 `H` 列，`reconcile_batch` 识别更新 1 条、`inspection_revision` 增至 2 条、`inspections.raw_id` 与 `batch_id` 同步推进；绑定 `P1` 的旧案仍回放旧 `H` 原文，绑定 `P2` 的新案回放新 `H` 原文。 | **CLOSED** |
| **联合复审 P1（多批次互不遮蔽楼幢）** | `test_p1_joint_disjoint_multi_batch_preserves_buildings_and_pins_p1`：发布不相交的 Batch A（楼 X，`P1`）与 Batch B（楼 Y，`P2`）后，`GET /api/v1/buildings` 与新案同时可见楼 X、楼 Y 与基线 `试点 A 楼`，且旧案 `Case A` 仍严格锁定 `P1`。 | **CLOSED** |
| **联合复审 P2（僵尸 `rendering` 任务恢复）** | `test_p2_joint_stale_rendering_job_recovery[True/False]`：未超时 `rendering` 任务不被误抢占/重置；超过 `stale_after_seconds=90` 后 `POST /report-revisions/{id}/retry` 与 `report_worker.process_next_job` 均能复用原 `revision_id` 接管恢复并渲染出有效 PDF（`attempt_count >= 2`）；同时验证并发接管冲突与已完成冻结 PDF 防覆盖保护（拒绝覆盖，原 SHA-256 绝对不变）。 | **CLOSED** |

---

## 四、本轮全量回归导出 PDF 指纹（独立隔离目录）

本次全量回归（`/private/tmp/r0reg2b3aecc249b916ff3070.FTCJU6uQ/browser/`）浏览器实测点击下载的 3 份中文 PDF：

1. **Case A（`case_a.pdf`，`事项 #146`，S0-A 历史回放，无应急横幅）**：
   - 字节数：`178,000`，**SHA-256**：`1b173c8ccfcdb3ca3cfa016751257985c6534428d190411c43ccf19219383149`
2. **Case B 修订 #1（`case_b_rev1.pdf`，`事项 #147`，S0-B 缺证更正态，无应急横幅）**：
   - 字节数：`197,129`，**SHA-256**：`26533e169784e34e2c7216ad1353a6ba7bf9388fc53a5b8accf2428bcb6c39e9`（切回修订 #1 指纹一致）
3. **Case B 修订 #2（`case_b_rev2_emergency.pdf`，`事项 #147`，“现在正在掉块”应急态 + 失败重试恢复）**：
   - 字节数：`221,371`，**SHA-256**：`04bd9a3c35ae522955d94c7b403d727e424b0b1c9a88cc30fbca41018b019239`

---

## 五、门禁结论

Wave-02 S3 所有放行门禁（`G3-01..G3-05`）、S3 复核（`P1-01..P1-05`、`P2-01`）与 Wave 1+2 联合复审（3 项 P1 + 1 项 P2）整改项，以及 Wave-01 / Wave-03 / Wave-04 全量回归测试已 **100% 通过（561/561 passed, 0 skipped）**，**正式签认 `G3 PASS`**。
