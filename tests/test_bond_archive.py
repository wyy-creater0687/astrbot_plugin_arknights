"""盟约榜历史归档：老的高分局被挤出 100 局窗口后仍要留在榜上。"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.garrison import (  # noqa: E402
    BOND_ARCHIVE_PER_BOND,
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
    games = [game(1000 + i, i + 1) for i in range(10)]
    merge_bond_archive(archive, [row(games=games)])
    layers = sorted(
        b["layer"] for g in archive["111"]["games"] for b in g["bonds"] if b["name"] == "叙拉古"
    )
    assert len(layers) == BOND_ARCHIVE_PER_BOND
    # 10 局里只留层数最高的 5 局
    assert set(layers) == {6, 7, 8, 9, 10}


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
