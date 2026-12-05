"""Offline tests for the no-space DPS query form."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from framework_stub import ensure_framework_logger

ensure_framework_logger()
from core.dps_tool import query_compact  # noqa: E402

ROWS = [
    {"干员": "新约能天使3使命必达"},
    {"干员": "新约能天使2开火成瘾症"},
    {"干员": "新约能天使1天空大扫除"},
    {"干员": "能天使3过载模式"},
    {"干员": "能天使2扫射模式"},
]


class CompactQueryTests(unittest.TestCase):
    def test_glued_skill_number(self):
        for text in ["新约能天使3技能", "新约能天使3", "新约能天使 3 技能"]:
            with self.subTest(text=text):
                self.assertEqual(query_compact(ROWS, text)["matched"], ROWS[0])

    def test_name_fragment(self):
        self.assertEqual(
            query_compact(ROWS, "新约能天使使命必达")["matched"],
            ROWS[0],
        )
        self.assertEqual(query_compact(ROWS, "能天使过载")["matched"], ROWS[3])

    def test_ambiguous_lists_candidates(self):
        result = query_compact(ROWS, "新约能天使")
        self.assertIsNone(result["matched"])
        self.assertEqual(len(result["candidates"]), 3)

    def test_missing(self):
        self.assertEqual(
            query_compact(ROWS, "不存在的干员"),
            {"candidates": [], "matched": None},
        )


if __name__ == "__main__":
    unittest.main()
