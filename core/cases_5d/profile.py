"""Five-dimension (5D) natural-language profile construction.

The profile is the retrieval-facing "house card": it states only observed or
registered facts (structure, floors, year, area, uses, appraisal type, date,
defect tags).  Ratings, conclusions, and repair suggestions are deliberately
excluded - those belong to the grade tracks, not to the 5D profile text.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime
from typing import Sequence

from .chunker import (
    extract_defect_tags,
    format_build_year,
    format_era,
    format_floors,
    has_label_leakage,
)

# The profile is a factual description, never a conclusion.  Any field value
# that would bring one of these words into the prose is either trimmed at a
# clause boundary or omitted.
FORBIDDEN_PROFILE_RE: re.Pattern[str] = re.compile(
    r"建议|处理|结论|评级|等级|评为|评定为|符合|不符合|维修条件|维修资金"
)
_CLAUSE_BOUNDARY_RE: re.Pattern[str] = re.compile(r"(?<=[。；;，,！？!?])")


@dataclass(frozen=True)
class ProfileInput:
    """Optional profile fields; every field may be missing independently."""

    structure_type: str | None = None
    floors_count: int | None = None
    build_year: int | None = None
    build_year_era: str | None = None
    building_area: float | int | str | None = None
    building_category: str | None = None
    actual_use: str | None = None
    design_use: str | None = None
    appraisal_name: str | None = None
    appraisal_slug: str | None = None
    detection_date: str | date | None = None
    damage_desc: str | None = None


@dataclass(frozen=True)
class ProfileResult:
    """The rendered profile, its canonical defect tags, and its source fields."""

    text: str
    defect_tags: tuple[str, ...]
    used_fields: tuple[str, ...]


def _safe_text(value: object | None) -> str | None:
    """Strip a prose value; drop clauses carrying rating/conclusion words."""
    if value is None:
        return None
    text = str(value).replace("﻿", "").strip()
    if not text:
        return None
    if not FORBIDDEN_PROFILE_RE.search(text) and not has_label_leakage(text):
        return text
    kept = [
        part
        for part in _CLAUSE_BOUNDARY_RE.split(text)
        if part.strip()
        and not FORBIDDEN_PROFILE_RE.search(part)
        and not has_label_leakage(part)
    ]
    cleaned = "".join(kept).strip("，,；;。 ")
    if not cleaned or FORBIDDEN_PROFILE_RE.search(cleaned):
        return None
    # A label such as ``Bsu级`` is not in the forbidden word list but is still
    # a rating token, so it must not enter the factual profile either.
    if has_label_leakage(cleaned):
        return None
    return cleaned


def _format_area(value: float | int | str | None) -> str | None:
    if value is None:
        return None
    if isinstance(value, float) and value.is_integer():
        text = str(int(value))
    else:
        text = str(value).strip()
    if not text:
        return None
    if re.fullmatch(r"\d+\.0+", text):
        text = text.split(".", 1)[0]
    if text.startswith("建筑面积") or text.endswith(("平方米", "㎡")):
        rendered = text
    else:
        rendered = f"建筑面积{text}平方米"
    return _safe_text(rendered)


def _format_detection_date(value: str | date | None) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        text = value.date().isoformat()
    elif isinstance(value, date):
        text = value.isoformat()
    else:
        text = str(value).strip()
    return _safe_text(text)


def _clean_tags(tags: Sequence[str]) -> tuple[str, ...]:
    cleaned: list[str] = []
    seen: set[str] = set()
    for tag in tags:
        text = str(tag).strip()
        if not text or text in seen:
            continue
        if FORBIDDEN_PROFILE_RE.search(text):
            continue
        seen.add(text)
        cleaned.append(text)
    return tuple(cleaned)


def build_profile(
    inputs: ProfileInput,
    *,
    defect_tags: Sequence[str] | None = None,
) -> ProfileResult:
    """Build a factual 5D profile from the fields that exist.

    Missing fields are omitted rather than filled with guesses.  When nothing at
    all is usable the text is ``该房屋暂无可用画像字段。``.  ``defect_tags`` come
    from the explicit argument when given, otherwise from the polarity-aware
    tagger over ``inputs.damage_desc``.
    """
    used: list[str] = []

    def mark(field: str) -> None:
        if field not in used:
            used.append(field)

    structure = _safe_text(inputs.structure_type)
    if structure:
        mark("structure_type")

    floor_value: str | None = None
    if inputs.floors_count is not None:
        rendered_floors = _safe_text(format_floors(inputs.floors_count))
        if rendered_floors and rendered_floors != "未知":
            floor_value = rendered_floors
            mark("floors_count")

    year_value: str | None = None
    if inputs.build_year is not None:
        rendered_year = _safe_text(format_build_year(inputs.build_year))
        if rendered_year and rendered_year != "未知":
            year_value = rendered_year
            mark("build_year")
    if year_value is None and inputs.build_year_era is not None:
        rendered_era = _safe_text(format_era(inputs.build_year_era))
        if rendered_era and rendered_era != "未知":
            year_value = rendered_era
            mark("build_year_era")

    area_value = _format_area(inputs.building_area)
    if area_value:
        mark("building_area")

    category = _safe_text(inputs.building_category)
    if category:
        mark("building_category")

    actual_use = _safe_text(inputs.actual_use)
    if actual_use:
        mark("actual_use")

    design_use = _safe_text(inputs.design_use)
    if design_use:
        mark("design_use")

    appraisal: str | None = None
    appraisal_name = _safe_text(inputs.appraisal_name)
    if appraisal_name:
        appraisal = appraisal_name
        mark("appraisal_name")
    elif inputs.appraisal_slug:
        appraisal_slug = _safe_text(inputs.appraisal_slug)
        if appraisal_slug:
            appraisal = appraisal_slug
            mark("appraisal_slug")

    detection_date = _format_detection_date(inputs.detection_date)
    if detection_date:
        mark("detection_date")

    if defect_tags is None:
        raw_tags: Sequence[str] = extract_defect_tags(inputs.damage_desc)
        derived_from_damage = bool(raw_tags) and bool(inputs.damage_desc)
    else:
        raw_tags = defect_tags
        derived_from_damage = False
    tags = _clean_tags(raw_tags)
    if derived_from_damage and tags:
        mark("damage_desc")

    lead_facts: list[str] = []
    if floor_value:
        lead_facts.append(f"地上{floor_value}")
    if year_value:
        lead_facts.append(f"建于{year_value}")
    if area_value:
        lead_facts.append(area_value)
    if category:
        lead_facts.append(f"建筑类别为{category}")
    if actual_use:
        lead_facts.append(f"实际用途为{actual_use}")
    if design_use:
        lead_facts.append(f"设计用途为{design_use}")

    lead = "该房屋" + (f"为{structure}" if structure else "")
    first_text: str | None
    if structure or lead_facts:
        if structure:
            first_text = lead + ("，" + "，".join(lead_facts) if lead_facts else "")
        else:
            first_text = lead + "，".join(lead_facts)
    else:
        first_text = None

    second_facts: list[str] = []
    if appraisal:
        second_facts.append(f"本次鉴定类型为{appraisal}")
    if detection_date:
        second_facts.append(f"检测日期为{detection_date}")
    second_text = "，".join(second_facts) if second_facts else None

    if first_text and second_text:
        main_text: str | None = first_text + "；" + second_text
    elif first_text:
        main_text = first_text
    elif second_text:
        main_text = "该房屋" + second_text
    else:
        main_text = None

    sentences: list[str] = []
    if main_text:
        sentences.append(f"{main_text}。")
    if tags:
        tag_sentence = f"现场记录的主要病害包括：{'、'.join(tags)}。"
        if not main_text:
            tag_sentence = "该房屋" + tag_sentence
        sentences.append(tag_sentence)

    if not sentences:
        return ProfileResult("该房屋暂无可用画像字段。", (), tuple(used))
    return ProfileResult("".join(sentences), tags, tuple(used))


__all__ = [
    "FORBIDDEN_PROFILE_RE",
    "ProfileInput",
    "ProfileResult",
    "build_profile",
]
