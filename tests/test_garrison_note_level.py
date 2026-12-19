"""卫戍便签「单人最佳记录」的取值：生涯接口的规程等级，上限 20。"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.garrison import (  # noqa: E402
    SINGLE_LEVEL_MAX,
    build_note_context,
)


def career(mode="规程等级16"):
    return {
        "mode": mode,
        "totalMultiBattleCnt": 175,
        "totalMultiBattleWinCnt": 92,
        "totalSingleBattleCnt": 18,
        "totalSingleBattleWinCnt": 7,
    }


def test_best_level_comes_from_career_mode():
    note = build_note_context(
        None, [], None, {}, historical_best=0, career=career()
    )
    assert note["best_level"] == 16
    assert note["best_label"] == "规程等级"


def test_best_level_is_clamped_to_20():
    note = build_note_context(
        None, [], None, {}, historical_best=0, career=career("规程等级25")
    )
    assert note["best_level"] == SINGLE_LEVEL_MAX == 20


def test_legacy_trophy_based_dirty_value_is_ignored():
    # 旧版兜底 (trophy + 9) // 10 曾把 83 写进 garrison_best.json，不能再沿用
    records = [
        {
            "completeState": 1,
            "modeType": "SINGLE",
            "mode": "难度等级7",
            "modeDifficulty": "ABYSS",
            "trophyBefore": 1,
            "trophyAfter": 827,
            "gameStartTs": 1796000000,
            "gameEndTs": 1796001200,
            "killCnt": 0,
            "coinCost": 0,
            "bondInfo": [],
            "chessSquad": [],
        }
    ]
    note = build_note_context(None, records, None, {}, historical_best=83)
    # 记录里的 7 有效，超过上限的 83 视为脏数据丢弃，绝不能显示 83
    assert note["best_level"] == 7


def test_no_solo_data_shows_zero_not_trophy_fraction():
    note = build_note_context(None, [], None, {}, historical_best=0, career={})
    assert note["best_level"] == 0
