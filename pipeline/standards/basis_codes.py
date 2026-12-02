#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""「房屋抗震鉴定依据」旧系统字典码 ↔ 标准名称。

背景
----
该字段是多选字段，旧系统只存字典码，新系统存标准名称，两种写法混在同一列。
逗号是选项分隔符，前端导出可能带首尾逗号（如 `,其他,`）。

数据校验
--------
全量 41,626 行中 3,046 行使用字典码，共 19 种组合。
每种组合与同一行「房屋安全鉴定依据名称」拆分后的名称集合逐一比对，
19/19 完全一致，0 例外。

注意
----
- `999999` = DB11/T 637-2024，**不是**「其他」；
- `9999991` 才是「其他」；
- `111100/111101/111102` 是并列叶子选项，不要按 `111|100` 拆位理解。
"""

BASIS_CODE_MAP = {
    "111100": "《建筑抗震鉴定标准》GB 50023-2009",
    "111101": "《房屋结构综合安全性鉴定标准》DB11/637-2015",
    "111102": "《建筑抗震设计规范》GB 50011-2010",
    "999999": "《房屋结构综合安全性鉴定标准》DB11/T 637-2024",
    "9999991": "其他",
}

OTHER_LABEL = "其他"


def split_multiselect(value) -> list[str]:
    """拆分多选字段：空值返回空列表，自动去掉首尾/重复逗号。"""
    if value is None:
        return []
    s = str(value).strip()
    if not s or s.lower() == "nan":
        return []
    return [p.strip() for p in s.split(",") if p.strip()]


def expand_basis_codes(value) -> str:
    """把旧字典码展开为标准名称；名称和「其他」原样保留。"""
    parts = split_multiselect(value)
    return ",".join(BASIS_CODE_MAP.get(p, p) for p in parts)


def find_unknown_codes(value) -> list[str]:
    """返回形如纯数字但不在字典中的 token，便于发现新增字典码。"""
    return [p for p in split_multiselect(value) if p.isdigit() and p not in BASIS_CODE_MAP]
