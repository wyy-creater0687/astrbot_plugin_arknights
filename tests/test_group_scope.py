"""群排名范围：在本群绑定过、或在本群发过言的成员都要算进来。"""

from core.garrison import binding_group_keys, group_sender_keys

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
