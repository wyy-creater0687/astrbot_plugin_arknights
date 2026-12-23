"""盟约榜正则与本插件指令名撞车时的让路规则。

背景：盟约榜是正则处理器（消息以「xx排行榜 / xx排行 / xx榜」结尾即触发），
而 `连胜榜` 本身是注册指令。AstrBot 会把同一条消息同时喂给 CommandFilter 和
这个正则，于是 `/连胜榜` 会先出图、再补一句「没有叫「连胜」的盟约榜」。
"""

from core.garrison import command_key, is_own_command_name

KNOWN = {
    "连胜榜",
    "ark连胜榜",
    "卫戍连胜榜",
    "ark卫戍连胜榜",
    "连败榜",
    "ark连败榜",
    "卫戍连败榜",
    "ark卫戍连败榜",
    "理智",
    "ark理智",
}


def test_command_key_strips_prefix_and_args():
    assert command_key("/连胜榜") == "连胜榜"
    assert command_key("  /连胜榜 20  ") == "连胜榜"
    assert command_key("～ark连胜榜") == "ark连胜榜"
    assert command_key("") == ""
    assert command_key("   ") == ""


def test_own_command_names_let_bond_regex_pass():
    for text in (
        "/连胜榜",
        "连胜榜",
        "连胜榜 20",
        "ark连胜榜",
        "卫戍连胜榜",
        "/ark卫戍连胜榜",
        "连胜榜 刷新",
        "/连败榜",
        "连败榜",
        "ark连败榜",
        "卫戍连败榜",
        "/ark卫戍连败榜",
        "连败榜 刷新",
    ):
        assert is_own_command_name(text, KNOWN), text


def test_bond_names_are_not_own_commands():
    for text in (
        "叙拉古排行榜",
        "维多利亚榜",
        "迅捷榜",
        "谢拉格排行",
        "/ark叙拉古排行榜",
        "叙拉古榜 20",
    ):
        assert not is_own_command_name(text, KNOWN), text


def test_empty_known_table_is_safe():
    assert is_own_command_name("/连胜榜", {}) is False
    assert is_own_command_name("", KNOWN) is False


def test_lookup_accepts_dict_keys():
    """handler 传的是 _HINT_HANDLERS（dict），不是 set。"""
    assert is_own_command_name("/连胜榜", {k.lower(): 1 for k in KNOWN}) is True
