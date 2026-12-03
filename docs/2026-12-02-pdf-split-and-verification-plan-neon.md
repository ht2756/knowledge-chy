# 全库 PDF 依据结构化拆分与核验计划（neon）

- **日期**：2026-12-02
- **适用仓库**：`knowledge-chy`
- **阶段定位**：仅覆盖“全量依据盘点 → 页级提取与 OCR → 四类文档结构拆分 → 自动化机检 → 原文核验分级”。本阶段**不修改业务数据库与线上问答代码**，拆完验收后再进入下游落库与检索接入。

---

## 1. 现状基线与本轮必须修复的 5 类硬伤

| 问题维度 | 现状实测 | 本轮强制修正要求 |
|---|---|---|
| 来源文件未统一收口 | `data/standards/pdfs/` 直属 100 份 PDF、86 份 JSON；14 份未配对；3 份大小不一致（GB 50209-2010、GB 50341-2014、GB 50550-2010）；Excel 去重依据 123 条（22 条未获取） | 先做全量只读盘点，冻结“版次—来源文件—SHA256”台账；未获取件保留缺口记录，不从分母消失 |
| 文本层漏拆 / 吞条 | GB 55021-2021 PDF 第 11 页（书页 1）中 `1.0.2`、`1.0.3` 因 `1. o. 2` 写法被并入 `1.0.1`；现有 `check_elements.py` 报 0 错但查不出漏拆 | 增加目录对账、条号单调递增检查、正文内吞条模式扫描，命中全部进入 `anomaly_queue.json`，严禁静默吞并 |
| 表格与阈值信息残缺 | 现有 `extract_elements.py` 仅抓表题 `TABLE_CAP`，评级表/裂缝限值表丢失合并表头、单位与表注 | 增加表格专项提取，同步落盘 `markdown` + `rows_json` + 单位 + 表注，并合并跨页续表 |
| 扫描件无法过核验链 | 27 份 OCR 来源 JSON 质量参差；现有 `clause_ledger.py` 导出强依赖文本层匹配，导致扫描件即使人工核过也无法入库 | 扩展“页图 + bbox + 转录比对”的扫描件核验链，严禁仅凭 OCR 文本自动置 `verified=true` |
| 异构文件一刀切 | 建村函〔2019〕200号为无编号导则导致零条文 JSON；政策件、旧国标、地标编号形态各异 | 按 4 类文档形态路由拆分，无编号导则按节块拆分并标记 `synthetic_id=true`，绝不伪造条号 |

---

## 2. 怎么拆：五阶段标准化拆分流水线

> **目录隔离铁律**：本轮所有新产物先输出到 `data/standards_work/elements_v2/`，**禁止覆盖**现有 `data/standards_work/elements/`，待验收通过后再切换。

### 阶段 A：全量只读盘点与文件冻结

1. **四源合一**：合并 `data/standards/pdfs/` 主目录、补充目录/业务补件、历史旧底本、`data/standards_work/` 既有清单及 Excel 业务依据（结合 `pipeline/standards/basis_codes.py` 展开旧字典码），输出 `data/standards_work/inventory/standards_inventory.json`。
2. **两层登记（版次 vs 来源文件）**：
   - **版次层（`edition_id`）**：严格保留原编号、`/T` 标记与年份（如 `DB11/T 637-2024` 与 `DB11/637-2015` 独立登记），记录发布/实施日期、现行/废止状态、替代关系。
   - **文件层（`file_sha256`）**：同一版次若存在多个 PDF，全部登记并标注角色：`primary_master`（主底本）、`alt_source`（同版另一来源）、`partial_revision`（局部修订）、`commentary_only`（独立条文说明）、`deprecated_copy`（被替换底本），写明主底本选择理由。
3. **动作指派**：逐文件计算 SHA-256、物理页数、是否加密、逐页文字层密度，打上唯一处理动作：`reuse_and_audit`、`first_extract`、`re_extract`、`ocr_required`、`missing_source`。

### 阶段 B：逐页诊断与版面感知提取

改为**页级分流**（禁止整本盲目重跑 OCR），每页生成 `page_profile`：

- **可信文本页（`text_layer_ok`）**：使用坐标级解析器（PyMuPDF / pdfplumber）提取带 `bbox` 的文本块与阅读顺序，过滤页眉、页脚与标准号水印。
- **伪文本/水印页 & 局部扫描页（`watermark_only` / `mixed_scan`）**：单页字符数异常、去重字符极低、存在大面积扫描嵌图或高频私用区乱码时，仅对该页执行 ≥300 DPI 渲染与版面 OCR。
- **双页合扫页（`double_spread`）**：检测页面宽高比与中缝，拆分左右书页，同时保留 `physical_page`、`book_page_side`（`left`/`right`）及页内坐标映射。
- **双轨文本保留**：同时落盘 `raw_text`（PDF/OCR 原始转录）与 `clean_text`（仅做 NFKC 归一、私用区小数点修复、跨行断词拼接），**绝不做语义改写或摘要**；疑似污染条号（如 `1. o. 2`）写入 `normalization_notes` 并入异常队列。

### 阶段 C：四类文档分流的结构化切分

升级 `pipeline/standards/extract_elements.py`，先按 `doc_type` 分流，再执行严格层级拆分：

| `doc_type` | 代表文件 | 切分层级 | 专项规则 |
|---|---|---|---|
| `engineering_standard` | DB11/T 637-2024、GB 50292-2015、GB 55021-2021、GB 50023-2009、JGJ 125-2016 | `文件 → 部分(正文/条文说明/附录) → 章 → 节 → 条 → 款/项` | 正文与条文说明**同号并存**（联合键 `(edition_id, clause_no, part)`）；GB 55xxx 全条标 `is_mandatory=true`，其余标准仅在识别黑体强条或人工确认后标 `true`，否则置 `null` |
| `policy_notice` | 京建发〔2010〕272号、京房地修字〔1999〕第930号 | `文件 → 章/大项(一、/第一章) → 条(1.1/第一条/1.1【目的】) → 项` | 清理网页转发页脚（如官网来源行），完整保留文号与层级 |
| `unnumbered_guideline` | 建村函〔2019〕200号 | `文件 → 一级标题 → 二级标题 → 语义段落块` | 生成内部块号（如 `S1.1`）并标 `synthetic_id=true`，前端展示“按节定位”，不伪造法定条号 |
| `partial_revision` | 各标准局部修订件 | `修订件 → 目标标准号 + 目标条号 + 修订动作(修改/新增/删去)` | 独立留档并绑定生效日期，不覆写原版历史条文 |

**共性切分铁律**：
1. **跨页完整闭合**：跨页条文合并为单条，准确记录 `page_from`、`page_to` 及每段 `page_spans`（含页内 `bbox`）。
2. **表格完整还原**：识别并合并跨页续表（`续表 X.X.X`）；保留表号、表题、多级合并表头、计量单位、完整单元格及表注（`注：1...`），同时输出 `markdown` 与 `rows_json`，并反向关联所属 `clause_no`。
3. **公式与交叉引用**：公式保留原文本/LaTeX 候选及原页裁剪坐标；自动提取文内交叉引用（本标准条/表及其他标准号）写入 `cross_refs` 与 `referenced_standards`。

### 阶段 D：单底本标准输出 Schema

每份底本在 `data/standards_work/elements_v2/<edition_slug>/` 下输出 4 个确定性文件：

1. **`elements.json`**
   - `metadata`：`edition_id`、`standard_code`、`name_zh`、`version`、`status`、`source_pdf`、`source_pdf_sha256`、`page_count`、`doc_type`、`extractor_version`、`ocr_engine_version`
   - `chapters[]` / `appendices[]`：目录与正文实际起始页
   - `clauses[]`：`clause_no`、`part`（`正文`/`条文说明`/`附录`/`局部修订`）、`synthetic_id`、`parent_id`、`heading`、`raw_text`、`clean_text`、`text_sha256`、`page_from`、`page_to`、`book_page_from`、`book_page_to`、`page_spans`、`tables[]`、`cross_refs[]`、`is_mandatory`、`extraction_source`（`text_layer`/`ocr`/`hybrid`）、`needs_review`
   - `tables[]`：`table_no`、`title`、`parent_clause_no`、`part`、`page_from`、`page_to`、`headers`、`rows_json`、`markdown`、`units`、`footnotes`、`bbox`
   - `terms[]` / `referenced_standards[]`
2. **`page_coverage.json`**：物理页 `1..N` 全覆盖表，记录每页角色（封面/前言/目录/正文/附录/条文说明/空白）、提取方式、可读性状态（`readable` / `ocr_suspect` / `unreadable`）及落在该页的条号列表。
3. **`anomaly_queue.json`**：自动拦截队列（目录缺失、条号跳号、同 part 重号、正文内疑似吞条、表格列数异常、低置信 OCR、关键数值/否定词复核提示）。
4. **`review_ledger.json`**：沿用并扩展 `pipeline/standards/clause_ledger.py`，记录页级/条级核验状态、差异与签认，按原始字节 SHA-256 冻结。

### 阶段 E：6 项自动机检 + 原文核验链

升级 `pipeline/standards/check_elements.py`，必须全部执行以下 6 项机检门禁：
1. **物理页 100% 覆盖**：`1..page_count` 无遗漏、无页码越界；
2. **目录 vs 正文对账**：目录中出现的章/节/附录在正文中缺失的，全部记入 `anomaly_queue.json`；
3. **条号单调递增校验**：同章同节内跳号（如 `1.0.1` 直接跳到 `1.0.4`）必告警；
4. **正文吞条模式扫描**：条文正文内部出现孤立条号或误拼条号（如 `\d+\.\s*[oO0]\.\s*\d+`）必告警；
5. **表格完整性检查**：表题与表格对象配对、列数对齐、表注未丢失；
6. **正文 / 条文说明分界校验**：分界页准确、无串库混入。

**原文核验双轨制**：
- **文本 PDF**：先走规范化全文定位匹配页段与文本哈希；凡命中 `anomaly_queue.json`、包含关键数值/否定词/表格的条文，输出原页高亮截图供人工核验。
- **扫描 PDF**：按 `bbox` 裁剪条文原图，采用“OCR 初稿 + 视觉模型交叉比对（仅写 `ai_diff_note`，禁止代填 `reviewed_by`）”+“人工看原页图签认”。

---

## 3. 做到什么程度：五级成熟度口径与分批验收

严禁用单一“已入库”统计进度，必须按 **L1–L5** 分别汇报数量与缺口：

| 级别 | 状态名称 | 量化达标条件（DoD） | 后续允许用途 |
|---|---|---|---|
| **L1** | 已登记 | 进入 `standards_inventory.json`，含 SHA-256、页数、底本关系或缺失原因 | 仅目录台账 |
| **L2** | 已结构拆分 | 生成完整 4 件套 JSON，零基础结构错误，物理页 100% 有归属 | 离线开发与质检 |
| **L3** | 机检闭合（导航态） | 6 项机检全部通过，目录差异/跳号/吞条/表格问题 100% 已修或显式标状态，跨页首尾闭合 | 可进入全库检索与原页定位（标“未人工核验”） |
| **L4** | 关键核验通过 | 强条、评级判定条文、阈值附表及 `anomaly_queue` 全部完成原页核对签认 | 核心业务条文可进入引用候选 |
| **L5** | 全文冻结（正式可引用态） | 全本正文条文与物理页均完成审核，`review_ledger.json` 原始字节 SHA-256 冻结 | 允许正式引用、AI 交叉核对白名单与冻结报告 |

**分批执行节奏（试跑 → 放量）**：
- **第 0 批（样板试跑，验收脚本前禁止全量开跑）**：完成全量只读盘点（阶段 A），仅对 `GB 55021-2021`、`DB11/T 637-2024`、`京建发〔2010〕272号`、`建村函〔2019〕200号` 及 1 份扫描件跑通 L2→L3，人工抽检通过后再放量。
- **P0（首批核心 5 份）**：京建发〔2010〕272号、DB11/T 637-2024、DB11/637-2015、GB 50292-2015、GB 55021-2021 → **100% 达到 L5**。
- **P1（Excel 高频 7 份）**：京房地修字〔1999〕第930号、DB11/509-2017、DB11/T 509-2025、GB 50023-2009、JGJ 125-2016、GB 50011-2010、DB11/T 882-2023 → **100% 达到 L3，核心评级/阈值章节达到 L4–L5**。
- **P2（其余全部在库 PDF）**：**100% 达到 L3**（全库可检、原页可查），按后续线上命中频次逐步转入 L4/L5；22 份未获取标准保留 L1 缺口状态，不补假数据。
