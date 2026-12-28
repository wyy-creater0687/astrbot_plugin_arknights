"""策略榜：Wilson 得分下限公式、多人终极口径与跨角色合并。"""

from __future__ import annotations

import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.garrison import (  # noqa: E402
    archive_strategy_extra_wins,
    strategy_leaderboard_rows,
    strategy_stats,
    wilson_lower_bound,
)


def record(band, win, mode="MULTI", diff="ABYSS"):
    return {
        "bandId": band,
        "completeState": 1 if win else 2,
        "modeType": mode,
        "modeDifficulty": diff,
    }


MAPS = {
    "bands": {
        "b1": {"name": "二重奏", "iconUrl": "https://example.test/b1.png"},
        "b2": {"name": "强制休整", "iconUrl": "https://example.test/b2.png"},
        "b3": {"name": "崇高牺牲", "iconUrl": ""},
    },
    "bonds": {},
    "chars": {},
    "items": {},
}


def row(uid, stats):
    return {"uid": uid, "name": f"账号{uid}", "strategy_stats": stats}


def test_wilson_matches_the_required_formula():
    expected = {
        (20, 35): 0.4085712925897336,
        (8, 12): 0.3906175873976139,
        (7, 11): 0.35379677689163724,
        (3, 4): 0.3006360524426366,
        (3, 3): 0.4384939195509822,
        (1, 1): 0.2065432914738929,
        (5, 5): 0.565508505247919,
        (2, 4): 0.15003570882017148,
        (3, 11): 0.09745880573921473,
    }
    for (wins, total), value in expected.items():
        assert math.isclose(
            wilson_lower_bound(wins, total, 1.96), value, rel_tol=1e-12
        ), (wins, total)


def test_wilson_handles_zero_and_clamps_negative_to_zero():
    assert wilson_lower_bound(0, 0) == 0.0
    assert wilson_lower_bound(5, 0) == 0.0
    assert wilson_lower_bound(0, 5) == 0.0
    assert wilson_lower_bound(0, 1) == 0.0
    # 胜场数大于场次的脏数据按 total 封顶，不能算出 >100% 的下限
    assert wilson_lower_bound(9, 3) == wilson_lower_bound(3, 3)


def test_small_sample_is_penalized_by_lower_bound():
    # 1/1 的原始胜率是 100%，但下限要低于 3/4（75%）、20/35（57.1%）
    assert wilson_lower_bound(1, 1) < wilson_lower_bound(3, 4)
    assert wilson_lower_bound(8, 12) < wilson_lower_bound(20, 35)


def test_strategy_stats_counts_wins_and_losses_multi_ultimate_only():
    records = [
        record("b1", True),
        record("b1", False),
        record("b1", True),
        record("b2", False),
        record("b1", True, mode="SINGLE"),      # 独立模拟不算
        record("b1", True, diff="HARD"),        # 非终极难度不算
        record("b1", True, mode="MULTI", diff="ABYSS"),  # 第 4 局二重奏
    ]
    stats = strategy_stats(records, MAPS)
    assert stats["二重奏"]["wins"] == 3
    assert stats["二重奏"]["total"] == 4
    assert stats["二重奏"]["icon"] == "https://example.test/b1.png"
    assert stats["强制休整"]["wins"] == 0
    assert stats["强制休整"]["total"] == 1
    assert set(stats) == {"二重奏", "强制休整"}


def test_strategy_stats_falls_back_to_band_id_and_skips_blank():
    records = [record("unknown_band", True), record("", True)]
    stats = strategy_stats(records, MAPS)
    assert set(stats) == {"unknown_band"}
    assert stats["unknown_band"]["wins"] == 1
    assert stats["unknown_band"]["total"] == 1


def test_leaderboard_merges_roles_and_ranks_by_lower_bound():
    rows = [
        row(
            "1",
            {
                "二重奏": {"name": "二重奏", "icon": "i1", "wins": 2, "total": 3},
                "强制休整": {"name": "强制休整", "icon": "i2", "wins": 8, "total": 12},
            },
        ),
        row(
            "2",
            {
                "二重奏": {"name": "二重奏", "icon": "", "wins": 18, "total": 32},
                "崇高牺牲": {"name": "崇高牺牲", "icon": "", "wins": 3, "total": 3},
            },
        ),
    ]
    ranked = strategy_leaderboard_rows(rows)
    assert [item["name"] for item in ranked] == ["崇高牺牲", "二重奏", "强制休整"]
    by_name = {item["name"]: item for item in ranked}
    assert by_name["二重奏"]["wins"] == 20
    assert by_name["二重奏"]["total"] == 35
    assert by_name["二重奏"]["rate"] == 57.1
    assert by_name["二重奏"]["lower"] == 40.86
    assert by_name["二重奏"]["icon"] == "i1"
    assert by_name["强制休整"]["rate"] == 66.7
    assert by_name["强制休整"]["lower"] == 39.06
    assert by_name["崇高牺牲"]["lower"] == 43.85


def test_leaderboard_applies_min_games_and_skips_legacy_rows():
    rows = [
        {"uid": "legacy", "games": [record("b1", True)]},
        row("1", {"二重奏": {"name": "二重奏", "wins": 1, "total": 1}}),
        row("2", {"强制休整": {"name": "强制休整", "wins": 8, "total": 12}}),
        row("3", {"损坏": "not-a-dict"}),
        row("4", {"空": {"name": "空", "wins": 0, "total": 0}}),
    ]
    ranked = strategy_leaderboard_rows(rows, min_games=2)
    assert [item["name"] for item in ranked] == ["强制休整"]
    assert strategy_leaderboard_rows([{"uid": "legacy"}]) == []


def test_leaderboard_tie_break_is_deterministic():
    rows = [
        row("1", {"B": {"name": "B", "wins": 1, "total": 1}}),
        row("2", {"A": {"name": "A", "wins": 1, "total": 1}}),
    ]
    ranked = strategy_leaderboard_rows(rows)
    assert [item["name"] for item in ranked] == ["A", "B"]
    assert ranked[0]["lower"] == ranked[1]["lower"]


def test_archive_extra_wins_dedupes_window_and_skips_non_ultimate():
    rows = [
        {
            "uid": "1",
            "games": [
                {"strategy": "二重奏", "success": True, "ts": 100},
                {"strategy": "二重奏", "success": False, "ts": 150},
            ],
        }
    ]
    archive = {
        "1": {
            "games": [
                # 当前窗口里已有（uid, ts, 策略名相同）：不重复计
                {"strategy": "二重奏", "success": True, "ts": 100,
                 "modeType": "MULTI", "modeDifficulty": "ABYSS"},
                # 窗口外的归档胜场：计 1
                {"strategy": "二重奏", "success": True, "ts": 200,
                 "modeType": "MULTI", "modeDifficulty": "ABYSS"},
                # 独立模拟 / 非终极难度：跳过
                {"strategy": "强制休整", "success": True, "ts": 300,
                 "modeType": "SINGLE", "modeDifficulty": "ABYSS"},
                {"strategy": "强制休整", "success": True, "ts": 400,
                 "modeType": "MULTI", "modeDifficulty": "HARD"},
                # 非通关记录即使混进来也不计
                {"strategy": "二重奏", "success": False, "ts": 500,
                 "modeType": "MULTI", "modeDifficulty": "ABYSS"},
            ]
        },
        "2": {
            "games": [
                {"strategy": "二重奏", "success": True, "ts": 200,
                 "modeType": "MULTI", "modeDifficulty": "ABYSS"},
            ]
        },
    }
    extra = archive_strategy_extra_wins(archive, rows)
    assert extra == {"二重奏": 2}


def test_archive_wins_are_display_only_and_do_not_change_ranking():
    rows = [row("1", {"二重奏": {"name": "二重奏", "wins": 20, "total": 35}})]
    plain = strategy_leaderboard_rows(rows)
    with_archive = strategy_leaderboard_rows(rows, archive_extra={"二重奏": 48})
    assert with_archive[0]["lower"] == plain[0]["lower"]
    assert with_archive[0]["rate"] == plain[0]["rate"]
    assert with_archive[0]["archive_wins"] == 48
    assert plain[0]["archive_wins"] == 0
