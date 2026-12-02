# S4 离线回放

`python -m pipeline.enrich extract INPUT.jsonl OUT [--replay CACHE.json]` 只读本地文件，不读取 API 配置或写库。输入须来自同一个已授权、已冻结的发布。每行包含唯一 `id`、`publish_id`、受控原格标识 `source_cell`、`track`（`safety` 或 `repair_fund`）、原文 `text`。若输入是格内截取的一句，另传 `cell_start`（默认 0）；不得先清洗原文再计算偏移。

`OUT/predictions.jsonl` 保存来源、输入文本 SHA-256、版本、质量、失败原因与原格 Unicode 字符半开区间。`width_mm` 和 `length_m` 为十进制字符串，未提供时为 null。逐行原子落盘；同输入、同版本和同回放可在同目录续跑，变更必须另选目录。回放文件是以 `core.extract.model.request` 的 `key` 为键、以冻结响应为值的 JSON 对象。

`python -m pipeline.enrich g4 GOLD.jsonl OUT/predictions.jsonl --gold-sha256 DIGEST`。金标行与预测共享来源字段、`cell_start`、`text_sha256` 和 `findings`，另含主场景 `scenario`。金标须由独立标注、裁决后冻结，调用方从受控清单提供预先登记的摘要。两轨各 80 positive、30 negative、20 template、20 mixed。退出 0 仅表示抽取子项达到微平均门槛；1 表示未通过或不可验证，2 表示输入或运行状态错误。软件不证明人工签认或楼组隔离，不代替检索消融。
