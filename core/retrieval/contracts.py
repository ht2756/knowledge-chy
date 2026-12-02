"""Controlled, anonymized offline export. No connection or current-pointer lookup."""

from datetime import date
from hashlib import sha256
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator


Id = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
Digest = Annotated[str, StringConstraints(pattern=r'^[0-9a-f]{64}$')]
Track = Literal['repair_fund', 'safety']


class Record(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)


class Tags(Record):
    part: list[Id] = Field(default_factory=list)
    defect: list[Id] = Field(default_factory=list)
    severity: list[Id] = Field(default_factory=list)
    triples: list[Id] = Field(default_factory=list)


class Features(Record):
    tags: Tags = Field(default_factory=Tags)
    structure: Id | None = None
    year: int | None = None
    floors: Annotated[int, Field(gt=0)] | None = None


class Observation(Record):
    cell: Id
    raw: str = Field(min_length=1)  # Offsets refer to original, untrimmed cells.
    # Only independently reviewed observation-only spans. Never index raw cells.
    spans: list[tuple[int, int]]

    @model_validator(mode='after')
    def check_spans(self):
        previous = 0
        for start, end in self.spans:
            if not previous <= start < end <= len(self.raw):
                raise ValueError('invalid or overlapping observation offsets')
            previous = end
        return self


class Case(Features):
    inspection_id: Id
    track: Track
    org: Id
    building: Id
    active: bool = Field(strict=True)
    identity_confirmed: bool = Field(strict=True)
    boilerplate: bool = Field(strict=True)
    mapped_label: Id | None
    inspected: date | None
    edition_era: Id | None
    summary_cells: list[Id] = Field(min_length=1)
    observations: list[Observation]
    suggestion: str
    suggestion_cell: Id


class Rule(Record):
    track: Track
    edition: Id
    valid_from: date
    valid_to: date | None
    status: Literal['confirmed', 'pending']
    current: bool = Field(strict=True)


class Clause(Record):
    edition: Id
    standard_no: Id
    number: Id
    text_part: Literal['正文', '条文说明']
    text: Id
    parent: str
    tables: list[str]
    pdf: Id
    pdf_sha256: Digest
    first: int
    last: int
    # Page states in physical page order, beginning at first.
    pages: list[Literal['readable', 'ocr_suspect', 'unreadable']]
    reviewed_by: Id | None
    reviewed_on: date | None
    citable: bool = Field(strict=True)
    active: bool = Field(strict=True)


class Binding(Record):
    publish_id: Id
    index_version: Id


class Snapshot(Binding):
    state: Literal['published']
    extractor: Id
    dictionary: Id
    clause_ledger: Id
    model: Id | None
    cases: list[Case]
    clauses: list[Clause]
    rules: list[Rule]
    # Same-model vectors keyed by SHA-256 of the exact UTF-8 ranking text.
    vectors: dict[Digest, Annotated[list[float], Field(min_length=1024, max_length=1024)]] = Field(default_factory=dict)


class Query(Binding, Features):
    channel: Literal['A', 'B']
    track: Track
    org: Id
    building: Id
    text: Id
    as_of: date
    before: date | None = None
    standard_no: Id | None = None
    number: Id | None = None


def digest(text: str) -> str:
    return sha256(text.encode()).hexdigest()
