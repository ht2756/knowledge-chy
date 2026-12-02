"""Read-only Excel preflight, SHA-256 hashing, and lossless ordered-column extraction."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Iterator

import openpyxl
from openpyxl.utils import get_column_letter

REQUIRED_HEADERS = (
    "id",
    "幢id",
    "房屋检测日期",
    "唯一标记code",
    "机构编码",
)

# Canonical cell lookup map for payload entries
PAYLOAD_COL_LETTERS = {
    "id": "A",
    "zhuang_id": "B",
    "suggestion_conclusion": "C",
    "suggestion_code": "D",
    "suggestion_name": "E",
    "basis_code": "G",
    "basis_name": "H",
    "floors_raw": "I",
    "appraisal_area": "J",
    "detection_date": "K",
    "appraisal_type": "L",
    "appraisal_name": "M",
    "structure_type_code": "N",
    "structure_type_name": "O",
    "build_year_raw": "P",
    "building_category": "R",
    "building_area": "S",
    "seismic_basis_code": "T",
    "seismic_category": "V",
    "history_status": "W",
    "actual_use": "Z",
    "design_use": "AA",
    "seismic_intensity": "AC",
    "damage_desc": "AD",
    "conclusion_code": "AE",
    "conclusion_name": "AF",
    "conclusion_explain": "AG",
    "check_rating_result": "AH",
    "project_type_code": "AJ",
    "project_type": "AK",
    "unique_code": "AM",
    "warranty_period": "AO",
    "org_code": "BG",
    "safety_conclusion_name": "BH",
    "comprehensive_name_bk": "BK",
    "safety_conclusion_code": "BL",
    "comprehensive_code_bm": "BM",
    "dangerous_code": "BP",
    "dangerous_name": "BR",
    "detection_end": "BS",
}


@dataclass(frozen=True)
class HeaderColumn:
    """Metadata for a single Excel column."""

    col_idx: int
    col_letter: str
    header: str


@dataclass(frozen=True)
class ExcelPreflight:
    """Summary of read-only Excel preflight inspection."""

    source_file: str
    source_sha256: str
    source_size: int
    sheet: str
    row_count: int
    col_count: int
    headers: list[HeaderColumn]
    duplicate_headers: dict[str, list[dict[str, Any]]]
    missing_required_headers: list[str]


def compute_sha256(path: Path) -> str:
    """Compute SHA-256 hex digest of a file using streaming reads."""
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def make_raw_id(source_namespace: str, source_sha256: str, sheet: str, row_no: int) -> str:
    """Generate deterministic ``raw_id`` keyed by namespace, file hash, sheet, and row."""
    raw = f"{source_namespace}|{source_sha256}|{sheet}|{row_no}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()


def serialize_cell_value(val: Any) -> Any:
    """Convert an openpyxl cell value into a JSON-safe scalar preserving fidelity."""
    if val is None:
        return None
    if isinstance(val, datetime):
        if (
            val.hour == 0
            and val.minute == 0
            and val.second == 0
            and val.microsecond == 0
        ):
            return val.date().isoformat()
        return val.isoformat()
    if isinstance(val, date):
        return val.isoformat()
    if isinstance(val, Decimal):
        return str(val)
    if isinstance(val, (str, int, float, bool)):
        return val
    return str(val)


def inspect_excel_preflight(
    xlsx_path: Path,
    *,
    sheet_name: str | None = None,
) -> ExcelPreflight:
    """Perform read-only Excel preflight: SHA-256, sheet, row count, headers, duplicates."""
    path = Path(xlsx_path)
    if not path.exists():
        raise FileNotFoundError(f"Excel file not found: {path}")

    source_sha256 = compute_sha256(path)
    source_size = path.stat().st_size

    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        if sheet_name is not None:
            if sheet_name not in wb.sheetnames:
                raise ValueError(f"Sheet '{sheet_name}' not found in {path}; available={wb.sheetnames}")
            target_sheet = sheet_name
        else:
            target_sheet = "Sheet1" if "Sheet1" in wb.sheetnames else wb.sheetnames[0]

        ws = wb[target_sheet]
        row_iter = ws.iter_rows(values_only=True)
        try:
            raw_headers = next(row_iter)
        except StopIteration as exc:
            raise ValueError(f"Worksheet '{target_sheet}' is empty in {path}") from exc

        headers: list[HeaderColumn] = []
        by_header: dict[str, list[dict[str, Any]]] = {}
        for idx, h in enumerate(raw_headers, start=1):
            col_letter = get_column_letter(idx)
            h_str = "" if h is None else str(h).strip()
            headers.append(HeaderColumn(col_idx=idx, col_letter=col_letter, header=h_str))
            by_header.setdefault(h_str, []).append(
                {"col_idx": idx, "col_letter": col_letter, "header": h_str}
            )

        duplicate_headers = {h: cols for h, cols in by_header.items() if h and len(cols) > 1}
        header_names = {c.header for c in headers}
        missing_required = [req for req in REQUIRED_HEADERS if req not in header_names]

        row_count = 0
        for row in row_iter:
            if row is not None and any(cell is not None and str(cell).strip() != "" for cell in row):
                row_count += 1
    finally:
        wb.close()

    return ExcelPreflight(
        source_file=str(path),
        source_sha256=source_sha256,
        source_size=source_size,
        sheet=target_sheet,
        row_count=row_count,
        col_count=len(headers),
        headers=headers,
        duplicate_headers=duplicate_headers,
        missing_required_headers=missing_required,
    )


def iter_excel_payload_rows(
    xlsx_path: Path,
    *,
    sheet_name: str,
    headers: list[HeaderColumn],
) -> Iterator[tuple[int, list[dict[str, Any]]]]:
    """Yield ``(row_no, payload)`` for each non-empty data row in ``xlsx_path``.

    ``payload`` is an ordered list of ``{"col_idx", "col_letter", "header", "value"}``
    so duplicate column headers (such as BK col 63 and BM col 65) never collide.
    """
    wb = openpyxl.load_workbook(xlsx_path, read_only=True, data_only=True)
    try:
        ws = wb[sheet_name]
        row_iter = ws.iter_rows(values_only=True)
        next(row_iter, None)  # skip header row 1
        col_count = len(headers)
        for row_no, row in enumerate(row_iter, start=2):
            if row is None or not any(cell is not None and str(cell).strip() != "" for cell in row):
                continue
            payload: list[dict[str, Any]] = []
            for idx in range(col_count):
                hdr = headers[idx]
                raw_val = row[idx] if idx < len(row) else None
                payload.append(
                    {
                        "col_idx": hdr.col_idx,
                        "col_letter": hdr.col_letter,
                        "header": hdr.header,
                        "value": serialize_cell_value(raw_val),
                    }
                )
            yield row_no, payload
    finally:
        wb.close()


class PayloadAccessor:
    """Fast indexed lookup over a ``raw_rows.payload`` ordered column array."""

    def __init__(self, payload: list[dict[str, Any]]) -> None:
        self.items = payload
        self.by_letter: dict[str, dict[str, Any]] = {}
        self.by_idx: dict[int, dict[str, Any]] = {}
        self.by_header: dict[str, list[dict[str, Any]]] = {}
        for item in payload:
            letter = str(item.get("col_letter", "")).upper()
            col_idx = int(item.get("col_idx", 0))
            header = str(item.get("header", ""))
            if letter:
                self.by_letter[letter] = item
            if col_idx:
                self.by_idx[col_idx] = item
            if header:
                self.by_header.setdefault(header, []).append(item)

    def get_by_letter(self, letter: str) -> Any:
        item = self.by_letter.get(letter.upper())
        return item.get("value") if item else None

    def get_by_header(self, header: str, occurrence: int = 0) -> Any:
        items = self.by_header.get(header)
        if not items or occurrence >= len(items):
            return None
        return items[occurrence].get("value")

    def get_field(self, *, header: str, col_letter: str | None = None, occurrence: int = 0) -> Any:
        """Resolve by exact header (supporting duplicate occurrence), falling back to col_letter."""
        items = self.by_header.get(header)
        if items:
            if col_letter is not None:
                for item in items:
                    if str(item.get("col_letter", "")).upper() == col_letter.upper():
                        return item.get("value")
            if occurrence < len(items):
                return items[occurrence].get("value")
        if col_letter is not None:
            return self.get_by_letter(col_letter)
        return None
