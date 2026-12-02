"""Pure-Python data models for controlled Q&A slots and planning."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, Mapping


@dataclass(frozen=True)
class QuestionOption:
    """Selectable option for a controlled question card."""

    value: str
    label: str

    def to_dict(self) -> dict[str, str]:
        return {"value": self.value, "label": self.label}


@dataclass(frozen=True)
class SlotSpec:
    """Canonical Tier 1 or Tier 2 question slot specification."""

    slot_id: str
    question_id: str
    fact_key: str
    tier: Literal[1, 2]
    priority: int
    tracks: tuple[str, ...]
    label: str
    prompt: str
    why_asked: str
    clause_ref: str
    options: tuple[QuestionOption, ...]
    bins: tuple[str, ...] = ()
    intents: tuple[str, ...] = ()
    is_evidence_gathering: bool = True


@dataclass(frozen=True)
class QuestionCard:
    """Rendered question card ready for API/UI consumption."""

    question_id: str
    fact_key: str
    tier: Literal[1, 2]
    prompt: str
    why_asked: str
    clause_ref: str | None
    allow_unknown: bool = True
    options: tuple[QuestionOption, ...] = ()
    unknown_options: tuple[QuestionOption, ...] = ()
    info_gain: float | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "question_id": self.question_id,
            "fact_key": self.fact_key,
            "tier": self.tier,
            "prompt": self.prompt,
            "why_asked": self.why_asked,
            "clause_ref": self.clause_ref,
            "allow_unknown": self.allow_unknown,
            "options": [opt.to_dict() for opt in self.options],
            "unknown_options": [opt.to_dict() for opt in self.unknown_options],
        }
        if self.info_gain is not None:
            payload["info_gain"] = round(self.info_gain, 6)
        return payload


@dataclass(frozen=True)
class Tier2Candidate:
    """One labeled historical candidate used to compute Tier-2 information gain."""

    label: str
    weight: float = 1.0
    features: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class SlotGainInfo:
    """Diagnostic record for a Tier-2 slot evaluated during planning."""

    fact_key: str
    question_id: str
    unknown_rate: float
    excluded_sparse: bool
    gain: float | None = None
    reason: str | None = None


@dataclass(frozen=True)
class QuestionPlan:
    """Deterministic output of the Tier 1 / Tier 2 question planner."""

    tier: Literal["tier1", "tier2", "stopped"]
    mode: Literal[
        "tier1_mandatory",
        "tier2_entropy_gain",
        "tier2_gap_order",
        "stopped",
    ]
    questions: tuple[QuestionCard, ...] = ()
    stop_reason: str | None = None
    n_eff: float = 0.0
    credible_distribution: bool = False
    slot_gains: tuple[SlotGainInfo, ...] = ()

    def to_question_dicts(self) -> list[dict[str, Any]]:
        return [q.to_dict() for q in self.questions]


@dataclass(frozen=True)
class BuildingSwitchDetection:
    """Pure detection result when user mentions another building."""

    detected: bool
    needs_clarification: bool
    mentioned_building: str | None = None
    suggested_mode: Literal["ambiguous", "compare_reference", "new_case", "none"] = "none"
    clarification_prompt: str | None = None
    options: tuple[QuestionOption, ...] = ()
