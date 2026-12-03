# v2 管线第 0 批试拆报告（5 份）

- 日期：2026-12-03
- 范围：仅 `GB 55021-2021`、`DB11/T 637-2024`、`京建发〔2010〕272号`、`建村函〔2019〕200号`、`JGJ 125-2016` 五份。
- 未对全库 PDF 执行拆分或 OCR；未写入/覆盖 `data/standards_work/elements/`；未 git commit。
- 输出根目录：`data/standards_work/elements_v2/`。
- 解释器：`python3`；OCR：tesseract 5.5.2，chi_sim，300 DPI，`--psm 6`，临时目录 `data/standards_work/_ocr_tmp/`（跑完已清空）。
- 文档类型：五份均先不传 `--doc-type` 自动识别，结果全部正确；最终产物未使用显式 `--doc-type` 覆盖。

## 1. 总表

| 文件 | doc_type（自动/指定） | pages | clauses | chapters（正文） | tables | 正文/条文说明条数 | page_coverage | 6 项机检 | anomaly（severity/type） | L2 | 可否声称 L3 |
|---|---|---:|---:|---:|---:|---|---|---|---|---|---|
| GB 55021-2021 | engineering_standard（自动） | 74 | 225（正文 110 / 条文说明 108 / 附录 7） | 26（6 章 + 20 节；含条文说明共 52） | 11 | 110 / 108 | 74/74 = 100% | pass / warn / warn / warn / warn / pass | 47（warn 44，info 3）：clause_number_normalized 29、swallowed_clause 5、table_caption_missing 4、table_incomplete 3、clause_number_gap 2、toc_title_mismatch 1、ocr_suspect 3 | 是 | 否（见 §4；0 error，warn 已显式入队，可作 L3 导航态候选） |
| DB11/T 637-2024 | engineering_standard（自动） | 281 | 586（正文 227 / 条文说明 170 / 附录 189） | 52（11 章 + 41 节；另有附录节 24、条文说明 71，合计 147） | 66 | 227 / 170 | 281/281 = 100% | pass / warn / warn / warn / warn / pass | 66（warn 42，info 24）：clause_number_gap 24、table_caption_missing 7、swallowed_clause 4、ocr_suspect 3、table_incomplete 2、toc_title_mismatch 2、toc_body_mismatch 24(info) | 是 | 否（同上，L3 导航态候选） |
| 京建发〔2010〕272号 | policy_notice（自动） | 6 | 31（正文 31） | 4（1 总则 / 2 基本规定 / 3 工程项目范围 / 4 工程维修条件） | 0 | 31 / 0 | 6/6 = 100% | pass ×6 | 0 | 是 | 是（6/6 pass；未人工核验） |
| 建村函〔2019〕200号 | unnumbered_guideline（自动） | 5 | 11（正文 11，全部 synthetic_id=true） | 7（一、总则 … 七、鉴定结论与处理建议） | 0 | 11 / 0 | 5/5 = 100% | pass ×6 | 0 | 是 | 是（6/6 pass；未人工核验） |
| JGJ 125-2016 | engineering_standard（自动） | 52 | 113（正文 69 / 条文说明 44） | 23（7 章 + 16 节；含条文说明共 42） | 0 | 69 / 44 | 52/52 = 100% | pass / warn / warn / warn / pass / pass | 115（warn 93，info 22）：ocr_suspect 52、clause_number_normalized 33、toc_body_mismatch 23(info)、clause_number_gap 3、toc_missing 1、swallowed_clause 1、table_caption_missing 1、toc_title_mismatch 1 | 是 | 否（OCR 质量，见 §4） |

> 6 项机检顺序：1 物理页覆盖 / 2 目录对账 / 3 条号单调 / 4 吞条扫描 / 5 表格完整性 / 6 正文与条文说明分界。五份 `check` 退出码均为 0（无 error）。

### 1.1 GB 55021 关键验收

- `1.0.2`、`1.0.3`、`2.0.5` 均为**正文独立条文**，`page_from=11/11/12`，`is_mandatory=true`。
- `2.0.S` 原文保留在 `raw_text`，归一后 `clause_no=2.0.5`；`2.0.4` 的正文不再包含 `2.0.S`。
- `5.4.3` 原文 OCR 写作 `s. 4. 3`（第 24 页），v2 已按条号上下文归一为 `5.4.3`，`raw_text` 保留 `s. 4. 3`；不再报“缺号”。
- 全部 110 条正文 `is_mandatory=true`（GB 55xxx 强制规范）。
- 归一/污染条号全部在 `anomaly_queue` 显式登记（29 条 `clause_number_normalized`），未静默吞条。
- 表格号已归一：`表4. 1. 1 → 4.1.1`（16–17 页跨页合并）、`表8. 0. 3-2 → 8.0.3-2`、`表8.0.5 → 8.0.5`、`表B. 0. 6 → B.0.6`；表题不再含前导点号。

### 1.2 DB11/T 637-2024 关键验收

- 目录页识别为 5–10 页，正文起点 11 页；`page_coverage` 1..281 无缺页。
- 目录解析出 61 条（章/节/附录）；正文识别 11 章 + 41 节；附录 A–J 及附录内节 B.1…J.3 均入 `chapters`（附录节 `part=附录`）。
- 正文与条文说明同号并存：118 个条号同时存在于 `正文` 与 `条文说明`，联合键为 `(clause_no, part)`。
- 条文说明正文起点 214 页（209 封面、210 修订说明、211–213 自带目次已跳过）。

### 1.3 京建发〔2010〕272号 关键验收

- 章：`1 总则`、`2 基本规定`、`3 工程项目范围`、`4 工程维修条件`。
- `1.1【目的】`、`2.1【质量保修执行标准】` 均存在（`clause_no=1.1/2.1`，`heading` 以 `【…】` 开头）。
- 首页“发文字号/发文机构/成文日期”和末页“来源：…/https://…”未进入条文；正文 31 条全部 `text_layer`。
- metadata 已修正：`standard_code=京建发〔2010〕272号`、`version=2010`、`publish_date=implement_date=2010-05-19`；正文引用的 `DB11/641-2009` 不再污染本文件编号。

### 1.4 建村函〔2019〕200号 关键验收

- 7 个一级标题（一、总则；二、基本规定；三、场地安全性鉴定；四、房屋组成部分危险程度鉴定；五、房屋整体危险程度鉴定；六、防灾措施鉴定；七、鉴定结论与处理建议）全部落入 `chapters`（内部 id `S1`…`S7`，`synthetic_id=true`）。
- 11 个段落块 `S1.1`、`S2.1`、`S2.2`、`S3.1`、`S4.1`–`S4.3`、`S5.1`、`S6.1`–`S6.2`、`S7.1`；全部 `synthetic_id=true`、`clause_no` 以 `S` 开头，未伪造法定条号。

### 1.5 JGJ 125-2016（扫描件）关键验收

- 52 页全部 `extraction=ocr`，`readable=ocr_suspect`（52/52）；无 `unreadable`。
- `page_coverage` 1..52 完整；`review_ledger` 页级/条级 `verified=true` 数量均为 **0**，`verified_count=0`。
- 所有 134 个 `page_spans[].bbox` 均为 `null`（OCR 行无文本层坐标），未伪造坐标。
- OCR 条号/章标题归一后，正文已恢复 1–7 章：`5 构件危险性鉴定`、`6 房屋危险性鉴定`、`7 鉴定报告`，以及 `5.1–5.7`、`6.1–6.3` 等节；正文条数由 51 增至 69，说明中的 `5.1.x`/`5.2.x`/`5.3–5.6` 条目尽量恢复。仍保留 33 条 `clause_number_normalized` warn，部分 OCR 字词/条号仍有误读（见 §4）。
- 目录解析过少已由 check.py 显式告警：`toc_missing`（章级目录条目 0 条）+ `toc_body_mismatch`（7 个正文章均未出现在目录），不再“静默通过”第 2 项机检。

## 2. 与 v1 对比

| 文件 | v1 结果 | v2 结果 | 关键变化 |
|---|---|---|---|
| GB 55021-2021 | 211 条；`1.0.2/1.0.3` 被吞进 `1.0.1`，`2.0.S` 被吞进 `2.0.4`；正文/条文说明分界未识别 | 225 条（正文 110 / 条文说明 108 / 附录 7）；独立 `1.0.2`、`1.0.3`、`2.0.5`、`5.4.3`（OCR `s. 4. 3`）；正文/条文说明分界 54 页 | 吞条修复 + `s/S/$` 条号归一 + 条文说明分栏 + 表格号归一 + 页级 bbox/来源 |
| DB11/T 637-2024 | 613 条、71 章/节、67 表；目录/正文未做强对账 | 586 条、正文 52 章/节 + 附录节 24、66 表；主目录 61 条、目录对账 0 error | 去掉了表格行/交叉引用造成的假条与假附录；目录与正文、正文与条文说明分栏可对账 |
| 京建发〔2010〕272号 | 31 条、4 章；但首页曾被当封面，导致 `1.1`、`2.1` 等条款与章标题丢失 | 31 条、4 章；`1.1【目的】`、`2.1【质量保修执行标准】` 齐全；metadata 取本文件文号 | 政策件首页不再误判封面；文号/版本/日期取本文件，不再取正文引用的 DB11/641-2009 |
| 建村函〔2019〕200号 | **0 条**、7 章 | **11 条** S 块、7 章、全部 `synthetic_id=true` | 无编号导则真正切出段落块，且不伪造条号 |
| JGJ 125-2016 | 85 条、16 章/节、2 表（疑含 OCR 噪声） | 113 条（正文 69 / 条文说明 44）、23 章/节（正文）、0 表；52 页全 OCR、0 verified | 走通页级 OCR 链路；恢复 5–7 章及 5.1–5.7 节；OCR 仍导致字词误读，已入队，未补假数据 |

## 3. 本轮代码修复（仅 `pipeline/standards/v2/`）

> 修改文件：`pipeline/standards/v2/page_profile.py`、`pipeline/standards/v2/extract.py`、`pipeline/standards/v2/check.py`。未改 v1 的 `extract_elements.py` / `check_elements.py`，未改 app/web/migrations，未改缺口清单。

| # | 函数/位置 | 问题（修复前） | 修复后 |
|---|---|---|---|
| 1 | `page_profile._looks_cover` | 政策件/导则首页被当封面：京建发丢失 `1.1/2.1`，建村函丢失“一、总则/二、基本规定”，并产生 `S1.1` 重复 | 首页含发文字号、`一、`/`第X章`/`X.Y【…】` 结构时不判封面 |
| 2 | `page_profile._is_header_footer` | 任何纯数字行都被当页眉页脚删除，误删章号、目录页码、列表序号 | 纯数字仅在页面上下 12% 边带时剔除；OCR 无 bbox 时保留 |
| 3 | `page_profile._merge_heading_lines`（新增） | PDF 文本层按列输出，`4. 2`/`5. I`/`6. 8`/`附录A` 与标题分离，章/节/附录/目录识别失败 | 在最近 8 行内按同一基线和水平间距回填“编号 + 标题”，恢复 20 个 GB 节、DB11 41 节、附录标题 |
| 4 | `page_profile.EXPLANATION_TITLE` | 只认精确“条文说明”，GB 的“四、条文说明”未识别，条文说明被当正文/附录 | 支持中文序号前缀；GB `explanation_start_page=54` |
| 5 | `page_profile.detect_part_boundaries` | “起草说明”封面到条文说明之间（GB 47–53 页）及条文说明自带目次（DB11 209–213 页）被当条文 | 新增 `drafting_note_start_page`、`explanation_body_start_page`，`_build_stream` 跳过 |
| 6 | `page_profile` hybrid 分支 | 文本层 + OCR 双轨直接相加，GB 第 13 页出现重复条文 | OCR 仅补充文本层没有的内容，重复句丢弃 |
| 7 | `page_profile.WEB_FOOTER_PATTERNS` | “发文字号/发文机构/成文日期/实施日期”等网页元数据可能进入正文 | 扩充页脚/来源行规则 |
| 8 | `extract._normalize_number_token`、`NUM_HEAD` | `S` 不在 OCR 修复字符集，`2.0.S` 无法拆出 | `S/s→5`；GB `2.0.S → 2.0.5` |
| 9 | `extract.parse_toc`、`_toc_logical_lines` | GB 主目录只解析 2 条；条文说明自带目次污染主目录；页码列丢失；`•` 点线不识别 | 主目录限定正文前；回填“编号/标题/页码”三列；支持 `•`；GB 28 条、DB11 61 条 |
| 10 | `extract._build_stream` | 封面/版权/公告/前言/目次和起草说明进入正文流，产生假章假条 | 仅解析 `body_start` 之后、起草说明/条文说明正文之前的内容 |
| 11 | `extract._title_matches`、`_accept_chapter`、`_accept_section` | DB11 表格行 `5 雪、冰荷载`、`6 风荷载` 等被认作第 5–8 章 | 章/节标题必须与目录标题相容；不相容时要求顺序正确且后接条文 |
| 12 | `extract._appendix_heading`、附录去重 | 正文“应符合附录B的相关要求”被认作附录，DB11 出现假附录 B/D/E/F/H | 拒绝“的/中/规定/要求/采用…”开头或带句读的长标题；按 `(part, id)` 去重 |
| 13 | `extract.parse_engineering` | `5. I` 未归一为 `5.1`；附录内节 `part` 误写正文；裸章号无法识别 | 节号归一；附录节 `part=附录`；裸章号在页首且目录存在时按目录标题补章 |
| 14 | `extract.parse_policy` | 京建发阿拉伯数字章 `1.总则` 不识别，章为空 | 新增 `POLICY_ARABIC_CHAPTER_HEAD`，识别 1–4 章 |
| 15 | `extract.parse_guideline` | 文档大标题被切成 `S1.1`，与“一、总则”正文重复 | 第一个一级标题前的短标题行丢弃，不单独成块 |
| 16 | `extract.REFERENCE_REST`、`_is_reference_rest`、`TABLE_REF_REST`、解析循环 lookahead | “3.6.2 的规定采用”“4.3.5 条…”“B.3.5 采用”“B.0.2-2”等交叉引用被当新条文，造成重号与台账哈希校验失败 | 条号后接“的/条/、/-”或“按表…后接采用/规定/进行”时按正文处理；GB/DB11 重号清零，ledger 0 error |
| 17 | `extract._normalize_number_token`、`NUM_HEAD`、`CHAPTER_HEAD`、`SECTION_HEAD`、`_normalize_chapter_token`、`_clean_heading_title` | GB `s. 4. 3` 漏条；JGJ `s$ 构件危险性鉴定`、`s$.1.1`、`$.1.4`、`sS.6`、`S$.S$.2`、`S.1.4`、`6 ”房屋危险性鉴定` 无法识别 | 仅在行首条号/章号上下文把 `s`/`S`/`$` 归一为 5；GB 恢复 5.4.3；JGJ 恢复 5–7 章和 5.1–5.7 节；清标题前引号；raw_text 与 normalization_notes 保留 |
| 18 | `extract.extract_metadata`、`DOC_NO_RE` | 政策件 `standard_code` 误取正文引用的 `DB11/641-2009`，`version=2009` | policy 取本文件文号（京建发〔2010〕272号），版本/成文/实施日期取文号或日期行；guideline 仍保持 null |
| 19 | `extract.TABLE_CAPTION`、`_normalize_table_caption`、`_neighbor_table_title` | `表4. 1. 1` 被拆成 table_no=4 + title=`. 1. 1`；`表8. 0. 3-2` 同样错位；表题换行时丢失 | 表号支持点号内空白/全角点/OCR“一”连字符；表题可取自紧邻短标题，续表不取表头；GB 得到 4.1.1、8.0.3-2、8.0.5、B.0.6 等 |
| 20 | `check.check_toc` | JGJ 目录只解析出 1 条，第 2 项机检仍不报目录不完整 | engineering_standard 章级（含附录）目录 <2 条报 `toc_missing` warn；正文章级标题大量不在目录报 `toc_body_mismatch` warn（不报 error） |

修复后单测：`PYTHONPATH="$(pwd)/.venv/lib/python3.13/site-packages" python3 -m pytest tests/standards_v2 -q` → **42 passed**。

## 4. L2 / L3 判定（如实）

- **L2**：五份均达到。四件套齐全、JSON 可解析、`page_coverage` 1..N 100% 覆盖、无基础结构 error。
- **L3**：
  - `京建发〔2010〕272号`、`建村函〔2019〕200号`：6 项机检 6/6 pass，可声称 L3（导航态；`review_ledger` 仍全部未人工核验）。
  - `GB 55021-2021`、`DB11/T 637-2024`：0 error，但 6 项中各有 4 项为 warn（目录标题差异、跳号/吞条引用、表格表题）。所有 warn 已显式写入 `anomaly_queue`，按计划中“已修或显式标状态”的口径可列为 **L3 导航态候选**；但**不宜声称“6 项全部 pass”**，正式 L3 前建议人工抽检警告项（尤其表格与条文说明跳号）。
  - `JGJ 125-2016`：**不声称 L3**。仅完成 L2 + OCR 链路验证；虽然 5–7 章及 5.1–5.7 节已从 OCR 文本恢复，但仍受 OCR 字词/条号误读与目录缺失影响，不具备“全库检索/原页定位”的可靠导航质量；新增 `toc_missing` / `toc_body_mismatch` warn 已显式暴露该问题。

## 5. 本轮未做 / 已知限制

1. 仅处理上述 5 份；未对全库 PDF 执行拆分或 OCR。
2. 未做人工核验：五份 `review_ledger` 的页级/条级 `verified` 全部为 false，条级 `ai_diff_note` 仅对 OCR 来源标注“须对照原页图像核验”。
3. `GB 55021-2021`：
   - 2 条 `clause_number_gap`（其一为条文说明合并说明造成的范围跳号；`5.4.3` 已由 OCR `s. 4. 3` 归一识别，不再缺号）。
   - 5 条 `swallowed_clause` warn 为条文正文中的交叉引用（如“4.3.5 条”），已显式入队，不是静默吞条。
   - 表格 11 个：4 条表题未配对、3 条表格不完整（第 39/40/46 页）；`B.0.6` 续表表题留空，未强填表头。
   - 目录标题 1 处 OCR 差异：`6.9 结构描固技术` vs 正文 `结构错固技术`。
4. `DB11/T 637-2024`：
   - 24 条跳号 warn 绝大多数在 `条文说明`（说明按条号范围合并，如 3.1.1~3.1.3），正文仅附录 B.4.13 附近 1 条。
   - 24 条 `toc_body_mismatch` 为 info：附录内节（B.1 等）未逐条列入主目录，正文有、目录未列，非缺失。
   - 66 个表格中 7 条缺表题、2 条不完整；未逐表人工核对合并单元格。
   - 2 处目录/正文标题差异（OCR 或正文截断）：`11.4`、`附录F`。
5. `京建发〔2010〕272号`：3.1–3.10、4.1–4.10 等“节”级条目未单独建 `chapters`，仅保留 1–4 章；条文本身完整。如后续需要节级导航可再补。
6. `建村函〔2019〕200号`：条号为内部块号 `S…`，不是法定条号；块边界按一级/二级标题和换页切分，未做语义段落合并。
7. `JGJ 125-2016`：
   - 52 页全 OCR，所有页面 `ocr_suspect`；52 条 OCR warn。
   - 所有条文 `bbox=null`（OCR 无坐标），`page_spans` 134/134 为 null。
   - 章节索引已恢复 1–7 章及 `5.1–5.7`、`6.1–6.3` 等节；但章/节标题仍有 OCR 错字（如 `地基和危险性鉴定`、`符 写`、`一般规定 .`）。
   - 正文 69 条、条文说明 44 条，合计 113 条；较 v1 的 85 条更多，但含 33 条 `clause_number_normalized` warn，部分条号/字词仍为 OCR 误读，未补假数据。
   - 目录仍只解析出 1 条（`2.1 术遂0`），已由 `toc_missing` + `toc_body_mismatch` warn 显式暴露。
   - 未抽取到表格（v1 的 2 个表格未能可靠复现）。

## 6. 自检结果

- `find data/standards_work/elements_v2 -name '*.json' | wc -l` = **20**。
- `page_coverage` 页数：GB 55021 **74**、DB11/T 637 **281**、京建发 **6**、建村函 **5**、JGJ 125 **52**；页码集合均等于 `1..N`。
- GB 55021 正文可查独立 `1.0.2`、`1.0.3`、`2.0.5`、`5.4.3`（`is_mandatory=true`；`5.4.3` 原文 `s. 4. 3`）。
- JGJ 125 正文章级标题包含 `5 构件危险性鉴定`、`6 房屋危险性鉴定`、`7 鉴定报告`，正文章节数 23（7 章 + 16 节）。
- 建村函 11 条全部 `synthetic_id=true`、`clause_no` 均以 `S` 开头。
- JGJ 125 `review_ledger` 中 `verified=true` 条数/页数均为 **0**。
- `data/standards_work/elements/`：**88 个文件**，目录 mtime **Nov 30 09:13**，与基线逐文件 `mtime/size` 比对无变化。
- 单测：`tests/standards_v2` **42 passed**。
- 五份 `python3 -m pipeline.standards.v2.check --dir …` 退出码均为 **0**（本轮只重跑 GB、JGJ、京建发；DB11、建村函 JSON 未改动）。

## 7. 交付物清单

```
data/standards_work/elements_v2/
├── GB_55021-2021/{elements,page_coverage,anomaly_queue,review_ledger}.json
├── DB11_T_637-2024/{elements,page_coverage,anomaly_queue,review_ledger}.json
├── 京建发_2010_272号/{elements,page_coverage,anomaly_queue,review_ledger}.json
├── 建村函_2019_200号/{elements,page_coverage,anomaly_queue,review_ledger}.json
├── JGJ_125-2016/{elements,page_coverage,anomaly_queue,review_ledger}.json
├── _check/{GB_55021-2021,DB11_T_637-2024,京建发_2010_272号,建村函_2019_200号,JGJ_125-2016}.md
└── TRIAL_REPORT.md
```
