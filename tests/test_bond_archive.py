"""盟约榜历史归档：只留各盟约榜前 50，只收多人终极通关局。"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.garrison import (  # noqa: E402
    BOND_ARCHIVE_PER_BOND,
    BOND_ARCHIVE_TOP_MAX,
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


def archive_layers(archive, bond="叙拉古"):
    return sorted(
        b["layer"]
        for bucket in archive.values()
        for g in bucket.get("games") or []
        for b in g["bonds"]
        if b["name"] == bond
    )


def test_merge_dedupes_same_game():
    archive = {}
    added = merge_bond_archive(archive, [row(games=[game(100, 86)])])
    assert added == 1
    # 同一局（同 ts）再采一次不应重复计入
    assert merge_bond_archive(archive, [row(games=[game(100, 86)])]) == 0
    assert len(archive["111"]["games"]) == 1


def test_default_top_is_50():
    assert BOND_ARCHIVE_PER_BOND == 50
    assert BOND_ARCHIVE_TOP_MAX == 50
    archive = {}
    games = [game(1000 + i, i + 1) for i in range(80)]
    merge_bond_archive(archive, [row(games=games)])
    layers = archive_layers(archive)
    # 80 局同盟约里只留层数最高的前 50 局
    assert len(layers) == 50
    assert set(layers) == set(range(31, 81))


def test_per_bond_is_configurable():
    archive = {}
    games = [game(1000 + i, i + 1) for i in range(20)]
    merge_bond_archive(archive, [row(games=games)], per_bond=10)
    layers = archive_layers(archive)
    assert len(layers) == 10
    assert set(layers) == set(range(11, 21))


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


def test_global_top50_across_roles():
    """前 50 是跨角色的全榜前 50，不是每个角色各自保留。"""
    archive = {}
    games_a = [game(1000 + i, 100 - i, bond="炎") for i in range(40)]  # 层 100..61
    games_b = [game(2000 + i, 50 - i, bond="炎") for i in range(40)]   # 层 50..11
    merge_bond_archive(
        archive,
        [row(uid="111", games=games_a), row(uid="222", games=games_b)],
    )
    layers = archive_layers(archive, bond="炎")
    assert len(layers) == 50
    # 甲角色 40 局全部在前 50；乙角色只留最高的 10 局（50..41）
    assert set(layers) == set(range(61, 101)) | set(range(41, 51))


def test_bond_entry_below_top50_removed_but_other_bond_kept():
    """某局里某个盟约掉出该盟约榜前 50 -> 删掉那条盟约记录；另一个盟约还在榜上就保留。"""
    archive = {}
    star = game(500, 5, bond="叙拉古")
    star["bonds"].append({"name": "炎", "icon": "", "layer": 900})
    # 55 局层数更高的叙拉古局 -> star 的 5 层排不进去
    others = [game(1000 + i, 6 + i, bond="叙拉古") for i in range(55)]
    merge_bond_archive(
        archive,
        [row(uid="111", games=others), row(uid="222", games=[star])],
    )
    kept = archive["222"]["games"]
    assert len(kept) == 1
    assert [b["name"] for b in kept[0]["bonds"]] == ["炎"]
    # 叙拉古榜前 50 都在，且没有 uid 222 的那条记录
    assert len(archive_layers(archive, "叙拉古")) == 50
    assert all(
        b["name"] != "叙拉古" for g in archive["222"]["games"] for b in g["bonds"]
    )
    assert archive_layers(archive, "炎") == [900]


def test_dirty_archive_entries_are_dropped_on_merge():
    """旧归档里的独立模拟/非终极/无模式条目在合并时直接清掉，不保存。"""
    single = game(1, 999)
    single["modeType"] = "SINGLE"
    normal = game(2, 500)
    normal["modeDifficulty"] = "NORMAL"
    legacy = game(3, 400)
    legacy.pop("modeType")
    legacy.pop("modeDifficulty")
    archive = {"111": {"name": "旧", "games": [single, normal, legacy]}}
    multi = game(900, 300)
    merge_bond_archive(archive, [row(games=[multi])])
    kept = archive["111"]["games"]
    assert [g["ts"] for g in kept] == [900]
    assert kept[0]["modeType"] == "MULTI"
    assert kept[0]["modeDifficulty"] == "ABYSS"


def test_lost_games_are_not_archived():
    """输掉的局没有比较意义，不进归档；但它在榜上占排名。"""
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


def test_live_rows_rank_against_archived_records():
    """归档老局要和缓存里全部对局（含输局）一起排名；掉出前 50 的老局被删。"""
    archive = {}
    merge_bond_archive(archive, [row(games=[game(10, 100)])])
    assert archive_layers(archive) == [100]
    live = []
    for i in range(50):
        g = game(1000 + i, 101 + i, bond="叙拉古")
        if i % 2 == 0:
            g["success"] = False  # 输局照样上盟约榜、占前 50 名额
        live.append(g)
    merge_bond_archive(archive, [row(uid="222", games=live)])
    layers = archive_layers(archive)
    assert 100 not in layers, "100 层被 50 局更高的对局挤出前 50，归档里应删掉"
    assert layers == sorted(101 + i for i in range(1, 50, 2))  # 只有赢局进归档


def test_prune_removes_whole_game_when_all_bonds_drop_out():
    """一局的所有盟约都掉出各自前 N -> 整局删除，不留空壳。"""
    archive = {}
    old = game(50, 1, bond="叙拉古")
    old["bonds"].append({"name": "炎", "icon": "", "layer": 1})
    # 两个盟约各来 50 局更高层的
    pool = []
    for i in range(50):
        g1 = game(500 + i, 100 + i, bond="叙拉古")
        g2 = game(2000 + i, 200 + i, bond="炎")
        pool.extend([g1, g2])
    merge_bond_archive(archive, [row(uid="111", games=pool), row(uid="222", games=[old])])
    assert "222" not in archive


def test_bond_rank_template_marks_archived_rows():
    """卡片模板必须能标出「这局是从归档补回来的」。"""
    root = Path(__file__).resolve().parents[1]
    template = (root / "templates" / "garrison_bond_rank.html").read_text(encoding="utf-8")
    handler = (root / "handlers" / "garrison.py").read_text(encoding="utf-8")
    assert 'class="gb-archived"' in template
    assert "row.archived" in template
    assert '"archived": int(game.get("ts") or 0) not in live_ts' in handler
