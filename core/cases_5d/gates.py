"""Mutually exclusive pre-ingest gate for historical inspection rows.

Every raw row is kept in ``raw_rows``; this module only assigns an
``ingest_status`` label.  The four partitions must sum exactly to the input row
count, so the priority order below is part of the data contract:

1. ``使用状态 = 0``                       -> ``excluded_inactive``
2. ``K`` / ``AD`` / ``AF`` all blank      -> ``excluded_shell``
3. optional returned-status-3 switch      -> ``excluded_returned``
4. everything else                        -> ``active``

Inactive wins over shell on purpose: 38 rows are both, and counting them twice
would break the 304 / 552 / 3,144 partition measured on ``data_small.xlsx``.
The shell rule is field-based (``K/AD/AF`` empty), never name-based, because the
legacy ``*_pingfang`` slug is not a reliable shell marker.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any, Iterable, Sequence

from .columns import cell_value


class IngestStatus(str, Enum):
    ACTIVE = "active"
    EXCLUDED_SHELL = "excluded_shell"
    EXCLUDED_INACTIVE = "excluded_inactive"
    EXCLUDED_RETURNED = "excluded_returned"


INGEST_STATUSES: tuple[str, ...] = tuple(status.value for status in IngestStatus)


@dataclass(frozen=True)
class GateDecision:
    """One row's ingest status plus a deterministic reason for auditing."""

    ingest_status: str
    reason: str

    @property
    def is_active(self) -> bool:
        return self.ingest_status == IngestStatus.ACTIVE.value


@dataclass(frozen=True)
class GateSummary:
    """Counts for the four mutually exclusive partitions."""

    total: int
    active: int
    excluded_inactive: int
    excluded_shell: int
    excluded_returned: int

    def as_dict(self) -> dict[str, int]:
        return {
            "total": self.total,
            "active": self.active,
            "excluded_inactive": self.excluded_inactive,
            "excluded_shell": self.excluded_shell,
            "excluded_returned": self.excluded_returned,
        }

    def assert_partition(self) -> None:
        """Raise when the four partitions do not sum to the input row count."""
        partitions = (
            self.active
            + self.excluded_inactive
            + self.excluded_shell
            + self.excluded_returned
        )
        if partitions != self.total:
            raise AssertionError(
                "ingest_status partitions are not mutually exclusive: "
                f"total={self.total}, sum={partitions}, summary={self.as_dict()}"
            )


def is_blank(value: Any) -> bool:
    """True for ``None``, empty/whitespace strings, and NaN-like floats."""
    if value is None:
        return True
    text = str(value).replace("﻿", "").strip()
    return text == "" or text.lower() in {"nan", "none", "null", "nat", "<none>"}


def _usage_status(value: Any) -> str | None:
    if is_blank(value):
        return None
    text = str(value).strip()
    # Excel frequently stores the enum as 3.0.
    if text.endswith(".0") and text[:-2].isdigit():
        text = text[:-2]
    return text


def classify_ingest_status(
    *,
    usage_status: Any,
    detection_date: Any,
    damage_desc: Any,
    conclusion_name: Any,
    return_date: Any = None,
    exclude_returned_status3: bool = False,
) -> GateDecision:
    """Assign one mutually exclusive ingest status.

    ``exclude_returned_status3`` is an opt-in business switch.  It is off by
    default because the 4,000-row sample cannot prove that every returned
    status-3 row was re-submitted; ``使用状态 = 3`` remains the default authority.
    """
    usage = _usage_status(usage_status)

    if usage == "0":
        return GateDecision(
            IngestStatus.EXCLUDED_INACTIVE.value,
            "usage_status=0 (失效) takes priority over every other rule",
        )

    if (
        is_blank(detection_date)
        and is_blank(damage_desc)
        and is_blank(conclusion_name)
    ):
        return GateDecision(
            IngestStatus.EXCLUDED_SHELL.value,
            "K/AD/AF are all blank (field-based shell rule, not name-based)",
        )

    if exclude_returned_status3 and usage == "3" and not is_blank(return_date):
        return GateDecision(
            IngestStatus.EXCLUDED_RETURNED.value,
            "optional switch: usage_status=3 with a non-empty return_date",
        )

    return GateDecision(IngestStatus.ACTIVE.value, "passes every gate")


def classify_row(
    row: Sequence[Any],
    *,
    exclude_returned_status3: bool = False,
) -> GateDecision:
    """Classify one raw workbook row using the frozen column contract."""
    return classify_ingest_status(
        usage_status=cell_value(row, "usage_status"),
        detection_date=cell_value(row, "detection_date"),
        damage_desc=cell_value(row, "damage_desc"),
        conclusion_name=cell_value(row, "conclusion_name"),
        return_date=cell_value(row, "return_date"),
        exclude_returned_status3=exclude_returned_status3,
    )


def summarize(decisions: Iterable[GateDecision]) -> GateSummary:
    """Count decisions and verify the partition invariant."""
    counters = {status: 0 for status in INGEST_STATUSES}
    total = 0
    for decision in decisions:
        if decision.ingest_status not in counters:
            raise ValueError(f"unknown ingest_status: {decision.ingest_status!r}")
        counters[decision.ingest_status] += 1
        total += 1
    summary = GateSummary(
        total=total,
        active=counters[IngestStatus.ACTIVE.value],
        excluded_inactive=counters[IngestStatus.EXCLUDED_INACTIVE.value],
        excluded_shell=counters[IngestStatus.EXCLUDED_SHELL.value],
        excluded_returned=counters[IngestStatus.EXCLUDED_RETURNED.value],
    )
    summary.assert_partition()
    return summary
