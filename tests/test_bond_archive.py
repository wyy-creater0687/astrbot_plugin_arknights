"""盟约榜历史归档：老的高分局被挤出 100 局窗口后仍要留在榜上。"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.garrison import (  # noqa: E402
    BOND_ARCHIVE_MAX_GAMES,
    BOND_ARCHIVE_PER_BOND,
    _prune_archive_games,
    archive_rows,
    merge_bond_archive,
    merge_rows_with_archive,
)


def game(ts, layer, bond="叙拉古", others=()):
    bonds = [{"name": bond, "icon": "", "layer": layer}]
    bonds.extend({"name": name, "icon": "", "layer": 1} for name in others)
    return {
        "ts": ts,
        "start": "2026-12-01 20:00",
        "strategy": "默认",
        "strategy_icon": "",
        "success": True,
        "modeType": "MULTI",
        "modeDifficulty": "ABYSS",
        "bonds": bonds,
    }


def row(uid="111", name="测试账号", games=()):
    return {"uid": uid, "name": name, "avatar": "", "owner": "", "games": list(games)}


def test_merge_dedupes_same_game():
    archive = {}
    added = merge_bond_archive(archive, [row(games=[game(100, 86)])])
    assert added == 1
    # 同一局（同 ts）再采一次不应重复计入
    assert merge_bond_archive(archive, [row(games=[game(100, 86)])]) == 0
    assert len(archive["111"]["games"]) == 1


def test_prune_keeps_only_top_layers_per_bond():
    archive = {}
    games = [game(1000 + i, i + 1) for i in range(20)]
    merge_bond_archive(archive, [row(games=games)])
    layers = sorted(
        b["layer"] for g in archive["111"]["games"] for b in g["bonds"] if b["name"] == "叙拉古"
    )
    assert len(layers) == BOND_ARCHIVE_PER_BOND
    # 20 局里只留层数最高的 BOND_ARCHIVE_PER_BOND 局
    assert set(layers) == set(range(21 - BOND_ARCHIVE_PER_BOND, 21))


def test_archive_survives_when_game_leaves_100_window():
    archive = {}
    # 第一次采集：打出 86 层的那局还在
    merge_bond_archive(archive, [row(games=[game(500, 86), game(400, 10)])])
    # 打了 100 局之后，那局已经不在接口返回的窗口里了
    live = [row(games=[game(20000 + i, 3) for i in range(3)])]
    merged = merge_rows_with_archive(live, archive)
    layers = {
        b["layer"] for r in merged for g in r["games"] for b in g["bonds"] if b["name"] == "叙拉古"
    }
    assert 86 in layers, "被挤出窗口的高分局仍然要出现在合榜数据里"
    # 实时数据（同 ts）优先，不重复
    assert sum(1 for r in merged for g in r["games"] if g["ts"] == 20000) == 1


def test_archive_rows_keep_display_fields():
    archive = {}
    merge_bond_archive(archive, [row(uid="222", name="某人#1234", games=[game(7, 42)])])
    rows = archive_rows(archive)
    assert rows[0]["uid"] == "222"
    assert rows[0]["name"] == "某人#1234"
    assert rows[0].get("archived") is True

def test_cap_never_drops_a_cold_bond_head():
    """cap 是总条数上限，不能因为某局打得早就把它的高分挤掉。"""
    # 25 个盟约最近各刷出 5 局高分，把容量塞满
    hot = ["不屈", "乌萨斯", "伊比利亚", "助力", "卡西米尔", "叙拉古", "坚守", "奇迹",
           "奥术", "投资人", "炎", "独行", "突袭", "精准", "绝技", "维多利亚", "聚合",
           "莱塔尼亚", "萨尔贡", "调和", "谢拉格", "迅捷", "远见", "阿戈尔", "协防干员"]
    games = []
    for index, bond in enumerate(hot):
        games.extend(game(50_000 + index * 100 + k, 500 + k, bond=bond) for k in range(5))
    # 灵巧只在很早以前打出过成绩，这 5 局全是老时间戳
    games.extend(game(1 + k, 300 + k, bond="灵巧") for k in range(5))

    kept = {g["ts"] for g in _prune_archive_games(games)}
    assert {1, 2, 3, 4, 5} <= kept, "老盟约的头部局不能被时间截断砍掉"
    assert len(kept) <= BOND_ARCHIVE_MAX_GAMES


def test_cap_only_bites_when_heads_alone_exceed_it():
    """只有「各盟约头部并集」就超限时才截断，而且要保多盟约头部的高分局。"""
    # 40 个虚构盟约 × 5 局 = 200 局头部；显式把 cap 压在 130 来验证兜底截断
    games = []
    for index in range(40):
        for k in range(5):
            games.append(game(10_000 + index * 100 + k, 100 + k, bond=f"测试盟约{index}"))
    kept = _prune_archive_games(games, cap=130)
    assert len(kept) == 130

    # 一局同时是多个盟约的头部时，比只占一个盟约的单局更该留下
    mixed = [game(999, 900, bond="灵巧", others=("精准", "奥术"))]
    mixed.extend(
        game(10_000 + i, 100, bond=f"测试盟约{i}") for i in range(40)
    )
    kept_mixed = _prune_archive_games(mixed, cap=130)
    assert 999 in {g["ts"] for g in kept_mixed}, "多盟约头部的高分局不能被挤掉"

    # 不传 cap 时，容量自动按「盟约数 × 每盟约保留数」放大，一局都不用砍
    assert len(_prune_archive_games(games)) == 200


def test_lost_games_are_not_archived():
    """输掉的局没有比较意义，不进归档。"""
    lost = game(100, 300)
    lost["success"] = False
    won = game(200, 280)
    archive = {}
    merge_bond_archive(archive, [row(games=[lost, won])])
    ts = {g["ts"] for g in archive["111"]["games"]}
    assert ts == {200}


def test_non_ultimate_difficulty_is_not_archived():
    """带难度字段但不是终极模拟的局，即便标了通关也不进归档。"""
    normal = game(300, 120)
    normal["modeDifficulty"] = "NORMAL"
    abyss = game(400, 260)
    abyss["modeDifficulty"] = "ABYSS"
    archive = {}
    merge_bond_archive(archive, [row(games=[normal, abyss])])
    ts = {g["ts"] for g in archive["111"]["games"]}
    assert ts == {400}


def test_single_mode_is_not_archived():
    """独立模拟（规程等级）也带 ABYSS 难度码，但不是多人终极，不进归档。"""
    single = game(500, 999)
    single["modeType"] = "SINGLE"
    multi = game(600, 300)
    archive = {}
    merge_bond_archive(archive, [row(games=[single, multi])])
    ts = {g["ts"] for g in archive["111"]["games"]}
    assert ts == {600}
    assert archive["111"]["games"][0]["modeType"] == "MULTI"
    assert archive["111"]["games"][0]["modeDifficulty"] == "ABYSS"


def test_legacy_archive_without_mode_is_dropped():
    """旧归档没有 modeType：无法验证是多人终极，清掉。"""
    legacy = game(700, 999)
    legacy.pop("modeType")
    legacy.pop("modeDifficulty")
    multi = game(800, 280)
    archive = {"111": {"name": "测试账号", "games": [legacy]}}
    merge_bond_archive(archive, [row(games=[multi])])
    ts = {g["ts"] for g in archive["111"]["games"]}
    assert ts == {800}


def test_per_bond_config_keeps_more_games():
    """每盟约保留数可配置：调大后头部跟着变多，箱子总容量同步放大。"""
    games = [game(1_000 + i, i + 1) for i in range(20)]
    ten = _prune_archive_games(games, per_bond=10)
    layers = sorted(
        b["layer"] for g in ten for b in g["bonds"] if b["name"] == "叙拉古"
    )
    assert len(layers) == 10
    assert set(layers) == set(range(11, 21))
    # 默认值就是 10：不传参数时也按 10 局保留
    default_layers = [
        b["layer"] for g in _prune_archive_games(games) for b in g["bonds"] if b["name"] == "叙拉古"
    ]
    assert len(default_layers) == 10


def test_bond_rank_template_marks_archived_rows():
    """卡片模板必须能标出「这局是从归档补回来的」。"""
    root = Path(__file__).resolve().parents[1]
    template = (root / "templates" / "garrison_bond_rank.html").read_text(encoding="utf-8")
    handler = (root / "handlers" / "garrison.py").read_text(encoding="utf-8")
    assert 'class="gb-archived"' in template
    assert "row.archived" in template
    assert '"archived": int(game.get("ts") or 0) not in live_ts' in handler
