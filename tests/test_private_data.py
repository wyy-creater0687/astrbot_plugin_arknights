"""仓库里不许出现真实账号信息。

历史上测试夹具把作者本人的森空岛昵称（带 #编号）和几个 QQ 号/会话 umo 写了进去，
预览图也是用真实账号渲染的，等于把人家的资料传到公开仓库。

这里锁两条：
1. 已泄露过的具体值不许再出现；
2. 会话 umo 里的 QQ 号/群号必须是 8 位以内的假号（真实 QQ 号 ≥ 9 位）。
"""

import base64
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).parents[1]
TEXT_SUFFIXES = {".py", ".md", ".json", ".yaml", ".yml", ".html", ".txt"}
SKIP_DIRS = {".git", "__pycache__", "render_cache", "node_modules", ".venv"}

# 已泄露过的真实值（脱敏后不该再出现）
# 值本身用 base64 存，避免这份「黑名单」把要防的东西又写回公开仓库。
BANNED_LITERALS = tuple(
    base64.b64decode(item).decode("utf-8")
    for item in (
        "5o6i5aes",
        "MjI2MDQ0MjA0MQ==",
        "NDU0MjA2NTQy",
        "ODM1NTE1MjY0",
    )
)

# umo 形如 coe:GroupMessage:10000002
REAL_UMO = re.compile(r"(?:GroupMessage|FriendMessage|GroupTempMessage):(\d{9,})")


def _tracked_texts():
    for path in ROOT.rglob("*"):
        if not path.is_file() or path.suffix not in TEXT_SUFFIXES:
            continue
        if SKIP_DIRS & set(path.parts):
            continue
        yield path


class PrivateDataTests(unittest.TestCase):
    def test_no_known_personal_literals(self):
        offenders = []
        for path in _tracked_texts():
            text = path.read_text(encoding="utf-8", errors="ignore")
            for literal in BANNED_LITERALS:
                if literal in text:
                    offenders.append(f"{path.relative_to(ROOT)}: {literal}")
        self.assertEqual(offenders, [], f"仓库里仍有真实账号信息: {offenders}")

    def test_umo_uses_fake_ids(self):
        offenders = []
        for path in _tracked_texts():
            text = path.read_text(encoding="utf-8", errors="ignore")
            for match in REAL_UMO.finditer(text):
                offenders.append(
                    f"{path.relative_to(ROOT)}: {match.group(0)}（真实号 ≥9 位，请换成 8 位假号）"
                )
        self.assertEqual(offenders, [], f"umo 里出现疑似真实 QQ/群号: {offenders}")


if __name__ == "__main__":
    unittest.main()
