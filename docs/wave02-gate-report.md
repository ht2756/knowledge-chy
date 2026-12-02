# Wave-02（S3）G3 门禁独立核验报告（含复核整改闭环）

- **核验日期**：2026-12-01
- **核验角色**：独立 Gate G3 Verifier（`verifier`）
- **门禁裁决**：**`G3 PASS`（含 [Wave-02 S3 复核](2026-12-01-wave-02-s3-review.md) 全部 5 项 P1 与 1 项 P2-01 闭环通过）**
- **代码基线与运行拓扑**：
  - Git 提交基线：`1dbf307`（含 `0004_wave02_s3_review_fixes` 及全部 P1/P2 修复）
  - 数据库：`house-safety-db`（PG16，`healthy`），Alembic 当前版本 `0004_wave02_s3_review_fixes (head)`；已发布治理快照 `publish_id=1`（`batch_id=1`，`mapping_version='wave01-v1'`，`published_timeline_snapshot` 2,239 行）。
  - 渲染引擎：`house-safety-report-worker`（Docker LibreOffice Headless + `Noto Sans CJK SC` / `WenQuanYi Zen Hei`，`healthy`），模板 `s3_repair_fund_v1`（[build_template.py](file:///Users/huangtao/Desktop/房屋安全知识库/templates/report/build_template.py)）。
  - 标准原件：`京建发〔2010〕272号`（[PDF](file:///Users/huangtao/Desktop/房屋安全知识库/data/standards/pdfs/京建发〔2010〕272号_北京市住宅专项维修资金使用审核标准.pdf)，6 页，SHA-256：`02349cefbf094389cf5d754d000402c3df730c5c572d40170445d54edd6051dc`），S0 必需条款 `1.2/2.1/2.2/2.3/4.5.1/4.5.3` 全部 `transcription_verified=true`，未核验条款 `4.3.2` 保持 `false`，`track_standard_rule.review_status` 保持 `pending`。

---

## 一、执行命令与总通过统计

```sh
G3_ARTIFACT_DIR="$(mktemp -d)" PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m pytest -p no:cacheprovider -v tests/wave01 tests/wave02 --tb=short
```

- **总计**：**38 passed, 0 failed, 0 skipped in 54.45s**
  - **Wave-01 回归（`tests/wave01`）**：**27 / 27 passed**（`test_s0_golden.py` 6 项、`test_gates_e2e.py` 3 项、`test_govern_timeline.py` 5 项、`test_ingest_reconcile.py` 6 项、`test_tracks_core.py` 7 项）。
  - **Wave-02 API 与 P1 反例集成（[test_g3_api.py](file:///Users/huangtao/Desktop/房屋安全知识库/tests/wave02/test_g3_api.py)）**：**10 / 10 passed**（`G3-01..G3-05` 5 项 + `P1-01..P1-05` 5 项）。
  - **Wave-02 真实浏览器三页全链路 E2E（[test_g3_browser.py](file:///Users/huangtao/Desktop/房屋安全知识库/tests/wave02/test_g3_browser.py) + [browser_e2e.mjs](file:///Users/huangtao/Desktop/房屋安全知识库/tests/wave02/browser_e2e.mjs)）**：**1 / 1 passed**（Chromium 1248 实测 FastAPI `uvicorn` + Vite + PostgreSQL + Docker `report-worker`，分别完成 **Case A 浏览器冻结+下载** 与 **Case B 缺证+刷新恢复+更正+应急+失败重试**，零 JS 异常、零未预期 HTTP 4xx/5xx、9 张脱敏截图与 3 份导出 PDF）。

---

## 二、G3-01 ~ G3-05 分项核验结果

| 门禁用例 | 核验内容与实测证据 | 裁决 |
|---|---|---|
| **G3-01 历史回放与 272 原页定位** | `org01029` 登录命中 S0 `试点 A 楼`（`building_id=8`），时间轴展示 `2023-11-16` 记录及脱敏原格 `K9/AD9/W9/AO9/H9/AH9/AF9/C9`（严禁 `A9/B9/AM9/AT9/BG9`）；S0-A 问答与冻结 PDF 明确标示“仅历史记录”，不将 `AF9` 写成当前资格；272 号条款 `1.2`（第 1 页）、`2.1`（第 1 页）、`2.2`（第 1 页）、`2.3`（第 2 页）、`4.5.1`（第 4 页，当年引用）、`4.5.3`（第 4 页，当年引用）均 `transcription_verified=true`，`GET /api/v1/evidence/{id}/pdf` 返回 `%PDF-` 字节流且 SHA-256 与原件一致（`02349cef...6051dc`）。 | **PASS** |
| **G3-02 缺证与紧急分支隔离** | S0-B 对 `q_completion_or_review_record`、`q_same_part_confirmed`、`q_within_warranty` 回答“不知道”后正常导出中文 PDF，明确声明不能证明维修已完成及无法判断是否修后复发，未复用 `AF9`；回放含“有脱落危险”的 `AD9` 及否定句（`“目前外墙没有正在掉块，也未发现楼体倾斜”`）均**未误触发**红色应急提示；输入 `“现在正在掉块，外墙饰面砖持续往下掉”` 后立即在页面顶部与报告首页置顶红色应急避险提示（含撤离与警戒指引），不要求用户近距离拍照或测量裂缝宽度；旧版标准请求与超范围请求正确拒答。 | **PASS** |
| **G3-03 可恢复、幂等、乐观锁与冻结修订** | `GET /api/v1/cases/{id}` 与浏览器刷新均完整恢复对话消息、`fact_version`、已确认/未知事实、待答问题与修订状态；`client_msg_id` 与 `idempotency_key` 同键同载重放返回原 `turn_id` / `revision_id`，同键异载返回 `409`；过期 `expected_fact_version` 在 `facts/confirm` 与 `report-revisions` 均返回 `409`；更正事实后 `case_fact` 原记录标 `superseded` 并关联 `superseded_by`，生成第 2 次修订时第 1 次修订 PDF 字节与 SHA-256 保持绝对不变。 | **PASS** |
| **G3-04 跨机构隔离与零泄漏** | 未认证访问返回 `401`；`org01047` 访问 `org01029` 的楼幢、时间轴、事项、对话、消息、事实确认、证据详情、272 PDF 流、报告修订、重试及下载全部返回 `404`；逐项校验 API JSON 与提取 PDF 文本，确认真实 `zhuang_id`、`unique_code`、`raw_id`、`jianwei_user_id`、`01029` 机构码及地址字段零泄漏；未核验条款 `4.3.2` 返回 `available=false, pdf_available=false, page_from=null, pdf_url=null` 且 `/pdf` 返回 `404`，绝不伪造页码。 | **PASS** |
| **G3-05 PDF Worker 失败重试与无模型降级** | 停止 `house-safety-report-worker` 后冻结报告，`GET /download` 在 `pending` 与模拟渲染 `failed` 态均返回 `409`；`POST /report-revisions/{id}/retry`（及浏览器点击“重试渲染”）复用原 `revision_id` 且完全保持原 `report_json` 不变，重启 Worker 后由容器内 LibreOffice 渲染至 `ready`；在移除 `DEEPSEEK_API_KEY` 并将 `LLM_BASE_URL` / `TEI_BASE_URL` 指向不可达端口条件下，全流程（含 API 与浏览器 E2E）100% 正常跑通。 | **PASS** |

---

## 三、Wave-02 S3 复核整改（P1-01..P1-05 & P2-01）闭环核验

| 复核项 | 反例实测方法与结果 | 关闭状态 |
|---|---|---|
| **P1-01** 当前险情识别边界 | `test_p1_01_emergency_temporal_and_quote_isolation` 验证：`“请回放旧报告中‘楼体倾斜’的记录”` 与 `“旧报告说‘外墙饰面砖正在脱落’，但现在已经修好没有再脱落”` 均 `emergency_active=False` 且不写入 `case_fact`、导出 PDF 首页无应急横幅；`“外墙饰面砖正在脱落”` 与 `“旧报告说无掉块，但现在正在掉块”` 均 `emergency_active=True` 且 PDF 首页置顶避险提示。 | **CLOSED** |
| **P1-02** 事实版本推进与旧快照冻结拦截 | `test_p1_02_versioned_fact_bump_and_stale_snapshot_freeze_blocked` 双快照验证：Turn 1 正常问询并冻结 Rev 1 后，Turn 2 上报掉块使 `fact_version` 由 `1` 原子推进至 `2`（同 `client_msg_id` 重放不二次推进）；尝试对旧快照 `turn_1` 用新 `idempotency_key` 冻结均返回 `409 Conflict`；Rev 2 首页置顶应急提示且 Rev 1 字节与 SHA-256 绝对不变。 | **CLOSED** |
| **P1-03** 历史“当年引用”严格出自原格 | `test_p1_03_historical_clause_citations_strictly_from_cells` 校验边界函数（`14.5.10` 不误匹配 `4.5.1`）及 3 组隔离记录（无条号 / 仅 `4.5.1` / `4.5.1 + 4.5.3`）：时间轴 `standard_citations`、Turn `evidence` 与 `report_json` 仅对原格实际可抽取的条号标 `"当年引用"`，其余已核验条文仅标 `"核查对照..."`。 | **CLOSED** |
| **P1-04** `publish_id` 不可变快照隔离 | `test_p1_04_pinned_publish_snapshot_isolation_and_missing_409` 验证：在 `P1`（`publish_id=1`）建 Case 1，再发布含篡改 `W9/C9` 内容的 `P2` 并建 Case 2；Case 1 的时间轴、单元格摘录、问答与冻结报告严格仅读取 `P1`（`"多次局部维修"`），Case 2 严格读取 `P2`；Case 3 绑定缺失快照 `P3` 时直接返回 `409 Conflict`，不回退读取当前版本。 | **CLOSED** |
| **P1-05** 标准 PDF 实盘 SHA-256 校验 | `test_p1_05_live_pdf_sha256_mismatch_blocks_pages_and_download` 在隔离副本将 `pdf_path` 替换为另一有效 `%PDF-` 文件，确认 `GET /evidence/{id}` 返回 `pdf_available=False, page_from=None, page_to=None, pdf_url=None`、`GET /evidence/{id}/pdf` 返回 `404`、新轮次与报告预览不宣称物理页码；恢复原 PDF 后恢复正常定位与下载。 | **CLOSED** |
| **P2-01** Case A 浏览器冻结与下载补证 | [browser_e2e.mjs](file:///Users/huangtao/Desktop/房屋安全知识库/tests/wave02/browser_e2e.mjs) 在切入 Case B 前，直接在浏览器完成 Case A（`S0-A`）冻结、等待 `ready` 并点击 `下载中文 PDF` 下载保存 `case_a.pdf`；[test_g3_browser.py](file:///Users/huangtao/Desktop/房屋安全知识库/tests/wave02/test_g3_browser.py) 用 `pypdf` 校验其属 `事项 #78`、四段结构完整、含 `K9/AD9/W9/AO9/H9/AH9/AF9/C9` 八个原格及第 `1/2/4` 物理页且首页无误报应急提示。 | **CLOSED** |

---

## 四、本轮导出 PDF 指纹与产物留存（运行独有目录）

本次全量跑批（`G3_ARTIFACT_DIR` 独立临时目录，已同步留存至 `g3_artifacts_v2`）浏览器实测点击下载的 3 份中文 PDF：

1. **Case A（`case_a.pdf`，`事项 #78`，S0-A 历史回放，无应急横幅）**：
   - 字节数：`177,801`，页数：`3` 页
   - **SHA-256**：`59950328659ffcc87327954a217532d5884c6b3aea00d991099a420aa6cb16d9`
2. **Case B 修订 #1（`case_b_rev1.pdf`，`事项 #79`，S0-B 缺证更正态，无应急横幅）**：
   - 字节数：`197,360`，页数：`3` 页
   - **SHA-256**：`01e9059a4bebc01d5e57578f282a152b0679a5236a567c10e99c970586315219`（与浏览器切回修订 #1 展示一致）
3. **Case B 修订 #2（`case_b_rev2_emergency.pdf`，`事项 #79`，“现在正在掉块”应急态 + 失败重试恢复）**：
   - 字节数：`221,631`，页数：`3` 页
   - **SHA-256**：`f236ef581f49f032e10a78e1f7851133c606ad1db78ffbb78c6745b4c21803e5`

- **截图与渲染留存**：`/Users/huangtao/.gemini/antigravity/brain/62966407-1358-42ae-9f9d-722fc1e1f134/g3_artifacts_v2/`（含 `01_unknown_date_timeline.png` ~ `09_report_case_b_emergency_ready.png`、`case_a_page-*.png`、`case_a.pdf`、`case_b_rev1.pdf`、`case_b_rev2_emergency.pdf`、`e2e_summary.json`）。目视检查均确认 `Noto Sans CJK SC` 字体清晰、无“豆腐块”缺字、页眉页脚持续保留 `unreviewed` 与免责声明，且零敏感原始 ID 暴露。

---

## 五、门禁结论

Wave-02 S3 所有放行门禁（`G3-01..G3-05`）、[Wave-02 S3 复核](2026-12-01-wave-02-s3-review.md) 全部整改项（`P1-01..P1-05`、`P2-01`）以及 Wave-01（`G0/G1/G2`）回归测试已 100% 通过（38/38 passed），**正式签认 `G3 PASS`**，满足后续波次接入前置条件。
