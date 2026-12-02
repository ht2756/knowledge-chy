# 第三波执行记录（2026-12-01）

以[总纲](2026-11-30-master-plan.md)与[第三波开发方案](2026-12-01-wave-03-s4-s5-dev-plan.md)为准。本记录不是放行签认。未修改共享库、未向模型服务发送工作簿、未把新检索或推断接入 S3。

## 已验证的范围

- 最终全量回归：`bash scripts/full-regression.sh`，201 项通过、0 跳过、14 条依赖弃用警告。覆盖 Wave 01/02/03、两种 schema 的迁移、PG16 实际排序和浏览器下载。脚本在本机独立创建数据库与 Worker，输出 JUnit、浏览器截图、下载 PDF 和运行日志；退出时核查本轮容器、卷和网络均已清理。
- 从本机 4,000 行基线作只读逻辑备份，在独立 PG16、独立报告 Worker 和临时报告目录复测。基线发布 `1`，原工作簿 SHA-256 `4a6ec02bc43fe483f20a44c4b8666e604dfdd17d52cb968758226541ef50aff0`。隔离库从 `0004` 升至 `0005_wave03_store`。实测扩展 `vector 0.8.7`、`pg_jieba 1.1.1`、`pg_trgm 1.6`。
- Chromium 实际回放 S0-A，下载中文 PDF；检查四段、八个原格、物理第 1/2/4 页及“仅历史记录”。S0-B 实际验证当前险情、失败重试、新修订首页警示及旧 PDF 指纹。独立人工签认尚待完成。
- 仅对试点机构验证本地规则抽取：固定发布的 255 条轨道事件中，11 条目标标签不适用、2 条无 AD 原文；242 条导出，207 条有可保留的结果、35 条送复核。未调用模型，不能视作准确率。重跑输入 SHA-256 `2085ce386f4ed0b46563a39eec4517b453ddc798ef4d8e166988eb577b5de863`，预测 SHA-256 `d2d9962767e68e9479976feb62a06a6b90bc767f95159153a354789f93963ecd`。原文临时文件未入库或提交。

## G4 / G5

| 门禁 | 当前结论 | 仍缺的证据 |
|---|---|---|
| G4 抽取、检索 | 未验证 | 独立双标与裁决后冻结的 300 句、独立候选清单与 100 题相关性金标、绑定实际内网模型的回放和正式消融。不用合成夹具代替。 |
| G5 维修资金 | 未验证，当前样本门槛不可达 | `2024-01-01` 起，全机构合计的可映射且已归属样本上限仅为 `eligible=117`、`ineligible=0`，还未扣除时点、楼组等限制。不能调日期、跨机构混投或删除未知排除项来补数。 |
| G5 安全 | 未验证 | 同层级上限 `Asu=120/Bsu=225/Csu=37/Dsu=42`（合计 424）；另外 67 行不是该层级。上限不代表有效测试 N。尚无独立校准、冻结的可用时点及正式逐轨盲测指标。 |

## 操作入口

先验证 `DATABASE_URL` 指向隔离副本。下列命令均不启用在线检索；原格导出、模型缓存、条款审阅材料与评测明细只存受控目录，不进 Git。

```sh
python -m pipeline.wave03_preflight --publish-id 1
python -m pipeline.wave03_export --publish-id 1 --org "$AUTHORIZED_ORG" --output "$PRIVATE_DIR/cells.jsonl"
python -m pipeline.enrich extract "$PRIVATE_DIR/cells.jsonl" "$PRIVATE_DIR/run"
python -m pipeline.enrich g4 --help
python -m pipeline.standards.clause_ledger --help
python -m pipeline.indexing --help
python -m pipeline.backtest --schema
```

抽取及评分契约见[抽取说明](../pipeline/enrich/README.md)，原件、页段与人工差异登记见[条款台账说明](../pipeline/standards/clause_ledger.md)，拆分、近邻来源和拒答分母见[回测说明](../pipeline/backtest/README.md)。本地参考排序和外部提供的近邻仅供诊断；与 PG16 及同版本向量的结果不可混报。

恢复策略：本轮没有启用在线 A/B 或发布回测运行，没有旧组合切换动作可演练。维持已修复 S3；保留既有 PDF、来源和候选版本。待人工签认、正式评测和预生产演练完成后再决定是否接入，不能据单测开启开关。
