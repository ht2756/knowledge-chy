"""Contract for an anonymized, one-organization, frozen channel-A export."""

from collections import Counter
from datetime import date
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StrictBool, model_validator

from core.inference import CLASSES, FACTS
from core.retrieval.contracts import Digest, Id, Track


class Record(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)


class Fact(Record):
    value: StrictBool | None
    source: Id | None
    available_at: AwareDatetime | None


class Hit(Record):
    inspection_id: Id
    score: float = Field(ge=0)


class Row(Record):
    inspection_id: Id
    building: Id
    org: Id
    track: Track
    inspected: date | None
    prediction_at: AwareDatetime | None
    features_at: AwareDatetime | None
    label: str | None  # Reviewed target; null denotes absent/untrusted.
    label_available_at: AwareDatetime | None
    era: int | None  # Ordinal in the frozen track-specific edition sequence.
    active: StrictBool
    identity_confirmed: StrictBool
    boilerplate: StrictBool
    degraded: StrictBool
    emergency: StrictBool
    facts: dict[str, Fact] = Field(default_factory=dict)
    hits: list[Hit] = Field(default_factory=list)

    @model_validator(mode='after')
    def check_facts(self):
        if self.facts.keys() - set(FACTS):
            raise ValueError('unknown exclusion fact')
        return self

    def known_facts(self):
        return {key: f.value if f and f.source and f.available_at and self.prediction_at
                and f.available_at <= self.prediction_at else None
                for key in FACTS for f in [self.facts.get(key)]}


class Export(Record):
    channel: Literal['A']
    state: Literal['published']
    publish_id: Id
    org: Id
    corpus_sha256: Digest
    index_sha256: Digest
    model_sha256: Digest | None
    upper_bound: float = Field(gt=0)
    calibration_start: date
    test_start: date = date(2024, 1, 1)
    rows: list[Row]

    @model_validator(mode='after')
    def validate_export(self):
        if self.calibration_start >= self.test_start:
            raise ValueError('invalid date boundaries')
        if len({(r.inspection_id, r.track) for r in self.rows}) != len(self.rows):
            raise ValueError('duplicate event/track identity')
        if any(h.score > self.upper_bound for r in self.rows for h in r.hits):
            raise ValueError('candidate exceeds frozen score bound')
        return self


def split(data):
    groups = {k: [] for k in ('train', 'calibration', 'test')}
    excluded = Counter()
    periods = {}
    rows = sorted(data.rows, key=lambda r: (r.inspection_id, r.track))
    for r in rows:
        if r.org == data.org and r.active and r.identity_confirmed and r.inspected:
            period = int(r.inspected >= data.calibration_start) + int(r.inspected >= data.test_start)
            periods[r.building] = max(periods.get(r.building, 0), period)
    for r in rows:
        if r.org != data.org or not r.active or not r.identity_confirmed:
            excluded['out_of_scope'] += 1
        elif not r.inspected:
            excluded['missing_date'] += 1
        elif r.label not in CLASSES[r.track]:
            excluded['untrusted_label'] += 1
        elif (not r.prediction_at or r.prediction_at.date() != r.inspected or not r.features_at
              or r.features_at > r.prediction_at):
            excluded['unknown_or_late_features'] += 1
        else:
            period = int(r.inspected >= data.calibration_start) + int(r.inspected >= data.test_start)
            if periods[r.building] != period:
                excluded['held_out_building'] += 1
            elif period == 0 and (r.boilerplate or not r.label_available_at or
                                  r.label_available_at.date() >= data.calibration_start):
                excluded['unusable_training_record'] += 1
            else:
                groups[('train', 'calibration', 'test')[period]].append(r)
    return groups, excluded
