"""v1.1.16：榜单完整场次标签 + 常用盟约历史最高层。"""

from core.garrison import (
    ULTIMATE_DIFFICULTY,
    archive_bond_maxima,
    rank_total_label,
    summarize_bonds,
)

MAPS = {
    "bonds": {
        "jinqiShip": {"name": "精准", "iconUrl": "i/jq.png"},
        "aoshuShip": {"name": "奥术", "iconUrl": "i/as.png"},
        "siracusaShip": {"name": "叙拉古", "iconUrl": "i/xy.png"},
    },
    "bands": {},
}


def record(bonds, ts=1796300000, difficulty=ULTIMATE_DIFFICULTY):
    return {
        "bondInfo": [{"bondId": bid, "layer": layer, "activate": 1} for bid, layer in bonds],
        "modeDifficulty": difficulty,
        "completeState": 1,
        "gameStartTs": str(ts),
        "gameEndTs": str(ts),
        "bandId": "",
    }


# ── 榜单行标签 ───────────────────────────────────────────────────────────


def test_label_uses_career_total():
    assert rank_total_label({"career_multi": [199, 123], "records": 100}) == "联合模拟 199 局"


def test_label_falls_back_to_window_records():
    assert rank_total_label({"career_multi": [0, 0], "records": 100}) == "100 场记录"
    assert rank_total_label({"records": 42}) == "42 场记录"
    assert rank_total_label({}) == "0 场记录"
    assert rank_total_label(None) == "0 场记录"


def test_label_ignores_malformed_career():
    assert rank_total_label({"career_multi": [199], "records": 7}) == "7 场记录"


# ── 归档最高层 ───────────────────────────────────────────────────────────


def test_archive_maxima_takes_the_peak():
    games = [
        {"bonds": [{"name": "精准", "layer": 586}, {"name": "奥术", "layer": 120}]},
        {"bonds": [{"name": "精准", "layer": 524}]},
    ]
    assert archive_bond_maxima(games) == {"精准": 586, "奥术": 120}


def test_archive_maxima_empty():
    assert archive_bond_maxima(None) == {}
    assert archive_bond_maxima([]) == {}


# ── 常用盟约合并 ─────────────────────────────────────────────────────────


def test_summarize_bonds_uses_archive_peak():
    records = [record([("jinqiShip", 524)]), record([("jinqiShip", 400)])]
    rows = summarize_bonds(records, MAPS, archive_max={"精准": 586})
    top = rows[0]
    assert top["name"] == "精准"
    assert top["max_layer"] == 586
    assert top["lifetime"] is True


def test_summarize_bonds_keeps_window_when_archive_is_lower():
    records = [record([("aoshuShip", 349)])]
    rows = summarize_bonds(records, MAPS, archive_max={"奥术": 300})
    top = rows[0]
    assert top["max_layer"] == 349
    assert top["lifetime"] is False


def test_summarize_bonds_without_archive_is_window_only():
    records = [record([("siracusaShip", 905)])]
    rows = summarize_bonds(records, MAPS)
    assert rows[0]["max_layer"] == 905
    assert rows[0]["lifetime"] is False


def test_summarize_bonds_archive_for_absent_bond_is_ignored():
    """归档里有、窗口里没有的盟约不会被凭空加进 5 个常用盟约。"""
    records = [record([("aoshuShip", 349)])]
    rows = summarize_bonds(records, MAPS, archive_max={"叙拉古": 905})
    assert [row["name"] for row in rows] == ["奥术"]
