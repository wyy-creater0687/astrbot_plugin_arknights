"""排名缓存的分层新鲜度：谁该重采、采几个、发起人优先。"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1]))
sys.path.insert(0, str(Path(__file__).parent))
from core.constants import RANK_CACHE_VERSION  # noqa: E402
from core.garrison import (  # noqa: E402
    RANK_TIER_COLD_SECONDS,
    RANK_TIER_HOT_SECONDS,
    RANK_TIER_WARM_SECONDS,
    rank_due_uids,
    rank_row_ttl,
)

NOW = 1_800_000_000
DAY = 24 * 3600


def row(last_game_age=None, updated_age=0, version=RANK_CACHE_VERSION):
    data = {"updated_at": NOW - updated_age, "v": version}
    if last_game_age is None:
        data["last_game"] = 0
    else:
        data["last_game"] = NOW - last_game_age
    return data


class RowTtlTests(unittest.TestCase):
    def test_tiers_follow_activity(self):
        self.assertEqual(rank_row_ttl(row(last_game_age=3600), NOW), RANK_TIER_HOT_SECONDS)
        self.assertEqual(rank_row_ttl(row(last_game_age=3 * DAY), NOW), RANK_TIER_WARM_SECONDS)
        self.assertEqual(rank_row_ttl(row(last_game_age=30 * DAY), NOW), RANK_TIER_COLD_SECONDS)
        self.assertEqual(rank_row_ttl(row(last_game_age=None), NOW), RANK_TIER_COLD_SECONDS)


class DueSelectionTests(unittest.TestCase):
    def test_respects_budget_and_picks_oldest_first(self):
        rows = {
            "a": row(last_game_age=0, updated_age=100),
            "b": row(last_game_age=0, updated_age=5000),
            "c": row(last_game_age=0, updated_age=3000),
            "d": row(last_game_age=0, updated_age=10),
        }
        due = rank_due_uids(rows, NOW, budget=2)
        self.assertEqual(due, ["b", "c"])

    def test_hot_rows_inside_ttl_are_skipped(self):
        rows = {"a": row(last_game_age=600, updated_age=60)}
        self.assertEqual(rank_due_uids(rows, NOW, budget=5), [])

    def test_cold_rows_wait_a_day(self):
        rows = {"a": row(last_game_age=30 * DAY, updated_age=2 * 3600)}
        self.assertEqual(rank_due_uids(rows, NOW, budget=5), [])
        rows = {"a": row(last_game_age=30 * DAY, updated_age=25 * 3600)}
        self.assertEqual(rank_due_uids(rows, NOW, budget=5), ["a"])

    def test_requester_jumps_the_queue(self):
        rows = {
            "old": row(last_game_age=0, updated_age=9 * 3600),
            "me": row(last_game_age=0, updated_age=600),
        }
        due = rank_due_uids(rows, NOW, budget=1, requester_uid="me")
        self.assertEqual(due, ["me"])

    def test_requester_within_fresh_window_is_not_dragged_in(self):
        rows = {
            "old": row(last_game_age=0, updated_age=9 * 3600),
            "me": row(last_game_age=0, updated_age=30),
        }
        due = rank_due_uids(rows, NOW, budget=1, requester_uid="me")
        self.assertEqual(due, ["old"])

    def test_old_schema_rows_are_always_refreshed(self):
        rows = {"a": row(last_game_age=0, updated_age=10, version=4)}
        self.assertEqual(rank_due_uids(rows, NOW, budget=5), ["a"])

    def test_ttl_override_ignores_tiers(self):
        rows = {"a": row(last_game_age=0, updated_age=16 * 60)}
        self.assertEqual(rank_due_uids(rows, NOW, budget=5, ttl_override=15 * 60), ["a"])


if __name__ == "__main__":
    unittest.main()
