# 第四波 Review 修复与本机预览

日期：2026-12-02。对应 [17 组 Review 问题](2026-12-02-wave-04-s6-s7-review.md)。

**结果：本轮工程整改通过完整回归，561 passed / 0 failed / 0 skipped。前端 32 项行为测试与构建通过，本机预览已启动。** 正式在线倾向、G4/G5 与人工核验边界仍按下文保留，不由工程测试代签。

## 实现范围

本轮修复 S6/S7 内部原型的领域、证据、版本、前端与网关边界，并增加 `0008_wave04_review_fixes`。保持 G4/G5 未验证，不把工程测试、模型夹具或自动文字匹配当作业务签认。

| Review | 修复结果 | 验证入口 |
|---|---|---|
| R04-01 | 引用绑定不可改写的核验 Ledger 原始字节、版次、文本/原件摘要和物理页；机器匹配只生成待核；缺凭据或撤销立即禁止引用 | `test_review_standard_provenance.py`，29 个核验/迁移/旧下载场景 |
| R04-02 | 固定响应标 fixture；真实模型统计为 `not_run`、实跑 0、一致率空；纯比较器另计工程场景 | `test_wave04_e2e.py` 工程矩阵、`test_review_gateway_fixes.py` |
| R04-03 | 正文必须匹配权威证据或受控模板，再由服务器重建；客户端 assertion_type 不赋予改写权 | `test_review_domain_fixes.py`；新增 HTTP 测试确认 422 且零修订/作业 |
| R04-04 | 原件已核验与同部位肯定确认均为复发必要条件；报修/否定/未知不升级 | 领域自然语言变体测试 |
| R04-05 | 日期本身不再屏蔽当前险情，历史引述与明确解除继续区分 | 领域测试及真实 HTTP 日期险情回归 |
| R04-06 | 否定和引用不当作换楼确认，澄清前不改本楼事实 | 领域测试及真实 HTTP 邻楼零污染回归 |
| R04-07 | 条文必须属于事项选定现行版次及轨道，拒绝 Claim 偷渡旧版/跨轨引用 | 领域冻结与 Claim 反例 |
| R04-08 | 前端按对象、版本、请求序号更新；切楼废弃迟到请求，更正后不展示旧结果 | `web/tests` 响应乱序、切楼、更正失败场景 |
| R04-09 | 移除把目录抽样送入正式投票的路径，不再静默采用 0.60；旧未绑定正式结果不显示为 verified | 非默认阈值/缺参数测试均断言拒绝正式写入；展示独立历史目录样本数 |
| R04-10 | 构包时核对冻结事实版本；显式/离线/在线响应统一核请求摘要、角色、模型及提示版本 | 网关测试及迟到响应隔离 PG 测试 |
| R04-11 | A/B 分别验证自己的对象、日期和引用；只允许证据支持的陈述，不靠单个成因词拦截 | 比较器一致/分歧/两路同错/单路缺失测试 |
| R04-12 | 未知项受槽位或来源授权约束；每次请求和离线落盘重新核授权有效期、用途及实际接收方 | MockTransport 零外发/授权变更测试，无真实模型调用 |
| R04-13 | 确认事实不接受客户端 evidence_id，服务端为新事实签发自身 token | HTTP 422、版本不变和零错绑测试 |
| R04-14 | 同事项事件分配前持锁至提交；前端统一服务器事件名，断线后重新同步快照 | 两个真实 PG 事务测试、JS 事件矩阵、浏览器重连 |
| R04-15 | 恢复所有已答槽位的枚举及未知选项；后端拒绝非法枚举 | JS 刷新更正与领域类型测试 |
| R04-16 | 新建邻楼进入独立选楼/建档流程，不假装已创建、不继续写 A | JS 新建流程与对象边界测试 |
| R04-17 | 快照加载完成才可冻结；浏览器等待明确的新 revision_id，旧 ready 不算成功 | 409/旧修订/迟到轮询测试及两代浏览器流程 |

**R04-09 的边界**：修复方式是失败关闭错误的正式路径，并保留真实历史目录统计。当前未实现或启用与正式盲测严格绑定的在线检索适配器；发布一条离线回测记录不会自动开启本楼倾向。后续正式启用仍须绑定索引、模型指纹、查询特征、校准阈值与权重并独立验收。本轮不宣称完成这项正式业务能力。

## 迁移与测试凭据

`0008` 新增 `standard_review_ledger`、条文核验关联及约束。历史无凭据的 `transcription_verified=true` 会变为 false；不重写历史 `report_json` 或已生成文件。迁移仅在本轮隔离测试库与本机预览副本执行，未迁移原基线库。

复用真实人工凭据的入口是 `pipeline.standards.clause_ledger.import_reviewed_ledger`，要求显式提供已经批准的原始 Ledger 字节和登记摘要。没有人工核验时保持待核。

测试的合成核验用 `review_kind=synthetic` 明示，仅 `APP_ENV=test` 允许登记/引用；本机预览使用 `dev`，不安装这些凭据。G3 PDF 回归只模拟六条所需条款的核验状态，故意未核条文继续未核，不生成真实业务签认。

## 验证记录

- 首轮集成：`543 passed / 6 failed / 0 skipped`，549 项，197.71 秒；证据 `/private/tmp/r0regb16ec559cb94ad8e93c6.UCCGE61d`。保留失败记录，不与后续通过拼成一次全量结果。
- 定向 HTTP/PG：`tests/wave04/test_review_api_fixes.py` 11 通过，含无依据 Claim、日期险情、邻楼边界、错 token 和真实事务提交顺序。
- 定向导出：`tests/wave04/test_s7_claims_export.py` 3 通过，含 S3/S7、中文 DOCX/PDF、复核身份及旧文件哈希。
- 最终完整回归：`bash scripts/full-regression.sh` **561 passed / 0 failed / 0 skipped**，188.41 秒，包含 G3 与 Wave04 两代真实 Chromium E2E、SSE 真实断线重连、中文导出与旧修订哈希。证据 `/private/tmp/r0regb2d0a847a8bc7b7f777a.HlF5L3fi/pytest.xml`、`run.log` 及 `browser/`；脚本退出 `exit=0 remaining_project_resources=none`。
- 前端 `npm --prefix web run test:behavior` **32 passed**，`npm --prefix web run build` 通过。`git diff --check` 与 Python 编译检查通过；现有 Starlette/Alembic 弃用警告未作为业务失败。
- 最终 A/B 产物拆分为 `engineering_summary`、`real_model_summary`、`scenarios`：工程四类样例覆盖，真实模型实跑数 0、一致率空，不再用夹具宣称真实 AI 一致性。

## 预览操作

从仓库根目录执行：

```sh
.venv/bin/python scripts/preview.py start
.venv/bin/python scripts/preview.py status
.venv/bin/python scripts/preview.py refresh
.venv/bin/python scripts/preview.py stop
```

默认前端 `http://127.0.0.1:5173`、API `http://127.0.0.1:8000`，端口被占用时自动选空闲端口，以 `status` 输出为准。账号和随机密码仅保存于已忽略、权限 0600 的 `data/local-preview/state.json`，不写入提交。服务仅监听 loopback。

`start` 只读复制基线到独立 `wave04_preview` 数据库，保留旧冻结下载副本，新增预览 analyst 账号。`refresh` 重载 API/Worker，保留预览事项和文件；第一次 refresh 后可能需要重新登录。`stop` 仅回收脚本拥有的进程、容器与网络；预览导出文件留在本地。停止后重新 start 会重新复制基线，不保证保留临时库里的预览事项。

已对实际预览完成登录、选楼、问答、冻结与下载验证：试点 A 楼新建事项的中文 PDF 为 177,949 字节，SHA-256 `9145edde3946baa809e77bd2c2367db4634dc9193929c22db0baa9e0a281d94a`；DOCX 为 42,302 字节。此为本次预览首次修订，后续源代码更新或新修订不会改写该文件。
