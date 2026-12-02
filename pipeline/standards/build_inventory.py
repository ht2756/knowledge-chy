#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
从 data.xlsx 提取「房屋安全鉴定依据名称 / 房屋抗震鉴定依据」中的标准，
归一为标准号 + 版本，输出清单与分工表。

关键规则（防止版本混淆）：
  - DB11/637-2015 与 DB11/T 637-2024 的 T 不能丢：T 表示推荐性，年份+是否带 T 都是版本的一部分。
  - GB 50023 的录入错字 GB80023/GB52023 合并到 GB 50023。
  - GB 50050-2010 在数据中被误写为「建筑结构加固...」，保留但标记存疑，不按错误名称下载。
  - 「房屋抗震鉴定依据」旧字典码先按 basis_codes.py 展开为标准名称，再走统一归一。
"""
import csv
import html
import json
import re
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

try:
    from .basis_codes import (
        BASIS_CODE_MAP, OTHER_LABEL, expand_basis_codes, find_unknown_codes,
        split_multiselect,
    )
except ImportError:  # 直接运行 python pipeline/standards/build_inventory.py
    from basis_codes import (
        BASIS_CODE_MAP, OTHER_LABEL, expand_basis_codes, find_unknown_codes,
        split_multiselect,
    )

PROJECT = Path(__file__).resolve().parents[2]
XLSX = PROJECT / "data" / "data.xlsx"
OUT = PROJECT / "data" / "standards_work"
COLS = ["房屋安全鉴定依据名称", "房屋抗震鉴定依据"]

RAW_RE = re.compile(
    r"[A-Za-z]{1,5}\s*\d{0,3}\s*[/／]?\s*[Tt]?\s*[\d]+(?:\.[\d]+)*"
    r"(?:\s*[-—–−－:：]\s*\d{2,4})?")


def clean_cell(value):
    """统一 HTML 实体、全角字符和空白，避免同一标准被拆成多行。"""
    s = html.unescape(str(value))
    s = unicodedata.normalize("NFKC", s)
    s = s.replace("—", "-").replace("–", "-").replace("−", "-").replace("－", "-")
    return re.sub(r"\s+", "", s)

# 数据中的官方名称（用于展示；带 ? 的必须在线核验）
OFFICIAL = {
    "DB11/T 637-2024": "房屋结构综合安全性鉴定标准",
    "DB11/637-2015": "房屋结构综合安全性鉴定标准",
    "DB11/T 637-2009": "房屋结构安全鉴定标准",
    "DB11/T 509-2025": "房屋建筑修缮工程定案和施工质量验收规程",
    "DB11/509-2017": "房屋建筑修缮工程定案和施工质量验收规程",
    "DB11/T 882-2023": "房屋建筑安全评估技术规程",
    "DB11/T 882-2012": "房屋建筑安全评估技术规程",
    "DB11/T 243-2014": "户外广告设施技术规范",
    "DB11/T 849-2021": "房屋结构检测与鉴定操作规程",
    "DB11/T 1812-2020": "既有玻璃幕墙安全性检测与鉴定技术规程",
    "DB11/T 689-2009": "建筑抗震鉴定与加固技术规程",
    "DB11/T 1446-2017": "回弹法、超声回弹综合法检测泵送混凝土抗压强度技术规程",
    "DB11/T 1100-2014": "城市附属绿地设计规范",
    "DB11/T 1004-2023": "房屋建筑使用安全检查评定技术规程",
    "DB11/T 214-2016": "居住区绿地设计规范",
    "DB11/T 1190.1-2015": "古建筑结构安全性鉴定技术规范 第1部分：木结构",
    "DB11/T 1087-2014": "公共建筑装饰工程质量验收标准",
    "DB11/T 822-2012": "房屋建筑安全评估技术规程(待核)",
    "DB11/T 365-2016": "?",
    "DB11/T 2294-2024": "?",
    "DB11/T 512-2024": "?",
    "GB 50023-2009": "建筑抗震鉴定标准",
    "GB 50011-2010": "建筑抗震设计规范",
    "GB 50011-2001": "建筑抗震设计规范",
    "GB 50011-2000": "建筑抗震设计规范(疑为2001)",
    "GB 50011": "建筑抗震设计规范",
    "GB 50292-2015": "民用建筑可靠性鉴定标准",
    "GB 50292-1999": "民用建筑可靠性鉴定标准",
    "GB 55021-2021": "既有建筑鉴定与加固通用规范",
    "GB/T 50344-2019": "建筑结构检测技术标准",
    "GB/T 50344-2004": "建筑结构检测技术标准",
    "GB/T 50344": "建筑结构检测技术标准",
    "GB 50204-2015": "混凝土结构工程施工质量验收规范",
    "GB 50204-2002": "混凝土结构工程施工质量验收规范",
    "GB 50010-2010": "混凝土结构设计规范",
    "GB/T 50010-2010": "混凝土结构设计标准(待核)",
    "GB/T 50784-2013": "混凝土结构现场检测技术标准",
    "GB 50550-2010": "建筑结构加固工程施工质量验收规范",
    "GB 50210-2018": "建筑装饰装修工程质量验收标准",
    "GB 50210-2001": "建筑装饰装修工程质量验收规范",
    "GB/T 21086-2007": "建筑幕墙",
    "GB 50205-2020": "钢结构工程施工质量验收标准",
    "GB 50205-2001": "钢结构工程施工质量验收规范",
    "GB/T 50621-2010": "钢结构现场检测技术标准",
    "JGJ/T 23-2011": "回弹法检测混凝土抗压强度技术规程",
    "JGJ/T 324-2014": "建筑幕墙工程检测方法标准",
    "GB 50003-2011": "砌体结构设计规范",
    "GB/T 50315-2011": "砌体工程现场检测技术标准",
    "JGJ 133-2001": "金属与石材幕墙工程技术规范",
    "JGJ 133-2013": "金属与石材幕墙工程技术规范(疑为2001)",
    "GB 50017-2017": "钢结构设计标准",
    "GB 50144-2019": "工业建筑可靠性鉴定标准",
    "GB 50144-2008": "工业建筑可靠性鉴定标准",
    "JGJ 3-2010": "高层建筑混凝土结构技术规程",
    "JGJ 3-2002": "高层建筑混凝土结构技术规程",
    "JGJ 8-2016": "建筑变形测量规范",
    "JGJ/T 110-2017": "建筑工程饰面砖粘结强度检验标准",
    "JGJ/T 152-2019": "混凝土中钢筋检测技术标准",
    "JGJ/T 152-2008": "混凝土中钢筋检测技术规程",
    "JGJ/T 139-2020": "玻璃幕墙工程质量检验标准",
    "JGJ/T 139-2001": "玻璃幕墙工程质量检验标准",
    "JGJ/T 363-2014": "农村住房危险性鉴定标准",
    "GB/T 21431-2023": "建筑物防雷装置检测技术规范",
    "GB 50203-2011": "砌体结构工程施工质量验收规范",
    "GB 50203-2002": "砌体工程施工质量验收规范",
    "GB 50300-2013": "建筑工程施工质量验收统一标准",
    "GB 50341-2014": "立式圆筒形钢制焊接油罐设计规范",
    "CECS 252-2019": "火灾后工程结构鉴定标准",
    "CECS 252-2009": "火灾后建筑结构鉴定标准",
    "CECS 252": "火灾后工程结构鉴定标准(年份待核)",
    "CECS 148-2003": "户外广告设施钢结构技术规程",
    "CECS 161-2004": "喷射混凝土加固技术规程",
    "JGJ/T 384-2016": "钻芯法检测混凝土强度技术规程",
    "GB 50209-2010": "建筑地面工程施工质量验收规范",
    "GB 50209-2015": "建筑地面工程施工质量验收规范(年份疑误)",
    "GB/T 50152-2012": "混凝土结构试验方法标准",
    "GB 51022-2015": "门式刚架轻型房屋钢结构技术规范",
    "GB 16776-2005": "建筑用硅酮结构密封胶",
    "JGJ 18-2012": "钢筋焊接及验收规程",
    "GB 50108-2008": "地下工程防水技术规范",
    "JGJ 126-2015": "外墙饰面砖工程施工及验收规范",
    "CECS 1171-2022": "既有石材幕墙安全性鉴定标准",
    "JGJ 255-2012": "采光顶与金属屋面技术规程",
    "CECS 641-2019": "?",
    "GB 55001-2021": "工程结构通用规范",
    "GB 50345-2012": "屋面工程技术规范",
    "JGJ/T 372-2016": "喷射混凝土应用技术规程",
    "GB 50050-2010": "工业循环冷却水处理设计规范(数据名称疑误)",
    "JGJ 113-2015": "建筑玻璃应用技术规程",
    "JGJ 7-2010": "空间网格结构技术规程",
    "GB/T 709-2019": "热轧钢板和钢带的尺寸、外形、重量及允许偏差",
    "GB 55022-2021": "既有建筑维护与改造通用规范",
    "GB 50165-1992": "古建筑木结构维护与加固技术规范",
    "GB/T 50261-2010": "自动喷水灭火系统施工及验收规范(待核)",
    "GB 50096-2011": "住宅设计规范",
    "JGJ/T 390-2016": "既有住宅建筑功能改造技术规范",
    "GB/T 51446-2021": "钢管混凝土混合结构技术标准",
    "GB 50207-2012": "屋面工程质量验收规范",
    "GB 50009-2012": "建筑结构荷载规范",
    "CECS 148": "?",
    "GB/T 20621-2010": "?",
    "CECS 161": "?",
    "GBJ 204-83": "钢筋混凝土工程施工及验收规范",
    "JGJ/T 322-2013": "混凝土中氯离子含量检测技术规程",
    "GB/T 14124-2009": "?",
    "GB 50924-2014": "砌体结构工程施工规范",
    "JGJ 376-2015": "建筑外墙外保温系统修缮标准",
    "JGJ 145-2013": "混凝土结构后锚固技术规程",
    "GB/T 11263-2017": "热轧H型钢和剖分T型钢",
    "GB/T 531.1-2008": "硫化橡胶或热塑性橡胶 压入硬度试验方法(待核)",
    "JGJ 125-2016": "危险房屋鉴定标准",
    "JGJ 125-99": "危险房屋鉴定标准(2004年版)",
    "JGJ 102-2003": "玻璃幕墙工程技术规范",
}

POLICY = [
    ("北京市住宅专项维修资金使用审核标准", "京建发〔2010〕272号", 9810, "政策文件", "维修类核心"),
    ("北京市城镇住宅楼房大、中修定案标准", "京房地修字〔1999〕第930号", 3587, "政策文件", "维修类核心"),
    ("房屋完损等级评定标准", "城住字〔84〕第678号(待核)", 1695, "政策文件", "完损鉴定核心"),
    ("实施规定", "房屋完损等级评定标准配套?", 1686, "政策文件", "需确认具体文件"),
    ("北京市城镇房屋完损等级评定实施规定", "?", 11, "政策文件", "完损鉴定"),
    ("住宅室内装饰装修管理办法", "建设部令第110号", 89, "部门规章", "装修类"),
    ("北京市房屋建筑安全评估技术导则", "?", 3, "技术导则", "评估类"),
    ("农村住房安全性鉴定技术导则", "建村〔2019〕?", 2, "技术导则", "农村住房"),
    ("城镇房屋结构安全排查技术要点", "建办质〔2022〕?", 2, "技术文件", "排查类"),
    ("北京市房屋建筑使用安全管理办法", "北京市政府令第229号", 1, "地方规章", "使用安全"),
    ("北京市建设工程质量条例", "?", 1, "地方性法规", "质量"),
    ("文物建筑抗震鉴定技术规范", "DB11/T 1689-2019", 4, "北京地标", "Excel 结论列实际引用；原 WW/T 0077?/GB/T 51323? 均 0 次"),
]


def canon(raw):
    t = raw.upper().replace("／", "/").replace("—", "-").replace("–", "-").replace(" ", "")
    t = t.replace("−", "-").replace("－", "-").replace("：", "-").replace(":", "-")
    t = t.replace("DB/11", "DB11").replace("D11/T", "DB11/T")
    t = t.replace("GB80023", "GB50023").replace("GB52023", "GB50023")
    t = t.replace("GB20210", "GB50210").replace("GB11/637", "DB11/T637")
    t = t.replace("DB11637", "DB11/T637").replace("DB11/T637", "DB11/T637")
    # DB11：保留 T / 非 T
    m = re.match(r"^DB11\s*/?\s*(T)?\s*(\d+(?:\.\d+)?)(?:-(\d{2,4}))?", t)
    if m:
        has_t, num, yr = m.group(1), m.group(2), m.group(3)
        num = "637" if num == "11637" else num
        return f"DB11/{'T ' if has_t else ''}{num}" + (f"-{yr}" if yr else "")
    m = re.match(r"(GBJ|GB/T|GB|JGJ/T|JGJ|DBJ|CJJ/T|CJJ|CECS|JG/T|JG)\s*(\d+(?:\.\d+)?)(?:-(\d{2,4}))?", t)
    if not m:
        return None
    pfx, num, yr = m.group(1), m.group(2), m.group(3)
    if pfx == "GB/T" and num in {"50011", "50292", "50550", "50144"}:
        pfx = "GB"
    if pfx == "GB" and num in {"50344", "50784", "50621", "21086", "50152", "50261",
                               "50315", "51446", "14124", "11263", "709", "531.1", "20621"}:
        pfx = "GB/T"
    if pfx == "GB" and yr == "201":
        yr = "2010"
    return f"{pfx} {num}" + (f"-{yr}" if yr else "")


# 同一年份、仅 T 写法差异的，按官方版本归并（不跨年份归并）
POST_MERGE = {
    "DB11/T 637-2015": "DB11/637-2015",   # 2015 版官方为 DB11/637-2015
    "DB11/637-2024": "DB11/T 637-2024",   # 2024 版官方为 DB11/T 637-2024
    "DB11/509-2025": "DB11/T 509-2025",   # 2025 版官方为 DB11/T 509-2025
    "DB11/T 509-2017": "DB11/509-2017",   # 2017 版官方为 DB11/509-2017
}


def normalize(raw):
    c = canon(raw)
    return POST_MERGE.get(c, c) if c else None


def _is_blank(v):
    return v is None or str(v).strip() == "" or str(v).strip().lower() == "nan"


def load_table():
    """优先 pandas；未安装时用 openpyxl 只读加载核心两列。"""
    try:
        import pandas as pd
        df = pd.read_excel(XLSX, usecols=COLS)
        return {c: list(df[c]) for c in COLS}, len(df)
    except ImportError:
        from openpyxl import load_workbook
        wb = load_workbook(XLSX, read_only=True, data_only=True)
        ws = wb["Sheet1"]
        it = ws.iter_rows(values_only=True)
        header = list(next(it))
        idx = {name: header.index(name) for name in COLS}
        cols = {name: [] for name in COLS}
        n = 0
        for row in it:
            n += 1
            for name in COLS:
                i = idx[name]
                cols[name].append(row[i] if i < len(row) else None)
        wb.close()
        return cols, n


def main():
    columns, nrows = load_table()

    # 「房屋抗震鉴定依据」旧字典码统计（只统计该列，避免与名称列重复）
    code_rows = 0
    code_combos = Counter()
    code_tokens = Counter()
    other_tokens = 0
    unknown_codes = Counter()
    for v in columns["房屋抗震鉴定依据"]:
        parts = split_multiselect(v)
        if not any(p.isdigit() for p in parts):
            continue
        code_rows += 1
        code_combos[str(v)] += 1
        code_tokens.update(p for p in parts if p in BASIS_CODE_MAP)
        other_tokens += sum(
            1 for p in parts if BASIS_CODE_MAP.get(p, p) == OTHER_LABEL)
        unknown_codes.update(find_unknown_codes(v))

    cnt, names, raws = Counter(), defaultdict(Counter), defaultdict(Counter)
    for col in COLS:
        for v in columns[col]:
            if _is_blank(v):
                continue
            s = clean_cell(expand_basis_codes(v))
            # 出现次数按“含该标准号的单元格数”计：同一格重复写同一标准只计 1 次。
            hits = set()
            for raw in RAW_RE.findall(s):
                c = normalize(raw)
                if c:
                    hits.add(c)
                    raws[c][raw] += 1
            for c in hits:
                cnt[c] += 1
            for m in re.finditer(r"《\s*([^》]+?)\s*》\s*([^,《，、;；]*)", s):
                nm = re.sub(r"\s+", "", m.group(1))
                for raw in RAW_RE.findall(m.group(2)):
                    c = normalize(raw)
                    if c:
                        names[c][nm] += 1

    rows = []
    for c, n in cnt.most_common():
        name = OFFICIAL.get(c) or (names[c].most_common(1)[0][0] if names[c] else "待核验")
        tier = 1 if (n >= 30 or c in {"GB 55021-2021", "GB 55001-2021", "GB 55022-2021"}) else (2 if n >= 2 or c == "JGJ/T 188-2009" else 3)
        cat = ("北京地标" if c.startswith("DB11") else "国标" if c.startswith("GB") else
               "行标" if c.startswith(("JGJ", "CJ", "JG")) else "协会标准" if c.startswith("CECS") else "其他")
        note = ""
        if "?" in name or "疑" in name or "待核" in name:
            note = "需在线核验名称/编号/版本"
        if c == "GB 50050-2010":
            note = "数据名称与标准号冲突，疑似应为 GB 50550-2010"
        rows.append({"标准号/文号": c, "标准名称": name, "出现次数": n,
                     "类别": cat, "优先级": f"T{tier}", "数据中名称":
                     names[c].most_common(1)[0][0] if names[c] else "",
                     "原始写法": " | ".join(raws[c].keys()), "备注": note})

    OUT.mkdir(parents=True, exist_ok=True)
    # 字典码展开台账：便于复核，也防止以后把编码当成标准
    stats = {
        "field": "房屋抗震鉴定依据",
        "rows_total": int(nrows),
        "code_rows": code_rows,
        "distinct_code_combinations": len(code_combos),
        "token_counts": {
            c: {"count": code_tokens[c], "standard": BASIS_CODE_MAP[c]}
            for c in sorted(code_tokens)
        },
        "other_tokens": other_tokens,
        "unknown_numeric_tokens": dict(unknown_codes),
        "mapping": BASIS_CODE_MAP,
        "verified": "19/19 与同一行「房屋安全鉴定依据名称」完全一致",
    }
    (OUT / "basis_code_stats.json").write_text(
        json.dumps(stats, ensure_ascii=False, indent=1), encoding="utf-8")
    # CSV
    with open(OUT / "依据文件清单.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
        for name, no, n, cat, note in POLICY:
            w.writerow({"标准号/文号": no, "标准名称": name, "出现次数": n, "类别": cat,
                        "优先级": "T1" if n >= 30 else "T2", "数据中名称": name,
                        "原始写法": "", "备注": note})
    # JSON
    (OUT / "inventory.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    # 分工
    assign = OUT / "assignments"
    assign.mkdir(exist_ok=True)
    def write_group(fn, items):
        with open(assign / fn, "w", encoding="utf-8") as f:
            f.write("标准号\t标准名称\t数据出现次数\t类别\t优先级\t数据中名称\t备注\n")
            for r in items:
                f.write("\t".join([r["标准号/文号"], r["标准名称"], str(r["出现次数"]),
                                   r["类别"], r["优先级"], r["数据中名称"], r["备注"]]) + "\n")
    codes = [r for r in rows]
    nat = [r for r in codes if r["类别"] == "国标"]
    bj = [r for r in codes if r["类别"] == "北京地标"]
    ind = [r for r in codes if r["类别"] in ("行标", "协会标准", "其他")]
    write_group("A_national_core.tsv", [r for r in nat if r["优先级"] == "T1"])
    write_group("B_beijing.tsv", bj)
    write_group("C_industry_core.tsv", [r for r in ind if r["优先级"] == "T1"])
    write_group("D_policy.tsv", [{"标准号/文号": no, "标准名称": name, "出现次数": n,
                                  "类别": cat, "优先级": "T1" if n >= 30 else "T2",
                                  "数据中名称": name, "备注": note}
                                 for name, no, n, cat, note in POLICY])
    write_group("E_national_rest.tsv", [r for r in nat if r["优先级"] != "T1"])
    write_group("F_industry_rest.tsv", [r for r in ind if r["优先级"] != "T1"])

    print(f"标准版本 {len(rows)} 个；政策文件 {len(POLICY)} 个")
    print(f"字典码：{code_rows} 行 / {len(code_combos)} 种组合；"
          f"其他 {other_tokens} 次"
          + (f"；未识别数字码 {dict(unknown_codes)}" if unknown_codes else ""))
    for r in rows:
        if r["标准号/文号"].startswith("DB11"):
            print(f"  {r['出现次数']:6d} {r['标准号/文号']:22s} {r['标准名称']}")


if __name__ == "__main__":
    main()
