"""Regression: a game with several main bonds must still reach every bond board."""

import pytest

from core.garrison import (
    ULTIMATE_DIFFICULTY,
    bond_display_text,
    elite_count,
    game_bond_rows,
    normalize_bond_entry,
    prepare_record,
    sunt_level,
)

MAPS = {
    "bonds": {
        "siracusaShip": {"name": "叙拉古", "iconUrl": "i/xy.png"},
        "kjeragShip": {"name": "谢拉格", "iconUrl": "i/xlg.png"},
        "swiftShip": {"name": "迅捷", "iconUrl": "i/xj.png"},
        "suntShip": {"name": "绝技", "iconUrl": "i/jj.png"},
        "maniShip": {"name": "调和", "iconUrl": "i/th.png"},
        "soloShip": {"name": "独行", "iconUrl": "i/dx.png"},
        "emptyShip": {"name": "协防干员", "iconUrl": "i/xf.png"},
    },
    "bands": {},
    "chars": {},
    "items": {},
}


def chess(index, *, elite=False, diy=False):
    """One chessSquad entry; elite uses golden/chess id equality or mergeLevel."""
    if diy:
        cid = f"chess_char_5_diy{index}_b"
        return {
            "chessId": cid,
            "mergeLevel": 0,
            "chessInfo": {
                "charId": f"char_diy{index}",
                "goldenChessId": cid,
            },
        }
    suffix = "b" if elite else "a"
    cid = f"chess_char_6_{index:02d}_{suffix}"
    return {
        "chessId": cid,
        "mergeLevel": 1 if elite else 0,
        "chessInfo": {
            "charId": f"char_{index}",
            "goldenChessId": f"chess_char_6_{index:02d}_b",
        },
    }


def squad(elites, total=8, *, diy_elite=0):
    """8-piece squad with the given number of elite pieces (some may be DIY)."""
    rows = []
    for index in range(total):
        if index < diy_elite:
            rows.append(chess(index, diy=True))
        else:
            rows.append(chess(index, elite=index < elites))
    return rows


def record(
    bonds,
    ts=1796300000,
    difficulty=ULTIMATE_DIFFICULTY,
    success=True,
    mode="MULTI",
    chess_squad=(),
):
    return {
        "bondInfo": [{"bondId": bid, "layer": layer, "activate": 1} for bid, layer in bonds],
        "chessSquad": list(chess_squad),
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


def test_zero_layer_bonds_are_kept_and_display_without_number():
    """零层盟约不再被丢掉：保留记录，但卡片上不显示 0。"""
    rows = game_bond_rows(
        [record([("siracusaShip", 905), ("soloShip", 0), ("maniShip", 0), ("emptyShip", 0)])],
        MAPS,
    )
    assert len(rows) == 1
    assert [bond["name"] for bond in rows[0]["bonds"]] == ["叙拉古", "独行", "调和", "协防干员"]
    by_name = {bond["name"]: bond for bond in rows[0]["bonds"]}
    for name in ("独行", "调和", "协防干员"):
        assert by_name[name]["layer"] == 0
        assert by_name[name]["display"] == ""
        assert by_name[name]["kind"] == "zero"
    assert by_name["叙拉古"]["display"] == "905"
    assert by_name["叙拉古"]["kind"] == "layer"


def test_zero_layer_numeric_bond_display_is_blank():
    rows = game_bond_rows([record([("siracusaShip", 905), ("kjeragShip", 0)])], MAPS)
    by_name = {bond["name"]: bond for bond in rows[0]["bonds"]}
    assert by_name["谢拉格"]["layer"] == 0
    assert by_name["谢拉格"]["display"] == ""
    assert by_name["谢拉格"]["kind"] == "zero"


def test_game_with_only_zero_layer_bonds_still_reaches_board():
    rows = game_bond_rows([record([("maniShip", 0), ("soloShip", 0)])], MAPS)
    assert len(rows) == 1
    assert [bond["name"] for bond in rows[0]["bonds"]] == ["调和", "独行"]


@pytest.mark.parametrize(
    "elites,level,roman",
    [(2, 1, "I"), (4, 1, "I"), (5, 2, "II"), (8, 2, "II")],
)
def test_sunt_level_comes_from_elite_count(elites, level, roman):
    rows = game_bond_rows(
        [record([("suntShip", 0), ("maniShip", 0)], chess_squad=squad(elites))],
        MAPS,
    )
    bonds = rows[0]["bonds"]
    assert [b["name"] for b in bonds] == ["绝技", "调和"]
    sunt = bonds[0]
    assert sunt["layer"] == level
    assert sunt["display"] == roman
    assert sunt["kind"] == "level"
    assert bond_display_text(sunt) == f"绝技{roman}"


def test_diy_elite_with_zero_merge_level_counts_towards_sunt():
    """DIY/助战精锐可以是 mergeLevel=0，但 chessId == goldenChessId 仍算精锐。"""
    squad_rows = [
        chess(0, elite=True),
        chess(1, diy=True),
        *[chess(i) for i in range(2, 8)],
    ]
    rec = record([("suntShip", 0)], chess_squad=squad_rows)
    assert elite_count(rec) == 2
    assert sunt_level(rec) == 1
    rows = game_bond_rows([rec], MAPS)
    assert rows[0]["bonds"][0]["layer"] == 1
    assert rows[0]["bonds"][0]["display"] == "I"


def test_sunt_with_too_few_elites_has_no_number():
    rows = game_bond_rows([record([("suntShip", 0)], chess_squad=squad(1))], MAPS)
    bond = rows[0]["bonds"][0]
    assert bond["layer"] == 0
    assert bond["display"] == ""
    assert bond_display_text(bond) == "绝技"


def test_prepare_record_shows_special_bonds_for_recent_games():
    rec = record(
        [("siracusaShip", 905), ("suntShip", 0), ("maniShip", 0), ("soloShip", 0)],
        chess_squad=squad(5),
    )
    shaped = prepare_record(rec, MAPS)
    assert [bond["name"] for bond in shaped["bonds"]] == [
        "叙拉古",
        "绝技",
        "调和",
        "独行",
    ]
    by_name = {bond["name"]: bond for bond in shaped["bonds"]}
    assert by_name["绝技"]["layer"] == 2
    assert by_name["绝技"]["display"] == "II"
    assert by_name["绝技"]["activate"] is True
    assert by_name["调和"]["display"] == ""
    assert by_name["独行"]["display"] == ""
    assert bond_display_text(by_name["叙拉古"]) == "叙拉古 905"
    assert bond_display_text(by_name["调和"]) == "调和"


def test_non_ultimate_games_do_not_enter():
    rows = game_bond_rows([record([("siracusaShip", 905)], difficulty="HARD")], MAPS)
    assert rows == []


def test_legacy_cached_bond_entry_gets_display_fields():
    legacy = {"name": "叙拉古", "icon": "", "layer": 905}
    normalized = normalize_bond_entry(legacy)
    assert normalized["display"] == "905"
    assert normalized["kind"] == "layer"
    assert "display" not in legacy  # 不改原对象
    zero = normalize_bond_entry({"name": "精准", "icon": "", "layer": 0})
    assert zero["display"] == ""
    assert zero["kind"] == "zero"


def test_single_mode_does_not_enter_even_with_abyss_tier():
    """独立模拟的规程等级 16~20 也带 modeDifficulty=ABYSS，但不能上多人终极的盟约榜。"""
    rows = game_bond_rows([record([("siracusaShip", 999)], mode="SINGLE")], MAPS)
    assert rows == []
