"""GachaMixin：从 main.py 拆出的处理函数。"""

from __future__ import annotations

from ..core.constants import (  # noqa: F401
    NO_BINDING_TEXT,
)
from ..core.gacha import GachaError
from ..core.gacha import analyze
from ..core.gacha import current_pool_context
from ..core.gacha import format_record_time
from ..core.skland import SklandError
from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent
from astrbot.api.event import filter
from astrbot.api.message_components import Image
from typing import Any
import re
import time


class GachaMixin:
    async def _gacha_records(self, event: AstrMessageEvent, force: bool = False):
        """Load headhunting records for the caller's primary role.

        Records are served from local storage while the sync is fresh, so
        repeated queries cost nothing. A sync merges the fetched window into
        the stored history rather than replacing it, which lets the history
        grow past what the official endpoint still returns.

        Args:
            event: Incoming message event.
            force: Skip the freshness check and sync now.

        Returns:
            Tuple of records, player data, sync state and an error message.
            Records are empty when an error message is present.
        """
        resolved = await self._resolve_binding(event)
        if not resolved:
            return [], {}, {}, NO_BINDING_TEXT
        user, binding = resolved
        uid = str(binding.get("uid") or "")
        token = str(user.get("token") or "")

        cached = await self._gacha_store.load(uid)
        ttl = max(0, int(self.config.get("gacha_cache_ttl", 21600) or 0))
        fresh = cached["records"] and (time.time() - cached["synced_at"]) < ttl
        if fresh and not force:
            state = {
                "synced_at": cached["synced_at"],
                "stored_total": len(cached["records"]),
                "just_synced": False,
            }
        else:
            try:
                await self._gamedata.ensure()
                fetched = await self._gacha.fetch_records(token, uid)
            except GachaError as exc:
                if cached["records"]:
                    # a failed refresh must not hide the history already held
                    logger.warning("抽卡同步失败，改用本地记录: %s", exc)
                    fetched = []
                else:
                    return [], {}, {}, f"抽卡记录获取失败：{exc}"
            except Exception as exc:  # noqa: BLE001 - surface any chain failure
                logger.error("抽卡记录获取异常: %s", exc)
                if cached["records"]:
                    fetched = []
                else:
                    return [], {}, {}, f"抽卡记录获取失败：{exc}"
            merged = await self._gacha_store.merge(uid, fetched)
            state = {
                "synced_at": merged["synced_at"],
                "stored_total": len(merged["records"]),
                "just_synced": True,
            }
            cached = merged

        try:
            player = await self._player_data(user, binding)
        except SklandError:
            player = {}
        return cached["records"], player, state, None

    @filter.command("ark抽卡分析", alias={"ark抽卡分析同步", "ark抽卡同步"})
    async def show_gacha(self, event: AstrMessageEvent):
        """Show the headhunting analysis card."""
        # CommandFilter only fires on an exact name or a name followed by a
        # space, so "ark抽卡分析同步" needs its own alias; the intent is then read
        # from the message rather than only from the parsed arguments.
        raw = re.sub(r"\s+", "", event.message_str or "")
        force = raw.endswith(("同步", "刷新", "sync")) or any(
            str(arg) in {"同步", "刷新", "sync"} for arg in self._args(event)
        )
        records, player, state, error = await self._gacha_records(event, force=force)
        if error:
            yield event.plain_result(error)
            return
        if not records:
            yield event.plain_result(
                "没有获取到抽卡记录。\n"
                "可能原因：该账号从未在官网同步过抽卡记录，或该角色没有抽卡数据。"
            )
            return
        context = analyze(records, self._gamedata, player.get("charInfoMap") or {})
        context["synced_text"] = format_record_time(state.get("synced_at"))
        context["stored_total"] = state.get("stored_total", len(records))
        context["just_synced"] = state.get("just_synced", False)
        image = await self._render("gacha.html", {"gacha": context})
        if image is None:
            yield event.plain_result(self._gacha_text(context))
            return
        yield event.chain_result([Image.fromFileSystem(str(image))])

    @staticmethod
    def _gacha_text(context: dict[str, Any]) -> str:
        """Build the plain text fallback for the gacha card.

        Args:
            context: Context produced by ``analyze``.

        Returns:
            Multi-line summary text.
        """
        lines = [
            f"总抽数 {context['total']} · 六星 {context['six_total']} "
            f"· 五星 {context['five_total']}",
            f"平均出六 {context['avg_six']} 抽 · 当前保底 {context['pity']} 抽",
        ]
        if context["up_known"]:
            lines.append(f"UP {context['up_hits']} 次 · 歪 {context['off_rate']} 次")
        lines.append(
            "稀有度："
            + "、".join(
                f"{stars}★ {context['counts'][stars]}" for stars in (6, 5, 4, 3)
            )
        )
        for item in context["six_stars"]:
            lines.append(f"{item['name']}（{item['pulls']} 抽，{item['pool_name']}）")
        return "\n".join(lines)

    @filter.command("ark当期抽卡记录")
    async def show_current_gacha_records(self, event: AstrMessageEvent):
        """Render the current banner's pulls as one card."""
        records, player, state, error = await self._gacha_records(event)
        if error:
            yield event.plain_result(error)
            return
        if not records:
            yield event.plain_result("没有获取到抽卡记录。")
            return
        await self._gamedata.ensure()
        context = current_pool_context(
            records,
            self._gamedata,
            player.get("charInfoMap") or {},
        )
        if context is None:
            yield event.plain_result("没有获取到抽卡记录。")
            return
        context["synced"] = format_record_time(state.get("synced_at"))
        image = await self._render("gacha_current.html", {"pool": context})
        if image is None:
            yield event.plain_result(
                f"当期卡池「{context['name']}」共 {context['total']} 抽，"
                f"六星 {context['six']} 次、五星 {context['five']} 次。"
            )
            return
        yield event.chain_result([Image.fromFileSystem(str(image))])
