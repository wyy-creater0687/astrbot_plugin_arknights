"""胜率榜：完整生涯（多人）优先，老缓存回退窗口内终极明细。"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.garrison import winrate_rows  # noqa: E402


def game(ts, win, mode="MULTI", diff="ABYSS"):
    return {"ts": ts, "success": win, "modeType": mode, "modeDifficulty": diff}


def row(uid, games=(), career=None):
    data = {"uid": uid, "name": f"账号{uid}", "games": list(games)}
    if career is not None:
        data["career_multi"] = list(career)
    return data


def test_career_is_preferred_over_window():
    ranked = winrate_rows([row("1", games=[game(1, True)], career=(133, 43))])
    assert len(ranked) == 1
    assert ranked[0]["total"] == 133
    assert ranked[0]["wins"] == 43
    assert ranked[0]["rate"] == 32.3
    assert ranked[0]["scope"] == "career"


def test_career_below_min_games_is_dropped():
    assert winrate_rows([row("1", career=(5, 3))]) == []


def test_window_fallback_counts_only_multi_abyss():
    games = [game(i, i % 2 == 0) for i in range(20)]
    games += [game(100 + i, True, mode="SINGLE") for i in range(5)]
    games += [game(200 + i, True, diff="HARD") for i in range(5)]
    ranked = winrate_rows([row("2", games=games)], min_games=10)
    assert len(ranked) == 1
    assert ranked[0]["total"] == 20
    assert ranked[0]["wins"] == 10
    assert ranked[0]["rate"] == 50.0
    assert ranked[0]["scope"] == "window"


def test_sorted_by_rate_then_games():
    rows = [
        row("a", career=(100, 60)),
        row("b", career=(200, 100)),
        row("c", career=(100, 60)),
    ]
    order = [item["uid"] for item in winrate_rows(rows)]
    assert order == ["a", "c", "b"]


def test_rows_without_any_data_are_skipped():
    assert winrate_rows([row("x")]) == []


def test_min_rate_filters_low_winrate():
    """胜率低于门槛的不上榜（默认门槛 20%）。"""
    rows = [
        row("high", career=(100, 60)),   # 60%
        row("edge", career=(100, 20)),   # 20% 整，不算「超过」
        row("low", career=(100, 10)),    # 10%
    ]
    kept = [item["uid"] for item in winrate_rows(rows, min_rate=20.0)]
    assert kept == ["high"]


def test_min_rate_zero_keeps_everyone():
    rows = [row("a", career=(100, 1))]
    assert [item["uid"] for item in winrate_rows(rows)] == ["a"]
