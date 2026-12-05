import ast
import asyncio
import os
import re
import sys
import unittest
from datetime import datetime
from pathlib import Path
import types
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).parents[1]))
sys.path.insert(0, str(Path(__file__).parent))
from framework_stub import ensure_framework_logger

ensure_framework_logger()
from core import dps_tool  # noqa: E402
from core.cards import build_note_context  # noqa: E402

def _fixture_path():
    """Locate the rendered arkdps snapshot; skip when it is not available.

    The file used to live at a hard-coded Windows path on the original author's
    machine, which made these tests fail on every other machine (including CI
    and the deployment server) with FileNotFoundError. Look for a repo-local
    copy or an env override first, and skip instead of failing when absent.
    """
    candidates = [
        Path(__file__).parent / "fixtures" / "arkdps_fixture.html",
        Path(__file__).parents[1] / "tests" / "fixtures" / "arkdps_fixture.html",
    ]
    override = os.environ.get("ARKDPS_FIXTURE")
    if override:
        candidates.insert(0, Path(override))
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise unittest.SkipTest(
        "缺少 arkdps 渲染快照（可用 ARKDPS_FIXTURE 指定路径）"
    )



DPS_METHODS = ("_dps_card", "_dps_skills", "_dps_notice", "_dps_name_parts")


def dps_methods():
    """把 _dps_card 及其依赖的小方法一起抽出来，绑到假插件上跑。

    `_dps_card` 会调用 `_dps_skills` / `_dps_notice` / `_dps_name_parts`，
    以前只抽了 `_dps_card`，一旦走到"多个候选"或"查不到"的分支就会
    AttributeError。这里把它们一起 exec 进同一个命名空间。
    """
    source = Path(__file__).parents[1] / "main.py"
    tree = ast.parse(source.read_text(encoding="utf-8"))
    nodes = [
        n
        for n in ast.walk(tree)
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
        and n.name in DPS_METHODS
    ]
    ns = dict(
        asyncio=asyncio,
        re=re,
        datetime=datetime,
        dps_tool=dps_tool,
        logger=SimpleNamespace(warning=lambda *args, **kwargs: None),
        Path=Path,
    )
    exec(
        compile(
            ast.fix_missing_locations(ast.Module(body=nodes, type_ignores=[])),
            str(source),
            "exec",
        ),
        ns,
    )
    return ns


class DPSCardTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.rows = dps_tool.parse_rank_html(
            _fixture_path().read_text(encoding="utf-8")
        )
        self.render = AsyncMock(return_value=Path("card.jpg"))
        self.harness = SimpleNamespace(_render=self.render)
        ns = dps_methods()
        for name in ("_dps_skills", "_dps_notice"):
            # 这两个是实例方法，绑到 harness 上，函数里的 self 才指向它
            setattr(self.harness, name, types.MethodType(ns[name], self.harness))
        # _dps_name_parts 原版是 staticmethod：直接挂函数，别再绑 self
        self.harness._dps_name_parts = ns["_dps_name_parts"]
        self.method = ns["_dps_card"]
        self.loader = patch.object(
            dps_tool,
            "load_rows",
            AsyncMock(
                return_value=dict(rows=self.rows, fetched_at=1700000000, stale=False)
            ),
        )
        self.loader.start()
        self.addCleanup(self.loader.stop)

    async def test_single_candidate_renders(self):
        image, text, title = await self.method(self.harness, "新约能天使", "3")
        self.assertEqual(image, Path("card.jpg"))
        self.assertIn("使命必达", title)
        self.render.assert_awaited_once()

    async def test_multiple_candidates_renders_skill_card(self):
        image, text, _ = await self.method(self.harness, "能天使")
        # 现状：多候选会出一张「技能对比」卡片，文字回退里仍列出候选
        self.assertEqual(image, Path("card.jpg"))
        self.assertIn("多个候选", text)
        self.assertEqual(len(text.splitlines()), 7)
        self.assertEqual(self.render.await_args.args[0], "dps_skills.html")

    async def test_not_found_renders_notice_card(self):
        image, text, title = await self.method(self.harness, "不存在的干员")
        # 现状：查不到时出一张「未找到干员」提示卡，文字回退给出原因
        self.assertEqual(image, Path("card.jpg"))
        self.assertIn("没在", text)
        self.assertEqual(title, "未找到干员")
        self.assertEqual(self.render.await_args.args[0], "dps_notice.html")

    async def test_render_failure_keeps_numbers(self):
        self.render.side_effect = TimeoutError()
        image, text, _ = await self.method(self.harness, "新约能天使", "3")
        self.assertIsNone(image)
        self.assertIn("DPS 9999", text)

    def test_uid_precedence(self):
        self.assertEqual(
            build_note_context({"status": {"uid": "123"}}, binding_uid="456")["uid"],
            "123",
        )
        self.assertEqual(build_note_context({}, binding_uid="456")["uid"], "456")
        self.assertEqual(build_note_context({})["uid"], "未知")
