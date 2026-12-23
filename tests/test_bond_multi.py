"""Regression: a game with several main bonds must still reach every bond board."""

from core.garrison import ULTIMATE_DIFFICULTY, game_bond_rows

MAPS = {
    "bonds": {
        "siracusaShip": {"name": "叙拉古", "iconUrl": "i/xy.png"},
        "kjeragShip": {"name": "谢拉格", "iconUrl": "i/xlg.png"},
        "swiftShip": {"name": "迅捷", "iconUrl": "i/xj.png"},
    },
    "bands": {},
}


def record(bonds, ts=1796300000, difficulty=ULTIMATE_DIFFICULTY, success=True, mode="MULTI"):
    return {
        "bondInfo": [{"bondId": bid, "layer": layer, "activate": 1} for bid, layer in bonds],
        "modeType": mode,
        "modeDifficulty": difficulty,
        "completeState": 1 if success else 0,
        "gameStartTs": str(ts),
        "gameEndTs": str(ts),
        "bandId": "",
    }


def test_two_main_bonds_both_reach_the_board():
    """嘉 那局：叙拉古 905 + 谢拉格 140，两个盟约都要能被查到。"""
    rows = game_bond_rows([record([("siracusaShip", 905), ("kjeragShip", 140)])], MAPS)
    assert len(rows) == 1
    names = {bond["name"]: bond["layer"] for bond in rows[0]["bonds"]}
    assert names == {"叙拉古": 905, "谢拉格": 140}


def test_each_bond_picks_its_own_layer():
    rows = game_bond_rows(
        [record([("siracusaShip", 905), ("kjeragShip", 140), ("swiftShip", 162)])],
        MAPS,
    )
    bonds = rows[0]["bonds"]
    pick = {bond: next(b["layer"] for b in bonds if b["name"] == bond) for bond in ("叙拉古", "谢拉格", "迅捷")}
    assert pick == {"叙拉古": 905, "谢拉格": 140, "迅捷": 162}


def test_zero_layer_bonds_are_dropped():
    rows = game_bond_rows([record([("siracusaShip", 905), ("kjeragShip", 0)])], MAPS)
    assert [bond["name"] for bond in rows[0]["bonds"]] == ["叙拉古"]


def test_non_ultimate_games_do_not_enter():
    rows = game_bond_rows([record([("siracusaShip", 905)], difficulty="HARD")], MAPS)
    assert rows == []


def test_single_mode_does_not_enter_even_with_abyss_tier():
    """独立模拟的规程等级 16~20 也带 modeDifficulty=ABYSS，但不能上多人终极的盟约榜。"""
    rows = game_bond_rows([record([("siracusaShip", 999)], mode="SINGLE")], MAPS)
    assert rows == []
