import ast
import asyncio
import json
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo


def load_sign_methods():
    source = Path(__file__).parents[1] / "main.py"
    tree = ast.parse(source.read_text(encoding="utf-8"))
    methods = []
    wanted = {
        "_sign_journal_path",
        "_read_sign_journal",
        "_write_sign_journal",
        "_auto_sign_job",
        "_recover_sign_job",
    }
    for node in ast.walk(tree):
        if (
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name in wanted
        ):
            methods.append(node)

    async def no_wait(_):
        return None

    # 被测函数体内有 `from .core.sign_groups import ...` 这种相对导入；exec 出来
    # 的代码没有包上下文，直接跑会 KeyError。测试只关心签到日志与补发逻辑，
    # 所以把函数体里的相对导入去掉，改为从命名空间注入替身。
    def strip_relative_imports(node):
        """把任意层级（含 if/for/try 里）的相对导入删掉。"""
        for child in ast.walk(node):
            body = getattr(child, "body", None)
            if isinstance(body, list):
                child.body = [
                    stmt
                    for stmt in body
                    if not (
                        isinstance(stmt, (ast.Import, ast.ImportFrom))
                        and getattr(stmt, "level", 0) > 0
                    )
                ]

    for node in methods:
        strip_relative_imports(node)

    async def fake_group_sign_destinations(*_args, **_kwargs):
        return [("group-a", "Doctor: signed"), ("group-b", "Doctor: signed")]

    namespace = {
        "group_sign_destinations": fake_group_sign_destinations,
        "render_sign_picture": lambda *_a, **_k: None,
        "Path": Path,
        "datetime": datetime,
        "ZoneInfo": ZoneInfo,
        "json": json,
        "asyncio": SimpleNamespace(sleep=no_wait),
        "random": SimpleNamespace(random=lambda: 0),
        "logger": SimpleNamespace(info=lambda *a: None, warning=lambda *a: None),
    }
    exec(
        compile(
            ast.fix_missing_locations(ast.Module(body=methods, type_ignores=[])),
            str(source),
            "exec",
        ),
        namespace,
    )
    return namespace


def test_recovery_persists_results_and_retries_only_failed_delivery(tmp_path):
    methods = load_sign_methods()

    class Harness:
        def __init__(self):
            self.context = SimpleNamespace()  # group_sign_destinations 的替身不看它
            self._sign_lock = asyncio.Lock()
            self.store = SimpleNamespace(
                _resolve_path=lambda: tmp_path / "users.json",
                all_users=self.users,
                list_sign_groups=self.groups,
            )
            self.calls = 0
            self.sent = []
            self.fail = True

        async def _miyoushe_lines_by_user(self):
            return {}

        async def users(self):
            return {"owner": {"bindings": [{"nick_name": "Doctor"}]}}

        async def groups(self):
            return [{"umo": "group-a"}, {"umo": "group-b"}]

        async def _sign_in_user(self, key, user):
            self.calls += 1
            return [(user["bindings"][0], "success")]

        def _sign_line(self, binding, result):
            return "Doctor: signed"

        async def _notify(self, target, text):
            if target == "group-b" and self.fail:
                return False
            self.sent.append(target)
            return True

    for name, method in methods.items():
        if name.startswith("_sign_") or name in {
            "_read_sign_journal",
            "_write_sign_journal",
            "_auto_sign_job",
            "_recover_sign_job",
        }:
            setattr(Harness, name, method)

    async def scenario():
        first = Harness()
        await first._auto_sign_job()
        assert first.calls == 1 and first.sent == ["group-a"]
        second = Harness()
        second.fail = False
        await second._auto_sign_job()
        assert second.calls == 0 and second.sent == ["group-b"]
        await second._auto_sign_job()
        assert second.calls == 0 and second.sent == ["group-b"]

    asyncio.run(scenario())
