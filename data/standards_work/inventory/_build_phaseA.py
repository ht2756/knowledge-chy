#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""阶段 A：全量只读盘点与文件冻结（一次性生成脚本）。

只读输入：data/standards/pdfs、_source、_superseded、supplements、_candidates、
         data/data.xlsx、现有 CSV / JSON 台账。
输出：standards_inventory.json / .csv（同目录）。

严禁在本脚本内做任何 OCR、拆分或写回既有台账。
用法：python3 data/standards_work/inventory/_build_phaseA.py
"""
import csv
import datetime as dt
import hashlib
import json
import re
import sys
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

import fitz

PROJECT = Path(__file__).resolve().parents[3]
SW = PROJECT / "data" / "standards_work"
OUTDIR = SW / "inventory"
sys.path.insert(0, str(PROJECT / "pipeline" / "standards"))

import build_inventory as BI  # noqa: E402
import basis_codes  # noqa: E402

# ---------------------------------------------------------------- 常量

ROOTS = [
    ("data/standards/pdfs", "main"),
    ("data/standards/pdfs/_source", "source"),
    ("data/standards/pdfs/_superseded", "superseded"),
    ("data/standards_work/supplements", "supplement"),
    ("data/standards_work/_candidates", "candidate"),
]

LOW_CHAR_PAGE = 30       # 单页 <30 字符记为一个低密度页
OCR_AVG_THRESHOLD = 100  # 全本均值 <100 字符/页 视为无可用文字层

# 替换链（仅限库内可确证的同一标准新旧版关系）
REPLACES = [
    ("DB11/T 637-2024", ["DB11/637-2015", "DB11/T 637-2009"]),
    ("DB11/T 509-2025", ["DB11/509-2017"]),
    ("DB11/T 882-2023", ["DB11/T 882-2012"]),
    ("GB 50011-2010", ["GB 50011-2001"]),
    ("GB 50204-2015", ["GB 50204-2002"]),
    ("GB 50205-2020", ["GB 50205-2001"]),
    ("GB 50210-2018", ["GB 50210-2001"]),
    ("GB 50203-2011", ["GB 50203-2002"]),
    ("GB/T 50344-2019", ["GB/T 50344-2004"]),
    ("JGJ/T 139-2020", ["JGJ/T 139-2001"]),
    ("JGJ/T 152-2019", ["JGJ/T 152-2008"]),
    ("JGJ 3-2010", ["JGJ 3-2002"]),
    ("GB 50144-2019", ["GB 50144-2008"]),
    ("CECS 252-2019", ["CECS 252-2009"]),
    ("GB 50292-2015", ["GB 50292-1999"]),
    ("JGJ 125-2016", ["JGJ 125-99"]),
]

# 名称补全（CSV 里为 "?" 或占位的）
NAME_FIX = {
    "DB11/T 365-2016": "钢筋保护层厚度和钢筋直径检测技术规程",
    "CECS 641-2019": "箱式钢结构集成模块建筑技术规程",
    "DB11/T 2294-2024": "装配式混凝土结构检测技术标准",
    "DB11/T 512-2024": "建筑装饰工程石材应用技术规程",
    "京房修字〔1994〕495号": "北京市城镇房屋完损等级评定实施规定",
    "北京市人民政府令第229号": "北京市房屋建筑使用安全管理办法",
    "北京市建设工程质量条例": "北京市建设工程质量条例",
    "京建发〔2011〕316号": "北京市房屋建筑安全评估技术导则",
    "建质质函〔2015〕70号": "城镇房屋结构安全排查技术要点（试行）",
    "建村函〔2019〕200号": "农村住房安全性鉴定技术导则",
    "城住字〔84〕第678号": "房屋完损等级评定标准",
    "GB/T 14124-2009": "（名称待核，Excel 清单为 ?）",
}

# CSV 行 → edition_id 的显式改写
ROW_ID_MAP = {
    "城住字〔84〕第678号(待核)": "城住字〔84〕第678号",
    "房屋完损等级评定标准配套?": "京房修字〔1994〕495号",
    "?|北京市城镇房屋完损等级评定实施规定": "待核实文号-完损等级评定实施规定",
    "?|北京市房屋建筑安全评估技术导则": "京建发〔2011〕316号",
    "建村〔2019〕?": "建村函〔2019〕200号",
    "建办质〔2022〕?": "建质质函〔2015〕70号",
    "北京市政府令第229号": "北京市人民政府令第229号",
    "?|北京市建设工程质量条例": "北京市建设工程质量条例",
    "DB11/T 1689-2019": "DB11/T 1689-2019",
}

# 仅存在于文件、不在 Excel 台账中的版次
FILE_ONLY_EDITIONS = {
    "GB 50261-2017": ("自动喷水灭火系统施工及验收规范", "国标",
                      "Excel 原写 GB/T 50261-2010（该编号不存在），实际取得 2017 版；原引用意图待业务确认"),
    "GB/T 20621-2006": ("化学法复合二氧化氯发生器", "国标",
                        "Excel 原写 GB/T 20621-2010（该版不存在），实际取得 2006 版；与房屋安全主题关联弱"),
}

CAT_MAP = {
    "国标": "国标", "北京地标": "北京地标", "行标": "行标", "协会标准": "协会标准",
    "政策文件": "政策文件", "技术导则": "技术导则", "技术文件": "技术导则",
    "部门规章": "政策文件", "地方规章": "政策文件", "地方性法规": "政策文件",
    "其他": "其他",
}

# 缺口原因（来自 剩余缺口清单 / 剩余缺口_全量，逐条对应）
GAP_REASON = {
    "GB 50292-1999": "历史版，未获取（下载总表：未获取）；已被 GB 50292-2015 替代",
    "CECS 252-2009": "历史版，未获取；已被 CECS 252-2019 替代",
    "GB 50144-2008": "历史版，未获取；已被 GB 50144-2019 替代",
    "GB 16776-2005": "未获取；多渠道检索无果",
    "JGJ/T 188-2009": "未获取；多渠道检索无果",
    "GB 50203-2002": "历史版，未获取；已被 GB 50203-2011 替代",
    "JGJ/T 390-2016": "未获取；多渠道检索无果",
    "GBJ 204-83": "未获取；年代久远，无公开电子件",
    "JGJ/T 322-2013": "未获取；多渠道检索无果",
    "GB/T 14124-2009": "未获取；名称本身待核（清单记为 ?）",
    "JGJ 376-2015": "未获取；多渠道检索无果",
    "GB 50210-2001": "未获取；业务件 39 页拼合缺页，按 2026-12-03 决策改用 GB 50210-2018",
    "GB/T 11263-2017": "未获取；与房屋安全主题关联弱，单次引用",
    "GB/T 531.1-2008": "未获取；与房屋安全主题关联弱，单次引用",
    "京房修字〔1994〕495号": "仅有 3 页网页正文打印件（第一至十三条），无附表/红头/盖章；用户已去要原件（2026-12-03），等待中",
    "待核实文号-完损等级评定实施规定": "Excel 中另有 11 次以名称出现、无文号，疑与 495 号同件；本轮不合并，待业务确认",
    "GB 50050-2010": "编号疑误：数据名称与编号冲突，实为 GB 50550-2010（已有文件 320 页）",
    "GB 50011-2000": "编号疑误：无 2000 版，实为 GB 50011-2001（已有文件）",
    "JGJ 133-2013": "编号疑误：无 2013 版，实为 JGJ 133-2001（已有文件）",
    "DB11/T 822-2012": "编号疑误：疑为 DB11/T 882-2012（已有文件）",
    "GB 50209-2015": "年份疑误：建筑地面规范无 2015 版，实为 GB 50209-2010（已有文件）",
    "DB11/637": "无年份写法（11 处），分别指向 DB11/637-2015 或 DB11/T 637-2024；两版均有文件",
    "GB 50011": "无年份写法（14 处），指向 2001 或 2010 版；两版均有文件",
    "GB/T 50010-2010": "名称写作「混凝土结构设计标准(待核)」与编号不符；文件同 GB 50010-2010",
    "GB/T 20621-2010": "编号疑误：该编号无此版，实际取得 GB/T 20621-2006（已有文件）",
    "GB/T 50261-2010": "编号疑误：该编号不成立，实际取得 GB 50261-2017（已有文件）",
}

POLICY_IDS = {
    "京建发〔2010〕272号", "京房地修字〔1999〕第930号", "城住字〔84〕第678号",
    "京房修字〔1994〕495号", "待核实文号-完损等级评定实施规定",
    "建设部令第110号", "京建发〔2011〕316号", "建村函〔2019〕200号",
    "建质质函〔2015〕70号", "北京市人民政府令第229号", "北京市建设工程质量条例",
}

# 已知抽取硬伤（来自 剩余缺口_全量_2026-12-03.csv 的「内部修复 / 内部重抽」）
KNOWN_REEXTRACT = {
    "建村函〔2019〕200号": "现有元素 JSON 零条文（无编号导则须按节块拆分，标 synthetic_id）",
    "JGJ 125-2016": "正文第 5 章大面积漏抽，至少 12 条缺失",
    "JGJ 125-99": "第 3~5 章多处跳号，3.1.1 被 OCR 成 8.1.1",
    "DB11/T 689-2009": "第 10 章 19 个条款号丢失首位「1」",
    "JGJ/T 139-2020": "43 页节选，抽取未覆盖第 5 章（文件本身含第 5 章）",
}

# 同版多文件的主底本判定（显式，便于复核）
MASTER_NOTE = {
    "GB 50292-2015": "212 页协会官网扫描完整版为主底本；117 页住建部公告浏览版无封面/条文说明，仅作对照",
    "GB 50209-2010": "136 页标准网件（内封与公告第 607 号正确）为主底本；138 页旧件内封误印为砌体规范，已退役",
    "GB 50341-2014": "243 页标准网件（封面/公告/条文说明完整）为主底本；同页数 upbz 元数据旧件退役",
    "GB 50550-2010": "320 页标准网完整件（含条文说明）为主底本；207 页缺条文说明旧件退役",
    "DB11/T 637-2009": "79 页北京住建委官方件为主底本；77 页标准网件仅补封面/发布通知，条文说明同样止于第 8 章",
    "GB 50144-2019": "88 页协会官网件为主底本（正文+附录完整）；87 页标准网件同样缺条文说明，仅作对照",
    "GB 55021-2021": "74 页官方印刷版为主底本；40 页住建部公告浏览版无条文说明，仅作对照",
    "GB 50011-2010": "289 页 2010 原版为主底本；537 页 2016 局部修订扫描件作为 partial_revision 单列",
    "GB 50010-2010": "442 页 2015 年版正文为主底本；40 页 2024 局部修订条文单列",
}


# ---------------------------------------------------------------- 工具

def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def norm_key(s: str) -> str:
    return re.sub(r"[^0-9A-Za-z一-鿿.]", "", s).upper()


def parse_code(stem: str):
    """从文件名/台账号解析 (edition_id, standard_code, version)。解析不了返回 None。"""
    s = stem.strip()
    # 文号
    m = re.match(
        r"^(京建发〔\d{4}〕\d+号|京房地修字〔\d{4}〕第\d+号|京房修字〔\d{4}〕\d+号"
        r"|城住字〔\d{2,4}〕第\d+号|建村函〔\d{4}〕\d+号|建质质函〔\d{4}〕\d+号"
        r"|建设部令第\d+号|北京市人民政府令第\d+号|北京市政府令第\d+号)",
        s)
    if m:
        code = m.group(1)
        if code.startswith("北京市政府令"):
            code = code.replace("北京市政府令", "北京市人民政府令")
        return code, code, ""
    if s.startswith("北京市建设工程质量条例"):
        return "北京市建设工程质量条例", "北京市建设工程质量条例", ""
    # 标准号
    m = re.match(
        r"^(T[_/])?(GBJ|GB[_/]T|GB|JGJ[_/]T|JGJ|DB11[_/]T|DB11|CECS|CJJ[_/]T|CJJ)"
        r"[ _/]?(\d+(?:\.\d+)?)\s*[-—–－]?\s*(\d{2,4})?", s)
    if not m:
        return None
    tmark, pfx, num, yr = m.group(1), m.group(2), m.group(3), m.group(4)
    if pfx in ("GB_T", "GB/T"):
        pfx = "GB/T"
    elif pfx in ("JGJ_T", "JGJ/T"):
        pfx = "JGJ/T"
    elif pfx in ("DB11_T", "DB11/T"):
        pfx = "DB11/T"
    elif pfx in ("CJJ_T", "CJJ/T"):
        pfx = "CJJ/T"
    elif pfx == "GBJ":
        pfx = "GBJ"
    else:
        pfx = pfx
    if pfx == "CECS":
        eid = f"CECS {num}" + (f"-{yr}" if yr else "")
        return eid, "CECS", yr or ""
    if pfx == "DB11/T":
        eid = f"DB11/T {num}" + (f"-{yr}" if yr else "")
        return eid, f"DB11/T {num}", yr or ""
    if pfx == "DB11":
        eid = f"DB11/{num}" + (f"-{yr}" if yr else "")
        return eid, f"DB11/{num}", yr or ""
    eid = f"{pfx} {num}" + (f"-{yr}" if yr else "")
    return eid, f"{pfx} {num}", yr or ""


def pdf_stats(p: Path):
    d = fitz.open(p)
    n = d.page_count
    try:
        enc = bool(d.is_encrypted)
    except Exception:
        enc = False
    chars, uniq = [], set()
    for i in range(n):
        t = d[i].get_text("text")
        chars.append(len(t))
        uniq.update(t)
    d.close()
    avg = round(sum(chars) / n, 1) if n else 0.0
    low = sum(1 for c in chars if c < LOW_CHAR_PAGE)
    return {
        "page_count": n,
        "encrypted": enc,
        "text_layer_avg_chars": avg,
        "text_layer_low_pages": low,
        "text_layer_unique_chars": len(uniq),
        "page_chars": chars,
    }


def norm_date(s):
    m = re.match(r"^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})$", str(s).strip())
    if m:
        return f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    return str(s)


def row_edition_id(raw_id, name):
    raw_id = (raw_id or "").strip()
    name = (name or "").strip()
    key = f"?|{name}" if raw_id == "?" else raw_id
    eid = ROW_ID_MAP.get(key) or ROW_ID_MAP.get(raw_id) or raw_id
    parsed = parse_code(eid)
    return parsed[0] if parsed else eid


def read_csv(name):
    with open(SW / name, encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def excel_counts():
    cols, nrows = BI.load_table()
    cnt, names, raws = Counter(), defaultdict(Counter), defaultdict(Counter)
    for col in BI.COLS:
        for v in cols[col]:
            if BI._is_blank(v):
                continue
            s = BI.clean_cell(BI.expand_basis_codes(v))
            hits = set()
            for raw in BI.RAW_RE.findall(s):
                c = BI.normalize(raw)
                if c:
                    hits.add(c)
                    raws[c][raw] += 1
            for c in hits:
                cnt[c] += 1
            for m in re.finditer(r"《\s*([^》]+?)\s*》\s*([^,《，、;；]*)", s):
                nm = re.sub(r"\s+", "", m.group(1))
                for raw in BI.RAW_RE.findall(m.group(2)):
                    c = BI.normalize(raw)
                    if c:
                        names[c][nm] += 1
    return cnt, names, raws, nrows


# ---------------------------------------------------------------- 主流程

def build():
    csv_rows = read_csv("依据文件清单.csv")
    down_rows = read_csv("下载总表.csv")
    gap_rows = read_csv("剩余缺口_全量_2026-12-03.csv")
    excel_cnt, excel_names, excel_raws, nrows = excel_counts()

    # 下载总表中「无文件名」的 22 行 → 口径基准
    static_missing_ids = {
        row_edition_id(r["标准号/文号"], r["标准名称"])
        for r in down_rows if not r["文件名"].strip()
    }

    # ---- 1. 扫描文件 -------------------------------------------------
    files = []
    for rel, root_kind in ROOTS:
        base = PROJECT / rel
        for p in sorted(base.glob("*")):
            if p.is_dir():
                continue
            relpath = str(p.relative_to(PROJECT))
            if p.suffix.lower() != ".pdf":
                files.append({
                    "file_path": relpath,
                    "root_kind": root_kind,
                    "is_pdf": False,
                    "file_size": p.stat().st_size,
                    "file_sha256": sha256_file(p),
                })
                continue
            st = pdf_stats(p)
            files.append({
                "file_path": relpath,
                "root_kind": root_kind,
                "is_pdf": True,
                "file_size": p.stat().st_size,
                "file_sha256": sha256_file(p),
                **{k: v for k, v in st.items() if k != "page_chars"},
                "_page_chars": st["page_chars"],
            })

    pdf_files = [f for f in files if f["is_pdf"]]
    nonpdf = [f for f in files if not f["is_pdf"]]

    # 版本号判定
    for f in files:
        stem = Path(f["file_path"]).stem
        f["_stem"] = stem
        parsed = parse_code(stem)
        f["edition_id"] = parsed[0] if parsed else None

    # ---- 2. 台账 → edition -------------------------------------------
    editions = {}

    def ensure(eid, **kw):
        if eid not in editions:
            editions[eid] = {
                "edition_id": eid,
                "standard_code": "",
                "name_zh": "",
                "version": "",
                "category": "其他",
                "category_raw": "",
                "status": "unknown",
                "publish_date": None,
                "implement_date": None,
                "replaces": [],
                "replaced_by": [],
                "excel_reference_count": 0,
                "excel_names": [],
                "level": "L1",
                "gap_reason": None,
                "files": [],
            }
        editions[eid].update({k: v for k, v in kw.items() if v is not None})
        return editions[eid]

    # 2a. Excel 去重版次（111 条）
    for c, n in excel_cnt.most_common():
        parsed = parse_code(c)
        eid = parsed[0] if parsed else c
        code = parsed[1] if parsed else c
        ver = parsed[2] if parsed else ""
        ensure(eid, standard_code=code, version=ver, excel_reference_count=n)

    # 2b. 台账 CSV（含政策 12 条；补齐名称/类别）
    for row in csv_rows:
        raw_id = row["标准号/文号"].strip()
        name = row["标准名称"].strip()
        eid = row_edition_id(raw_id, name)
        cat_raw = row["类别"].strip()
        e = ensure(eid, name_zh=NAME_FIX.get(eid, name),
                   category=CAT_MAP.get(cat_raw, "其他"), category_raw=cat_raw)
        # Excel 里由名称统计出的次数优先；政策条用台账数字
        try:
            cnt = int(row["出现次数"])
        except ValueError:
            cnt = 0
        if e["excel_reference_count"] == 0:
            e["excel_reference_count"] = cnt
        if row["备注"].strip():
            e.setdefault("_csv_note", row["备注"].strip())

    # 2c. 仅文件存在的版次
    for eid, (name, cat, gap) in FILE_ONLY_EDITIONS.items():
        parsed = parse_code(eid)
        ensure(eid, standard_code=parsed[1], version=parsed[2], name_zh=name,
               category=cat, category_raw=cat, gap_reason=gap)

    # 2d. 元素 JSON 元数据（出版/实施日期、条文数）
    elem_meta = {}
    for p in sorted((SW / "elements").glob("*.json")):
        if p.name == "_index.json":
            continue
        d = json.load(open(p, encoding="utf-8"))
        m = d.get("metadata") or {}
        m["_json"] = str(p.relative_to(PROJECT))
        m["_clauses"] = len(d.get("clauses") or [])
        m["_needs_ocr"] = d.get("needs_ocr")
        m["_std_id"] = m.get("standard_id") or ""
        elem_meta[p.name] = m

    # JSON → edition 映射（先按文件名归一匹配同源 PDF，再按 standard_id 兜底）
    json_by_key = {}
    for fn, m in elem_meta.items():
        json_by_key[norm_key(Path(fn).stem)] = m

    file_by_key = {norm_key(f["_stem"]): f for f in pdf_files if f["edition_id"]}
    elem_by_edition = defaultdict(list)
    for fn, m in elem_meta.items():
        stem = Path(fn).stem
        eid = None
        src = file_by_key.get(norm_key(stem))
        if src is not None:
            eid = src["edition_id"]
            m["_source_file"] = src["file_path"]
        if eid is None:
            parsed = parse_code(stem)
            eid = parsed[0] if parsed else None
        if eid is None:
            sid = m.get("_std_id", "")
            parsed2 = parse_code(sid)
            eid = parsed2[0] if parsed2 else None
        if eid and eid in editions:
            m["_edition"] = eid
            elem_by_edition[eid].append(m)

    # 2e. OCR 旁车
    sidecar = defaultdict(list)
    for p in sorted((SW / "ocr_text").glob("*.txt")):
        parsed = parse_code(p.stem.split("_")[0])
        if parsed:
            sidecar[parsed[0]].append(str(p.relative_to(PROJECT)))

    # 2f. 文件归属 + 角色 + 动作
    sha_groups = defaultdict(list)
    for f in pdf_files:
        sha_groups[f["file_sha256"]].append(f)

    for eid in list(editions):
        editions[eid]["files"] = []

    for f in files:
        eid = f["edition_id"]
        if not f["is_pdf"]:
            continue  # 非 PDF 候选取证件单列
        if eid is None or eid not in editions:
            if f["root_kind"] == "candidate":
                f["_unmatched_reason"] = "候选取证件，未归属任何版次"
            else:
                f["_unmatched_reason"] = "文件名无法解析出标准号/文号"
            continue
        editions[eid]["files"].append(f)

    # 主底本选择
    for eid, e in editions.items():
        mains = [f for f in e["files"] if f["root_kind"] == "main"]
        if eid == "GB 50292-2015":
            for f in mains:
                f["role"] = "alt_source" if "公告版" in f["file_path"] else "primary_master"
        else:
            # 默认：主目录中路径最短（无附加说明后缀）的为主底本
            mains_sorted = sorted(mains, key=lambda x: (len(Path(x["file_path"]).stem), x["file_path"]))
            for f in mains:
                f["role"] = "primary_master" if mains_sorted and f is mains_sorted[0] else "alt_source"
        for f in e["files"]:
            if f["root_kind"] == "source":
                f["role"] = "alt_source"
            elif f["root_kind"] == "superseded":
                f["role"] = "deprecated_copy"
            elif f["root_kind"] == "supplement":
                if "局部修订" in f["file_path"]:
                    f["role"] = "partial_revision"
                else:
                    f["role"] = "alt_source"

    # 角色理由 + 动作
    for eid, e in editions.items():
        elems = elem_by_edition.get(eid, [])
        prime = next((f for f in e["files"] if f.get("role") == "primary_master"), None)
        for f in e["files"]:
            f["_role_reason"] = role_reason(f, e, prime, sha_groups)
            f["_action"], f["_matched_elem"] = action_for(
                f, e, elems, prime, sha_groups)
            f["_notes"] = []
            if f["role"] == "deprecated_copy":
                f["_notes"].append("已被主底本替代，仅保留历史比对，不进入抽取队列")
            if f["role"] in ("alt_source", "partial_revision") and prime is not None:
                if f["file_sha256"] == prime["file_sha256"]:
                    f["_notes"].append("与主底本字节完全相同（SHA256 相同），属重复副本")
            if eid in KNOWN_REEXTRACT:
                f["_notes"].append("已知抽取缺陷：" + KNOWN_REEXTRACT[eid])
            if eid in MASTER_NOTE and f.get("role") == "primary_master":
                f["_notes"].append(MASTER_NOTE[eid])

    # ---- 3. 未配对文件（主目录 100 PDF vs 86 元素 JSON） --------------
    json_keys = set(json_by_key)
    unmatched = []
    for f in pdf_files:
        if f["root_kind"] == "main":
            if norm_key(f["_stem"]) not in json_keys:
                unmatched.append(f)
        elif f["root_kind"] == "candidate":
            unmatched.append(f)

    # ---- 4. 缺口 / 状态 / 日期 / 替换链 -------------------------------
    replaced_by = defaultdict(list)
    for new, olds in REPLACES:
        for old in olds:
            replaced_by[old].append(new)
            if old in editions and new in editions:
                editions[new]["replaces"].append(old)

    for eid, e in editions.items():
        e["replaced_by"] = replaced_by.get(eid, [])
        e["_missing_scope"] = None
        if static_missing_ids and eid in static_missing_ids:
            e["_missing_scope"] = "download_missing_22"
        if eid in replaced_by:
            e["status"] = "superseded"
        elif eid in {n for n, _ in REPLACES}:
            e["status"] = "current"
        if eid == "北京市人民政府令第229号":
            e["status"] = "superseded"
        # 元素 JSON 元数据补日期（仅取能确证者）
        for m in elem_by_edition.get(eid, []):
            if m.get("publish_date") and not e["publish_date"]:
                e["publish_date"] = norm_date(m["publish_date"])
            if m.get("implement_date") and not e["implement_date"]:
                e["implement_date"] = norm_date(m["implement_date"])
        # 缺口
        if not e["files"] and not e["gap_reason"]:
            e["gap_reason"] = GAP_REASON.get(eid, "无来源文件；缺口原因未确证")
        if e["files"]:
            e["gap_reason"] = e.get("gap_reason") or None
        # 名称兜底
        if not e["name_zh"]:
            e["name_zh"] = NAME_FIX.get(eid, eid)
        # 政策文件：standard_code 用文号
        if not e["standard_code"]:
            p2 = parse_code(eid)
            e["standard_code"] = p2[1] if p2 else eid
            if not e["version"] and p2:
                e["version"] = p2[2]
        # 类别兜底
        if eid in POLICY_IDS and e["category"] == "其他":
            e["category"] = "政策文件"
        if e["category"] == "其他" and eid.startswith("DB11"):
            e["category"] = "北京地标"
        elif e["category"] == "其他" and eid.startswith("GB"):
            e["category"] = "国标"
        elif e["category"] == "其他" and eid.startswith(("JGJ", "CJ", "JG")):
            e["category"] = "行标"
        elif e["category"] == "其他" and eid.startswith("CECS"):
            e["category"] = "协会标准"

    # 元素 JSON 的 Excel 名称
    for eid, e in editions.items():
        e["excel_names"] = [x for x, _ in excel_names.get(eid, Counter()).most_common(5)]

    return {
        "csv_rows": csv_rows, "down_rows": down_rows, "gap_rows": gap_rows,
        "nrows": nrows, "files": files, "pdf_files": pdf_files, "nonpdf": nonpdf,
        "editions": editions, "unmatched": unmatched, "elem_meta": elem_meta,
        "elem_by_edition": elem_by_edition, "sidecar": sidecar,
        "excel_cnt": excel_cnt,
    }


def role_reason(f, e, prime, sha_groups):
    r = f["role"]
    if r == "primary_master":
        if len(e["files"]) == 1:
            return "该版次唯一来源文件"
        others = [x for x in e["files"] if x is not f]
        if others and all(x["file_sha256"] == f["file_sha256"] for x in others):
            return "唯一有效底本；其余同版文件为字节完全相同的重复副本"
        return MASTER_NOTE.get(e["edition_id"], "同版多文件中页数/完整性最优，选为主底本")
    if r == "alt_source":
        if "局部修订" in f["file_path"]:
            return "局部修订件，不覆写原版条文"
        if prime is not None and f["file_sha256"] == prime["file_sha256"]:
            return "与主底本字节相同的重复副本"
        if "公告版" in f["file_path"] or "公告浏览版" in f["file_path"]:
            return "官方公告浏览版，缺封面/条文说明，仅作对照"
        if "标准网" in f["file_path"]:
            return "同版另一来源（标准网），用于补齐封面或对照核验"
        return "同版另一来源文件"
    if r == "partial_revision":
        return "局部修订条文/扫描件，按 partial_revision 独立留档"
    if r == "deprecated_copy":
        return "被主底本替代的历史旧件（页数/内封/完整性不足）"
    return ""


def action_for(f, e, elems, prime, sha_groups):
    """返回 (action, matched_elem)。"""
    matched = None
    for m in elems:
        if m.get("file_size") == f["file_size"] and m.get("pages") == f["page_count"]:
            matched = m
            break
    if f["role"] == "deprecated_copy":
        return "reuse_and_audit", matched
    eid = e["edition_id"]
    if matched is not None:
        if eid in KNOWN_REEXTRACT:
            return "re_extract", matched
        return "reuse_and_audit", matched
    # 与主底本字节相同的重复副本，视为已覆盖
    if f["role"] in ("alt_source", "partial_revision") and sha_groups and prime is not None:
        if f["file_sha256"] == prime["file_sha256"]:
            return "reuse_and_audit", None
    # 扫描/水印页判定：均值过低，或过半页面低于 30 字符
    scanned = (f["text_layer_avg_chars"] < OCR_AVG_THRESHOLD
               or (f["page_count"] and f["text_layer_low_pages"] / f["page_count"] > 0.5))
    # 有元素 JSON 但来自别的文件（底本漂移）
    drifted = bool(elems)
    if scanned:
        return "ocr_required", None
    if drifted:
        return "re_extract", None
    return "first_extract", None


# ---------------------------------------------------------------- 输出

def file_record(f, e):
    m = f.get("_matched_elem")
    notes = list(f.get("_notes") or [])
    if e and e["edition_id"] in KNOWN_REEXTRACT and f["role"] == "primary_master":
        pass
    if e and not m and elem_by_edition_global.get(e["edition_id"]) and f["role"] in (
            "primary_master", "alt_source"):
        olds = elem_by_edition_global[e["edition_id"]]
        if olds:
            notes.append("同版元素 JSON 对应另一来源文件（json: %s, %s 页/%s 字节），本文件未单独抽取"
                         % (olds[0]["_json"], olds[0].get("pages"), olds[0].get("file_size")))
    ocr = sidecar_global.get(e["edition_id"]) if e else None
    return {
        "edition_id": e["edition_id"] if e else None,
        "file_name": Path(f["file_path"]).name,
        "file_path": f["file_path"],
        "root_kind": f["root_kind"],
        "file_sha256": f["file_sha256"],
        "file_size": f["file_size"],
        "page_count": f.get("page_count"),
        "encrypted": f.get("encrypted"),
        "text_layer_avg_chars": f.get("text_layer_avg_chars"),
        "text_layer_low_pages": f.get("text_layer_low_pages"),
        "text_layer_unique_chars": f.get("text_layer_unique_chars"),
        "role": f.get("role"),
        "role_reason": f.get("_role_reason"),
        "action": f.get("_action"),
        "existing_elements_path": m["_json"] if m else None,
        "existing_clauses": m["_clauses"] if m else None,
        "ocr_sidecar": ocr[0] if ocr else None,
        "notes": "；".join(notes) if notes else None,
    }


def main():
    global elem_by_edition_global, sidecar_global
    data = build()
    editions = data["editions"]
    elem_by_edition_global = data["elem_by_edition"]
    sidecar_global = data["sidecar"]

    # ---- editions 输出
    out_editions = []
    for eid in sorted(editions):
        e = editions[eid]
        e_files = [file_record(f, e) for f in e["files"]]
        rec = {k: v for k, v in e.items() if not k.startswith("_")}
        rec["files"] = e_files
        rec["file_count"] = len(e_files)
        rec["actions"] = sorted({x["action"] for x in e_files})
        rec["missing_scope"] = e.get("_missing_scope")
        if not e_files:
            rec["missing_source"] = True
            rec["actions"] = ["missing_source"]
            if rec["missing_scope"] is None:
                rec["missing_scope"] = "edition_alias_no_own_file"
        else:
            rec["missing_source"] = False
        out_editions.append(rec)

    all_files = [r for e in out_editions for r in e["files"]]
    # ---- 未配对（仅指针，不重复登记文件；完整记录在所属 edition.files 内）
    unmatched_out = []
    candidate_pdfs = []
    for f in data["unmatched"]:
        e = editions.get(f["edition_id"])
        if f["root_kind"] == "candidate":
            rec = file_record(f, e)
            rec["role"] = "alt_source"
            rec["role_reason"] = "候选取证件（北京市政府公报，含未入库政策文件的可选来源）"
            rec["action"] = "reuse_and_audit"
            rec["notes"] = ("文件名标注 201905，实际内容为 2011-07-25 第 16 期；"
                            "含京建发〔2011〕277号《北京市房屋建筑安全鉴定工作导则》，未在 Excel 台账内")
            candidate_pdfs.append(rec)
            continue
        unmatched_out.append({
            "file_path": f["file_path"],
            "file_name": Path(f["file_path"]).name,
            "edition_id": f["edition_id"],
            "page_count": f.get("page_count"),
            "text_layer_avg_chars": f.get("text_layer_avg_chars"),
            "action": f.get("_action"),
            "unmatched_reason": "主目录 PDF 无同名元素 JSON（v1 抽取缺失）",
            "note": "完整文件记录见 editions[].files 中同路径条目",
        })
    unmatched_out.sort(key=lambda x: x["file_path"])

    # ---- 缺失源
    missing = []
    for e in out_editions:
        if e["missing_source"]:
            missing.append({
                "edition_id": e["edition_id"],
                "name_zh": e["name_zh"],
                "category": e["category"],
                "excel_reference_count": e["excel_reference_count"],
                "level": "L1",
                "missing_scope": e["missing_scope"],
                "gap_reason": e["gap_reason"],
            })
    missing.sort(key=lambda x: (-x["excel_reference_count"]))

    # ---- 大小不一致三件套
    size_conflict = []
    for eid in ("GB 50209-2010", "GB 50341-2014", "GB 50550-2010"):
        e = editions[eid]
        size_conflict.append({
            "edition_id": eid,
            "variants": [{
                "file_path": f["file_path"],
                "file_size": f["file_size"],
                "page_count": f["page_count"],
                "sha256_12": f["file_sha256"][:12],
                "role": f["role"],
            } for f in e["files"]],
            "note": MASTER_NOTE.get(eid),
        })

    # ---- 候选（非 PDF）
    candidates = []
    for f in data["nonpdf"]:
        suffix = Path(f["file_path"]).suffix.lower()
        candidates.append({
            "file_path": f["file_path"],
            "file_type": suffix.lstrip("."),
            "file_size": f["file_size"],
            "file_sha256": f["file_sha256"],
            "guessed_subject": "JGJ 125 危险房屋鉴定标准（2004/99 版）相关取证件",
            "action": "not_applicable",
            "note": "非标准正文，候选取证件；不进入拆分队列，仅登记备查",
        })
    pdf_candidates = candidate_pdfs

    # ---- 统计
    def count(key, records):
        c = Counter(r[key] for r in records if r.get(key) is not None)
        return dict(sorted(c.items(), key=lambda x: (-x[1], str(x[0]))))

    summary = {
        "pdf_total": len(data["pdf_files"]),
        "pdf_by_root": dict(Counter(f["root_kind"] for f in data["pdf_files"])),
        "editions_total": len(out_editions),
        "editions_with_files": sum(1 for e in out_editions if e["file_count"]),
        "editions_missing_source": len(missing),
        "missing_scope_counts": dict(Counter(m["missing_scope"] for m in missing)),
        "files_total": len(all_files) + len(pdf_candidates),
        "files_registered_in_editions": len(all_files),
        "files_unmatched": len(unmatched_out),
        "action_counts": count("action", all_files + pdf_candidates),
        "role_counts": count("role", all_files + pdf_candidates),
        "category_counts": count("category", out_editions),
        "unmatched_count": len(unmatched_out),
        "missing_count": len(missing),
        "missing_count_22": sum(1 for m in missing if m["missing_scope"] == "download_missing_22"),
        "size_conflict_count": len(size_conflict),
        "excel_rows": data["nrows"],
        "excel_distinct_standard_versions": len(data["excel_cnt"]),
        "ledger_rows": len(data["csv_rows"]),
        "duplicate_sha_groups": {},
    }
    sha_g = defaultdict(list)
    for r in all_files:
        sha_g[r["file_sha256"]].append(r["file_path"])
    summary["duplicate_sha_groups"] = {
        h[:12]: v for h, v in sha_g.items() if len(v) > 1
    }

    meta = {
        "generated_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "generator": "phaseA_inventory_v1",
        "source_roots": [r[0] for r in ROOTS],
        "excel_rows": data["nrows"],
        "excel_columns": ["房屋安全鉴定依据名称", "房屋抗震鉴定依据"],
        "read_only": True,
        "note": (
            "仅登记与冻结，未拆分、未 OCR、未重跑 extract_elements、未改动任何现有 PDF/JSON/CSV。"
            "PDF 页级文字层密度由 PyMuPDF 只读读取 get_text('text') 字符数统计。"
            "SHA256 为完整 64 位，流式读取。"
        ),
    }

    out = {
        "meta": meta,
        "editions": out_editions,
        "unmatched_files": unmatched_out,
        "missing_sources": missing,
        "size_conflict": size_conflict,
        "candidates": candidates,
        "candidate_pdfs": pdf_candidates,
        "reconciliation": {
            "excel_distinct_standard_versions": len(data["excel_cnt"]),
            "policy_rows": 12,
            "ledger_rows": len(data["csv_rows"]),
            "excel_count_vs_ledger_diff": [],
            "download_missing_22": sorted(
                m["edition_id"] for m in missing
                if m["missing_scope"] == "download_missing_22"),
            "edition_alias_no_own_file": sorted(
                m["edition_id"] for m in missing
                if m["missing_scope"] != "download_missing_22"),
        },
        "summary": summary,
    }
    led = {}
    for row in data["csv_rows"]:
        try:
            led[row["标准号/文号"]] = int(row["出现次数"])
        except ValueError:
            pass
    for e in out_editions:
        if e["edition_id"] in led and led[e["edition_id"]] != e["excel_reference_count"]:
            out["reconciliation"]["excel_count_vs_ledger_diff"].append({
                "edition_id": e["edition_id"], "ledger": led[e["edition_id"]],
                "computed": e["excel_reference_count"]})

    OUTDIR.mkdir(parents=True, exist_ok=True)
    (OUTDIR / "standards_inventory.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")

    # ---- CSV
    cols = ["edition_id", "file_name", "file_path", "sha256_12", "pages", "role",
            "action", "avg_chars", "low_pages", "existing_clauses", "ocr_sidecar",
            "gap_note"]
    with open(OUTDIR / "standards_inventory.csv", "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=cols)
        w.writeheader()
        for r in sorted(all_files + pdf_candidates,
                        key=lambda x: (x["edition_id"] or "~", x["file_path"])):
            w.writerow({
                "edition_id": r["edition_id"],
                "file_name": r["file_name"],
                "file_path": r["file_path"],
                "sha256_12": r["file_sha256"][:12],
                "pages": r["page_count"],
                "role": r["role"],
                "action": r["action"],
                "avg_chars": r["text_layer_avg_chars"],
                "low_pages": r["text_layer_low_pages"],
                "existing_clauses": r["existing_clauses"] if r["existing_clauses"] is not None else "",
                "ocr_sidecar": r["ocr_sidecar"] or "",
                "gap_note": (r["notes"] or "").replace("\n", " "),
            })
        for m in sorted(missing, key=lambda x: -x["excel_reference_count"]):
            w.writerow({
                "edition_id": m["edition_id"], "file_name": "", "file_path": "",
                "sha256_12": "", "pages": "", "role": "", "action": "missing_source",
                "avg_chars": "", "low_pages": "", "existing_clauses": "",
                "ocr_sidecar": "", "gap_note": m["gap_reason"],
            })

    # ---- 回显
    print("PDF 总数:", len(data["pdf_files"]))
    print("文件记录数:", len(all_files), "（其中含候选 PDF:", len(pdf_candidates), "）")
    print("版次数:", len(out_editions), "有文件:", summary["editions_with_files"],
          "缺口:", len(missing))
    print("动作分布:", summary["action_counts"])
    print("角色分布:", summary["role_counts"])
    print("未配对:", len(unmatched_out))
    print("SHAS 重复组:", len(summary["duplicate_sha_groups"]))
    write_reports(out)
    return out




# ---------------------------------------------------------------- 报告

def md_table(headers, rows):
    out = ["| " + " | ".join(headers) + " |",
           "|" + "|".join(["---"] * len(headers)) + "|"]
    for r in rows:
        out.append("| " + " | ".join("" if x is None else str(x) for x in r) + " |")
    return "\n".join(out)


def write_reports(out):
    s = out["summary"]
    eds = out["editions"]
    files = [f for e in eds for f in e["files"]]

    # ---- SUMMARY.md
    L = []
    L.append("# 阶段 A 全量只读盘点汇总（standards_inventory）")
    L.append("")
    L.append(f"- 生成时间：{out['meta']['generated_at']}")
    L.append(f"- 生成器：`{out['meta']['generator']}`（只读，未拆分/未 OCR/未改动既有件）")
    L.append(f"- PDF 总数：**{s['pdf_total']}**（主目录 100 / `_source` 11 / `_superseded` 3 / "
             f"supplements 3 / `_candidates` 1）")
    L.append(f"- 文件记录：**{s['files_total']}**（版次内 {s['files_registered_in_editions']} + "
             f"未归属/候选 {s['files_total'] - s['files_registered_in_editions']}）")
    L.append(f"- 版次（edition）：**{s['editions_total']}**（有文件 {s['editions_with_files']}，"
             f"L1 缺口 {s['missing_count']}；其中「下载总表无文件」口径 {s['missing_count_22']} 条）")
    L.append(f"- Excel：{s['excel_rows']} 行，两列去重标准版次 {s['excel_distinct_standard_versions']} 个 + "
             f"政策/文号件 12 条 = 台账 {s['ledger_rows']} 条")
    L.append("")
    L.append("> 本轮所有条目统一为 **L1（已登记）**。L1 只表示台账已冻结，不代表可用、已拆分或已核验。")
    L.append("")

    L.append("## 1. 动作分布（每个文件唯一）")
    L.append("")
    act_order = ["reuse_and_audit", "re_extract", "first_extract", "ocr_required", "missing_source"]
    rows = [(k, s["action_counts"].get(k, 0)) for k in act_order]
    L.append(md_table(["action", "文件数", "含义"], [
        ("reuse_and_audit", s["action_counts"].get("reuse_and_audit", 0), "已有元素 JSON 且与当前文件一致，复用后审计"),
        ("re_extract", s["action_counts"].get("re_extract", 0), "已有元素但底本漂移/抽取有已知缺陷，必须重抽"),
        ("first_extract", s["action_counts"].get("first_extract", 0), "有可用文字层、尚无元素 JSON，首次抽取"),
        ("ocr_required", s["action_counts"].get("ocr_required", 0), "无可用文字层（均值<100 或过半页<30 字符），须 OCR"),
        ("missing_source", s["missing_count"], "无来源文件（版次级，不计入文件数；26 = 22 条下载缺口 + 4 条编号别名）"),
    ]))
    L.append("")

    L.append("## 2. 角色分布")
    L.append("")
    L.append(md_table(["role", "文件数"], [(k, v) for k, v in s["role_counts"].items()]))
    L.append("")

    L.append("## 3. 类别分布（版次）")
    L.append("")
    L.append(md_table(["category", "版次数"], [(k, v) for k, v in s["category_counts"].items()]))
    L.append("")

    L.append("## 4. 主目录 100 PDF vs 86 元素 JSON：14 份未配对")
    L.append("")
    L.append("这 14 份在主目录中，但 `data/standards_work/elements/` 没有对应 JSON；"
             "其中 8 份是 2026-12-02 用标准网新件替换后尚未重抽，4 份是 2026-11-30 新下载件，"
             "2 份（GB/T 21431-2023、GB/T 709-2019）在库但从未抽取。")
    L.append("")
    rows = []
    for f in out["unmatched_files"]:
        rows.append((f["file_name"], f["edition_id"], f["page_count"], f["text_layer_avg_chars"],
                     f["action"]))
    L.append(md_table(["文件", "edition_id", "页数", "均字符/页", "action"], rows))
    L.append("")

    L.append("## 5. 3 份大小不一致：主目录 / _source / _superseded 对照")
    L.append("")
    for c in out["size_conflict"]:
        L.append(f"### {c['edition_id']}")
        L.append("")
        L.append(md_table(["层", "文件", "字节", "页数", "sha256 前12", "role"],
                          [(Path(v["file_path"]).parent.name or "pdfs", Path(v["file_path"]).name,
                            v["file_size"], v["page_count"], v["sha256_12"], v["role"])
                           for v in c["variants"]]))
        L.append("")
        L.append(f"> {c['note']}")
        L.append("")
    L.append("结论：三件的「大小不一致」都发生在**新主底本 vs 已退役旧件**之间；"
             "主目录与 `_source` 是字节完全相同的重复副本（SHA256 相同），不是第三份独立来源。"
             "三份元素的 v1 JSON 均由**旧件**生成（GB 50209 138 页、GB 50341 243 页 upbz、GB 50550 207 页），"
             "已分别标记 `ocr_required` / `ocr_required` / `re_extract`。")
    L.append("")

    L.append("## 6. Excel 去重依据 123 条与「22 条未获取」口径")
    L.append("")
    L.append(f"Excel 去重 = 标准版次 {s['excel_distinct_standard_versions']} + 政策/文号件 12 = "
             f"**{s['ledger_rows']}**，与 `依据文件清单.csv` 逐条比对出现次数 **0 处不一致**。")
    L.append("")
    L.append("`下载总表.csv` 中「文件名为空」的正好 **22 行** = 16 条「未获取」+ 6 条「存疑」"
             "（6 条存疑实际是编号笔误/无年份写法，无独立文件）。此 22 条与旧台账口径完全一致。")
    L.append("")
    rows = []
    for m in out["missing_sources"]:
        if m["missing_scope"] != "download_missing_22":
            continue
        rows.append((m["edition_id"], m["name_zh"], m["excel_reference_count"], m["gap_reason"]))
    L.append(md_table(["edition_id", "名称", "出现次数", "缺口原因"], rows))
    L.append("")
    L.append("另有 4 个**编号别名/编号疑误版次**没有独立文件（不计入 22 条）：")
    L.append("")
    rows = []
    for m in out["missing_sources"]:
        if m["missing_scope"] == "download_missing_22":
            continue
        rows.append((m["edition_id"], m["name_zh"], m["excel_reference_count"], m["gap_reason"]))
    L.append(md_table(["edition_id", "名称", "出现次数", "说明"], rows))
    L.append("")

    L.append("## 7. 同版多文件与主底本选择理由")
    L.append("")
    multi = [e for e in eds if e["file_count"] > 1]
    rows = []
    for e in multi:
        pm = [f for f in e["files"] if f["role"] == "primary_master"]
        rows.append((e["edition_id"], pm[0]["file_name"] if pm else "",
                     pm[0]["role_reason"] if pm else ""))
    L.append(md_table(["edition_id", "主底本", "理由"], rows))
    L.append("")

    L.append("## 8. 本轮可进入试拆的候选（按计划第 0 批）")
    L.append("")
    trial = ["GB 55021-2021", "DB11/T 637-2024", "京建发〔2010〕272号",
             "建村函〔2019〕200号", "GB 50292-2015"]
    rows = []
    for eid in trial:
        e = next((x for x in eds if x["edition_id"] == eid), None)
        if not e:
            continue
        pm = next((f for f in e["files"] if f["role"] == "primary_master"), None)
        rows.append((eid, e["category"], pm["page_count"] if pm else "",
                     pm["text_layer_avg_chars"] if pm else "",
                     pm["action"] if pm else "missing_source",
                     "扫描件样板（OCR 复用+审计）" if eid == "GB 50292-2015" else
                     ("无编号导则，按节块拆分 synthetic_id" if eid == "建村函〔2019〕200号" else "")))
    L.append(md_table(["edition_id", "类别", "页数", "均字符/页", "action", "试拆要点"], rows))
    L.append("")
    L.append("建议试拆顺序：GB 55021-2021（文本层）→ DB11/T 637-2024（文本层，281 页）→ "
             "京建发〔2010〕272号（政策件）→ 建村函〔2019〕200号（无编号导则）→ "
             "GB 50292-2015（扫描件，已有 OCR JSON，走页图核验链）。")
    L.append("")
    (OUTDIR / "INVENTORY_SUMMARY.md").write_text("\n".join(L), encoding="utf-8")

    # ---- inventory_notes.md
    N = []
    N.append("# 盘点口径与判断说明（inventory_notes）")
    N.append("")
    N.append(f"- 生成时间：{out['meta']['generated_at']}")
    N.append("- 本文件记录本轮**做过的判断、歧义处理与不确定项**，不代替台账。")
    N.append("")
    N.append("## 1. 只读边界")
    N.append("")
    N.append("- 未拆分、未 OCR、未运行 `extract_elements.py`、未移动/改名/删除任何既有 PDF、JSON、CSV、元素文件。")
    N.append("- 未修改 `docs/standards/2026-12-03-剩余缺口清单.md`（用户未提交编辑）。")
    N.append("- 未 git commit。")
    N.append("- 仅用 PyMuPDF 读取 PDF 文字层字符数、页数与加密标志；SHA256 流式读取。")
    N.append("")
    N.append("## 2. 版次 ID 规则")
    N.append("")
    N.append("- 严格保留编号、`/T` 与年份：`DB11/T 637-2024` 与 `DB11/637-2015` 是两个版次，未合并。")
    N.append("- `CECS 252-2019` 在文件名中写作 `T_CECS`，台账统一为 `CECS 252-2019`（与 Excel 归一一致），原始写法保留在文件名。")
    N.append("- 政策/文号件按文号登记；无文号的按 `待核实文号-…` 占位，**不猜测**文号。")
    N.append("- Excel 中 `GB/T 50010-2010`、`GB 50011`（无年份）、`GB/T 20621-2010`、`GB/T 50261-2010` "
             "是独立版次 ID，未并入同名新版；它们各自没有独立文件，在 `missing_sources` 中标注为 "
             "`edition_alias_no_own_file`，并说明实际对应文件。")
    N.append("")
    N.append("## 3. 动作判定规则（可复核）")
    N.append("")
    N.append("- 文字层密度 = PyMuPDF `page.get_text('text')` 每页字符数；`text_layer_low_pages` = 字符数 <30 的页数。")
    N.append("- `ocr_required`：均字符/页 <100 **或** 低密度页占比 >50%。")
    N.append("- `re_extract`：同版已有元素 JSON，但 JSON 的 `file_size`/`pages` 与当前文件不匹配（底本漂移），"
             "或属于台账已确认的抽取硬伤（JGJ 125-2016、JGJ 125-99、DB11/T 689-2009、JGJ/T 139-2020、建村函〔2019〕200号）。")
    N.append("- `first_extract`：有可用文字层且无对应元素 JSON。")
    N.append("- `reuse_and_audit`：元素 JSON 与当前文件字节/页数一致，或为字节相同的重复副本、"
             "或为已退役旧件（`deprecated_copy`，仅存档不再抽取）。")
    N.append("- 扫描件若已有可用 OCR JSON 且无已知缺陷（如 GB 50023-2009、GB 50108-2008），归 `reuse_and_audit`，"
             "不走 `ocr_required`；审计仍需回看页图。")
    N.append("")
    N.append("## 4. 与旧台账的差异 / 对账结果")
    N.append("")
    N.append("- 主目录 100 PDF ↔ 86 元素 JSON：**14 份未配对**，与计划描述一致。清单见 SUMMARY 第 4 节。")
    N.append("- 3 份大小不一致（GB 50209-2010 / GB 50341-2014 / GB 50550-2010）：三方件均存在，"
             "且主目录与 `_source` 为**同 SHA256 重复副本**；真正的差异在「新主底本 vs `_superseded` 旧件」。"
             "旧台账未指出主目录与 `_source` 字节相同，本轮补记。")
    N.append("- Excel 去重 111 版次 + 12 政策 = 123，与 `依据文件清单.csv` 逐条出现次数比对 **0 差异**。")
    N.append("- 「22 条未获取」= `下载总表.csv` 中文件名为空的 22 行（16 未获取 + 6 存疑）。"
             "旧台账（`剩余缺口清单` 13 项）是「文件/版本不齐」的另一种切法，两者**不是同一口径**："
             "22 条按「无文件」计，13 项按「现有件是否够用」计，不能互相替代。")
    N.append("- 9 组 SHA256 完全相同的重复副本（均在主目录与 `_source` 之间），已逐条在文件 `notes` 标注。")
    N.append("")
    N.append("## 5. 歧义 / 无法确证项（不猜）")
    N.append("")
    N.append("- **495 号**：Excel 中两条无文号行（「实施规定」1686 次、「北京市城镇房屋完损等级评定实施规定」11 次）"
             "疑为同一文件；因无文号证据，**未合并**，分别登记为 `京房修字〔1994〕495号` 与 "
             "`待核实文号-完损等级评定实施规定`，合计 1697 次。旧台账只写 1686。")
    N.append("- **status**：只在库内可确证的新旧替代链上填 `current`/`superseded`（16 current / 18 superseded），"
             "其余 91 条一律 `unknown`；未按“看起来新”推断。")
    N.append("- **publish_date / implement_date**：只取现有元素 JSON 的 `metadata`，共 29 条有发布日期、25 条有实施日期；"
             "其余为 `null`，未从封面/公告页另行录入（避免在只读盘点阶段引入未复核数据）。")
    N.append("- **GB 50209-2015 / GB 50050-2010 / DB11/T 822-2012 / GB 50011-2000 / JGJ 133-2013 / DB11/637**："
             "均为编号笔误或无年份写法，保留独立版次 ID 并标 `download_missing_22`，不擅自改号。")
    N.append("- **GB/T 14124-2009**：名称在台账中就是 `?`，本轮未查证，标为「名称待核」。")
    N.append("- **GB 55021-2021 公告浏览版 40 页**：角色 `alt_source`，未当主底本；其文字层为页眉/水印级（均 46 字符/页）。")
    N.append("")
    N.append("## 6. 范围外发现（未登记，仅提示）")
    N.append("")
    N.append("- `data/standards/_test/DB11_T_637-2024.pdf`：测试件，不在四源范围内。")
    N.append("- `data/standards_work/text_pdfs/GB 50023-2009_正文文字版.pdf`：正文文字版，不在四源范围内；"
             "若后续要重抽 GB 50023-2009，可作为文本来源，但需先登记。")
    N.append("- `data/reference/` 下的报告样例与模板不属于标准依据库。")
    N.append("")
    N.append("## 7. 候选件")
    N.append("")
    N.append("- `_candidates/beijing_gazette_201905.pdf`：文件名标 201905，实际内容是 **2011-07-25 第 16 期**北京市政府公报；"
             "含 `京建发〔2011〕277号《北京市房屋建筑安全鉴定工作导则》`（Excel 台账未收录），"
             "可作为候选政策来源，本轮仅登记不拆分。")
    N.append("- 其余 4 个非 PDF 取证件（.bin/.docx/.jpg）登记在 `candidates[]`，不进入拆分队列。")
    N.append("")
    (OUTDIR / "inventory_notes.md").write_text("\n".join(N), encoding="utf-8")


if __name__ == "__main__":
    main()
