"""Tier 1 mandatory gates and Tier 2 discrete-bin information-gain planner."""

from __future__ import annotations

import math
from typing import Any, Mapping, Sequence

from core.ontology.vocab import is_unknown_value

from .models import (
    QuestionCard,
    QuestionOption,
    QuestionPlan,
    SlotGainInfo,
    SlotSpec,
    Tier2Candidate,
)
from .slots import (
    ASSESSMENT_PURPOSE_SLOT,
    TIER1_QUESTIONS_DEF,
    TIER1_SLOTS,
    TIER2_SLOTS,
    UNKNOWN_ANSWER_OPTIONS,
)

DEFAULT_MAX_QUESTIONS = 3
DEFAULT_MAX_UNKNOWN_RATE = 0.70
DEFAULT_MIN_N_EFF = 5.0


def pending_s3_questions(
    facts: list[dict[str, Any]],
    *,
    emergency_active: bool,
    intent: str,
) -> list[dict[str, Any]]:
    """Wave-02 S3 compatible pending Tier-1 question list."""
    if intent in {"history_playback", "out_of_scope", "old_standard"}:
        return []
    answered_qids = {
        str(f["question_id"])
        for f in facts
        if f.get("question_id") and f.get("verify_status") in {"confirmed", "unknown"}
    }
    pending: list[dict[str, Any]] = []
    for q in TIER1_QUESTIONS_DEF:
        qid = q["question_id"]
        if qid in answered_qids:
            continue
        if emergency_active and qid == "q_active_falling_risk":
            continue
        pending.append(
            {
                "question_id": qid,
                "fact_key": q["fact_key"],
                "prompt": q["prompt"],
                "why_asked": q["why_asked"],
                "clause_ref": q["clause_ref"],
                "allow_unknown": True,
                "options": q["options"],
            }
        )
    return pending


def compute_shannon_entropy(weights_by_label: Mapping[str, float]) -> float:
    """Compute base-2 Shannon entropy H(P) over non-negative label weights."""
    total = sum(w for w in weights_by_label.values() if w > 0)
    if total <= 0:
        return 0.0
    entropy = 0.0
    for w in weights_by_label.values():
        if w > 0:
            p = w / total
            entropy -= p * math.log2(p)
    return entropy


def _effective_sample_size(candidates: Sequence[Tier2Candidate]) -> float:
    weights = [float(c.weight) for c in candidates if float(c.weight) > 0]
    if not weights:
        return 0.0
    total = sum(weights)
    squares = sum(w * w for w in weights)
    if squares <= 0:
        return 0.0
    return (total * total) / squares


def compute_slot_information_gain(
    slot: SlotSpec,
    candidates: Sequence[Tier2Candidate],
    *,
    max_unknown_rate: float = DEFAULT_MAX_UNKNOWN_RATE,
) -> SlotGainInfo:
    """Compute ``gain(f) = H(P) - sum_v P(f=v) H(P|f=v)`` for a predefined binned slot.

    Slots whose ``unknown`` rate exceeds ``max_unknown_rate`` (default 70%) are
    excluded from gain ranking so sparse columns never distort follow-up choice.
    """
    if not slot.bins:
        return SlotGainInfo(
            fact_key=slot.fact_key,
            question_id=slot.question_id,
            unknown_rate=1.0,
            excluded_sparse=True,
            gain=None,
            reason="no_predefined_bins",
        )
    if not candidates:
        return SlotGainInfo(
            fact_key=slot.fact_key,
            question_id=slot.question_id,
            unknown_rate=1.0,
            excluded_sparse=True,
            gain=None,
            reason="no_candidates",
        )

    allowed_bins = set(slot.bins)
    unknown_count = 0
    active_count = 0
    known_candidates: list[tuple[str, str, float]] = []

    for c in candidates:
        w = float(c.weight)
        if w <= 0:
            continue
        active_count += 1
        raw_val = c.features.get(slot.fact_key)
        val_str = str(raw_val).strip() if raw_val is not None else ""
        if not val_str or is_unknown_value(val_str) or val_str not in allowed_bins:
            unknown_count += 1
        else:
            known_candidates.append((c.label, val_str, w))

    unknown_rate = unknown_count / active_count if active_count else 1.0
    if unknown_rate > max_unknown_rate:
        return SlotGainInfo(
            fact_key=slot.fact_key,
            question_id=slot.question_id,
            unknown_rate=unknown_rate,
            excluded_sparse=True,
            gain=None,
            reason="sparse_unknown_rate_exceeded",
        )

    if not known_candidates:
        return SlotGainInfo(
            fact_key=slot.fact_key,
            question_id=slot.question_id,
            unknown_rate=unknown_rate,
            excluded_sparse=True,
            gain=None,
            reason="no_known_values",
        )

    # Compute H(P) and conditional entropy over the known-value subset so
    # missingness never inflates gain and gain >= 0 always holds.
    base_weights: dict[str, float] = {}
    by_bin: dict[str, dict[str, float]] = {}
    total_known_weight = 0.0
    for label, bin_val, w in known_candidates:
        total_known_weight += w
        base_weights[label] = base_weights.get(label, 0.0) + w
        bucket = by_bin.setdefault(bin_val, {})
        bucket[label] = bucket.get(label, 0.0) + w

    if total_known_weight <= 0:
        return SlotGainInfo(
            fact_key=slot.fact_key,
            question_id=slot.question_id,
            unknown_rate=unknown_rate,
            excluded_sparse=False,
            gain=0.0,
            reason="zero_known_weight",
        )

    h_prior = compute_shannon_entropy(base_weights)
    h_cond = 0.0
    for bucket in by_bin.values():
        bw = sum(bucket.values())
        if bw > 0:
            h_cond += (bw / total_known_weight) * compute_shannon_entropy(bucket)

    gain = max(0.0, h_prior - h_cond)
    return SlotGainInfo(
        fact_key=slot.fact_key,
        question_id=slot.question_id,
        unknown_rate=unknown_rate,
        excluded_sparse=False,
        gain=gain,
        reason=None,
    )


def _answered_keys_and_qids(
    facts: Sequence[Mapping[str, Any]],
) -> tuple[set[str], set[str]]:
    answered_keys: set[str] = set()
    answered_qids: set[str] = set()
    for f in facts:
        status = str(f.get("verify_status") or "")
        if status not in {"confirmed", "unknown"}:
            continue
        if f.get("fact_key"):
            answered_keys.add(str(f["fact_key"]))
        if f.get("question_id"):
            answered_qids.add(str(f["question_id"]))
    return answered_keys, answered_qids


def _slot_to_card(slot: SlotSpec, *, info_gain: float | None = None) -> QuestionCard:
    return QuestionCard(
        question_id=slot.question_id,
        fact_key=slot.fact_key,
        tier=slot.tier,
        prompt=slot.prompt,
        why_asked=slot.why_asked,
        clause_ref=slot.clause_ref,
        allow_unknown=True,
        options=slot.options,
        unknown_options=UNKNOWN_ANSWER_OPTIONS,
        info_gain=info_gain,
    )


def plan_questions(
    *,
    tracks: Sequence[str],
    facts: Sequence[Mapping[str, Any]],
    intent: str = "new_case",
    emergency_active: bool = False,
    stop_on_emergency: bool = True,
    skip_subject_confirmation: bool = False,
    building_bound: bool = False,
    known_part: str | None = None,
    known_build_year_era: str | None = None,
    known_structure_type: str | None = None,
    candidates: Sequence[Tier2Candidate] = (),
    max_questions: int = DEFAULT_MAX_QUESTIONS,
    max_unknown_rate: float = DEFAULT_MAX_UNKNOWN_RATE,
    min_n_eff: float = DEFAULT_MIN_N_EFF,
    stop_when_no_distribution: bool = False,
) -> QuestionPlan:
    """Plan 1–3 follow-up questions across Tier 1 (mandatory) and Tier 2 (binned gain).

    Key safety & methodological guarantees:
    1. Immediately stops evidence-gathering questions when ``emergency_active=True``.
    2. Never re-asks slots already answered as ``confirmed`` or ``unknown`` (including
       ``不知道``, ``无法现场测得``, ``不适用``).
    3. Tier 1 verifies emergency, building identity, part, build-year era, and
       ``repair_fund`` reverse exclusions before any Tier 2 questions.
    4. Tier 2 computes ``gain(f)`` only on predefined discrete/binned slots, drops
       slots with ``unknown_rate > 70%``, and ties break deterministically by
       ``fact_key``.
    5. When no credible distribution exists (``n_eff < min_n_eff`` or single class),
       never fabricates ``gain(f)``; falls back to fixed gap order or stops.
    """
    if intent in {"history_playback", "out_of_scope", "old_standard"}:
        return QuestionPlan(
            tier="stopped",
            mode="stopped",
            questions=(),
            stop_reason=f"intent_{intent}",
        )

    if emergency_active and stop_on_emergency:
        return QuestionPlan(
            tier="stopped",
            mode="stopped",
            questions=(),
            stop_reason="emergency_active",
        )

    limit = max(1, min(int(max_questions), 3))
    track_set = set(tracks or ["repair_fund"])
    answered_keys, answered_qids = _answered_keys_and_qids(facts)

    has_pending_purpose = any(
        (
            f.get("fact_key") == ASSESSMENT_PURPOSE_SLOT.fact_key
            or f.get("question_id") == ASSESSMENT_PURPOSE_SLOT.question_id
        )
        and str(f.get("verify_status") or "") == "pending"
        for f in facts
    )
    if (
        (has_pending_purpose or (skip_subject_confirmation and intent in {"new_case", "recurrence_check", "emergency_report"}))
        and ASSESSMENT_PURPOSE_SLOT.fact_key not in answered_keys
        and ASSESSMENT_PURPOSE_SLOT.question_id not in answered_qids
    ):
        return QuestionPlan(
            tier="tier1",
            mode="purpose_clarification",
            questions=(_slot_to_card(ASSESSMENT_PURPOSE_SLOT),),
        )

    # Pre-populated context facts do not need redundant Tier 1 asking
    implicit_known_keys: set[str] = set()
    if building_bound or skip_subject_confirmation:
        implicit_known_keys.add("building.subject_confirmed")
    if skip_subject_confirmation:
        for f in facts:
            if str(f.get("verify_status") or "") != "confirmed":
                continue
            fk = str(f.get("fact_key") or "")
            fv = f.get("fact_value")
            val = fv.get("value") if isinstance(fv, dict) else fv
            if fk == "damage.involves_load_bearing" and val == "否":
                implicit_known_keys.add("damage.load_bearing_part")
            elif fk == "damage.part" and val in {"承重墙", "基础"}:
                implicit_known_keys.add("damage.involves_load_bearing")
    if known_part and not is_unknown_value(known_part):
        implicit_known_keys.add("damage.part")
    if known_build_year_era and not is_unknown_value(known_build_year_era):
        implicit_known_keys.add("building.build_year_era")
    if known_structure_type and not is_unknown_value(known_structure_type):
        implicit_known_keys.add("building.structure_type")

    skip_keys = answered_keys | implicit_known_keys

    # 1. Tier 1 mandatory gates (ordered by priority, then fact_key)
    tier1_pending: list[SlotSpec] = []
    for slot in sorted(TIER1_SLOTS, key=lambda s: (s.priority, s.fact_key)):
        if not (set(slot.tracks) & track_set):
            continue
        if slot.intents and intent not in slot.intents:
            continue
        if slot.fact_key in skip_keys or slot.question_id in answered_qids:
            continue
        tier1_pending.append(slot)

    if tier1_pending:
        selected = tuple(_slot_to_card(s) for s in tier1_pending[:limit])
        return QuestionPlan(
            tier="tier1",
            mode="tier1_mandatory",
            questions=selected,
        )

    # 2. Tier 2 discrete/binned slots
    tier2_candidates_slots = [
        slot
        for slot in sorted(TIER2_SLOTS, key=lambda s: (s.priority, s.fact_key))
        if (set(slot.tracks) & track_set)
        and slot.fact_key not in skip_keys
        and slot.question_id not in answered_qids
    ]

    if not tier2_candidates_slots:
        return QuestionPlan(
            tier="stopped",
            mode="stopped",
            questions=(),
            stop_reason="all_slots_resolved",
        )

    n_eff = _effective_sample_size(candidates)
    label_weights: dict[str, float] = {}
    for c in candidates:
        if float(c.weight) > 0:
            label_weights[c.label] = label_weights.get(c.label, 0.0) + float(c.weight)
    prior_entropy = compute_shannon_entropy(label_weights)
    credible = n_eff >= min_n_eff and len(label_weights) >= 2 and prior_entropy > 0.0

    if not credible:
        diagnostics = tuple(
            SlotGainInfo(
                fact_key=s.fact_key,
                question_id=s.question_id,
                unknown_rate=1.0,
                excluded_sparse=False,
                gain=None,
                reason="no_credible_distribution",
            )
            for s in tier2_candidates_slots
        )
        if stop_when_no_distribution:
            return QuestionPlan(
                tier="stopped",
                mode="stopped",
                questions=(),
                stop_reason="no_credible_distribution",
                n_eff=n_eff,
                credible_distribution=False,
                slot_gains=diagnostics,
            )
        selected = tuple(_slot_to_card(s) for s in tier2_candidates_slots[:limit])
        return QuestionPlan(
            tier="tier2",
            mode="tier2_gap_order",
            questions=selected,
            n_eff=n_eff,
            credible_distribution=False,
            slot_gains=diagnostics,
        )

    # Credible distribution -> compute information gain & prune sparse (>70% unknown)
    gains: list[SlotGainInfo] = []
    eligible_pairs: list[tuple[SlotSpec, float]] = []
    for slot in tier2_candidates_slots:
        info = compute_slot_information_gain(
            slot,
            candidates,
            max_unknown_rate=max_unknown_rate,
        )
        gains.append(info)
        if not info.excluded_sparse and info.gain is not None and info.gain > 1e-12:
            eligible_pairs.append((slot, info.gain))

    if not eligible_pairs:
        return QuestionPlan(
            tier="stopped",
            mode="stopped",
            questions=(),
            stop_reason="no_informative_tier2_slots",
            n_eff=n_eff,
            credible_distribution=True,
            slot_gains=tuple(gains),
        )

    # Sort descending by gain, tie-breaking deterministically by fixed fact_key ascending
    eligible_pairs.sort(key=lambda item: (-round(item[1], 12), item[0].fact_key))
    selected = tuple(
        _slot_to_card(slot, info_gain=gain) for slot, gain in eligible_pairs[:limit]
    )
    return QuestionPlan(
        tier="tier2",
        mode="tier2_entropy_gain",
        questions=selected,
        n_eff=n_eff,
        credible_distribution=True,
        slot_gains=tuple(gains),
    )
