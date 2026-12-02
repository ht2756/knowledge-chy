# 第二波次 S3 开发文档：单楼最小问答、Vue 三页与中文 PDF

GPT 6.2astra（依 Master Plan Review 增补冻结版）｜2026-11-30｜状态：已实施，G3 PASS（2026-12-01，38/38 + 5 项 P1 与 P2-01 复核闭环，见 [wave02-gate-report.md](wave02-gate-report.md)）。

总纲：[Master Plan §2、§4–6](2026-11-30-master-plan.md)。进入依据：[Wave-01 放行记录](wave01-gate-report.md) 已记录 G0/G1/G2 通过，S0 负责人已签认，且需已落盘 Wave-01 Review P1/P2 修复（含 `0002_wave01_review_fixes.py` 迁移与重治理发布的不可变快照 `published_timeline_snapshot`）作为 S3 读取前置条件；这是引用既有结果，不是本波次重新验收。样稿以[已签认的 S0-A / S0-B](../tests/wave01/golden/s0_report_samples.md)为准。

## 1. 用户能完成什么

从浏览器选 A 楼，查看 2023 年外墙记录，询问“当年怎么写”或“现在又脱落，是修后复发吗”，看到有原始出处的回答，并下载与预览同一修订的中文 PDF。业务数据只读已发布的治理结果；新增数据限于认证会话、评估事项、对话、事实、报告修订及渲染作业。夹具只作测试预期，不作为 API 数据源，不把样稿全文硬编码成回答。

只开放 `repair_fund` 单楼试点。允许受限意图、按钮和固定问句，不承诺任意自然语言识别；不匹配时给出可选意图，不推测。无需 TEI、在线 LLM、向量召回、相似案例或评级。完整追问工作台、SSE 推流、通用 Claim 校验和现场签认不在本波次（延后至 S5–S7）。

## 2. 工程目录与运行拓扑（对齐总纲 §2.2）

- **目录落盘**：后端落在 `app/`（`api/`、`models/`、`repo/`、`services/`、`workers/`，依赖共用 `core/`，严禁修改 `core/tracks/` 的零 DB/Web 依赖约束）；前端落在 `web/`（Vue 3 + Vite + Element Plus + Pinia + vue-router）；Word 模板落在 `templates/report/`；增量迁移落在 `migrations/versions/0003_wave02_s3_schema.py`（`down_revision = '0002_wave01_review_fixes'`）；测试落在 `tests/wave02/`（API 集成 + Playwright 浏览器回归）。
- **依赖与容器编排**：在 `pyproject.toml` 补入 `fastapi`、`uvicorn`、`docxtpl`、`pypdf`、`python-multipart`、`itsdangerous`（或等价密码/会话库）等 S3 依赖；在 [docker-compose.yml](file:///Users/huangtao/Desktop/房屋安全知识库/docker-compose.yml) 补充 `api`、`web` 服务（按需启用）及 `report-worker` 的真实执行方式。
- **LibreOffice Worker 契约**：`report-worker` 不再仅执行 `sleep infinity` 占位，改为通过共享私有卷（`REPORT_OUTPUT_DIR` 挂载 `/reports`）+ 轮询 `report_render_job`（或内网只读 HTTP 转换端点）执行 `soffice --headless -env:UserInstallation=file:///tmp/lo_profile_<job_id>`。`docxtpl` 模板**必须显式使用 [report-worker/Dockerfile](file:///Users/huangtao/Desktop/房屋安全知识库/docker/report-worker/Dockerfile) 已安装的中文字体**（`Noto Sans CJK SC` / `Noto Serif CJK SC` / `WenQuanYi Zen Hei`），避免容器缺宋体/黑体引发字体静默回退。

## 3. 读取真实证据，再生成回答

1. **会话鉴权与脱敏选楼**：服务端从 `HttpOnly` Cookie 认证会话取得 `user_id`、`org_code` 与角色，不从请求体接受机构或审计角色。试点账号只允许访问授权范围内的楼幢。按事项绑定的 `publish_id` 读取 `published_timeline_snapshot`（视图 `published_building_track_timeline` 仅作当前发布展示，不作为历史事项读取源；快照不可恢复时返回 `409`，严禁回退当前发布），不硬编码数据库主键、发布号或机构号；创建评估时把所用 `publish_id` 固定到事项上。`GET /api/v1/buildings` 返回内部代理主键 `building_id` 与脱敏展示别名（如 `"试点 A 楼｜2003年建 · 31层 · 钢筋混凝土结构"`），严禁向前端或 PDF 返回 `A/B/AM/AT/BG` 列对应敏感字段（原始 `id`、`幢id`、`唯一标记code`、`建委用户id`、`机构编码`）或地址。
   - **认证安全基线（后补加固）**：`APP_ENV` 非 `dev/development/test` 时，缺失或等于默认值的 `SESSION_SECRET`（及长度 `< 32`）必须阻断启动；`0003` 中的确定性试点账号仅限开发/测试夹具环境，非 `dev/test` 环境由应用层与 `0006` 迁移一并禁用；`/auth/login` 启用失败滑动窗口限速（`429`）。
2. **单元格摘录白名单**：依据实际 `inspection` 关联取源行和列白名单，生成不可猜路径的证据 ID（如不透明 Token / UUID）。历史事实返回 `self_history`、日期、脱敏原值和 `文件哈希/工作表/行/列`。面板提供授权后的单元格摘录，不下发整本 Excel 或完整原行。
3. **272 号条文原页入库与核对**：272 号条文按历史引用精确定位，不做向量匹配。S3 迁移/初始化阶段需把[272号 JSON](file:///Users/huangtao/Desktop/房屋安全知识库/data/standards_work/elements/%E4%BA%AC%E5%BB%BA%E5%8F%91_2010_272%E5%8F%B7_%E5%8C%97%E4%BA%AC%E5%B8%82%E4%BD%8F%E5%AE%85%E4%B8%93%E9%A1%B9%E7%BB%B4%E4%BF%AE%E8%B5%84%E9%87%91%E4%BD%BF%E7%94%A8%E5%AE%A1%E6%A0%B8%E6%A0%87%E5%87%86.json) 中 S0 必需条款（至少第 `1.2`、`2.1`、`2.2`、`2.3`、`4.5.1`、`4.5.3` 条）导入 `clauses`（`edition_id = '京建发〔2010〕272号'`），索引键包含文件指纹（`doc_sha256`）、版本、`text_part`（`正文`/`条文说明`）、条号与 PDF 物理页码（绑定[272号 PDF](file:///Users/huangtao/Desktop/房屋安全知识库/data/standards/pdfs/%E4%BA%AC%E5%BB%BA%E5%8F%91%E3%80%942010%E3%80%95272%E5%8F%B7_%E5%8C%97%E4%BA%AC%E5%B8%82%E4%BD%8F%E5%AE%85%E4%B8%93%E9%A1%B9%E7%BB%B4%E4%BF%AE%E8%B5%84%E9%87%91%E4%BD%BF%E7%94%A8%E5%AE%A1%E6%A0%B8%E6%A0%87%E5%87%86.pdf)），并在演示前逐项与原件核对后仅对已核条目置 `transcription_verified = true`。核对通过的历史条款显示“当年引用”，不显示“本案已适用”。G2 中适用矩阵及 Tier 1 清单仍为 `pending`。授权或原件不足时标为不可查看，不伪造链接；S0 必需条文无法回原页则 G3 不通过。
4. **标准版次策略（方案 A：默认最新现行版 + 预留历史覆写槽位）**：新建评估事项（`POST /api/v1/cases`）自动从 `track_standard_rule` 与 `standard_edition` 选定当前轨道最新现行有效版次（`status = '现行'` 且 `valid_to IS NULL`：S3 试点 `repair_fund` 对应 `京建发〔2010〕272号`；后续波次 `safety` 对应 `DB11/T 637-2024`、`GB 55021-2021`、`GB 50292-2015`）。S3 前端与问答保持单楼精简范围，**不制作复杂版本选择器**；本幢历史时间轴（`self_history`）继续原样展示各次历史检测的 `editions_raw`（明确“当年引用不等于本次适用”）。若用户在问答中要求按历史旧版或废止版次（如 `DB11/ 637-2015`）评估，系统统一回复“S3 在线评估仅采用当前最新现行标准，按历史旧版评估延后至 S4/S6（或需人工复核）”。`assessment_case.edition_overrides`（`JSONB NOT NULL DEFAULT '[]'::jsonb`）仅作结构预留，待 S4/S6 启用且指向已废止（`status = '废止'`）版次时，**UI 与 PDF 报告均须在显著位置渲染警示，标明所选废止版次及当前现行有效版次**。

| 场景 | 服务端行为 | 输出边界 |
|---|---|---|
| 历史回放 S0-A | 组合 K9、AD9、W9、AO9、H9、AH9、AF9、C9 对应的真实字段；每个历史结论附日期和原格 | 可说“当次记录为符合维修条件”；不能写成今天的资格或完工结论；`AD9` 含“有脱落危险”字样不得误触发当前红色避险 |
| 新事项 S0-B | 区分当前自述和旧档。优先问是否有上次完工/复查材料、是否能确认同一部位，允许“不知道” | W9 的多次维修、AH9 的临时修补不能证明 C9 建议工程已完成。不能确认复发；本次维修条件另行核实，不沿用 AF9 |
| 明确正在掉块 | 在一般意图及补问前处理；页面首屏与报告首句提示远离危险区域、勿靠近取证、联系物业或应急处置人员 | 不重复确认已明示的危险，不要求用户拍照、量宽或自行设置警戒；历史险情（如 `AD9`）或明确否定不能单独触发当前危险断言 |
| 回答未知或超出试点（含请求旧版标准） | 未知写入具体槽位，不再重复问；超范围返回“不支持此项研判”；若请求按历史旧版评估，提示“S3 仅采用最新现行标准，旧版评估延后至 S4/S6（或需人工复核）” | 可导出缺证报告；“用户说有材料”不等于系统已核验材料 |

## 4. 最小持久化与 API

在 `0002_wave01_review_fixes` 之后增量迁移（`0003_wave02_s3_schema.py`），遵循总纲命名，不改历史表语义：

- **认证与标准元数据补齐**：新增 `users`（`user_id`, `username`, `password_hash`, `org_code`, `role`, `active`）并预置本机构（如 `01029`）与其他机构（如 `01047`）试点测试账号；`standard_edition` 增补 `doc_sha256`、`pdf_path`；`clauses` 增补 `text_part TEXT NOT NULL DEFAULT '正文'`。
- **四级交互与快照防串对话（对齐总纲 §4.2）**：`assessment_case` 绑定 `org_code`、`building_id`、`publish_id`、`tracks`、`edition_overrides JSONB NOT NULL DEFAULT '[]'::jsonb`（预留供 S4/S6 显式指定历史旧版，S3 默认 `'[]'` 即自动选定最新现行版）、`status`、`fact_version`、`created_by`；`case_event` 记录状态流转；`conversation` 归属事项；`message` 建 `UNIQUE (conversation_id, client_msg_id)` 与 `UNIQUE (conversation_id, message_id)`；`case_fact` 记录 `question_id`、`fact_key`、`fact_value`、`source`、`verify_status`、`fact_version`、`superseded_by`；`turn_snapshot` 保留 `FOREIGN KEY (conversation_id, message_id) REFERENCES message (conversation_id, message_id)` 复合外键，冻结 `fact_version`、`publish_id`、回答与证据。
- **不可变修订与独立渲染作业**：`report_revision` 按 `(case_id, revision_no)` 唯一，保存 `turn_id`、`publish_id`、`fact_version`、`template_version`、`idempotency_key`（按 `case_id` 唯一）、`review_status`（固定默认 `'unreviewed'`）、冻结 `report_json`（四段正文 + 事实 + 证据摘录/定位）、`docx_path`、`pdf_path`、`pdf_sha256`、`status`（`frozen/void`）；新增 `report_render_job`（`job_id`, `revision_id`, `status`: `pending/rendering/ready/failed`, `attempt_count`, `error_message`, `docx_sha256`, `pdf_sha256`, `updated_at`），失败重试只更新作业记录，**严禁改写已冻结 `report_json`**。

以下均以 `/api/v1` 为前缀；路径遵循总纲，认证、证据与作业查询为 S3 必需路由（`/inference`、`/events`、`/search/standards`、`/field-review` 延后至 S5–S7）：

| 请求 | 输入与返回契约 |
|---|---|
| `POST /auth/login`、`POST /auth/logout`、`GET /auth/me` | 提交账号密码签发 `HttpOnly` Cookie 会话；`/me` 返回脱敏当前用户与机构范围（未登录返回 401） |
| `GET /buildings?q=`、`GET /buildings/{id}/timeline` | 当前机构可见的脱敏楼幢列表（支持无参列出试点楼幢及按别名/属性搜索）与 `published_building_track_timeline` 历史事件；空结果不拿别楼补位 |
| `POST /cases`、`POST /cases/{id}/conversations` | 提交 `building_id`、轨道（限定 `repair_fund`）、事项说明（`edition_overrides` 预留且 S3 固定空列表 `[]`，后端自动选定 `track_standard_rule` 中当前最新现行版次）；分别返回 `case_id/fact_version/publish_id`、`conversation_id`。刷新沿用原 ID |
| `POST /conversations/{id}/messages` | `client_msg_id, intent?, text, expected_fact_version`；返回 `turn_id, status, warning?, answer, questions[], evidence[], fact_version`。同键同内容重试返回原结果，不重复建轮次；同键异内容返回 409 |
| `POST /cases/{id}/facts/confirm` | 提交 `question_id, value, expected_fact_version`；在同一事务内以 `WHERE case_id = :id AND fact_version = :expected` 乐观锁推进版本、关联 `superseded_by`，**并生成一条更新后的系统/状态消息与新 `turn_snapshot`**，返回新 `turn_id, answer, questions[], fact_version`。旧版本返回 409 并提示刷新 |
| `GET /cases/{id}` | 恢复对话、最近 `turn_snapshot` 答复、已确认/未知事实、待答问题与各修订渲染作业状态；不因切页自动新建评估 |
| `GET /evidence/{id}`、`GET /evidence/{id}/pdf` | 校验机构归属后，`/evidence/{id}` 返回脱敏 Excel 单元格摘录或条文定位 JSON；`/evidence/{id}/pdf` 返回带 Cookie 鉴权的授权标准 PDF 字节流（供前端 `#page=<n>` 打开原页）；不接受客户端文件路径 |
| `POST /cases/{id}/report-revisions` | 按指定 `turn_id` 与 `expected_fact_version` 冻结，带 `idempotency_key`；返回 `202`、`revision_id`、`job_id` 及初始作业状态。前端不能上传最终正文 |
| `GET /report-revisions/{id}`、`POST /report-revisions/{id}/retry` | 查询单次修订冻结状态与渲染作业详情（供前端轮询）；渲染失败时 `/retry`（或同幂等键重提）复用原 `revision_id` 重建渲染作业，不重算/改写 `report_json` |
| `GET /report-revisions/{id}/download?format=pdf` | `ready` 才返回私有 PDF；`pending/rendering/failed` 未就绪返回 409；跨机构和不存在的 ID 统一 404 |

没有认证返回 401；文本为空或枚举非法返回 422。历史、证据、会话、作业状态与下载各自校验机构归属，不能仅靠界面隐藏按钮。

## 5. Vue 三页与导出

| 页面 | 核心操作 | 必须能观察的状态 |
|---|---|---|
| 楼幢档案 | 选 A 楼（含脱敏标签展示）、展开时间线、查看脱敏原格、发起事项 | 加载、无可见记录、原件无权限；时间轴未知日期单独展示且不伪造 |
| 单楼问答 | 选择历史回放或新事项，录入现象，回答补问（含“不知道”及更正事实）；点击证据查看单元格摘录或条款原页 | 明确区分“档案记载”“本次自述”“待补材料”；未知可继续出稿；当前危险提示置顶且历史危险不误报；刷新保留会话 |
| 报告预览 | 展示四段：历史事实回放、风险与缺证判断、依据条文定位、建议与免责边界；触发生成、轮询/重试与下载本修订 | 始终显示“辅助分析，未经专业鉴定，需现场复核”及 `unreviewed`；渲染中、失败可重试、成功可下载，不用旧文件冒充新报告 |

使用 Vue 3 + Element Plus，按路由保存业务 ID，前端不复制判定逻辑。预览与 `docxtpl` 共用冻结 `report_json`；LibreOffice Worker 使用独立 profile、已安装中文字体（`Noto Sans CJK SC` / `Noto Serif CJK SC` / `WenQuanYi Zen Hei`）和任务临时目录。渲染设置超时，成功校验 PDF 非空且页数/可读性有效后原子发布到私有 `REPORT_OUTPUT_DIR`，写 `pdf_sha256`。重复下载直接返回已存字节，不承诺重新转换得到相同字节。报告中用可读原格、标准号、条号和页码作离线引用，不嵌入本机路径或永久公开下载地址。

## 6. 开发顺序与放行门禁 G3

1. **资料与权限预检**：确认 Wave-01 Review P1/P2 修复已落盘（`0002_wave01_review_fixes.py` 迁移及 `0004` 不可变发布快照 `published_timeline_snapshot`），核对快照（`publish_id`）、`01029` 机构下的 S0 真实行与多事件/缺日期真实样例、可授权 272 号原页（含 `standard_page_audit` 可读性审计与 `text_part = '正文'`）并入库 `clauses`；准备本机构（`01029`）、其他机构（`01047`）两个测试身份与 `templates/report/` 模板。记录所用治理版本、PDF 指纹和模板版本。
2. **后端纵向打通**：`0003` 增量迁移与 272 号条款入库 → Cookie 会话鉴权与脱敏仓储 → 固定意图和补问 → `facts/confirm` 事务乐观锁与 `turn_snapshot` 推进 → 幂等冻结与 `report-worker` 渲染。先用接口测试完成 A/B 两条路径，再接前端。
3. **浏览器与 PDF**：实现三页和证据查看，连接独立 Worker；使用真实治理数据进行浏览器测试（含 `01029` 下带缺日期的真实时间轴检查）。故意停止 Worker 验证失败/重试恢复，再关闭模型服务重复主流程。

| 门禁用例 | 可执行检查与通过条件 |
|---|---|
| G3-01 历史回放 | 浏览器登录 `01029` 选 A 楼，完成 S0-A，下载中文 PDF；逐项比对签认样稿的四段关键含义与原格（`K9/AD9/W9/AO9/H9/AH9/AF9/C9`）。沿历史引文打开匹配版本、条号和第 1/2/4 物理原页，不以可点击代替定位正确 |
| G3-02 缺证与紧急分支 | S0-B 对两项补问答“不知道”，能导出，不能判本次符合或修后复发。仅回放含“有脱落危险”的 `AD9` 历史记录时**不误报**当前红色应急提示；另输入“现在正在掉块”，首屏/报告首句先避险 |
| G3-03 可恢复与幂等 | 刷新恢复同一对话；重复提交不增轮次或修订；更正事实后生成新修订，旧 PDF 仍按旧指纹下载；旧版本写入返回 409 |
| G3-04 隔离 | 未登录返回 401；`01047` 跨机构直接访问 `01029` 的楼、事项、消息、证据和 PDF 均不能得到内容（下载返回 404）；响应及 PDF 无禁用标识（`id`/`幢id`/`唯一标记code`/`机构编码`/地址）。证据原件失效时不给假页码 |
| G3-05 PDF 与降级 | 核对实际下载文件的首页、末页、已安装中文字体渲染效果、引文和四段内容；失败作业不标成功，重试复用原 `revision_id` 且不覆盖旧版。无 GPU、TEI 或 LLM 仍完成 A/B |

留存浏览器操作记录、脱敏截图、接口断言、原页对照、测试 PDF 及 SHA-256、回归结果和签认日期。G3 要求上述用例全通过且 Wave-01 回归不倒退；任何证据错楼、历史标签变成本次结论、危险提示延迟或误报、或越权下载均阻止放行。**G3 已放行（38/38，含 S3 复核闭环）；Wave 03 仅可离线准备，接入仍须通过 R0 复验与独立签认。**
