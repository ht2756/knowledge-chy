# 全库文本层主底本 v2 拆分与 7 项机检批跑报告

- 生成时间：2026-12-03T14:02:58+0800
- 台账：`/Users/huangtao/Desktop/房屋安全知识库/data/standards_work/inventory/standards_inventory.json`
- 产物根目录：`/Users/huangtao/Desktop/房屋安全知识库/data/standards_work/elements_v2`
- 口径：`role == primary_master` 且 `action != ocr_required` 的文本层 PDF；`ocr_required` 扫描件与 v1 `elements/` 均不在本批统计内。（`JGJ 125-2016` 在台账中为 `re_extract`，故计入本批 87 份；它不在 12 份 `ocr_required` 扫描件之列。）
- **分组**：本批成功 87 份中，真文本层主底本 **70** 份、扫描/伪文本件 **17** 份（属于 29 份扫描底本）。下文 b–d 与 L2/L3 指标**只统计 70 份真文本层**，扫描件单独列示，不参与文本层验收。

## a) 执行总览

- 计划：**87** 份
- 成功：**87** 份（其中真文本层 70 份）
- 失败：**0** 份
- 跳过（--skip-existing）：0 份

全部文件执行成功，无失败。

### 扫描件分组（不计入文本层验收指标）

| edition_id | 条文 | 表格 | error |
|---|---:|---:|---:|
| CECS 252-2019 | 90 | 0 | 0 |
| CECS 641-2019 | 273 | 0 | 3 |
| GB 50010-2010 | 15 | 0 | 5 |
| GB 50023-2009 | 377 | 0 | 4 |
| GB 50108-2008 | 529 | 0 | 0 |
| GB 50144-2019 | 229 | 0 | 1 |
| GB 50203-2011 | 266 | 0 | 0 |
| GB 50292-2015 | 428 | 0 | 0 |
| GB/T 21086-2007 | 318 | 0 | 0 |
| GB/T 50152-2012 | 337 | 0 | 1 |
| GB/T 50344-2004 | 490 | 0 | 0 |
| GB/T 50344-2019 | 1181 | 0 | 3 |
| JGJ 125-2016 | 113 | 0 | 0 |
| JGJ/T 139-2020 | 115 | 0 | 0 |
| JGJ/T 152-2008 | 52 | 0 | 3 |
| JGJ/T 152-2019 | 183 | 0 | 1 |
| JGJ/T 23-2011 | 74 | 0 | 7 |

## b) 数据规模

- 条文总数：**22364**
  - 正文：15064
  - 条文说明：5411
  - 附录：1889
- 表格总数：**1655**
- `page_coverage` 物理页 100% 覆盖：**70 / 70** 份
- 扫描件分组（不计入验收）：17 份，条文 5070，表格 0，error 28

## c) L2 / L3 分层统计

口径：L2 = 四件套齐全 + 物理页 1..N 全覆盖 + 无 `structure_error`；L3 = L2 且 7 项机检全部 pass；L3 候选 = L2 且 7 项机检 0 error（允许 warn）。

- L2（结构拆分达标）：**69** 份
- L3（7 项机检全 pass）：**7** 份
- L3 候选（0 error，含 warn）：**54** 份
- 存在 error 的文件：**9** 份

> 注：本轮已修复同类问题——同 part 重号按续行并入（`clause_repeat_merged`）；局部修订误路由、GB/T 1.1 二级条号、body_start 滞后、英文/乱码目录、吞条自身号误报、跨页同号续表，均已处理。剩余 error 仅目录对账 8 份（多为文本层缺标题/OCR 目录损坏）与 GB/T 20621-2006 文本层乱码（需 OCR）。

| edition_id | error 数 | 类型分布 | 未通过机检项 |
|---|---|---|---|
| CECS 148-2003 | 8 | toc_body_mismatch×8 | #2 目录 vs 正文对账 |
| DB11/T 1446-2017 | 3 | toc_body_mismatch×3 | #2 目录 vs 正文对账 |
| GB 50011-2001 | 1 | toc_body_mismatch×1 | #2 目录 vs 正文对账 |
| GB 50207-2012 | 2 | toc_body_mismatch×2 | #2 目录 vs 正文对账 |
| GB 50550-2010 | 2 | toc_body_mismatch×2 | #2 目录 vs 正文对账 |
| GB 55001-2021 | 1 | toc_body_mismatch×1 | #2 目录 vs 正文对账 |
| GB/T 20621-2006 | 1 | structure_error×1 | #2 目录 vs 正文对账 |
| JGJ 3-2010 | 6 | toc_body_mismatch×6 | #2 目录 vs 正文对账 |
| JGJ/T 324-2014 | 1 | toc_body_mismatch×1 | #2 目录 vs 正文对账 |

## d) 异常热力分布

### 全批 anomaly 类型 Top 10

| 排名 | 类型 | 总数 |
|---|---|---|
| 1 | clause_number_normalized | 861 |
| 2 | clause_number_gap | 815 |
| 3 | dirty_text_layer | 558 |
| 4 | table_caption_missing | 548 |
| 5 | toc_body_mismatch | 505 |
| 6 | swallowed_clause | 427 |
| 7 | clause_repeat_merged | 371 |
| 8 | toc_title_mismatch | 261 |
| 9 | ocr_suspect | 215 |
| 10 | table_incomplete | 203 |

### `dirty_text_layer` 命中 Top 15（疑似 PDF 自带劣质 OCR 文本层）

| 排名 | edition_id | 命中数 |
|---|---|---|
| 1 | GB 50017-2017 | 72 |
| 2 | GB 50205-2020 | 64 |
| 3 | GB 50550-2010 | 45 |
| 4 | JGJ 3-2010 | 30 |
| 5 | GB 50009-2012 | 29 |
| 6 | GB/T 50315-2011 | 29 |
| 7 | JGJ 8-2016 | 29 |
| 8 | GB 50003-2011 | 27 |
| 9 | GB 50345-2012 | 26 |
| 10 | JGJ 145-2013 | 24 |
| 11 | DB11/T 2294-2024 | 19 |
| 12 | GB 50207-2012 | 17 |
| 13 | GB/T 50784-2013 | 16 |
| 14 | GB 55021-2021 | 15 |
| 15 | GB/T 50621-2010 | 14 |

## e) 重点标准清单

### P0（首批核心 5 份）

| edition_id | 条数 | 表数 | 7 项机检 | 主要 warn |
|---|---|---|---|---|
| 京建发〔2010〕272号 | 31 | 0 | PPPPPPP | — |
| DB11/T 637-2024 | 584 | 134 | PWWWWPP | clause_number_gap×24、table_caption_missing×13、swallowed_clause×4 |
| DB11/637-2015 | 489 | 75 | PWWWWPW | clause_number_gap×24、table_caption_missing×13、table_incomplete×4 |
| GB 50292-2015 | 428 | 0 | PWWWPPW | ocr_suspect×212、clause_number_normalized×63、table_caption_missing×53 |
| GB 55021-2021 | 225 | 11 | PWWWWPW | clause_number_normalized×29、dirty_text_layer×15、swallowed_clause×5 |

### P1（Excel 高频）

| edition_id | 条数 | 表数 | 7 项机检 | 主要 warn |
|---|---|---|---|---|
| 京房地修字〔1999〕第930号 | 25 | 0 | PPPPPPP | — |
| DB11/509-2017 | 957 | 30 | PWWWWPW | clause_number_gap×57、ocr_suspect×55、clause_number_normalized×19 |
| DB11/T 509-2025 | 1035 | 32 | PWWPWPW | clause_number_gap×17、dirty_text_layer×8、toc_title_mismatch×2 |
| GB 50023-2009 | 377 | 0 | FWWWPPW | ocr_suspect×218、table_caption_missing×72、clause_number_gap×59 |
| GB 50011-2010 | 1000 | 108 | PWWWWPW | clause_number_gap×36、table_caption_missing×18、table_incomplete×10 |
| DB11/T 882-2023 | 308 | 1 | PPWPPPW | clause_number_gap×10、dirty_text_layer×4 |

> 机检状态缩写：P=pass，W=warn，F=fail；按 #1–#7 顺序给出。所有 `review_ledger.json` 均保持 `verified=false`，本报告不构成签认。

