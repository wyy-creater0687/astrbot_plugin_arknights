"""卫戍战绩分页与发送方式的回归测试。

规则：30 局以内一张长图；超过 30 局每 20 局一张；能合并转发的适配器
（``aiocqhttp``）把多张图包成一条 QQ 聊天记录，其它适配器（如 QQ 官方机器人）
直接连发多张图 —— 官方接口不支持 ``Nodes``，旧实现不分平台都用它，于是渲染完
只发出去一条空白消息。
"""

import asyncio
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

PLUGIN_ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(PLUGIN_ROOT))
sys.path.insert(0, str(PLUGIN_ROOT.parent))
sys.path.insert(0, str(Path(__file__).parent))
from framework_stub import ensure_framework_logger

ensure_framework_logger()

_FRAMEWORK_ERROR: Exception | None = None
try:
    import astrbot_plugin_arknights.main as plugin_main
except ImportError as exc:  # 未安装 AstrBot 时跳过，core 层测试不受影响
    plugin_main = None
    _FRAMEWORK_ERROR = exc


class FakeEvent:
    """只记录 ``plain_result`` / ``chain_result`` 的最小事件。"""

    def __init__(self, platform: str = "qq_official") -> None:
        self.platform = platform
        self.plain: list[str] = []
        self.chains: list[list] = []

    def get_platform_name(self) -> str:
        return self.platform

    def plain_result(self, text: str):
        self.plain.append(text)
        return SimpleNamespace(chain=[text])

    def chain_result(self, chain):
        self.chains.append(chain)
        return SimpleNamespace(chain=chain)


class FakeGamedata:
    """跳过游戏数据预热。"""

    char_names: dict = {}

    async def ensure(self) -> None:
        return None


def _fake_build_context(resource, records, data, char_names, limit=15, offset=0, success_only=False):
    records = records or []
    shown = max(0, min(limit, len(records) - offset))
    return {
        "records": [{} for _ in range(shown)],
        "heading": f"最近战绩 · {shown} 局",
        "user": {},
        "season_name": "S",
        "version": "v",
        "phase_name": "p",
    }


def _make_plugin(record_count: int):
    plugin = plugin_main.ArknightsPlugin.__new__(plugin_main.ArknightsPlugin)
    plugin._gamedata = FakeGamedata()
    plugin._garrison_text = lambda context: "TEXT:" + context["heading"]

    async def _garrison_data(event):
        records = [{} for _ in range(record_count)]
        return (resource, records, data), None

    async def _render(name, payload):
        return None  # 走纯文本回退，测试不依赖浏览器渲染

    async def _garrison_context(event, success_only=False, limit=15, offset=0):
        shown = [{} for _ in range(min(limit, record_count))]
        return {"records": shown, "heading": "x", "user": {}}, None

    plugin._garrison_data = _garrison_data
    plugin._render = _render
    plugin._garrison_context = _garrison_context
    return plugin


resource = {}
data = {}


@unittest.skipIf(plugin_main is None, f"需要已安装 AstrBot：{_FRAMEWORK_ERROR}")
class GarrisonPagesTests(unittest.TestCase):
    def _run(self, record_count: int, count: int, platform: str = "qq_official"):
        plugin_main.build_context = _fake_build_context
        event = FakeEvent(platform)
        plugin = _make_plugin(record_count)

        async def collect():
            return [
                result
                async for result in plugin_main.ArknightsPlugin.show_garrison(
                    plugin, event, count=count
                )
            ]

        return event, asyncio.run(collect())

    def test_thirty_games_fit_in_one_card(self):
        event, results = self._run(30, 30)
        self.assertEqual(len(results), 1)
        self.assertEqual(event.chains, [])
        self.assertEqual(len(event.plain), 1)

    def test_more_than_thirty_games_send_twenty_per_page(self):
        event, results = self._run(40, 40)
        self.assertEqual(len(results), 1)
        self.assertEqual(len(event.chains[0]), 2)

    def test_hundred_games_five_pages(self):
        event, _ = self._run(100, 100)
        self.assertEqual(len(event.chains[0]), 5)

    def test_aiocqhttp_wraps_pages_into_merged_forward(self):
        event, _ = self._run(40, 40, platform="aiocqhttp")
        chain = event.chains[0]
        self.assertEqual(len(chain), 1)
        self.assertEqual(type(chain[0]).__name__, "Nodes")
        self.assertEqual(len(chain[0].nodes), 2)

    def test_official_platform_never_sends_forward_nodes(self):
        event, _ = self._run(40, 40, platform="qq_official")
        kinds = {type(component).__name__ for component in event.chains[0]}
        self.assertNotIn("Nodes", kinds)
        self.assertNotIn("Node", kinds)

    def test_default_count_still_single_card(self):
        event, results = self._run(15, 0)
        self.assertEqual(len(results), 1)
        self.assertEqual(event.chains, [])
        self.assertEqual(len(event.plain), 1)


if __name__ == "__main__":
    unittest.main()
