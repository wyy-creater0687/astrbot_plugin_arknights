"""Offline tests for the current banner record card."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from framework_stub import ensure_framework_logger

ensure_framework_logger()
from core.gacha import current_pool, current_pool_context  # noqa: E402

ROWS = [
    {
        "poolId": "A",
        "charId": "c1",
        "charName": "甲",
        "rarity": 2,
        "gachaTs": 1000,
        "pos": 0,
        "poolName": "旧池",
    },
    {
        "poolId": "B",
        "charId": "c2",
        "charName": "乙",
        "rarity": 5,
        "gachaTs": 2000,
        "pos": 0,
        "poolName": "当期",
    },
    {
        "poolId": "B",
        "charId": "c3",
        "charName": "丙",
        "rarity": 2,
        "gachaTs": 3000,
        "pos": 0,
        "poolName": "当期",
    },
]


class CurrentPoolTests(unittest.TestCase):
    def test_pool_follows_newest_pull(self):
        pool_id, records = current_pool(ROWS)
        self.assertEqual(pool_id, "B")
        self.assertEqual([record["charName"] for record in records], ["乙", "丙"])

    def test_empty(self):
        self.assertEqual(current_pool([]), ("", []))
        self.assertIsNone(current_pool_context([]))

    def test_context_oldest_first_and_counts(self):
        context = current_pool_context(ROWS)
        self.assertEqual(context["name"], "当期")
        self.assertEqual(context["total"], 2)
        self.assertEqual(context["six"], 1)
        self.assertEqual(context["five"], 0)
        self.assertEqual(context["pulls"][0]["name"], "乙")
        self.assertTrue(context["pulls"][0]["six"])
        self.assertEqual(context["pulls"][0]["star_text"], "★★★★★★")
        self.assertEqual(context["pulls"][1]["name"], "丙")
        self.assertFalse(context["pulls"][1]["six"])
        self.assertFalse(context["truncated"])

    def test_limit_keeps_the_newest_pulls(self):
        context = current_pool_context(ROWS, limit=1)
        self.assertEqual(context["shown"], 1)
        self.assertTrue(context["truncated"])
        self.assertEqual(len(context["pulls"]), 1)
        self.assertEqual(context["pulls"][0]["name"], "丙")


if __name__ == "__main__":
    unittest.main()
