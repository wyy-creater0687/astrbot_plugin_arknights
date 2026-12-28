"""策略榜：Wilson 得分下限公式、多人终极口径与跨角色合并。"""

from __future__ import annotations

import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.garrison import (  # noqa: E402
    strategy_board_target,
    strategy_leaderboard_rows,
    strategy_player_rows,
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


def test_strategy_board_target_parses_single_strategy_names():
    assert strategy_board_target("二重奏策略榜") == "二重奏"
    assert strategy_board_target("复奏策略榜") == "二重奏"
    assert strategy_board_target("/ark二重奏策略榜") == "二重奏"
    assert strategy_board_target("@机器人 二重奏策略榜") == "二重奏"
    assert strategy_board_target("二重奏的策略榜") == "二重奏"
    # 总榜及其注册别名不归单策略正则处理
    assert strategy_board_target("策略榜") is None
    assert strategy_board_target("ark策略榜") is None
    assert strategy_board_target("卫戍策略榜") is None
    assert strategy_board_target("ark卫戍策略榜") is None
    assert strategy_board_target("普通聊天") is None


def test_strategy_board_target_accepts_operator_names_and_slang():
    assert strategy_board_target("大丑策略榜") == "暴躁铁皮"
    assert strategy_board_target("森蚺策略榜") == "暴躁铁皮"
    assert strategy_board_target("铃兰策略榜") == "御守之力"
    assert strategy_board_target("苏苏洛策略榜") == "强制休整"
    assert strategy_board_target("复奏策略榜") == "二重奏"
    assert strategy_board_target("机械师策略榜") == "精巧设计"
    assert strategy_board_target("Mechanist策略榜") == "精巧设计"
    assert strategy_board_target("罗素策略榜") == "统御号令"
    assert strategy_board_target("哥蕾蒂亚策略榜") == "猎人战法"
    assert strategy_board_target("阿米娅策略榜") == "众志合一"
    assert strategy_board_target("鸭爵策略榜") == "“神秘顾客”"
    assert strategy_board_target("神秘顾客策略榜") == "“神秘顾客”"
    assert strategy_board_target("好多委托策略榜") == "好多委托！"
    assert strategy_board_target("电气化策略榜") == "电气化！"
    assert strategy_board_target("touch策略榜") == "外勤医疗"
    assert strategy_board_target("pepe策略榜") == "博学多通"
    assert strategy_board_target("大丑的策略榜") == "暴躁铁皮"


def test_strategy_player_rows_ranks_roles_by_their_own_lower_bound():
    rows = [
        {
            **row(
                "1",
                {
                    "二重奏": {"name": "二重奏", "wins": 20, "total": 35},
                    "强制休整": {"name": "强制休整", "wins": 8, "total": 12},
                },
            ),
            "name": "甲",
        },
        {
            **row("2", {"二重奏": {"name": "二重奏", "wins": 8, "total": 12}}),
            "name": "乙",
        },
        {
            **row("3", {"强制休整": {"name": "强制休整", "wins": 7, "total": 11}}),
            "name": "丙",
        },
        {
            **row("4", {"二重奏": {"name": "二重奏", "wins": 1, "total": 1}}),
            "name": "丁",
        },
        {"uid": "5", "name": "戊", "games": []},
    ]
    ranked = strategy_player_rows(rows, "二重奏")
    assert [item["uid"] for item in ranked] == ["1", "2", "4"]
    by_uid = {item["uid"]: item for item in ranked}
    assert by_uid["1"]["wins"] == 20
    assert by_uid["1"]["total"] == 35
    assert by_uid["1"]["rate"] == 57.1
    assert by_uid["1"]["lower"] == 40.86
    assert by_uid["1"]["strategy"] == "二重奏"
    assert by_uid["2"]["lower"] == 39.06
    assert by_uid["4"]["lower"] == 20.65


def test_strategy_player_rows_alias_and_unknown_handling():
    rows = [
        {
            **row("1", {"二重奏": {"name": "二重奏", "wins": 3, "total": 4}}),
            "name": "甲",
        }
    ]
    target = strategy_board_target("复奏策略榜")
    assert target == "二重奏"
    ranked = strategy_player_rows(rows, target)
    assert len(ranked) == 1
    assert ranked[0]["lower"] == 30.06
    assert strategy_player_rows(rows, "不存在") == []
    assert strategy_player_rows(rows, "") == []
    assert strategy_player_rows([{"uid": "x"}], "二重奏") == []
