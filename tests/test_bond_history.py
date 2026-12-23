"""常用盟约「最高」口径：窗口最高，归档更高时打 *。"""

from core.garrison import (
    ULTIMATE_DIFFICULTY,
    archive_bond_maxima,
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
        "modeType": "MULTI",
        "modeDifficulty": difficulty,
        "completeState": 1,
        "gameStartTs": str(ts),
        "gameEndTs": str(ts),
        "bandId": "",
    }


def test_archive_maxima_takes_the_peak():
    games = [
        {"modeType": "MULTI", "bonds": [{"name": "精准", "layer": 586}, {"name": "奥术", "layer": 120}]},
        {"modeType": "MULTI", "bonds": [{"name": "精准", "layer": 524}]},
    ]
    assert archive_bond_maxima(games) == {"精准": 586, "奥术": 120}


def test_archive_maxima_empty():
    assert archive_bond_maxima(None) == {}
    assert archive_bond_maxima([]) == {}


def test_window_peak_is_used_when_archive_is_lower():
    records = [record([("jinqiShip", 524)])]
    rows = summarize_bonds(records, MAPS, archive_max={"精准": 300})
    assert rows[0]["max_layer"] == 524
    assert rows[0]["lifetime"] is False


def test_archive_peak_wins_and_is_marked():
    records = [record([("jinqiShip", 524)]), record([("jinqiShip", 400)])]
    rows = summarize_bonds(records, MAPS, archive_max={"精准": 586})
    assert rows[0]["max_layer"] == 586
    assert rows[0]["lifetime"] is True


def test_without_archive_everything_is_window():
    rows = summarize_bonds([record([("siracusaShip", 905)])], MAPS)
    assert rows[0]["max_layer"] == 905
    assert rows[0]["lifetime"] is False


def test_archive_bond_absent_from_window_is_not_added():
    rows = summarize_bonds([record([("aoshuShip", 349)])], MAPS, archive_max={"叙拉古": 905})
    assert [row["name"] for row in rows] == ["奥术"]
    assert rows[0]["lifetime"] is False


def test_single_mode_is_not_counted_in_common_bonds():
    records = [{**record([("jinqiShip", 900)]), "modeType": "SINGLE"}]
    assert summarize_bonds(records, MAPS) == []


def test_archive_maxima_skips_non_multi_games():
    games = [
        {"modeType": "SINGLE", "bonds": [{"name": "精准", "layer": 999}]},
        {"modeType": "MULTI", "bonds": [{"name": "精准", "layer": 500}]},
    ]
    assert archive_bond_maxima(games) == {"精准": 500}
