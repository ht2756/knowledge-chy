# S5 离线重放

在仓库根目录用 `python -m pipeline.backtest --schema` 查看输入 JSON 契约；
用 `python -m pipeline.backtest --input frozen.json > diagnostic.json` 重放外部 hits，仅作诊断。
不读取 `.env`，不调用检索服务，不写发布指针。逐题记录与事实来源 ID 属受控产物。

- 每份输入绑定单一授权机构、已发布语料、索引和模型摘要。无向量模型时用 `null`，不能据此认证混合检索。`inspection_id` 与 `track` 组成事件键；`building` 是跨期稳定的脱敏楼幢 ID。
- 外部 `hits` 的来源和排序前隔离不可验证。这条路径始终标 `gate_evidence=false`、`verdict=diagnostic_only`，即使全部数值达标，也不能作为门禁依据。
- `upper_bound` 是该索引配置含软权重的理论上界，不是本批最高分。`era` 是同轨冻结版次序号，未知填 `null`。`label` 是核实过的结果，不能确认则填 `null`。安全轨只接受单元层级 `Asu` 至 `Dsu`。
- 时间戳含时区，导出时统一使用项目当地时区；检测日用于严格早于过滤。保修期内、户内非共用、人为或第三方损坏均以“是即排除”为方向；`private_noncommon` 与“是否共用”的布尔方向相反。未核实填未知，不用最终标签补录。
- `calibration_start` 必填，在看盲测集前锁定。校准从 0.60 起按 0.05 递增，取首个非空且准确率达到 85% 的阈值。无阈值时报告按初始 0.60 给出诊断统计，但校准门禁失败。
- `unverified` 表示支持数或事实证据不足，`failed` 表示未达到门槛。即使指标为 `passed`，报告仍是 `draft`；逐题预测只供离线审计，不是本楼评级、资金资格或在线展示授权。

## 从冻结 S4 重建候选

```sh
python -m pipeline.backtest --input events.json --snapshot s4.json \
  --features questions.json --features-sha256 "$FROZEN_LEDGER_SHA256" \
  --pdf-root /controlled/pdfs > draft.json
```

`events.json` 使用同一 S5 契约，所有 `hits` 必须为空或省略。`questions.json` 包含
`publish_id`、`index_version`、`index_sha256`（S4 原文件摘要）、`export_sha256`（S5 原文件摘要）、
`mode` 和 `questions`。摘要按原始字节 SHA-256 计算，台账摘要应从独立冻结记录取得。
每条题目用 `inspection_id`、`track`、`features_at` 和经复核的观察 `text`，可加
`tags`、`structure`、`year`、`floors`；须恰好覆盖拆分后全部校准及测试事件。只准使用
预测时可得的特征，不用目标标签、建议或事后材料。摘要核验不替代来源复核。

重放先验证发布、索引、模型绑定和训练事件元数据，再将每题的同机构、同轨、严格早于检测日的
训练视图交给 S4 排序器；校准楼和测试楼的全部历史均不参与各路 Top 50。按楼去重后才取 Top 30。
向量模式要求 S4 `model` 是与 S5 一致的模型 SHA-256；纯文本无模型时两者均可为 null。
冻结的 `upper_bound` 对应 `路数 / 61 × 1.06`，`no_soft` 不乘 1.06。
默认 `reference`，以及所有非 `hybrid` 模式（包括 PG16 的消融），均只输出
`gate_evidence=false` 和 `diagnostic_only`。仅真实 PG16 的 `hybrid` 重放可生成门禁证据；
这不表示指标达标或允许发布。PG16 不可用时运行失败，不回退到 reference。

正式重放须在上述命令追加 `--backend pg16`，冻结台账同时写入 `backend: "pg16"` 和
`backend_sha256`。冻结前可用以下命令取得排序器与 PG 实现的组合摘要，再独立封存台账摘要：

```sh
python -c "from pipeline.backtest.retrieve import backend_digest; print(backend_digest('pg16'))"
```

PG16 需显式提供 `WAVE03_PG_URL`，仅使用指定本机 `wave03_disposable` 和会话临时表，不更新业务数据。
报告参数记录实际 backend 名称、实现摘要、模式及 PG 服务端和扩展版本。
