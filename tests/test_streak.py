"""Tests for the garrison win-streak counter behind 连胜榜."""

from core.garrison import (
    advance_loss_streak,
    advance_streak,
    current_loss_streak,
    current_streak,
    streak_board_rows,
)


def game(win, end, difficulty="ABYSS", mode="MULTI"):
    """Build a minimal history record: outcome, end timestamp, mode and tier."""
    return {
        "completeState": 1 if win else 0,
        "gameEndTs": end,
        "modeType": mode,
        "modeDifficulty": difficulty,
    }


def test_streak_board_accepts_v8_rows_after_schema_bump_to_v9():
    rows = [
        {"uid": "old", "v": 8, "streak": 3, "loss_streak": 0},
        {"uid": "new", "v": 9, "streak": 1, "loss_streak": 2},
        {"uid": "ancient", "v": 4, "streak": 9, "loss_streak": 9},
        {"uid": "idle", "v": 8, "streak": 0, "loss_streak": 0},
    ]
    assert [row["uid"] for row in streak_board_rows(rows)] == ["old", "new"]
    assert [row["uid"] for row in streak_board_rows(rows, key="loss_streak")] == ["new"]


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
    records = [{"gameEndTs": 10, "modeType": "MULTI", "modeDifficulty": "ABYSS"}, game(True, 20)]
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


def series(*items):
    """(ts, win) 按 ts 降序，模拟森空岛窗口内的逐局胜负。"""
    return sorted(((ts, win) for ts, win in items), key=lambda item: -item[0])


def test_first_collect_starts_from_the_window():
    assert advance_streak(0, 0, series((30, True), (20, True), (10, False))) == (2, 30)


def test_anchor_inside_window_extends_the_streak():
    # 上次数到 100 连胜，锚点 20；此后 30/40 又赢两把
    streak, anchor = advance_streak(100, 20, series((40, True), (30, True), (20, True), (10, True)))
    assert (streak, anchor) == (102, 40)


def test_a_loss_after_the_anchor_resets_instead_of_extending():
    # 锚点 20 之后先输一把再赢两把 -> 只剩 2 连胜，不能续到 102
    streak, anchor = advance_streak(100, 20, series((40, True), (30, True), (25, False), (20, True)))
    assert (streak, anchor) == (2, 40)


def test_anchor_rolled_out_but_window_is_full_of_wins():
    # 100 局窗口全是胜局，锚点已被挤出去 -> 旧连胜 + 100
    window = [(ts, True) for ts in range(200, 100, -1)]
    assert advance_streak(100, 99, window) == (200, 200)


def test_anchor_rolled_out_with_a_loss_inside_restarts():
    window = [(200, False)] + [(ts, True) for ts in range(199, 100, -1)]
    assert advance_streak(100, 99, window) == (0, 200)


def test_empty_window_keeps_previous_state():
    assert advance_streak(7, 55, []) == (7, 55)


def test_single_mode_games_are_ignored():
    # 独立模拟的规程等级也带 ABYSS：不算多人终极，既不续连胜也不打断
    records = [game(True, 20, mode="SINGLE"), game(True, 10)]
    assert current_streak(records) == (1, 10)


# ── 连败榜（与连胜榜对称） ──────────────────────────────────────────────

def test_loss_streak_counts_every_loss_from_newest():
    records = [game(False, 10), game(False, 20), game(False, 30)]
    assert current_loss_streak(records) == (3, 30)


def test_a_win_breaks_the_loss_streak():
    # 老到新：负 负 胜 负 负 → 最近两把都是负，2 连败
    records = [game(False, 10), game(False, 20), game(True, 30), game(False, 40), game(False, 50)]
    assert current_loss_streak(records) == (2, 50)


def test_newest_win_resets_loss_streak_to_zero():
    records = [game(False, 10), game(False, 20), game(True, 30)]
    assert current_loss_streak(records) == (0, 30)


def test_empty_log_has_no_loss_streak():
    assert current_loss_streak([]) == (0, 0)


def test_loss_streak_ignores_single_and_other_tiers():
    # 独立模拟的规程等级带 ABYSS 也不算；中间夹着其它难度不会打断连败
    records = [
        game(False, 10),
        game(True, 20, "NORMAL"),
        game(False, 25, "SINGLE"),
        game(False, 30),
    ]
    assert current_loss_streak(records) == (2, 30)


def test_loss_streak_advance_anchor_inside_window_extends():
    assert advance_loss_streak(0, 0, series((30, False), (20, False), (10, True))) == (2, 30)
    assert advance_loss_streak(100, 20, series((40, False), (30, False), (20, False), (10, False))) == (102, 40)


def test_loss_streak_advance_win_after_anchor_resets():
    # 锚点之后先赢一场再输两场 -> 只剩 2 连败，不能续到 102
    streak, anchor = advance_loss_streak(
        100, 20, series((40, False), (35, False), (30, True), (20, False))
    )
    assert (streak, anchor) == (2, 40)


def test_loss_streak_advance_anchor_rolled_out_full_window_all_losses():
    window = [(ts, False) for ts in range(200, 100, -1)]
    assert advance_loss_streak(100, 99, window) == (200, 200)


def test_loss_streak_advance_anchor_rolled_out_with_a_win_restarts():
    window = [(200, True)] + [(ts, False) for ts in range(199, 100, -1)]
    assert advance_loss_streak(100, 99, window) == (0, 200)


def test_loss_streak_advance_empty_window_keeps_previous_state():
    assert advance_loss_streak(7, 55, []) == (7, 55)
