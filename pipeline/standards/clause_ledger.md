# Wave03 物理页台账

每版一份台账，只读取显式指定根目录内的 PDF。示例文件名均为占位符：

```sh
python -m pipeline.standards.clause_ledger init demo.pdf --pdf-root ROOT --edition DEMO-1 --standard-no DEMO --output draft.json
python -m pipeline.standards.clause_ledger export frozen.json --ledger-sha256 APPROVED_DIGEST --pdf-root ROOT --output channel-b.json
```

初始化只做物理页计数和 SHA-256，封面也计为第 1 页；不推断可读性。审核人对照独立来源核实版次、标准号、原件 SHA 和页数，再逐页查看原件，填写 `state`（`readable`、`ocr_suspect`、`unreadable`），未审保留 `pending`。页和条款的 `review` 都用 `{"reviewed_by":"审核人标识","reviewed_on":"2026-12-01","differences":"差异和处理结果，无差异也须明记"}`。

`clauses` 每项录入 `number`、`text_part`（正文或条文说明）、`parent`（父章/节）、`tables`（表题数组，可为空）、`first`、`last`（含首尾）、`text`（完整转录）。只有人工核对整条与物理页并解决全部差异，才写入条款 `review` 并置 `verified: true`。OCR 可供起草，不能代填人工记录。冻结整份 JSON 并在受控清单登记其**原始字节** SHA-256；导出使用已批准的摘要，不要临时对待验文件自行签认。内容变化须重新审核冻结。工具不认证审核人身份。

导出重新校验台账、PDF、实际页数和连续页段。与离线索引一致，转录还须匹配所报物理页的文本层；纯图像扫描件即使人工可读，也不进入此版索引。将 `clauses` 和 `clause_ledger` 并入受控快照，`excluded` 单独留作排除原因，不含排除项正文。适用轨道与版次授权仍由独立规则确定；导出不发布、不覆盖已有文件。
