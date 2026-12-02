"""Golden validation tests for S0 / G0 (S0-外墙-001 / building A 楼)."""

from __future__ import annotations

import hashlib
import json
import re
import unittest
from datetime import datetime
from pathlib import Path

import openpyxl

REPO_ROOT = Path(__file__).resolve().parents[3]
GOLDEN_DIR = Path(__file__).resolve().parent
FIXTURE_PATH = GOLDEN_DIR / "s0_fixture.json"
SAMPLES_PATH = GOLDEN_DIR / "s0_report_samples.md"
EXCEL_PATH = REPO_ROOT / "data" / "data_small.xlsx"
LLM_DOC_PATH = REPO_ROOT / "docs" / "archive" / "2026-11-30-llm-endpoint-deepseek-flash.md"
STANDARDS_272_PATH = (
    REPO_ROOT
    / "data"
    / "standards_work"
    / "elements"
    / "京建发_2010_272号_北京市住宅专项维修资金使用审核标准.json"
)

VERIFIED_CELL_COORDS = ("K9", "AD9", "H9", "AH9", "AO9", "W9", "AF9", "C9")
SENSITIVE_CELL_COORDS = ("A9", "B9", "AM9", "AT9", "BG9")
REQUIRED_SKELETON_SECTIONS = (
    "历史事实回放",
    "风险与缺证判断",
    "依据条文定位",
    "建议与免责边界",
)


def _normalize_excel_value(value: object) -> str:
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d")
    return str(value)


class TestS0Golden(unittest.TestCase):
    """Validate S0 fixture schema, Excel SHA-256, redaction rules, and S0-A/S0-B samples."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.fixture_text = FIXTURE_PATH.read_text(encoding="utf-8")
        cls.fixture = json.loads(cls.fixture_text)
        cls.samples_text = SAMPLES_PATH.read_text(encoding="utf-8")

    def test_fixture_schema_and_metadata(self) -> None:
        self.assertEqual(self.fixture["fixture_id"], "S0-外墙-001")
        self.assertEqual(self.fixture["building_alias"], "A 楼")
        self.assertEqual(self.fixture["track"], "repair_fund")
        self.assertEqual(self.fixture["gate"], "G0")
        self.assertEqual(self.fixture["sign_off_status"], "approved")
        self.assertEqual(self.fixture["sign_off_date"], "2026-11-30")
        self.assertEqual(self.fixture["signed_off_by"], "project_owner")
        self.assertEqual(
            self.fixture["key_rotation_decision"],
            "no_rotation_continue_local_env",
        )

        source = self.fixture["source"]
        self.assertEqual(source["file_path"], "data/data_small.xlsx")
        self.assertEqual(source["sheet_name"], "Sheet1")
        self.assertEqual(source["header_row"], 1)
        self.assertEqual(source["row_no"], 9)
        self.assertRegex(source["file_sha256"], r"^[0-9a-f]{64}$")

        verified = self.fixture["verified_cells"]
        for coord in VERIFIED_CELL_COORDS:
            self.assertIn(coord, verified, f"Missing verified cell {coord}")
            entry = verified[coord]
            for key in ("cell", "col_letter", "col_index", "header", "value", "allowed_meaning"):
                self.assertIn(key, entry, f"Missing key {key} in {coord}")
            self.assertEqual(entry["cell"], coord)

        self.assertEqual(self.fixture["report_skeleton"], list(REQUIRED_SKELETON_SECTIONS))

    def test_excel_sha256_and_verified_cells_match_source(self) -> None:
        self.assertTrue(EXCEL_PATH.exists(), "data/data_small.xlsx must exist")
        actual_sha256 = hashlib.sha256(EXCEL_PATH.read_bytes()).hexdigest()
        self.assertEqual(self.fixture["source"]["file_sha256"], actual_sha256)

        wb = openpyxl.load_workbook(EXCEL_PATH, read_only=True, data_only=True)
        try:
            self.assertIn("Sheet1", wb.sheetnames)
            ws = wb["Sheet1"]
            rows = list(ws.iter_rows(min_row=1, max_row=9, values_only=True))
            headers = rows[0]
            row9 = rows[8]
        finally:
            wb.close()

        for coord, entry in self.fixture["verified_cells"].items():
            col_idx = entry["col_index"] - 1
            self.assertEqual(
                openpyxl.utils.get_column_letter(entry["col_index"]),
                entry["col_letter"],
            )
            self.assertEqual(headers[col_idx], entry["header"], f"Header mismatch for {coord}")
            self.assertEqual(
                _normalize_excel_value(row9[col_idx]),
                entry["value"],
                f"Value mismatch for {coord}",
            )

        for coord, entry in self.fixture["context_cells"].items():
            col_idx = entry["col_index"] - 1
            self.assertEqual(headers[col_idx], entry["header"], f"Header mismatch for {coord}")
            self.assertEqual(
                _normalize_excel_value(row9[col_idx]),
                entry["value"],
                f"Value mismatch for {coord}",
            )

    def test_redaction_no_sensitive_ids_leaked(self) -> None:
        self.assertTrue(EXCEL_PATH.exists(), "data/data_small.xlsx must exist")
        wb = openpyxl.load_workbook(EXCEL_PATH, read_only=True, data_only=True)
        try:
            ws = wb["Sheet1"]
            row9 = list(ws.iter_rows(min_row=9, max_row=9, values_only=True))[0]
        finally:
            wb.close()

        # Verify none of the raw sensitive identifiers from row 9 appear in public golden files.
        # Keep failure messages generic so raw sensitive values are never printed in test logs.
        for coord in SENSITIVE_CELL_COORDS:
            col_letter = re.match(r"^([A-Z]+)", coord).group(1)
            col_idx = openpyxl.utils.column_index_from_string(col_letter) - 1
            raw_val = row9[col_idx]
            self.assertIsNotNone(raw_val)
            raw_str = str(raw_val).strip()
            self.assertGreater(len(raw_str), 0)
            self.assertNotIn(
                raw_str,
                self.fixture_text,
                f"Sensitive value from {coord} leaked into s0_fixture.json",
            )
            self.assertNotIn(
                raw_str,
                self.samples_text,
                f"Sensitive value from {coord} leaked into s0_report_samples.md",
            )

        # Also assert structural redaction guarantees (no 18-25 digit zhuang_id/unique_code patterns).
        self.assertIsNone(re.search(r"\b\d{18,25}\b", self.fixture_text))
        self.assertIsNone(re.search(r"\b\d{18,25}\b", self.samples_text))
        self.assertIn("A 楼", self.samples_text)

    def test_report_samples_skeleton_and_boundaries(self) -> None:
        self.assertIn("## 验收题 S0-A", self.samples_text)
        self.assertIn("## 验收题 S0-B", self.samples_text)

        s0a_start = self.samples_text.index("## 验收题 S0-A")
        s0b_start = self.samples_text.index("## 验收题 S0-B")
        precheck_start = self.samples_text.index("## G0 放行前核查记录")
        s0a_section = self.samples_text[s0a_start:s0b_start]
        s0b_section = self.samples_text[s0b_start:precheck_start]

        for idx, section_name in enumerate(REQUIRED_SKELETON_SECTIONS, start=1):
            heading = f"### {idx}. {section_name}"
            self.assertIn(heading, s0a_section, f"S0-A missing {heading}")
            self.assertIn(heading, s0b_section, f"S0-B missing {heading}")

        # S0-A must bind every verified cell and mark as history-only
        for coord in VERIFIED_CELL_COORDS:
            self.assertIn(coord, s0a_section, f"S0-A missing cell citation {coord}")
        for phrase in self.fixture["expected_cases"]["S0-A"]["must_include"]:
            self.assertIn(phrase, s0a_section, f"S0-A missing required phrase: {phrase}")

        # S0-B must refuse completion/recurrence conclusion and list missing evidence + emergency slot
        for phrase in self.fixture["expected_cases"]["S0-B"]["must_include"]:
            self.assertIn(phrase, s0b_section, f"S0-B missing required phrase: {phrase}")
        self.assertIn("严禁把 `AF9`", s0b_section)
        self.assertIn("emergency_warning_slot", s0b_section)
        self.assertIn("unreviewed", s0a_section)
        self.assertIn("unreviewed", s0b_section)

    def test_standard_272_clause_pages_match_elements(self) -> None:
        data = json.loads(STANDARDS_272_PATH.read_text(encoding="utf-8"))
        clauses_by_id = {c["clause_id"]: c for c in data["clauses"]}
        for ref in self.fixture["standard_references"]["clauses"]:
            cid = ref["clause_id"]
            self.assertIn(cid, clauses_by_id, f"Clause {cid} missing from 272号 elements JSON")
            self.assertEqual(clauses_by_id[cid]["page"], ref["page"])
            self.assertEqual(clauses_by_id[cid]["part"], ref["part"])

    def test_g0_llm_doc_has_no_plaintext_api_key(self) -> None:
        doc_text = LLM_DOC_PATH.read_text(encoding="utf-8")
        # Must not contain OpenAI/DeepSeek-style plaintext secret tokens (sk-...)
        self.assertIsNone(re.search(r"sk-[A-Za-z0-9_-]{16,}", doc_text))
        self.assertIn("DEEPSEEK_API_KEY", doc_text)
        self.assertIn("已验证无明文", self.samples_text)
        self.assertIn("approved", self.samples_text)
        self.assertIn("2026-11-30", self.samples_text)

        env_example_path = REPO_ROOT / ".env.example"
        env_example_text = env_example_path.read_text(encoding="utf-8")
        self.assertIsNone(re.search(r"sk-[A-Za-z0-9_-]{16,}", env_example_text))
        self.assertIn("DEEPSEEK_API_KEY=\n", env_example_text)
        self.assertIn("DATABASE_URL=", env_example_text)


if __name__ == "__main__":
    unittest.main()
