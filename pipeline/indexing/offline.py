"""Build rankable slices from a digest-pinned local export. No DB or service IO."""

from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from types import MappingProxyType
from math import hypot, isfinite

from pypdf import PdfReader

from core.inference import CLASSES
from core.clause_location import matches_numbered_pages
from core.retrieval.contracts import Case, Clause, Snapshot


@dataclass(frozen=True)
class Slice:
    key: tuple
    source: Case | Clause
    text: str
    cells: tuple


@dataclass(frozen=True)
class Index:
    binding: tuple
    fingerprint: str
    model: str | None
    cases: tuple
    clauses: tuple
    rules: tuple
    vectors: MappingProxyType


def _unique(keys):
    keys = list(keys)
    if len(set(keys)) != len(keys):
        raise ValueError('ambiguous source identity')


def _verified_pages(root, clause, cache):
    path = (root / clause.pdf).resolve()
    if Path(clause.pdf).is_absolute() or not path.is_relative_to(root):
        raise ValueError('PDF outside controlled root')
    if path not in cache:
        raw = path.read_bytes()
        cache[path] = sha256(raw).hexdigest(), PdfReader(BytesIO(raw), strict=True), {}
    checksum, pdf, pages = cache[path]
    if checksum != clause.pdf_sha256 or not 1 <= clause.first <= clause.last <= len(pdf.pages):
        raise ValueError('invalid PDF digest or physical pages')
    parts = []
    for page in range(clause.first, clause.last + 1):
        if page not in pages:
            pages[page] = ''.join((pdf.pages[page - 1].extract_text() or '').split())
        parts.append(pages[page])
    if not matches_numbered_pages(parts, clause.number, clause.text):
        raise ValueError('transcription not verified across claimed pages')


def build(raw: bytes, expected_sha256: str, pdf_root: Path) -> Index:
    checksum = sha256(raw).hexdigest()
    if checksum != expected_sha256:
        raise ValueError('frozen export digest mismatch')
    data = Snapshot.model_validate_json(raw, strict=True)
    _unique((c.track, c.inspection_id) for c in data.cases)
    _unique((c.edition, c.number, c.text_part) for c in data.clauses)
    _unique((r.track, r.edition) for r in data.rules if r.current)
    cases, clauses, cache = [], [], {}
    for c in data.cases:
        if not (c.active and c.identity_confirmed and not c.boilerplate and c.mapped_label in CLASSES[c.track]):
            continue
        fields = [c.structure, c.year, c.floors, c.track, c.edition_era,
                  *c.tags.part, *c.tags.defect, *c.tags.severity, *c.tags.triples]
        cases.append(Slice((c.inspection_id, 'summary', 0), c,
                           ' '.join(str(x) for x in fields if x is not None), tuple(c.summary_cells)))
        for i, obs in enumerate(c.observations):
            for j, (a, b) in enumerate(obs.spans):
                text = obs.raw[a:b]
                if text.strip():
                    cases.append(Slice((c.inspection_id, 'observation', i, j), c, text, ((obs.cell, a, b),)))
        # The suggestion view is retained on the source, never emitted to a ranker.
    for c in data.clauses:
        if not (c.active and c.citable and c.text_part == '正文' and c.reviewed_by and c.reviewed_on):
            continue
        if (c.first < 1 or c.last < c.first or len(c.pages) != c.last - c.first + 1
                or any(state != 'readable' for state in c.pages)):
            raise ValueError('invalid citation page ledger')
        _verified_pages(pdf_root.resolve(), c, cache)
        clauses.append(Slice((c.edition, c.number), c, c.text, ()))
    vectors = {}
    for key, vector in data.vectors.items():
        norm = hypot(*vector)
        if not data.model or not norm or not isfinite(norm):
            raise ValueError('unbound or invalid embedding')
        vectors[key] = tuple(v / norm for v in vector)
    return Index((data.publish_id, data.index_version), checksum, data.model, tuple(cases),
                 tuple(clauses), tuple(data.rules), MappingProxyType(vectors))
