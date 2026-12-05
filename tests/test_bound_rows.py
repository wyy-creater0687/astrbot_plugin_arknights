"""榜单缓存与绑定库的一致性：解绑后不能继续挂在榜上。"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1]))
sys.path.insert(0, str(Path(__file__).parent))
from framework_stub import ensure_framework_logger

ensure_framework_logger()

from core.garrison import drop_unbound_rows


class DropUnboundRowsTests(unittest.TestCase):
    def test_unbound_uid_is_dropped_from_both_buckets(self):
        users = {
            "u1": {"bindings": [{"uid": "111"}, {"uid": "222"}]},
            "u2": {"bindings": [{"uid": "222"}]},          # 同一 uid 两人绑定，只算一行
            "u3": {"bindings": []},                        # 空绑定不该炸
            "u4": {},                                      # 没有 bindings 字段
        }
        rows = {"111": {"uid": "111"}, "222": {"uid": "222"}, "999": {"uid": "999"}}
        stale = {"333": {"uid": "333"}, "111": {"uid": "111"}}
        kept_rows, kept_stale = drop_unbound_rows(rows, stale, users)
        self.assertEqual(set(kept_rows), {"111", "222"})
        self.assertEqual(set(kept_stale), {"111"})

    def test_empty_store_drops_everything(self):
        rows = {"111": {}}
        stale = {"222": {}}
        kept_rows, kept_stale = drop_unbound_rows(rows, stale, {})
        self.assertEqual((kept_rows, kept_stale), ({}, {}))


if __name__ == "__main__":
    unittest.main()
