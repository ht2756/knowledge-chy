# 全库文本层主底本 v2 拆分与 7 项机检批跑报告

- 生成时间：2026-12-03T12:11:20+0800
- 台账：`/Users/huangtao/Desktop/房屋安全知识库/data/standards_work/inventory/standards_inventory.json`
- 产物根目录：`/Users/huangtao/Desktop/房屋安全知识库/data/standards_work/elements_v2`
- 口径：`role == primary_master` 且 `action != ocr_required` 的文本层 PDF；`ocr_required` 扫描件与 v1 `elements/` 均不在本批统计内。（`JGJ 125-2016` 在台账中为 `re_extract`，故计入本批 87 份；它不在 12 份 `ocr_required` 扫描件之列。）

## a) 执行总览

- 计划：**87** 份
- 成功：**87** 份
- 失败：**0** 份
- 跳过（--skip-existing）：0 份

全部文件执行成功，无失败。

## b) 数据规模

- 条文总数：**25518**
  - 正文：15902
  - 条文说明：7040
  - 附录：2559
  - 其他：局部修订 17
- 表格总数：**1578**
- `page_coverage` 物理页 100% 覆盖：**87 / 87** 份

## c) L2 / L3 分层统计

口径：L2 = 四件套齐全 + 物理页 1..N 全覆盖 + 无 `structure_error`；L3 = L2 且 7 项机检全部 pass；L3 候选 = L2 且 7 项机检 0 error（允许 warn）。

- L2（结构拆分达标）：**82** 份
- L3（7 项机检全 pass）：**7** 份
- L3 候选（0 error，含 warn）：**42** 份
- 存在 error 的文件：**39** 份

> 注：同 part 重号已在本轮修复——同号再次出现按跨页续排/表引用并入原条，记 info 级 `clause_repeat_merged`（原文保留，不伪造条号）；`clause_duplicate` 及级联的 `review_ledger_invalid` 已归零。剩余 error 主要为目录对账、页不可读、吞条与表格完整性。

| edition_id | error 数 | 类型分布 | 未通过机检项 |
|---|---|---|---|
| CECS 148-2003 | 3 | toc_body_mismatch×3 | #2 目录 vs 正文对账 |
| CECS 161-2004 | 1 | structure_error×1 | #2 目录 vs 正文对账 |
| CECS 641-2019 | 3 | page_unreadable×2、toc_body_mismatch×1 | #1 物理页 100% 覆盖、#2 目录 vs 正文对账 |
| DB11/509-2017 | 1 | toc_body_mismatch×1 | #2 目录 vs 正文对账 |
| DB11/T 1190.1-2015 | 2 | table_duplicate×2 | #5 表格完整性 |
| DB11/T 1446-2017 | 3 | toc_body_mismatch×3 | #2 目录 vs 正文对账 |
| DB11/T 214-2016 | 2 | table_duplicate×2 | #5 表格完整性 |
| GB 50003-2011 | 1 | swallowed_clause×1 | #4 正文吞条模式扫描 |
| GB 50009-2012 | 3 | swallowed_clause×2、table_incomplete×1 | #4 正文吞条模式扫描、#5 表格完整性 |
| GB 50010-2010 | 5 | toc_body_mismatch×5 | #2 目录 vs 正文对账 |
| GB 50011-2001 | 98 | partial_revision_unresolved×1、toc_body_mismatch×97 | #2 目录 vs 正文对账 |
| GB 50011-2010 | 1 | table_duplicate×1 | #5 表格完整性 |
| GB 50017-2017 | 2 | swallowed_clause×1、table_duplicate×1 | #4 正文吞条模式扫描、#5 表格完整性 |
| GB 50023-2009 | 4 | page_unreadable×4 | #1 物理页 100% 覆盖 |
| GB 50144-2019 | 1 | toc_body_mismatch×1 | #2 目录 vs 正文对账 |
| GB 50165-1992 | 1 | structure_error×1 | #2 目录 vs 正文对账 |
| GB 50204-2015 | 16 | toc_body_mismatch×16 | #2 目录 vs 正文对账 |
| GB 50207-2012 | 4 | swallowed_clause×2、toc_body_mismatch×2 | #2 目录 vs 正文对账、#4 正文吞条模式扫描 |
| GB 50300-2013 | 1 | swallowed_clause×1 | #4 正文吞条模式扫描 |
| GB 50345-2012 | 2 | swallowed_clause×2 | #4 正文吞条模式扫描 |
| GB 50550-2010 | 94 | swallowed_clause×7、toc_body_mismatch×87 | #2 目录 vs 正文对账、#4 正文吞条模式扫描 |
| GB 55001-2021 | 2 | swallowed_clause×1、toc_body_mismatch×1 | #2 目录 vs 正文对账、#4 正文吞条模式扫描 |
| GB/T 20621-2006 | 1 | structure_error×1 | #2 目录 vs 正文对账 |
| GB/T 21431-2023 | 1 | structure_error×1 | #2 目录 vs 正文对账 |
| GB/T 50152-2012 | 1 | toc_body_mismatch×1 | #2 目录 vs 正文对账 |
| GB/T 50315-2011 | 17 | swallowed_clause×16、toc_body_mismatch×1 | #2 目录 vs 正文对账、#4 正文吞条模式扫描 |
| GB/T 50344-2019 | 3 | page_unreadable×2、toc_body_mismatch×1 | #1 物理页 100% 覆盖、#2 目录 vs 正文对账 |
| GB/T 50621-2010 | 9 | table_duplicate×1、table_incomplete×8 | #5 表格完整性 |
| GB/T 50784-2013 | 1 | toc_body_mismatch×1 | #2 目录 vs 正文对账 |
| JGJ 125-99 | 1 | structure_error×1 | #2 目录 vs 正文对账 |
| JGJ 145-2013 | 4 | swallowed_clause×4 | #4 正文吞条模式扫描 |
| JGJ 3-2002 | 1 | partial_revision_unresolved×1 | — |
| JGJ 3-2010 | 13 | swallowed_clause×7、toc_body_mismatch×6 | #2 目录 vs 正文对账、#4 正文吞条模式扫描 |
| JGJ/T 139-2001 | 2 | table_incomplete×2 | #5 表格完整性 |
| JGJ/T 152-2008 | 3 | page_unreadable×2、toc_body_mismatch×1 | #1 物理页 100% 覆盖、#2 目录 vs 正文对账 |
| JGJ/T 152-2019 | 1 | toc_body_mismatch×1 | #2 目录 vs 正文对账 |
| JGJ/T 23-2011 | 7 | page_unreadable×6、toc_body_mismatch×1 | #1 物理页 100% 覆盖、#2 目录 vs 正文对账 |
| JGJ/T 324-2014 | 5 | toc_body_mismatch×5 | #2 目录 vs 正文对账 |
| JGJ/T 384-2016 | 1 | toc_body_mismatch×1 | #2 目录 vs 正文对账 |

## d) 异常热力分布

### 全批 anomaly 类型 Top 10

| 排名 | 类型 | 总数 |
|---|---|---|
| 1 | ocr_suspect | 2511 |
| 2 | clause_number_normalized | 1336 |
| 3 | clause_number_gap | 1185 |
| 4 | swallowed_clause | 1145 |
| 5 | table_caption_missing | 979 |
| 6 | toc_body_mismatch | 977 |
| 7 | dirty_text_layer | 616 |
| 8 | clause_repeat_merged | 372 |
| 9 | toc_title_mismatch | 364 |
| 10 | table_incomplete | 213 |

### `dirty_text_layer` 命中 Top 15（疑似 PDF 自带劣质 OCR 文本层）

| 排名 | edition_id | 命中数 |
|---|---|---|
| 1 | GB 50017-2017 | 72 |
| 2 | GB 50205-2020 | 64 |
| 3 | GB 50550-2010 | 45 |
| 4 | GB 50009-2012 | 29 |
| 5 | GB/T 50315-2011 | 29 |
| 6 | JGJ 3-2010 | 29 |
| 7 | JGJ 8-2016 | 29 |
| 8 | GB 50003-2011 | 27 |
| 9 | GB 50345-2012 | 26 |
| 10 | JGJ 145-2013 | 24 |
| 11 | DB11/T 2294-2024 | 19 |
| 12 | GB 50207-2012 | 17 |
| 13 | GB/T 50784-2013 | 16 |
| 14 | GB 55021-2021 | 15 |
| 15 | GB 50204-2015 | 12 |

## e) 重点标准清单

### P0（首批核心 5 份）

| edition_id | 条数 | 表数 | 7 项机检 | 主要 warn |
|---|---|---|---|---|
| 京建发〔2010〕272号 | 31 | 0 | PPPPPPP | — |
| DB11/T 637-2024 | 584 | 134 | PWWWWPP | clause_number_gap×24、table_caption_missing×13、swallowed_clause×4 |
| DB11/637-2015 | 490 | 75 | PWWWWPW | clause_number_gap×23、table_caption_missing×13、table_incomplete×4 |
| GB 50292-2015 | 428 | 0 | PWWWPPW | ocr_suspect×212、clause_number_normalized×63、table_caption_missing×53 |
| GB 55021-2021 | 225 | 11 | PWWWWPW | clause_number_normalized×29、dirty_text_layer×15、swallowed_clause×5 |

### P1（Excel 高频）

| edition_id | 条数 | 表数 | 7 项机检 | 主要 warn |
|---|---|---|---|---|
| 京房地修字〔1999〕第930号 | 25 | 0 | PPPPPPP | — |
| DB11/509-2017 | 957 | 30 | PFWWWPW | clause_number_gap×57、ocr_suspect×55、clause_number_normalized×19 |
| DB11/T 509-2025 | 1035 | 32 | PWWPWPW | clause_number_gap×17、dirty_text_layer×8、toc_title_mismatch×2 |
| GB 50023-2009 | 377 | 0 | FWWWPPW | ocr_suspect×218、table_caption_missing×72、clause_number_gap×59 |
| GB 50011-2010 | 979 | 109 | PWWWFPW | clause_number_gap×35、table_caption_missing×18、toc_title_mismatch×10 |
| DB11/T 882-2023 | 308 | 1 | PPWPPPW | clause_number_gap×10、dirty_text_layer×4 |

> 机检状态缩写：P=pass，W=warn，F=fail；按 #1–#7 顺序给出。所有 `review_ledger.json` 均保持 `verified=false`，本报告不构成签认。

