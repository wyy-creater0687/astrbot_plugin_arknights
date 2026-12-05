"""MAA 镜像解析的回归测试。

线上曾经整条指令只回一句「暂时无法取得最新下载直链」：HiWiki 不管
``Accept-Encoding`` 怎么写都返回 Brotli，环境里没有解码器，``latest()`` 直接抛
``ValueError``。这里锁住「带 br 的环境能装、解析规则正确、异常场景不瞎猜」。
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1]))
sys.path.insert(0, str(Path(__file__).parent))
from framework_stub import ensure_framework_logger

ensure_framework_logger()

try:
    from core.maa_mirror import MIRROR_PAGE, _decode_body, parse_mirror_release
except ImportError as exc:  # 没装 httpx 时跳过
    _IMPORT_ERROR = exc
    _decode_body = parse_mirror_release = None
    MIRROR_PAGE = ""
else:
    _IMPORT_ERROR = None


def _asset(tag: str) -> dict:
    filename = f"MAA-{tag}-win-x64.zip"
    return {
        "fileName": filename,
        "originUrl": (
            "https://github.com/MaaAssistantArknights/MaaAssistantArknights"
            f"/releases/download/{tag}/{filename}"
        ),
        "sha256": "deadbeef",
    }


def _flatten(root) -> list:
    """把嵌套结构编成 Nuxt flat payload：每个值都换成指向列表下标的整数。"""
    flat: list = []

    def enc(value):
        index = len(flat)
        flat.append(None)
        if isinstance(value, dict):
            flat[index] = {key: enc(item) for key, item in value.items()}
        elif isinstance(value, list):
            flat[index] = [enc(item) for item in value]
        else:
            flat[index] = value
        return index

    enc(root)
    return flat


def _payload(releases) -> str:
    import json

    root = {
        "data": {
            "repo-maaassistantarknights-maaassistantarknights-zh-CN": {
                "detail": {"releases": releases}
            }
        }
    }
    return json.dumps(_flatten(root), ensure_ascii=False)


PAGE = (
    '<html><script>const c={defaultProxyMirror:{base:"https://mirror.example",'
    'pathPrefix:"/gh"}};</script></html>'
)


@unittest.skipIf(parse_mirror_release is None, f"需要 httpx：{_IMPORT_ERROR}")
class MirrorParseTests(unittest.TestCase):
    def test_picks_newest_stable_and_builds_mirror_url(self):
        info = parse_mirror_release(
            PAGE,
            _payload(
                [
                    # Nuxt 的 flat payload 里布尔值也会被编成索引，这里用假值/真值字符串保持语义
                    {"tag": "v6.1.0", "assets": [_asset("v6.1.0")]},
                    {"tag": "v6.10.0", "assets": [_asset("v6.10.0")]},
                    {"tag": "v9.9.9", "prerelease": "yes", "assets": [_asset("v9.9.9")]},
                ]
            ),
        )
        self.assertEqual(info["version"], "v6.10.0")
        self.assertEqual(info["filename"], "MAA-v6.10.0-win-x64.zip")
        self.assertEqual(
            info["url"],
            "https://mirror.example/gh/MaaAssistantArknights/"
            "MaaAssistantArknights/releases/download/v6.10.0/MAA-v6.10.0-win-x64.zip",
        )
        self.assertEqual(info["page"], MIRROR_PAGE)

    def test_missing_windows_package_is_an_error(self):
        with self.assertRaises(ValueError):
            parse_mirror_release(
                PAGE,
                _payload(
                    [
                        {
                            "tag": "v6.1.0",
                            "assets": [{"fileName": "something-else.zip"}],
                        }
                    ]
                ),
            )

    def test_rejects_non_https_mirror(self):
        bad_page = PAGE.replace("https://mirror.example", "http://mirror.example")
        with self.assertRaises(ValueError):
            parse_mirror_release(
                bad_page,
                _payload([{"tag": "v6.1.0", "assets": [_asset("v6.1.0")]}]),
            )

    def test_plain_body_is_passed_through(self):
        class Resp:
            content = b'<html><script src="/x_payload.json"></script></html>'
            headers = {}

        self.assertIn("payload", _decode_body(Resp()))


if __name__ == "__main__":
    unittest.main()
