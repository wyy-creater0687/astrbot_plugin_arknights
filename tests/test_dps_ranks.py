"""Offline tests for the computed 总伤 ranking."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from framework_stub import ensure_framework_logger

ensure_framework_logger()
from core.dps_tool import parse_total_damage, total_damage_ranks  # noqa: E402

ROWS = [
    {"干员": "甲3技能", "总伤": "143323"},
    {"干员": "乙2技能", "总伤": "145133"},
    {"干员": "丙1技能", "总伤": "不适用"},
    {"干员": "丁2技能", "总伤": "≥65274"},
    {"干员": "戊2技能", "总伤": "65,274"},
]


class TotalDamageRankTests(unittest.TestCase):
    def test_parse(self):
        cases = {
            "143323": 143323,
            "≥65274": 65274,
            "65,274": 65274,
            "不适用": None,
            "": None,
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(parse_total_damage(text), expected)

    def test_ranks_and_ties(self):
        ranks = total_damage_ranks(ROWS)
        self.assertEqual(ranks["乙2技能"], ("145133", "1 / 5"))
        self.assertEqual(ranks["甲3技能"], ("143323", "2 / 5"))
        self.assertEqual(ranks["丁2技能"], ("≥65274", "3 / 5"))
        self.assertEqual(ranks["戊2技能"], ("65,274", "3 / 5"))
        self.assertEqual(ranks["丙1技能"], ("不适用", "—"))

    def test_missing_total(self):
        ranks = total_damage_ranks([{"干员": "己1技能"}])
        self.assertEqual(ranks["己1技能"], ("不适用", "—"))


if __name__ == "__main__":
    unittest.main()
