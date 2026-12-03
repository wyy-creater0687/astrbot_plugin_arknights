"""Tests for the garrison win-streak counter behind 连胜榜."""

from core.garrison import current_streak


def game(win, end, difficulty="ABYSS"):
    """Build a minimal history record: outcome, end timestamp and tier."""
    return {
        "completeState": 1 if win else 0,
        "gameEndTs": end,
        "modeDifficulty": difficulty,
    }


def test_counts_every_win_from_the_newest_game():
    records = [game(True, 10), game(True, 20), game(True, 30)]
    assert current_streak(records) == (3, 30)


def test_a_loss_breaks_the_streak():
    # 老到新：胜 胜 负 胜 胜 → 最近两把都是胜，只有 2 连胜
    records = [game(True, 10), game(True, 20), game(False, 30), game(True, 40), game(True, 50)]
    assert current_streak(records) == (2, 50)


def test_newest_loss_resets_to_zero():
    records = [game(True, 10), game(True, 20), game(False, 30)]
    assert current_streak(records) == (0, 30)


def test_empty_log():
    assert current_streak([]) == (0, 0)


def test_unsorted_input_is_sorted_by_time():
    # 时间顺序：30 负 → 40 胜，最近一把 40 是连胜起点，只有 1 连胜
    records = [game(True, 20), game(False, 30), game(True, 40)]
    assert current_streak(records) == (1, 40)


def test_missing_outcome_counts_as_loss():
    records = [{"gameEndTs": 10, "modeDifficulty": "ABYSS"}, game(True, 20)]
    assert current_streak(records) == (1, 20)


def test_other_difficulties_are_ignored():
    # 中间两把是险境/绝境（NORMAL / HARD），既不打断也不延长终极连胜
    records = [
        game(True, 10),
        game(False, 20, "NORMAL"),
        game(True, 30),
        game(False, 40, "HARD"),
    ]
    assert current_streak(records) == (2, 30)


def test_non_ultimate_loss_does_not_reset():
    # 最新一把是终极胜利，之后打了两把其它难度的败场：连胜仍是终极度那串
    records = [game(False, 60, "FUNNY"), game(True, 40), game(True, 30)]
    assert current_streak(records) == (2, 40)


def test_no_ultimate_game_at_all():
    records = [game(True, 10, "NORMAL"), game(True, 20, "HARD")]
    assert current_streak(records) == (0, 0)


def test_difficulty_none_counts_every_tier():
    records = [game(True, 10, "NORMAL"), game(True, 20, "HARD"), game(True, 30)]
    assert current_streak(records, difficulty=None) == (3, 30)
