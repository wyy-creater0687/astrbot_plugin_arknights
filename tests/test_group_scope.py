"""群排名范围：在本群绑定过、或在本群发过言的成员都要算进来。"""

from core.garrison import (
    binding_group_keys,
    group_sender_keys,
    name_bridge_keys,
    umo_group_id,
)

USERS = {
    "OPENID_A": {
        "umo": "default_1906525149:GroupMessage:G1",
        "bindings": [{"uid": "1"}],
    },
    "OPENID_B": {
        "umo": "default_1906525149:FriendMessage:OPENID_B",
        "bindings": [{"uid": "2"}],
    },
    "OPENID_C": {"bindings": [{"uid": "3"}]},
    "QQ_D": {"umo": "default:GroupMessage:G10", "bindings": [{"uid": "4"}]},
}


# ── umo → 群号 ───────────────────────────────────────────────────────────


def test_umo_group_id():
    assert umo_group_id("default:GroupMessage:123") == "123"
    assert umo_group_id("default_1906525149:GroupMessage:ABC") == "ABC"
    assert umo_group_id("default:FriendMessage:123") == ""
    assert umo_group_id("") == ""
    assert umo_group_id("weird") == ""


# ── 绑定会话归属 ─────────────────────────────────────────────────────────


def test_binding_in_group_is_included():
    """绑定时所在会话就是本群 → 必须算本群成员。"""
    assert binding_group_keys(USERS, "G1") == {"OPENID_A"}


def test_group_segment_must_match_whole_id():
    """G1 不能把 G10 的人也拉进来。"""
    assert binding_group_keys(USERS, "G10") == {"QQ_D"}


def test_friend_chat_binding_is_not_group_scope():
    """私聊绑定的 umo 不属于任何群——哪怕私聊对象 id 恰好等于群号。"""
    assert binding_group_keys(USERS, "OPENID_B") == set()
    assert group_sender_keys([("u1", "default:FriendMessage:G1")], "G1") == set()


def test_missing_umo_is_ignored():
    """没有绑定会话记录的账号不参与群范围推断。"""
    assert binding_group_keys({"X": {}}, "G1") == set()
    assert binding_group_keys({"X": {"umo": ""}}, "G1") == set()


def test_empty_group_id_returns_nothing():
    assert binding_group_keys(USERS, "") == set()
    assert group_sender_keys([("s1", "default:GroupMessage:")], "") == set()


# ── 发言人跨平台实例 ─────────────────────────────────────────────────────


def test_senders_from_any_platform_instance():
    """同一个群换过平台实例也要都能查到。"""
    rows = [
        ("OPENID_A", "default_1906525149:GroupMessage:G1"),
        ("QQ_9", "default:GroupMessage:G1"),
        ("OPENID_B", "suyou_1906525149:GroupMessage:G1"),
        ("OPENID_C", "default:GroupMessage:G10"),
        ("OPENID_D", "default:FriendMessage:OPENID_D"),
    ]
    assert group_sender_keys(rows, "G1") == {"OPENID_A", "QQ_9", "OPENID_B"}


def test_sender_rows_skip_empty_sender():
    assert group_sender_keys([("", "default:GroupMessage:G1")], "G1") == set()


# ── 昵称桥 ───────────────────────────────────────────────────────────────


def test_name_bridge_links_same_person():
    """群里叫「小白」的 openid，和私聊绑定时的另一个 openid 是同一个人。"""
    senders = [("OPENID_X", "小白")]
    persons = [("小白", "778699792")]
    uid_owner = {"778699792": "QQ_3417398160"}
    assert name_bridge_keys(senders, persons, uid_owner, known=set()) == {
        "QQ_3417398160"
    }


def test_name_bridge_skips_ambiguous_names():
    """名册里同名多义就不猜。"""
    senders = [("OPENID_X", "小白")]
    persons = [("小白", "1"), ("小白", "2")]
    uid_owner = {"1": "K1", "2": "K2"}
    assert name_bridge_keys(senders, persons, uid_owner, known=set()) == set()


def test_name_bridge_skips_already_known():
    """发言者本人就在绑定库里，不需要再桥一次。"""
    senders = [("OPENID_X", "小白")]
    persons = [("小白", "778699792")]
    uid_owner = {"778699792": "OPENID_X"}
    assert name_bridge_keys(senders, persons, uid_owner, known={"OPENID_X"}) == set()


def test_name_bridge_requires_a_binding():
    senders = [("OPENID_X", "辰逸")]
    persons = [("辰逸", "999")]
    assert name_bridge_keys(senders, persons, {}, known=set()) == set()


def test_name_bridge_ignores_unknown_nickname():
    assert (
        name_bridge_keys([("OPENID_X", "路人甲")], [("小白", "1")], {"1": "K1"}, set())
        == set()
    )
