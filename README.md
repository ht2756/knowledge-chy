# 房屋安全知识库

## 当前有效文档

| 文档 | 说明 |
|---|---|
| [`docs/2026-11-30-master-plan.md`](docs/2026-11-30-master-plan.md) | **总纲**：全项目唯一实施准绳（架构、数据模型、API、S0–S9 路线与验收门禁） |
| [`docs/2026-11-30-wave-01-s0-s2-dev-plan-gpt-6.2astra.md`](docs/2026-11-30-wave-01-s0-s2-dev-plan-gpt-6.2astra.md) | **第一波次开发文档**：S0 单楼金标、S1 数据库底座、S2 四千条治理与时间轴 |
| [第二波次开发文档](docs/2026-11-30-wave-02-s3-dev-plan-gpt-6.2astra.md) | S3 单楼问答、Vue 三页和 PDF；[历史 G3 签认](docs/wave02-gate-report.md) |
| [第二波次复核](docs/2026-12-01-wave-02-s3-review.md) | 当前发现、关闭条件和复验方式；历史签认不替代本轮复验 |
| [第三波次开发文档](docs/2026-12-01-wave-03-s4-s5-dev-plan.md) | S4 缺陷抽取与检索消融、S5 历史倾向离线评测；正式业务门槛不变 |
| [第三波执行记录](docs/wave03-execution.md) | 隔离库复验、真实基线样本上限、离线命令与尚未满足的放行条件 |
| [Wave 01–03 代码复核与修复记录](docs/2026-12-01-wave-01-03-code-review-and-fixes.md) | 对照总纲的现行代码 Review 问题清单、代码/迁移/文档修复及 216 项全回归结果 |
| [第四波次开发文档](docs/2026-12-01-wave-04-s6-s7-dev-plan.md) | S6/S7 内部原型可开工：AI 交叉核对、追问工作台、Claim 校验及四题联调；不代表 G4/G5 放行 |
| [第四波实现复核](docs/2026-12-02-wave-04-s6-s7-review.md) | 原始 Review 问题与复现证据；整改及最新验证见下一行 |
| [第四波修复与本机预览](docs/2026-12-02-wave-04-fixes-and-preview.md) | 17 组问题整改，0008 核验凭据迁移；561 项全回归及 32 项前端行为测试通过；含预览启动方法，正式倾向和人工签认继续关闭 |

## 资料目录

| 目录 | 内容 |
|---|---|
| [`docs/standards/`](docs/standards/) | 标准依据核查、要素口径、缺口清单与指标待办（总览见 `standards-report.md`） |
| [`docs/archive/`](docs/archive/) | 历史方案、评审与设计草案（已被总纲取代，仅作沿革留档，不作为实施依据） |

## 代码与数据

- `pipeline/standards/`：标准 PDF 要素提取与核查脚本
- `pipeline/explore/`：数据探索脚本
- `data/`：原始 Excel、标准 PDF 与中间产物（不入库）
