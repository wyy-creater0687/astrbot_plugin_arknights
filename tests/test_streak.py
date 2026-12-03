"""Tests for the garrison win-streak counter behind 连胜榜."""

from core.garrison import current_streak


def game(win, end):
    """Build a minimal history record: outcome flag plus end timestamp."""
    return {"completeState": 1 if win else 0, "gameEndTs": end}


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
    records = [{"gameEndTs": 10}, game(True, 20)]
    assert current_streak(records) == (1, 20)
