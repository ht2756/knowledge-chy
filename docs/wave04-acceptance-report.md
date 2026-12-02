# 第四波（S6 + S7）内部工程端到端验收报告

> 2026-12-02 勘误：本文件为修复前历史记录，不再单独作为当前放行凭据。下文“非夹具响应/实跑四题/25%一致率”的来源实际是代码构造的固定响应，应归类为工程比较器测试，真实模型运行数为 0、状态 `not_run`、一致率空。原分目录测试计数也应以 JUnit 为准。最新实现和复验见[第四波修复与本机预览](2026-12-02-wave-04-fixes-and-preview.md)；G4/G5 和真实人工签认不由本轮工程回归代签。

- **验收日期**：2026-12-02
- **验收角色**：独立端到端验收（`verifier-e2e`）
- **阶段裁决**：**第四波（S6 + S7）内部工程原型验收通过（`Wave-04 Internal Prototype PASS`）**；**`G4` / `G5` 维持 `未验证 / 待核验`（严禁改记 PASS）**，默认功能开关（`WAVE04_PROTOTYPE_ENABLED=False`、`FIELD_REVIEW_WRITE_ENABLED=False`、`LLM_OUTBOUND_ENABLED=False`）维持关闭。

---

## 一、全量回归与独立环境实测汇总

1. **全量回归命令**：`bash scripts/full-regression.sh`（独立一次性 PostgreSQL 16 容器 + 独立 Docker `report-worker` + 临时目录 `/private/tmp/r0reg0e700abaacd0e9fec13f.GeBLYA9p`）
   - **Alembic 迁移链路**：从基线 `0004_wave02_s3_review_fixes` 依次升级至 `0005_wave03_store` → `0006_wave03_fixes` → **`0007_wave04_s6_s7`**（单头收敛）。
   - **全量测试结果**：**`286 passed, 0 failed, 0 skipped`（耗时 `172.72s`）**，覆盖 Wave 01–04 全部单元、金标、迁移、API、LLM 网关、SSE/Worker 并发及真实浏览器 E2E：
     - `tests/wave01/`：27 passed
     - `tests/wave02/`：16 passed（含 `test_g3_api.py` 15 项 + `test_g3_browser.py` 1 项）
     - `tests/wave03/`：151 passed
     - `tests/wave04/`：92 passed（`test_core_domain.py` 27、`test_llm_gateway.py` 19、`test_s6_db_and_api.py` 4、`test_s7_claims_export.py` 3、`test_sse_and_worker.py` 3、`test_wave04_migration.py` 5、`test_wave04_e2e.py` 9 + 额外兼容子项）
   - **容器资源回收核查**：`project=r0reg0e700abaacd0e9fec13f exit=0 remaining_project_resources=none`（零残留容器、卷与网络）。

---

## 二、总纲 §6.1 四道联调题端到端实测留证

测试实现见 [test_wave04_e2e.py](file:///Users/huangtao/Desktop/房屋安全知识库/tests/wave04/test_wave04_e2e.py) 与 [browser_e2e.mjs](file:///Users/huangtao/Desktop/房屋安全知识库/tests/wave04/browser_e2e.mjs)。所有业务数据均为隔离库脱敏合成样本（禁用真实内网模型与外部网关）。

| 联调题 | 脱敏输入摘要 | 实测结果与逐域核对（Q&A / JSON / DOCX / PDF） | 裁决 |
|---|---|---|---|
| **① A 楼外墙又脱落无完工证据** | 选定含历史维修建议（`AO9` 建议局部维修）及废止版 `DB11/ 637-2015` 的脱敏 A 楼（双轨 `repair_fund + safety`），提问 `“A楼外墙又脱落，是否维修后复发？”`，确认缺失完工/复查材料 | 问答明确返回“无法确认”并列明“完工/验收记录”“复查记录”及同部位核实材料；`report_json`（`s7_multitrack_v1`）、下载 DOCX 及 LibreOffice PDF 完整包含 6 域结构（`本次确认事实与缺口`、`本幢历史事实回放`、`邻楼历史参考`、`风险与缺证判断`、`依据条文定位`、`建议与免责边界`）及 `已废止，仅作历史说明`，**均未把维修建议改写成已完工验收事实**；`review_status=unreviewed`，零敏感标识泄漏。 | **PASS** |
| **② 隔天更正“修过”为“只报修”** | 先确认 `q_completion_or_review_record="有（用户自述，未核验原件）"` 并冻结 Rev #1；刷新/重拉 `GET /cases/{id}` 后更正为 `"无"`；随后向原旧 `fact_version` 注入迟到 AI 响应 | 更正后旧版本推断立即退出当前视图，`repair_fund` 与 `safety` 双轨各自产出新版本 `case_inference_diagnostic`；迟到旧版本 AI 写入 SSE 事件 `crosscheck_completed_stale_version` 且**刷新 `GET /cases/{id}`、`GET /inference` 与 SSE 均不回退**；Rev #2 PDF/DOCX 正确反映 `"无"` 与“无法确认”，**重下 Rev #1 PDF 字节与 SHA-256 保持绝对不变**。 | **PASS** |
| **③ 提到隔壁 B 楼也有裂缝** | 确认 A 楼 `外墙` 事实后输入 `“隔壁B楼也有裂缝”`；选 `compare_reference` 后尝试将 B 楼 `Csu` 等级与邻楼 token 写入 A 楼 `current_case / current_facts` 提交导出 | 系统先返回 `status=needs_clarification`（反问“对比参考还是新建”），确认前后 A/B `case_fact` 均零污染；选 `compare_reference` 后仅出现脱敏 `neighbor_references`；故意把 B 楼等级拼入 A 楼结论提交 `POST /report-revisions` 被 **422**（`subject_mismatch`）阻断，DB 中**零新增 `report_revision` 与 `report_render_job`**。 | **PASS** |
| **④ 当前正在掉块 / 明显倾斜** | 关闭模型（`DEEPSEEK_API_KEY` 移除、`LLM_OUTBOUND_ENABLED=false`、不可达端口）输入 `“外墙墙皮正在往下掉块，且楼体明显倾斜”`；并测两条反例 | 主流程即时触发 `emergency_active=True`，首屏与报告首页/DOCX 首段置顶`【紧急避险提示】`（撤离、警戒、严禁靠近拍照或量宽），停止裂缝宽度等取证追问。反例①“请回放旧报告中‘楼体倾斜、外墙正在掉块’的记录”与反例②“旧档案曾记录外墙掉块但已无此现象，目前电梯已恢复正常，未见外墙掉块或倾斜”均 `emergency_active=False`，报告首页无误报横幅。 | **PASS** |

---

## 三、三条必测负向用例实测结果

| 负向用例 | 测试方法与脱敏输入 | 实测结果 | 裁决 |
|---|---|---|---|
| **① 两路 AI 同错（渗水成因无原格依据）** | 构造 A 楼合成证据包（原格 AD9 仅“外墙面砖局部空鼓、脱落”，无成因），两路非夹具响应均判定 `“外墙脱落系渗水导致”`；冻结 A 楼报告并直接提交该假设 Claim 到 `/report-revisions` | `run_ab_crosscheck` 产出 `outcome=insufficient`、`rule_validation=blocked`（`unsupported_cause_hallucination`）、`can_enter_report=False`；`GET /cases/{id}/inference` 内部 `ai_crosscheck` 保留该阻塞记录供内部查看，但冻结 `report_json`、DOCX、PDF **正文与附注均零出现“渗水”**；直接提交该假设 Claim 绑定 AD9 原格被 `core/report/validator.py` 拦截并返回 **422**（`hallucinated_fact`），无修订或作业入库。 | **PASS** |
| **② 同机构 A/B 错楼隔离** | 隔离 PG 直连向 `turn_snapshot` 写入 `(case_id_B, conv_id_A, msg_id_A)`；同机构 `01029` 下为 A/B 建独立记录（B 含独有 `B_ONLY_SECRET_DESC_*`），订阅 Case A SSE 同时变更 Case B | DB 复合外键 `fk_turn_snapshot_case_conv` 直接抛出 `IntegrityError` 拒绝；Case A SSE 流仅接收 `case_id=A` 事件（零 `case_id=B` 事件）；Case A 恢复、推断、`report_json`、DOCX 与 PDF 中均零出现 B 楼独有描述。 | **PASS** |
| **③ 未核条文两路 AI 同意（漏“不”字反例）** | 写入 `4.9.9` 条文（正确 PDF SHA-256、物理第 2 页、`readable`、`正文`，文本故意漏“不”字，缺人工抽查 `transcription_verified=false`）；测检索、证据、PDF 流、出站包、两路 AI 同意及导出 | `GET /search/standards`、`GET /cases/{id}`、`GET /evidence/{id}` 均返回 `transcription_verified=false`、`citable=false`、`page_from=null`、`pdf_url=null`、`pdf_available=false`；`GET /evidence/{id}/pdf` 返回 **404**；出站包 `build_frozen_bundle` 报 `OutboundPolicyError(unverified_clause_rejected)`；`validate_ai_claims_against_rules` 在 `agreed_by_both=True` 下仍判 `unverified_clause` 拦截，DB `transcription_verified` 保持 `false`；提交导出返回 **422**（`unverified_clause`）。 | **PASS** |

---

## 四、A/B 交叉核对四类样例逐题表

数据来自 `bash scripts/full-regression.sh` 运行期内实测输出（见 [ab_crosscheck_matrix.json](file:///private/tmp/r0reg0e700abaacd0e9fec13f.GeBLYA9p/browser/wave04_browser/ab_crosscheck_matrix.json)，合成脱敏证据包 + 离线双路非夹具响应）。

| 样例类别 | 题号 (`claim_key`) | 来源摘要 | A 判断 | B 判断 | 规则校验 | 暂定结果 | 分歧 / 阻塞原因 | 待核验人 / 条件 |
|---|---|---|---|---|---|---|---|---|
| **同意 (`agree`)** | `k_agree` | `ev_02`（合成 AD9：外墙面砖局部空鼓脱落，`2023-11-16`） | 外墙面砖局部空鼓脱落（缺：`缺完工记录`） | 外墙面砖局部空鼓脱落（`support`，缺：`缺完工记录`） | `passed` | `agree`（`can_enter_candidate=True`, `can_enter_report=False`） | 无 | 缺完工记录；待人工复核确认后方可入报告 |
| **分歧 (`disagree`)** | `k_disagree` | `ev_03`（272号第 4.5.1 条，正文第 4 页） | 4.5.1 条款支持外墙空鼓脱落纳入核查 | 4.5.1 条款暂不支持直接认定（`contradict`，缺：`缺比例测算`） | `not_applicable` | `disagree`（`can_enter_candidate=False`, `can_enter_report=False`） | `model_b_contradict` | 需人工复核 A/B 分歧依据与现场比例测算 |
| **两路同错被阻断 (`both_wrong_blocked`)** | `k_both_wrong` | `ev_02`（合成 AD9，原格无成因记录） | 外墙脱落系渗水导致 | 外墙脱落系渗水导致（`support`） | `blocked` | `insufficient`（`rule_rejected`，`can_enter_report=False`） | `unsupported_cause_hallucination` | AI 推断成因（渗水）在绑定原格与已确认事实中均无依据，禁止进入报告 |
| **单路缺失 (`single_missing`)** | `k_single` | `ev_02`（合成 AD9，`2023-11-16`） | 原格记载外墙面砖局部空鼓脱落 | 失败（`finish_reason=length` 截断） | `not_applicable` | `insufficient`（`can_enter_report=False`） | `single_side_failed_or_missing` | 补齐双路完整 `stop` 响应或转人工核验，严禁标为一致 |

- **汇总统计（4 组样例合计）**：实际运行题数 `4`，一致 `1`，分歧 `1`，缺证/阻断 `2`（其中规则阻断 `1`、单路缺失 `1`），未运行 `0`；两路一致率 = `1 / 4 = 25.0%`（**分母 = 实跑题数 4，仅作双路一致性参考，不代表系统或模型准确率**）。

---

## 五、浏览器三页流、多窗口 SSE 重连与导出指纹留存

在 `bash scripts/full-regression.sh` 中经 Chromium Playwright 实测跑通（0 console error、0 page error、0 未预期 HTTP 4xx/5xx）：

1. **三页流与多窗口重连**：
   - `BuildingsView`：多轨（`repair_fund + safety`）勾选建档、时间轴显示现行标准与“日期未知（不伪造日期）”及“已废止，仅作历史说明（对应现行版 DB11/T 637-2024）”、未匹配楼幢弹窗新建事项。
   - `CaseQaView`：双标签页同开 Case A 均连接 `SSE 实时同步`，Window 1 确认/更正事实后 Window 2 自动同步至最新 `fact_version`，重载重连后状态完整一致；主动标准检索默认隐藏 `4.9.9`、勾选“含未核条文”后显示且禁用 PDF 链接（`<a>` 数为 0）；邻楼澄清卡隔离展示；紧急避险置顶红色 Alert 且停止裂缝宽度追问。
   - `ReportPreviewView`：完成 Rev #1 / Rev #2 / Rev #3 冻结、DOCX 与 PDF 浏览器按钮真实下载、`unreviewed` 与禁用复核提示展示，切回 Rev #1 重下 PDF 验证字节完全不变。
2. **本轮全量回归实测下载文件与 SHA-256（来自 `wave04_browser_summary.json`）**：
   - **Rev #1 PDF**（`case_a_rev1.pdf`）：`182,158` 字节，SHA-256 = `e9cb30cb52ea056a9f2004bdefeaacd857d60bf93f5a1c024526fda5cdd63f8d`
   - **Rev #1 重下 PDF**（`case_a_rev1_redownload.pdf`）：`182,158` 字节，SHA-256 = `e9cb30cb52ea056a9f2004bdefeaacd857d60bf93f5a1c024526fda5cdd63f8d`（**与初次下载完全一致**）
   - **Rev #1 DOCX**（`case_a_rev1.docx`）：`42,987` 字节，SHA-256 = `983588fd06a95b31750a43717f7e32b599d557753fdefc5d851ec7d0bee8b0c3`
   - **Rev #2 PDF**（更正 + 邻楼参考，`case_a_rev2.pdf`）：`182,662` 字节，SHA-256 = `fac3c2c09a524e68c0454b5716819e67545819f4b9a0a3913dca0c4179dad2dc`
   - **Rev #2 DOCX**（`case_a_rev2.docx`）：`43,013` 字节，SHA-256 = `213bde0295324106a7da4021b2bd55b97100c636e821afca4ca492b84164eb03`
   - **Rev #3 PDF**（紧急避险置顶，`case_a_rev3_emergency.pdf`）：`211,650` 字节，SHA-256 = `06e56e78f54443ca159f1c7bcaf08e7ca3acaf22052e529e9d7a2b5dc80e8c03`
   - **Rev #3 DOCX**（`case_a_rev3_emergency.docx`）：`43,271` 字节，SHA-256 = `924730c8f8a8924a54401d6178b2d2065c4ca92d18b0cefa5e1fd92883816eb6`
3. **浏览器截图留存路径（9 张）**：
   - 所在目录：`/private/tmp/r0reg0e700abaacd0e9fec13f.GeBLYA9p/browser/wave04_browser/`（另在独立跑批目录 `/tmp/w04_e2e_evidence/wave04_browser/` 同步留有一份复核副本）
   - `01_buildings_multitrack_abolished.png`、`02_case_qa_recurrence_and_tabs.png`、`03_report_rev1_ready.png`、`04_case_qa_corrected_fact.png`、`05_case_qa_neighbor_clarified.png`、`06_report_rev2_corrected_neighbor.png`、`07_case_qa_emergency.png`、`08_report_rev3_emergency_and_rev1_immutable.png`、`09_unmatched_building_case.png`

---

## 六、联调闭环缺陷台账与正式放行待核验项

### 6.1 本轮联调发现并已闭环修复的缺陷

| 编号 | 缺陷摘要 | 责任方与修复 | 复测状态 |
|---|---|---|---|
| **#24** | UI 选项值 `有（用户自述，未核验原件）` 与 `vocab.py`/`engine.py` 的 `有（用户自述，系统未核验原件）` 不一致，导致勾选“有相关记录”+“同一部位”误返 `verified_recurrence` | `@core-domain` 于 #25 在 `core/ontology/vocab.py` 与 `core/rules/engine.py` 兼容两种表述并补单测 | **已闭环通过** |
| **#29** | `detect_building_switch_intent` 对真实 `short_alias`（`试点 A 楼` 或 `框架结构（2005年/6层）`）把本楼提问 `“A楼外墙又脱落...”` 误判为换楼澄清 | `@core-domain` 于 #30 新增 `_extract_explicit_building_tags` 并限定无显式标签时不误触发 | **已闭环通过** |
| **#34** | `core/report/validator.py` 仅在 `current_case` 分支校验 `cause_inference`，导致 `self_history` 绑定 AD9 提交“渗水导致”绕过校验返回 202 | `@core-domain` 于 #35 将 `cause_inference` 反幻觉校验外提至全 `subject_type` 通用校验 | **已闭环通过** |

### 6.2 正式放行待核验台账（沿用方案红线，严禁越权签认）

| 待核验项 | 当前状态 | 关闭所需证据与负责人 |
|---|---|---|
| **G4 抽取与检索消融** | **未验证（不改记 PASS）** | 需独立双标裁决的 300 句金标、100 题相关性金标及绑定内网模型实测消融报告（待指派） |
| **G5 维修资金轨道正式盲测** | **未验证（样本门槛不可达）** | 补齐 2024 年后少数类（`ineligible ≥ 20`）真实来源并完成时间切分隔离盲测（待指派） |
| **G5 结构安全轨道正式盲测** | **未验证** | 固定楼组与时间切分、标定阈值并完成真实盲测指标验收（待指派） |
| **真实内网模型 (`deepseek-flash` / `bge-m3`) 联调** | **未接入（本轮离线/禁用模型通过）** | 内网端点联通、模型指纹固定与脱敏授权实测回放（待指派） |
| **现场复核实名签认** | **默认关闭（报告保持 `unreviewed`）** | 经授权业务复核人实名签认具体已导出修订，严禁系统或模型代签（待指派） |
