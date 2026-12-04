"""Exact Excel column contract for the five-dimension (5D) case corpus.

Two rules dominate this module:

1. **Encoding columns and name columns are different.**  ``N`` (结构类型码)
   is never a substitute for ``O`` (结构类型名称); ``Q``/``R``, ``L``/``M``,
   ``AJ``/``AK`` and ``Y``/``Z`` follow the same rule.  Downstream code reads the
   code column when it needs a stable dictionary key and the name column when it
   needs human-readable text.
2. **Area columns are not interchangeable.**  ``S`` is 房屋建筑面积 (whole
   building, profile dimension); ``J`` is 房屋鉴定面积 (this inspection's scope).
   Mixing them turns a local inspection into a whole-building claim.

The workbook repeats the header ``房屋综合安全鉴定名称`` at ``BK`` and ``BM``.
``BK`` carries the name, ``BM`` carries the legacy code; the expected letter is
therefore mandatory for these two columns and never resolved by header text.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal, Sequence

from openpyxl.utils import column_index_from_string

ColumnKind = Literal[
    "id",
    "code",
    "name",
    "text",
    "date",
    "number",
    "slug",
    "enum",
]

CODE_KINDS: frozenset[str] = frozenset({"code"})
NAME_KINDS: frozenset[str] = frozenset({"name"})


class ColumnContractError(ValueError):
    """The workbook header row does not satisfy the frozen column contract."""


@dataclass(frozen=True)
class ColumnSpec:
    """One workbook column with its exact letter, header, kind, and role."""

    key: str
    header: str
    letter: str
    kind: ColumnKind
    role: str
    required: bool = True

    @property
    def index(self) -> int:
        """Zero-based index of the column in an ``openpyxl`` row tuple."""
        return column_index_from_string(self.letter) - 1


# The frozen contract.  Order follows the business reading order, not the
# workbook order, so the five dimensions stay legible.
COLUMN_SPECS: tuple[ColumnSpec, ...] = (
    # -- identity / audit -------------------------------------------------
    ColumnSpec("id", "id", "A", "id", "来源记录主键"),
    ColumnSpec("zhuang_id", "幢id", "B", "text", "同楼身份（幢）"),
    ColumnSpec("created_at", "创建时间戳", "F", "text", "源系统创建时间", required=False),
    # -- ④ 规范依据 -------------------------------------------------------
    ColumnSpec("basis_code", "房屋安全鉴定依据", "G", "code", "安全依据字典码"),
    ColumnSpec("basis_name", "房屋安全鉴定依据名称", "H", "text", "安全依据原文"),
    ColumnSpec("seismic_basis", "房屋抗震鉴定依据", "T", "text", "抗震依据原文"),
    # -- ① 房子画像 -------------------------------------------------------
    ColumnSpec("floors_raw", "房屋层数", "I", "text", "层数原文（需归一化）"),
    ColumnSpec("structure_type_code", "房屋结构类型", "N", "code", "结构类型字典码"),
    ColumnSpec("structure_type_name", "房屋结构类型名称", "O", "name", "结构类型名称"),
    ColumnSpec("build_year_raw", "房屋建造年代", "P", "text", "建造年代原文（需归一化）"),
    ColumnSpec("building_category_code", "房屋建筑类别", "Q", "code", "建筑类别字典码"),
    ColumnSpec("building_category_name", "房屋建筑类别名称", "R", "name", "建筑类别名称"),
    ColumnSpec("building_area", "房屋建筑面积", "S", "number", "整幢建筑面积（非鉴定面积）"),
    ColumnSpec("history_status", "房屋历史状况", "W", "text", "历史状况"),
    ColumnSpec(
        "seismic_intensity",
        "房屋抗震设计设防烈度名称",
        "AC",
        "text",
        "抗震设防烈度（reconciler meta）",
        required=False,
    ),
    ColumnSpec(
        "seismic_category",
        "房屋抗震设计设防类别名称",
        "V",
        "text",
        "抗震设防类别（reconciler meta）",
        required=False,
    ),
    ColumnSpec("actual_use_code", "房屋实际使用性质", "Y", "code", "实际使用性质字典码"),
    ColumnSpec("actual_use_name", "房屋实际使用性质名称", "Z", "name", "实际使用性质名称"),
    ColumnSpec("design_use", "房屋设计用途", "AA", "text", "设计用途"),
    # -- ② 鉴定类别与范围 -------------------------------------------------
    ColumnSpec("appraisal_area", "房屋鉴定面积", "J", "number", "本次鉴定面积（非建筑面积）"),
    ColumnSpec("detection_date", "房屋检测日期", "K", "date", "检测开始日期"),
    ColumnSpec("appraisal_type_code", "房屋鉴定类型", "L", "code", "鉴定类型字典码"),
    ColumnSpec("appraisal_type_name", "房屋鉴定类型名称", "M", "name", "鉴定类型名称"),
    ColumnSpec("appraisal_slug", "鉴定类型", "AI", "slug", "业务 slug（anquan/kangzhen/...）"),
    ColumnSpec("project_type_code", "项目类型", "AJ", "code", "项目类型字典码"),
    ColumnSpec("project_type_name", "项目类型名称", "AK", "name", "项目类型名称"),
    # -- 多轴结论来源 -----------------------------------------------------
    ColumnSpec("conclusion_code", "鉴定结论-鉴定结论", "AE", "code", "结论字典码"),
    ColumnSpec("conclusion_name", "鉴定结论-鉴定结论名称", "AF", "text", "结论名称/多轴等级原文"),
    ColumnSpec("conclusion_explain", "鉴定结论-鉴定结论解释", "AG", "text", "结论解释"),
    ColumnSpec("check_rating_raw", "鉴定结论-验算评级结果", "AH", "text", "验算评级原文"),
    ColumnSpec("safety_conclusion_name", "房屋安全鉴定结论名称", "BH", "text", "安全性结论名称"),
    ColumnSpec("safety_conclusion_code", "房屋安全鉴定结论", "BL", "code", "安全性结论字典码"),
    ColumnSpec("comprehensive_name", "房屋综合安全鉴定名称", "BK", "name", "综合安全性名称"),
    ColumnSpec("comprehensive_code", "房屋综合安全鉴定名称", "BM", "code", "综合安全性字典码"),
    ColumnSpec("dangerous_code", "危房鉴定结论", "BP", "code", "危房结论字典码"),
    ColumnSpec("dangerous_name", "危房鉴定结论名称", "BR", "text", "危房结论名称"),
    # -- ③ 检测时间区间 ---------------------------------------------------
    ColumnSpec("detection_end", "房屋检测日期结束日期", "BS", "date", "检测结束日期"),
    # -- 安检门 / 机构 ----------------------------------------------------
    ColumnSpec("usage_status", "使用状态", "AL", "enum", "使用状态（0=失效）"),
    ColumnSpec("return_date", "退回日期", "BO", "date", "退回日期"),
    ColumnSpec("unique_code", "唯一标记code", "AM", "text", "业务唯一标记"),
    ColumnSpec("org_code", "机构编码", "BG", "code", "机构编码（可为空）"),
    # -- ⑤ 现场现状 -------------------------------------------------------
    ColumnSpec("damage_desc", "鉴定结论-现场检查检测情况及主要损坏", "AD", "text", "现场检查/损坏描述"),
    # -- 展示层（严禁检索） ----------------------------------------------
    ColumnSpec("suggestion_conclusion", "处理建议结论", "C", "text", "展示：处理建议结论", required=False),
    ColumnSpec("suggestion", "处理建议", "D", "text", "展示：处理建议", required=False),
    ColumnSpec("suggestion_name", "处理建议名称", "E", "text", "展示：处理建议名称", required=False),
    ColumnSpec("quality_warranty_years", "质量保修期限", "AO", "text", "展示：保修期限", required=False),
    ColumnSpec("project_scope", "工程项目范围", "BE", "text", "展示：工程范围", required=False),
    ColumnSpec("explain_1", "鉴定结论-鉴定结论解释1", "BI", "text", "展示：结论解释1", required=False),
    ColumnSpec("explain_2", "鉴定结论-鉴定结论解释2", "BJ", "text", "展示：结论解释2", required=False),
    ColumnSpec("assessment_scope", "评估范围和内容", "BN", "text", "展示：评估范围", required=False),
)

SPECS_BY_KEY: dict[str, ColumnSpec] = {spec.key: spec for spec in COLUMN_SPECS}
SPECS_BY_LETTER: dict[str, ColumnSpec] = {spec.letter: spec for spec in COLUMN_SPECS}
REQUIRED_KEYS: tuple[str, ...] = tuple(spec.key for spec in COLUMN_SPECS if spec.required)

# Headers that appear more than once in the workbook.  Their expected letter is
# the only way to tell the name column from the code column.
DUPLICATE_HEADER_LETTERS: dict[str, tuple[str, ...]] = {
    "房屋综合安全鉴定名称": ("BK", "BM"),
}

# Business-group convenience readers.  Each tuple is (code_key, name_key).
CODE_NAME_PAIRS: dict[str, tuple[str, str]] = {
    "structure_type": ("structure_type_code", "structure_type_name"),
    "building_category": ("building_category_code", "building_category_name"),
    "appraisal_type": ("appraisal_type_code", "appraisal_type_name"),
    "project_type": ("project_type_code", "project_type_name"),
    "actual_use": ("actual_use_code", "actual_use_name"),
    "comprehensive": ("comprehensive_code", "comprehensive_name"),
}

# Area columns that must never be mixed: S = whole building, J = inspection.
BUILDING_AREA_KEY = "building_area"
APPRAISAL_AREA_KEY = "appraisal_area"

# Display-only columns: recall may show them, but they never enter embeddings,
# full-text search, or the LLM's retrieval context.
DISPLAY_ONLY_KEYS: frozenset[str] = frozenset(
    {
        "suggestion_conclusion",
        "suggestion",
        "suggestion_name",
        "quality_warranty_years",
        "project_scope",
        "explain_1",
        "explain_2",
        "assessment_scope",
    }
)


def _normalize_header(value: Any) -> str:
    if value is None:
        return ""
    return str(value).replace("﻿", "").strip()


def spec_for(key: str) -> ColumnSpec:
    try:
        return SPECS_BY_KEY[key]
    except KeyError as exc:  # pragma: no cover - programming error
        raise KeyError(f"unknown 5D column key: {key!r}") from exc


def column_index(key: str) -> int:
    """Return the zero-based row index for ``key``."""
    return spec_for(key).index


def validate_headers(
    headers: Sequence[Any],
    *,
    required_keys: Sequence[str] | None = None,
) -> dict[str, int]:
    """Validate a workbook header row and return ``key -> zero-based index``.

    Missing names are reported before letter mismatches so a shifted or removed
    column yields the actionable error first.  Every required header must sit at
    its frozen letter: the readers (``cell_value``/``row_to_dict``) always read
    ``ColumnSpec.index``, so accepting a moved unique header here would silently
    read the wrong cell.  The duplicated ``房屋综合安全鉴定名称`` pair is therefore
    resolved only by ``BK`` (name) / ``BM`` (code).
    """
    normalized = [_normalize_header(value) for value in headers]
    required = tuple(required_keys) if required_keys is not None else REQUIRED_KEYS

    missing = [
        f"{spec_for(key).header} ({spec_for(key).letter})"
        for key in required
        if spec_for(key).header not in normalized
    ]
    if missing:
        raise ColumnContractError(
            "缺少必填表头: " + ", ".join(missing) + f"（实际列数 {len(normalized)}）"
        )

    index: dict[str, int] = {}
    for key in required:
        spec = spec_for(key)
        expected = spec.index
        if expected < len(normalized) and normalized[expected] == spec.header:
            index[key] = expected
            continue
        actual = normalized[expected] if expected < len(normalized) else "(缺列)"
        if spec.header in DUPLICATE_HEADER_LETTERS:
            raise ColumnContractError(
                f"重复表头 {spec.header!r} 必须位于 {spec.letter} 列，实际为 {actual!r}"
            )
        raise ColumnContractError(
            f"表头 {spec.header!r} 必须位于 {spec.letter} 列，实际为 {actual!r}"
        )
    return index


def cell_value(row: Sequence[Any], key: str) -> Any:
    """Read one raw cell from a row tuple without normalizing it."""
    index = column_index(key)
    return row[index] if index < len(row) else None


def row_to_dict(row: Sequence[Any]) -> dict[str, Any]:
    """Map one raw workbook row to ``key -> raw cell`` for every contract key."""
    return {spec.key: cell_value(row, spec.key) for spec in COLUMN_SPECS}


def code_and_name(row: Sequence[Any], pair: str) -> tuple[Any, Any]:
    """Return ``(raw_code, raw_name)`` for a declared code/name pair."""
    try:
        code_key, name_key = CODE_NAME_PAIRS[pair]
    except KeyError as exc:
        raise KeyError(f"unknown code/name pair: {pair!r}") from exc
    return cell_value(row, code_key), cell_value(row, name_key)
