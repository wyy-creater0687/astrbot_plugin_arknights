"""盟约榜单人战绩查询：@某人 + 盟约 + 名次 → 单局战绩卡。"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.garrison import (  # noqa: E402
    bond_leaderboard_entries,
    chinese_number,
    extract_mention_ids,
    game_bond_rows,
    game_full_bonds,
    merge_bond_archive,
    merge_rows_with_archive,
    parse_bond_command,
    parse_bond_query,
    player_bond_games,
    strip_mention_markup,
)

KNOWN = ["炎", "谢拉格", "维多利亚", "迅捷", "绝技", "调和", "独行", "协防干员"]


def test_chinese_and_arabic_rank_numbers():
    cases = {
        "1": 1,
        "一": 1,
        "二": 2,
        "两": 2,
        "十": 10,
        "十二": 12,
        "二十": 20,
        "二十三": 23,
        "一百零一": 101,
    }
    for raw, expected in cases.items():
        assert chinese_number(raw) == expected, raw
    assert chinese_number("0") is None
    assert chinese_number("零") is None
    assert chinese_number("abc") is None


def test_parse_bond_query_all_requested_forms():
    # 只要说盟约名（炎）、加「盟约」或「榜」，再跟数字 / 中文数字都行。
    for text in (
        "炎 第一",
        "炎 一",
        "炎 1",
        "炎 第一名",
        "炎 第1名",
        "炎盟约 第一",
        "炎盟约 1",
        "炎盟约榜 第一名",
        "炎榜 1",
        "ark炎榜 第一",
        "炎排行榜 第一名",
        "炎盟约排行榜 第1名",
        "  炎  第一  ",
        "@机器人 炎 第一",
        "炎第一",
        "炎第一名",
    ):
        query = parse_bond_query(text, KNOWN)
        assert query is not None, text
        assert query["bond"] == "炎", text
        assert query["rank"] == 1, text


def test_parse_bond_query_rank_and_suffix():
    query = parse_bond_query("谢拉格盟约 第2名", KNOWN)
    assert query == {
        "bond": "谢拉格",
        "rank": 2,
        "suffix": "盟约",
        "force": False,
        "leaderboard_form": False,
    }
    query = parse_bond_query("维多利亚榜 3", KNOWN)
    assert query["bond"] == "维多利亚"
    assert query["rank"] == 3
    assert query["leaderboard_form"] is True
    query = parse_bond_query("迅捷排行榜 20", KNOWN)
    assert query["rank"] == 20 and query["leaderboard_form"] is True
    # 带「刷新 / 同步」时强制重采
    assert parse_bond_query("炎榜 第一 刷新", KNOWN)["force"] is True
    assert parse_bond_query("炎 1 同步", KNOWN)["force"] is True


def test_parse_bond_query_no_rank_forms():
    bare = parse_bond_query("炎", KNOWN)
    assert bare["bond"] == "炎" and bare["rank"] is None and bare["suffix"] == ""
    suffixed = parse_bond_query("炎盟约", KNOWN)
    assert suffixed["suffix"] == "盟约" and suffixed["leaderboard_form"] is False
    board = parse_bond_query("炎榜", KNOWN)
    assert board["suffix"] == "榜" and board["leaderboard_form"] is True


def test_parse_bond_query_rejects_unknown_or_chat():
    assert parse_bond_query("今天吃什么", KNOWN) is None
    assert parse_bond_query("炎 第0名", KNOWN) is None
    assert parse_bond_query("不知道 第一", KNOWN) is None
    assert parse_bond_query("炎 第一 还有别的", KNOWN) is None
    assert parse_bond_query("炎 第一", []) is None


def test_mention_markup_forms():
    openid = "A1B2C3D4E5F6A1B2C3D4E5F6A1B2C3D4"
    text = f"<@{openid}> 炎 第一"
    assert extract_mention_ids(text) == [openid]
    assert strip_mention_markup(text) == "炎 第一"
    assert extract_mention_ids(f"<@!{openid}> 炎盟约 第一名") == [openid]
    assert extract_mention_ids(f'<qqbot-at-user id="{openid}" /> 炎榜 1') == [openid]
    assert strip_mention_markup(f'<qqbot-at-user id="{openid}" /> 炎榜 1') == "炎榜 1"
    # @全体成员不是可查询的个人
    assert extract_mention_ids("<@all> 炎 第一") == ["all"]


def _raw_record(ts=1798251757, *, success=True, layer=634, end=None, bond_id="kjeragShip"):
    rec = {
        "id": f"531710854-act3autochess-{ts}",
        "completeState": 1 if success else 0,
        "trophyBefore": 100,
        "trophyAfter": 110,
        "coinCost": 120,
        "killCnt": 102,
        "bandId": "band_closeout",
        "title": "",
        "bondInfo": [{"bondId": bond_id, "layer": layer, "activate": 1}],
        "chessSquad": [
            {
                "chessId": "chess_char_6_10_a",
                "mergeLevel": 0,
                "equips": [{"equipId": "chess_item_6_07_e_a"}],
                "chessInfo": {
                    "charId": "char_4146_nymph",
                    "chessLevel": 6,
                    "charName": "妮芙",
                    "goldenChessId": "chess_char_6_10_b",
                },
            }
        ],
        "passRound": 15,
        "gameStartTs": str(ts),
        "gameEndTs": str(end if end is not None else ts + 3256),
        "modeType": "MULTI",
        "modeDifficulty": "ABYSS",
        "versionId": "v1",
    }
    return rec


MAPS = {
    "bands": {
        "band_closeout": {
            "name": "二重奏",
            "iconUrl": "https://example.invalid/band.png",
        }
    },
    "bonds": {
        "kjeragShip": {"name": "谢拉格", "iconUrl": "https://example.invalid/xlg.png"},
        "siracusaShip": {"name": "叙拉古", "iconUrl": "https://example.invalid/xl.png"},
        "yanShip": {"name": "炎", "iconUrl": "https://example.invalid/yan.png"},
        "suntShip": {"name": "绝技", "iconUrl": "https://example.invalid/jj.png"},
    },
    "chars": {
        "char_4146_nymph": {
            "name": "妮芙",
            "avatarUrl": "https://example.invalid/nymph.png",
        }
    },
    "items": {"chess_item_6_07_e_a": {"iconUrl": "https://example.invalid/equip.png"}},
}


def test_game_bond_rows_keep_full_detail_snapshot():
    rows = game_bond_rows([_raw_record()], MAPS)
    assert len(rows) == 1
    detail = rows[0]["detail"]
    assert detail["title"] == "模拟成功"
    assert detail["pass_round"] == 15
    assert detail["mode"] == "联合模拟"
    assert detail["strategy_name"] == "二重奏"
    assert detail["difficulty"] == "终极模拟"
    assert detail["duration"] == "54分16秒"
    assert detail["trophy_before"] == 100 and detail["trophy_after"] == 110
    assert detail["kill_cnt"] == 102 and detail["coin_cost"] == 120
    assert detail["squad"] == [
        {
            "name": "妮芙",
            "avatar": "https://example.invalid/nymph.png",
            "roman": "VI",
            "level": 6,
            "equips": [{"icon": "https://example.invalid/equip.png"}],
        }
    ]
    assert detail["bonds"][0]["name"] == "谢拉格"


def test_archive_keeps_detail_for_winning_games():
    rows = game_bond_rows([_raw_record(ts=1000)], MAPS)
    archive = {}
    row = {"uid": "111", "name": "测试", "avatar": "", "owner": "", "games": rows}
    merge_bond_archive(archive, [row])
    kept = archive["111"]["games"][0]
    assert kept["detail"]["pass_round"] == 15
    assert kept["detail"]["squad"][0]["name"] == "妮芙"


def test_archive_refreshes_detail_from_live_copy_without_duplicate():
    legacy = {
        "ts": 1000,
        "start": "12-26 13:59",
        "strategy": "二重奏",
        "strategy_icon": "",
        "success": True,
        "modeType": "MULTI",
        "modeDifficulty": "ABYSS",
        "bonds": [{"name": "谢拉格", "icon": "", "layer": 634, "display": "634", "kind": "layer"}],
    }
    archive = {"111": {"name": "测试", "games": [legacy]}}
    rows = game_bond_rows([_raw_record(ts=1000)], MAPS)
    row = {"uid": "111", "name": "测试", "avatar": "", "owner": "", "games": rows}
    assert merge_bond_archive(archive, [row]) == 0
    assert len(archive["111"]["games"]) == 1
    assert archive["111"]["games"][0]["detail"]["squad"][0]["name"] == "妮芙"


def test_player_bond_games_order_includes_archive_and_live():
    live_rows = [
        {
            "uid": "111",
            "name": "测试",
            "games": [
                {
                    "ts": 300,
                    "success": True,
                    "bonds": [{"name": "炎", "layer": 100, "display": "100", "kind": "layer"}],
                },
                {
                    "ts": 200,
                    "success": True,
                    "bonds": [{"name": "炎", "layer": 120, "display": "120", "kind": "layer"}],
                },
                {
                    "ts": 500,
                    "success": True,
                    "bonds": [{"name": "炎", "layer": 120, "display": "120", "kind": "layer"}],
                },
            ],
        }
    ]
    archive = {
        "111": {
            "name": "测试",
            "games": [
                {
                    "ts": 100,
                    "success": True,
                    "modeType": "MULTI",
                    "modeDifficulty": "ABYSS",
                    "bonds": [{"name": "炎", "layer": 150, "display": "150", "kind": "layer"}],
                }
            ],
        }
    }
    merged = merge_rows_with_archive(live_rows, archive)
    games = merged[0]["games"]
    picked = player_bond_games(games, "炎")
    # 150(归档) > 120(ts=500 新) > 120(ts=200) > 100
    assert [g["ts"] for g, _ in picked] == [100, 500, 200, 300]
    assert [hit["layer"] for _, hit in picked] == [150, 120, 120, 100]


def test_player_bond_games_skips_games_without_bond():
    games = [
        {"ts": 1, "success": True, "bonds": [{"name": "炎", "layer": 10}]},
        {"ts": 2, "success": True, "bonds": [{"name": "谢拉格", "layer": 99}]},
    ]
    picked = player_bond_games(games, "炎")
    assert [g["ts"] for g, _ in picked] == [1]


def test_failed_games_never_enter_bond_rows_or_queries():
    rec = _raw_record(ts=1000, success=False, layer=999)
    assert game_bond_rows([rec], MAPS) == []
    picked = player_bond_games(
        [
            {"ts": 1, "success": False, "bonds": [{"name": "炎", "layer": 999}]},
            {"ts": 2, "success": True, "bonds": [{"name": "炎", "layer": 100}]},
        ],
        "炎",
    )
    assert [(g["ts"], hit["layer"]) for g, hit in picked] == [(2, 100)]


def test_bond_leaderboard_entries_global_order_cross_roles():
    rows = [
        {
            "uid": "111",
            "name": "甲",
            "games": [
                {"ts": 100, "success": True, "bonds": [{"name": "炎", "layer": 90}]},
                {"ts": 300, "success": True, "bonds": [{"name": "炎", "layer": 120}]},
            ],
        },
        {
            "uid": "222",
            "name": "乙",
            "games": [
                {"ts": 200, "success": True, "bonds": [{"name": "炎", "layer": 150}]},
                {"ts": 400, "success": True, "bonds": [{"name": "炎", "layer": 120}]},
                {"ts": 500, "success": True, "bonds": [{"name": "谢拉格", "layer": 999}]},
            ],
        },
    ]
    entries = bond_leaderboard_entries(rows, "炎")
    # 150(乙,ts200) > 120(乙,ts400 更新) > 120(甲,ts300) > 90(甲,ts100)
    assert [(r["uid"], g["ts"], h["layer"]) for r, g, h in entries] == [
        ("222", 200, 150),
        ("222", 400, 120),
        ("111", 300, 120),
        ("111", 100, 90),
    ]
    assert bond_leaderboard_entries(rows, "不存在") == []


def test_parse_bond_command_global_rank_without_mentions():
    for text, rank in (
        ("炎 第一", 1),
        ("炎 一", 1),
        ("炎 1", 1),
        ("炎 第一名", 1),
        ("炎 第1名", 1),
        ("炎盟约 1", 1),
        ("炎盟约 第一名", 1),
        ("炎盟约第一", 1),
        ("炎榜 第一", 1),
        ("炎榜 第一名", 1),
        ("炎榜 第5名", 5),
        ("炎榜 5名", 5),
        ("炎 第 12 名", 12),
        ("炎排行榜 第一名", 1),
        ("炎排行榜 第20名", 20),
        ("炎 第五 刷新", 5),
    ):
        command = parse_bond_command(text, KNOWN)
        assert command is not None, text
        assert command["bond"] == "炎", text
        assert command["intent"] == "record_global", text
        assert command["rank"] == rank, text
        assert command["name"] == "", text
    assert parse_bond_command("炎 第五 刷新", KNOWN)["force"] is True


def test_parse_bond_command_keeps_top_n_leaderboard_forms():
    for text in (
        "炎榜",
        "炎排行榜",
        "炎排行",
        "炎榜 1",
        "炎榜 20",
        "炎排行榜 1",
        "炎排行榜 20",
        "炎排行 20",
        "炎榜 刷新",
    ):
        command = parse_bond_command(text, KNOWN)
        assert command is not None, text
        assert command["intent"] == "leaderboard", text
    assert parse_bond_command("炎榜 1", KNOWN)["rank"] == 1
    assert parse_bond_command("炎榜 20", KNOWN)["rank"] == 20
    assert parse_bond_command("炎排行榜 1", KNOWN)["rank"] == 1
    assert parse_bond_command("炎排行榜 20", KNOWN)["rank"] == 20
    assert parse_bond_command("炎排行榜 20", KNOWN)["force"] is False
    assert parse_bond_command("炎榜 刷新", KNOWN)["force"] is True
    # 「炎盟约」没有名次也没有榜/排行：默认全榜第 1 名
    bare = parse_bond_command("炎盟约", KNOWN)
    assert bare["intent"] == "record_global" and bare["rank"] == 1


def test_parse_bond_command_person_by_name_or_qq():
    command = parse_bond_command("炎榜 挽月", KNOWN)
    assert command["intent"] == "record_person"
    assert command["name"] == "挽月"
    assert command["rank"] == 1

    command = parse_bond_command("炎榜 挽月 第二", KNOWN)
    assert command["intent"] == "record_person"
    assert command["name"] == "挽月"
    assert command["rank"] == 2

    command = parse_bond_command("炎榜 挽月第二名", KNOWN)
    assert command["intent"] == "record_person"
    assert command["name"] == "挽月"
    assert command["rank"] == 2

    # 角色名里的 #7730 不能被当成名次
    command = parse_bond_command("炎榜 二阶堂血狼破蛆#7730", KNOWN)
    assert command["intent"] == "record_person"
    assert command["name"] == "二阶堂血狼破蛆#7730"
    assert command["rank"] == 1

    command = parse_bond_command("炎榜 二阶堂血狼破蛆#7730 第三名", KNOWN)
    assert command["intent"] == "record_person"
    assert command["name"] == "二阶堂血狼破蛆#7730"
    assert command["rank"] == 3

    command = parse_bond_command("炎 2902413293", KNOWN)
    assert command["intent"] == "record_person"
    assert command["name"] == "2902413293"
    assert command["rank"] == 1

    # 不带「榜」也能按名字查
    for text in ("炎 挽月", "炎盟约 挽月", "炎盟约 挽月 第二"):
        command = parse_bond_command(text, KNOWN)
        assert command["intent"] == "record_person", text
        assert command["name"] == "挽月", text


def test_parse_bond_command_rejects_bare_bond_or_unknown():
    assert parse_bond_command("炎", KNOWN) is None
    assert parse_bond_command("不存在 第一", KNOWN) is None
    assert parse_bond_command("今天吃什么", KNOWN) is None


def test_parse_bond_command_at_name_after_bond():
    # 实际群聊写法：「@机器人 炎榜@挽月」「@机器人 炎盟约@挽月 第二」
    # @ 放在盟约/榜后面、有无空格都要能认出来。
    for text, expected_rank in (
        ("炎榜@挽月", 1),
        ("炎榜 @挽月", 1),
        ("炎盟约@挽月", 1),
        ("炎盟约 @挽月 第二", 2),
        ("炎排行榜 @挽月 第2名", 2),
    ):
        command = parse_bond_command(text, KNOWN)
        assert command is not None, text
        assert command["intent"] == "record_person", text
        assert command["name"].lstrip("@") == "挽月", text
        assert command["rank"] == expected_rank, text


def test_garrison_cards_only_show_game_uid_not_platform_owner():
    root = Path(__file__).resolve().parents[1]
    for template_name in ("garrison_bond_rank.html", "garrison_bond_game.html"):
        html = (root / "templates" / template_name).read_text(encoding="utf-8")
        for forbidden in ("row.owner", "p.owner", "owner_is_qq", "uid_tail", "QQ"):
            assert forbidden not in html, f"{template_name} 仍展示平台账号字段: {forbidden}"
        assert "uid {{" in html or "uid " in html


def test_archive_prune_preserves_full_bonds_for_legacy_cards():
    """归档裁剪只留上榜盟约时，full_bonds 仍保留原局全部盟约（副盟约可见）。"""
    g_a = {
        "ts": 100, "start": "12-10 12:26", "strategy": "强制休整",
        "strategy_icon": "", "success": True,
        "modeType": "MULTI", "modeDifficulty": "ABYSS",
        "bonds": [
            {"name": "伊比利亚", "icon": "", "layer": 823},
            {"name": "灵巧", "icon": "", "layer": 263},
        ],
    }
    g_b = {
        "ts": 200, "start": "12-10 13:00", "strategy": "二重奏",
        "strategy_icon": "", "success": True,
        "modeType": "MULTI", "modeDifficulty": "ABYSS",
        "bonds": [{"name": "灵巧", "icon": "", "layer": 999}],
    }
    g_c = {
        "ts": 300, "start": "12-10 14:00", "strategy": "二重奏",
        "strategy_icon": "", "success": True,
        "modeType": "MULTI", "modeDifficulty": "ABYSS",
        "bonds": [{"name": "灵巧", "icon": "", "layer": 300}],
    }
    archive = {}
    merge_bond_archive(
        archive,
        [
            {"uid": "111", "name": "甲", "avatar": "", "owner": "", "games": [g_a, g_c]},
            {"uid": "222", "name": "乙", "avatar": "", "owner": "", "games": [g_b]},
        ],
        per_bond=1,
    )
    kept = archive["111"]["games"][0]
    assert [b["name"] for b in kept["bonds"]] == ["伊比利亚"]
    assert [b["name"] for b in kept["full_bonds"]] == ["伊比利亚", "灵巧"]
    assert [b["layer"] for b in kept["full_bonds"]] == [823, 263]


def test_game_full_bonds_for_display_includes_secondary_bonds():
    """排行榜/单局卡展示取全部盟约：优先 full_bonds，其次 detail.bonds，最后 bonds。"""
    full = [{"name": "伊比利亚", "layer": 823}, {"name": "灵巧", "layer": 263}]
    assert [b["name"] for b in game_full_bonds({"bonds": [full[0]], "full_bonds": full})] == ["伊比利亚", "灵巧"]
    assert [b["name"] for b in game_full_bonds({"bonds": [full[0]], "detail": {"bonds": full}})] == ["伊比利亚", "灵巧"]
    assert [b["name"] for b in game_full_bonds({"bonds": full})] == ["伊比利亚", "灵巧"]
