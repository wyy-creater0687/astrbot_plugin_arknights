"""AstrBot entry point for the Arknights (罗德岛终端) plugin.

This is the only module that touches the AstrBot framework; every protocol
detail lives under ``core/`` so it can be unit tested without the framework.
"""

from __future__ import annotations

import asyncio
import base64
import html as html_module
import io
import json
import random
import re
import sqlite3
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import qrcode
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.date import DateTrigger
from apscheduler.triggers.interval import IntervalTrigger
from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, MessageChain, filter
from astrbot.api.message_components import (
    At,
    AtAll,
    Image,
    Node,
    Nodes,
    Plain,
    Reply,
)
from astrbot.api.star import Context, Star, register
from astrbot.core.pipeline.context_utils import call_handler
from astrbot.core.star.filter.command import CommandFilter
from astrbot.core.star.star_handler import EventType, star_handlers_registry
from astrbot.core.utils.astrbot_path import (
    get_astrbot_data_path,
    get_astrbot_plugin_data_path,
)

from .core import dps_tool
from .core.announce import AnnounceClient, AnnounceError
from .core.cards import build_note_context, build_sanity_context
from .core.daily import (
    build_building_context,
    build_campaign_context,
    build_recruit_context,
    build_rogue_context,
    build_task_context,
)
from .core.feed import DEFAULT_BASE_URL, FeedClient, FeedError, _body_html
from .core.gacha import (
    GachaClient,
    GachaError,
    analyze,
    current_pool_context,
    format_record_time,
)
from .core.gacha_store import GachaStore
from .core.gamedata import GameData
from .core.garrison import (
    MAX_HISTORY,
    GarrisonClient,
    GarrisonError,
    build_context,
    build_maps,
    binding_group_keys,
    build_note_context as build_garrison_note_context,
    current_streak,
    group_sender_keys,
    name_bridge_keys,
    game_bond_rows,
)
from .core.hypergryph import HypergryphClient, HypergryphError
from .core.maa_mirror import MIRROR_PAGE, MAAMirror
from .core.operators import (
    build_operator_context,
    build_roster_context,
    find_operator,
    group_operators,
)
from .core.prts import get_total
from .core.render import Renderer
from .core.sign_picture import render_sign_picture
from .core.skland import SignInResult, SklandClient, SklandError, UserBinding
from .core.store import Store

from .handlers.garrison import GarrisonMixin
from .handlers.bind import BindMixin
from .handlers.announce import AnnounceMixin
from .handlers.gacha import GachaMixin
from .handlers.render import RenderMixin


def _adopt_split_handlers() -> int:
    """把 handlers/* 里注册的处理器挂回插件主模块路径。

    AstrBot 分发处理器前会用 ``star_map[handler_module_path]`` 找所属插件、
    判断插件是否启用；拆分出的模块路径不在 star_map 里，处理器会被整段跳过
    （表现：指令发出去没反应，消息落到 LLM，被回一句「没有这个指令」）。
    这里把路径统一改回主模块，顺便让加载时的实例绑定能覆盖到它们。

    Returns:
        被改写的处理器数量。
    """
    try:
        from astrbot.core.star.star_handler import star_handlers_registry
    except ImportError:  # 单元测试环境没有 astrbot
        return 0
    adopted = 0
    for handler in list(star_handlers_registry.star_handlers_map.values()):
        path = str(getattr(handler, "handler_module_path", "") or "")
        if ".handlers." in path and path.startswith((__package__ or "", __name__.rsplit(".", 1)[0])):
            handler.handler_module_path = __name__
            adopted += 1
    return adopted


ADOPTED_HANDLERS = _adopt_split_handlers()
from .core.constants import (  # noqa: F401
    PLUGIN_NAME,
    PLUGIN_VERSION,
    REPO_SLUG,
    REPO_URL,
    REPO_MIRROR,
    REPO_ZIP,
    GARRISON_SINGLE_PAGE_LIMIT,
    GARRISON_PAGE_SIZE,
    RANK_CACHE_VERSION,
    BOND_RANK_DEFAULT,
    BOND_RANK_MAX,
    BOND_RANK_CACHE_TTL,
    HEALTH_WATCH_MINUTES,
    HEALTH_WATCH_FAILURES,
    QR_TIMEOUT,
    QR_POLL_INTERVAL,
    QR_PROMPT,
    GROUP_QR_WARNING,
    BIND_HINT_GROUP,
    BIND_HINT_PRIVATE,
    NO_BINDING_TEXT,
    WELCOME_TEXT,
    SUYOU_ROSTER_DB,
    AUTH_ERROR_MARKERS,
    RATE_LIMIT_MARKERS,
    _MAX_FALLBACK_IMAGES,
    CMD_PREFIX,
    HELP_TEXT,
    HELP_SECTIONS,
)


@register(PLUGIN_NAME, "Coe", "罗德岛终端", PLUGIN_VERSION)
class ArknightsPlugin(GarrisonMixin, BindMixin, AnnounceMixin, GachaMixin, RenderMixin, Star):
    """Arknights data query and sign-in plugin."""

    def __init__(self, context: Context, config: AstrBotConfig | None = None) -> None:
        """Initialize the plugin.

        Args:
            context: AstrBot plugin context.
            config: Plugin configuration parsed from ``_conf_schema.json``.
        """
        super().__init__(context)
        self.config: dict[str, Any] = config if config is not None else {}
        self.store = Store()
        self.skland = SklandClient()
        self.hypergryph = HypergryphClient()
        self._qr_tasks: set[asyncio.Task[None]] = set()
        self._maa_mirror = MAAMirror()
        try:
            from astrbot.core.pipeline.waking_check.owner_command_policy import (
                PUBLIC_COMMANDS,
            )

            PUBLIC_COMMANDS.setdefault(PLUGIN_NAME, set()).update(
                {"arkmaa", "ark海嗣", "ark区", "ark插件仓库", "连胜榜", "连败榜", "胜率榜", "策略榜"}
            )
        except ImportError:
            pass  # The optional deployment policy is not part of upstream AstrBot.
        self._templates_dir = Path(__file__).parent / "templates"
        self._renderer: Renderer | None = None
        self._base_css: str | None = None
        # uid -> (expiry timestamp, player info payload)
        self._player_cache: dict[str, tuple[float, dict[str, Any]]] = {}
        self._gamedata = GameData(
            Path(get_astrbot_plugin_data_path()) / PLUGIN_NAME / "gamedata"
        )
        self._gacha = GachaClient()
        self._gacha_store = GachaStore()
        self._garrison_best_path = (
            Path(get_astrbot_plugin_data_path()) / PLUGIN_NAME / "garrison_best.json"
        )
        self._garrison_rank_path = (
            Path(get_astrbot_plugin_data_path()) / PLUGIN_NAME / "garrison_rank.json"
        )
        self._welcome_path = (
            Path(get_astrbot_plugin_data_path()) / PLUGIN_NAME / "welcome_seen.json"
        )
        self._announce = AnnounceClient()
        # user_key -> whether a sanity-full notice has already been sent
        self._sanity_notified: dict[str, bool] = {}
        # Health-watchdog state: consecutive bad observations, and whether an
        # alert has already gone out for the current incident.
        self._health_failures = 0
        self._health_alerted = False
        self._sign_lock = asyncio.Lock()
        self._query_locks: dict[str, asyncio.Lock] = {}
        self._credential_cache: dict[tuple[str, str], tuple[float, Any]] = {}
        self._avatar_task: asyncio.Task | None = None
        self._dps_task: asyncio.Task | None = None
        self.scheduler: AsyncIOScheduler | None = None
        self._prts_total: int | None = None

    async def _refresh_prts_total(self) -> None:
        try:
            async with httpx.AsyncClient(timeout=10, follow_redirects=True) as session:
                total, _ = await get_total(
                    Path(get_astrbot_plugin_data_path()) / PLUGIN_NAME, session
                )
            self._prts_total = total
        except Exception:
            pass
        if self._prts_total is None:
            logger.warning(
                "PRTS total unavailable without cache; using Skland operator total"
            )

    async def initialize(self) -> None:
        """Start the automatic sign-in and sanity polling jobs."""
        await self._refresh_prts_total()
        self._dps_task = asyncio.create_task(self._warm_dps_cache())
        self._renderer = Renderer(
            self._templates_dir,
            Path(get_astrbot_plugin_data_path()) / PLUGIN_NAME / "render_cache",
            proxy_url=str(self.config.get("asset_proxy_url") or ""),
            max_concurrent=self._render_concurrency(),
        )
        # Launch Chromium during startup so the first card does not pay for it.
        self._render_warm_task = asyncio.create_task(self._renderer.start())
        logger.info("[dispatch] 已挂回 %d 个拆分处理器", ADOPTED_HANDLERS)
        # 排名缓存分层刷新：每 5 分钟后台补几行，指令本身就不再等全量采集。
        self._rank_topup_task = asyncio.create_task(self._garrison_rank_topup())
        self._mys_notice_task = asyncio.create_task(self._notify_mys_compat())
        self._pending_sign_task = asyncio.create_task(self._flush_pending_sign_pushes())
        # Prewarming every bound account is expensive on a 2C2G VPS: it walks
        # all bindings and requests every avatar at once.  Load avatars on demand
        # unless the operator explicitly opts in.
        if bool(self.config.get("avatar_prewarm", False)):
            self._avatar_task = asyncio.create_task(
                self._renderer.prewarm_avatars(self.store, self.skland)
            )
        # The self-hosted source is preferred; the website source stays as the
        # fallback and is also what `feed_source: official` selects outright.
        self._feed = FeedClient(
            base_url=str(self.config.get("feed_base_url") or DEFAULT_BASE_URL),
            api_key=str(self.config.get("feed_api_key") or ""),
        )
        hour, minute = self._parse_sign_time(self.config.get("sign_time", "00:05"))
        minutes = max(10, int(self.config.get("sanity_poll_interval", 20) or 20))
        try:
            self.scheduler = AsyncIOScheduler(timezone="Asia/Shanghai")
            self.scheduler.add_job(
                self._refresh_prts_total,
                IntervalTrigger(hours=24),
                id="arknights_prts_total",
                replace_existing=True,
                misfire_grace_time=3600,
            )
            self.scheduler.add_job(
                self._auto_sign_job,
                CronTrigger(hour=hour, minute=minute),
                id="arknights_auto_sign",
                replace_existing=True,
                # A stall around 00:05 must not cost the whole day's sign-in.
                misfire_grace_time=3600,
            )
            self.scheduler.add_job(
                self._sanity_poll_job,
                IntervalTrigger(minutes=minutes),
                id="arknights_sanity_poll",
                replace_existing=True,
                misfire_grace_time=300,
            )
            announce_minutes = max(
                15, int(self.config.get("announce_poll_interval", 30) or 30)
            )
            self.scheduler.add_job(
                self._announce_poll_job,
                IntervalTrigger(minutes=announce_minutes),
                id="arknights_announce_poll",
                replace_existing=True,
                # Rendering blocks the same event loop for seconds; without this
                # the poll is skipped and the push slips a whole interval.
                misfire_grace_time=300,
            )
            self.scheduler.add_job(
                self._health_watch_job,
                IntervalTrigger(minutes=HEALTH_WATCH_MINUTES),
                id="arknights_health_watch",
                replace_existing=True,
                misfire_grace_time=300,
            )
            self.scheduler.add_job(
                self._recover_sign_job,
                DateTrigger(
                    run_date=datetime.now(ZoneInfo("Asia/Shanghai"))
                    + timedelta(seconds=15)
                ),
                id="arknights_sign_startup_recovery",
                replace_existing=True,
                # 开机补偿只跑一次，错过就永远不补；默认 1 秒宽限太苛刻。
                misfire_grace_time=300,
            )
            self.scheduler.add_job(
                self._recover_sign_job,
                IntervalTrigger(minutes=15),
                id="arknights_sign_delivery_recovery",
                replace_existing=True,
                max_instances=1,
                coalesce=True,
                misfire_grace_time=300,
            )
            self.scheduler.start()
            test_request = self._sign_journal_path().with_name("sign_picture_test.json")
            if test_request.exists():
                test_data = json.loads(test_request.read_text(encoding="utf-8"))
                picture = render_sign_picture(
                    test_data["title"], test_data["lines"], test_request.parent
                )
                if await self._notify(
                    test_data["umo"],
                    "签到图片测试（使用已有签到记录，不重复执行签到）",
                    image=picture,
                ):
                    test_request.unlink()
                    logger.info("Sign picture private test delivered")
            group_test_request = self._sign_journal_path().with_name(
                "group_sign_test_request.json"
            )
            if group_test_request.exists():
                processing = group_test_request.with_suffix(".processing")
                group_test_request.replace(processing)
                test = json.loads(processing.read_text(encoding="utf-8"))
                from .core.sign_groups import group_sign_destinations

                test_day = str(test["day"])
                test_records = (
                    self._read_sign_journal().get(test_day, {}).get("users", {})
                )
                test_users = await self.store.all_users()
                test_groups = await self.store.list_sign_groups()
                if test.get("only_groups"):
                    test_groups = [
                        g
                        for g in test_groups
                        if str(g.get("group_id")) in test["only_groups"]
                    ]
                diagnostics = []
                test_destinations = await group_sign_destinations(
                    self.context,
                    test_users,
                    test_records,
                    test_groups,
                    "森空岛签到记录 · " + test_day,
                    diagnostics=diagnostics,
                )
                receipt = {
                    "id": test["id"],
                    "day": test_day,
                    "subscribed_groups": len(test_groups),
                    "eligible_groups": len(test_destinations),
                    "sent": [],
                    "failed": [],
                    "diagnostics": diagnostics,
                }
                receipt_path = processing.with_name("group_sign_test_result.json")
                receipt_path.write_text(json.dumps(receipt), encoding="utf-8")
                for target, report in [] if test.get("dry_run") else test_destinations:
                    title, _, body = report.partition("\n")
                    try:
                        picture = render_sign_picture(
                            title, body.splitlines(), self._sign_journal_path().parent
                        )
                        accepted = await self._notify(target, "", image=picture)
                    except Exception:
                        accepted = False
                    receipt["sent" if accepted else "failed"].append(target)
                    receipt_path.write_text(json.dumps(receipt), encoding="utf-8")
                processing.unlink()
            logger.info(
                "罗德岛终端定时任务已启动：签到 %02d:%02d，理智轮询每 %d 分钟，公告轮询每 %d 分钟",
                hour,
                minute,
                minutes,
                announce_minutes,
            )
        except Exception as exc:  # noqa: BLE001 - scheduling must not block loading
            logger.error("启动定时任务失败: %s", exc)
            self.scheduler = None

    @staticmethod
    def _parse_sign_time(raw: Any) -> tuple[int, int]:
        """Parse the configured ``HH:MM`` sign-in time.

        Args:
            raw: Configured value.

        Returns:
            Tuple of ``(hour, minute)``, falling back to ``(0, 5)`` when invalid.
        """
        try:
            hour_text, _, minute_text = str(raw or "").partition(":")
            hour, minute = int(hour_text), int(minute_text)
        except (TypeError, ValueError):
            return 0, 5
        if 0 <= hour <= 23 and 0 <= minute <= 59:
            return hour, minute
        return 0, 5

    async def terminate(self) -> None:
        """Release network resources and cancel background tasks."""
        if self._avatar_task is not None:
            self._avatar_task.cancel()
            await asyncio.gather(self._avatar_task, return_exceptions=True)
            self._avatar_task = None
        if self._dps_task is not None:
            self._dps_task.cancel()
            await asyncio.gather(self._dps_task, return_exceptions=True)
            self._dps_task = None
        topup = getattr(self, "_rank_topup_task", None)
        if topup is not None:
            topup.cancel()
            await asyncio.gather(topup, return_exceptions=True)
            self._rank_topup_task = None
        if self.scheduler is not None:
            try:
                self.scheduler.shutdown(wait=False)
            except Exception as exc:  # noqa: BLE001 - shutdown must not raise
                logger.debug("关闭定时任务失败: %s", exc)
            self.scheduler = None
        for task in list(self._qr_tasks):
            task.cancel()
        self._qr_tasks.clear()
        if self._renderer is not None:
            await self._renderer.close()
            self._renderer = None
        await self.skland.close()
        await self.hypergryph.close()
        await self._gamedata.close()
        await self._gacha.close()
        await self._announce.close()
        await self._feed.close()

    async def _warm_dps_cache(self) -> None:
        """Refresh expired DPS data without blocking plugin initialization."""
        try:
            await dps_tool.load_rows()
        except Exception as exc:
            logger.warning("[ark-dps] Startup refresh failed: %s", exc)

    @filter.llm_tool(name="ark_dps")
    async def ark_dps(self, event: AstrMessageEvent, 干员: str, 技能: str = ""):
        """查询明日方舟干员技能的 DPS、总伤和榜单排名。

        Args:
            干员(string): 干员名，可用简称。
            技能(string): 可选，技能序号(1/2/3)或技能名片段。
        """
        image, text, title = await self._dps_card(干员, 技能)
        if image is None:
            return text
        try:
            await event.send(event.chain_result([Image.fromFileSystem(str(image))]))
        except Exception as exc:
            logger.warning("[ark-dps] Image delivery failed: %s", exc)
            return text
        return f"已把 DPS 卡发出去（{title}）"

    @filter.command("arkdps")
    async def show_dps(self, event: AstrMessageEvent, 干员: str = "", 技能: str = ""):
        """Show a DPS card or a text candidate list."""
        image, text, _ = await self._dps_card(干员, 技能)
        if image is None:
            yield event.plain_result(text)
        else:
            yield event.chain_result([Image.fromFileSystem(str(image))])

    @filter.regex(r"^arkdps\S")
    async def show_dps_compact(self, event: AstrMessageEvent):
        """Handle the no-space form such as ``/arkdps新约能天使3技能``.

        AstrBot's command filter only matches a command name followed by a
        space, so the glued chat form would otherwise fall through to the LLM
        and get a spoken reply next to the card. This handler keeps it
        image-only.
        """
        if not event.is_at_or_wake_command:
            return
        text = event.get_message_str().strip()[len("arkdps") :].strip()
        image, fallback, _ = await self._dps_card(text, compact=True)
        if image is None:
            yield event.plain_result(fallback)
        else:
            yield event.chain_result([Image.fromFileSystem(str(image))])

    @staticmethod
    def _dps_name_parts(name: str) -> tuple[str, str]:
        """Split a ranking row name into operator and skill label.

        Args:
            name: Row name such as ``新约能天使3使命必达``.

        Returns:
            Operator name and a display label such as ``3技能「使命必达」``.
        """
        parts = re.fullmatch(r"(.*?)([123])(.*)", name)
        if not parts:
            return name, ""
        operator, number, skill = parts.groups()
        return operator, f"{number}技能「{skill}」" if skill else f"{number}技能"

    async def _dps_notice(
        self,
        title: str,
        message: str,
        *,
        hint: str = "",
        stale: bool = False,
        updated: str = "",
        fallback: str = "",
    ):
        """Render a DPS notice card, keeping the plain-text fallback.

        Args:
            title: Headline shown on the card.
            message: Explanatory sentence.
            hint: Command hint under the panel.
            stale: Whether the data came from an expired cache.
            updated: Data timestamp shown in the footer.
            fallback: Plain text used when rendering is unavailable.

        Returns:
            Image path (``None`` when rendering fails), text fallback and title.
        """
        text = fallback or "\n".join(part for part in (message, hint) if part)
        try:
            image = await asyncio.wait_for(
                self._render(
                    "dps_notice.html",
                    {
                        "title": title,
                        "message": message,
                        "hint": hint,
                        "stale": stale,
                        "updated": updated,
                    },
                ),
                timeout=25,
            )
        except Exception as exc:
            logger.warning("[ark-dps] Notice rendering failed: %s", exc)
            image = None
        return image, text, title

    async def _dps_skills(
        self,
        operator: str,
        candidates: list[dict[str, str]],
        rows: list[dict[str, str]],
        *,
        stale: bool = False,
        updated: str = "",
        fallback: str = "",
    ):
        """Render the per-skill comparison card for an operator-only query.

        Args:
            operator: Operator text the user typed.
            candidates: Every matching row, already ordered by DPS rank.
            rows: Full ranking rows, used for total damage ranking.
            stale: Whether the data came from an expired cache.
            updated: Data timestamp shown in the footer.
            fallback: Plain text used when rendering is unavailable.

        Returns:
            Image path (``None`` when rendering fails), text fallback and title.
        """
        operator = operator.strip()
        rank_map = dps_tool.total_damage_ranks(rows)

        def skill_sort_key(candidate: dict[str, str]) -> tuple[bool, str, int]:
            name, _ = self._dps_name_parts(candidate["干员"])
            match = re.fullmatch(r"(.*?)([123])(.*)", candidate["干员"])
            number = int(match.group(2)) if match else 0
            return (name != operator, name, number)

        shown = sorted(candidates, key=skill_sort_key)[:6]
        eligible = [
            int(candidate["DPS排名"])
            for candidate in shown
            if candidate["DPS排名"].isdigit()
        ]
        best_rank = min(eligible) if eligible else None
        skills = []
        for candidate in shown:
            name, skill_label = self._dps_name_parts(candidate["干员"])
            label = skill_label if name == operator else f"{name} · {skill_label}"
            total_text, total_rank = rank_map.get(candidate["干员"], ("不适用", "—"))
            if total_rank == "—":
                total_rank_number, total_rank_total = "—", ""
            else:
                total_rank_number, total_rank_total = total_rank.split(" / ")
            skills.append(
                {
                    "label": label,
                    "best": candidate["DPS排名"].isdigit()
                    and int(candidate["DPS排名"]) == best_rank,
                    "dps": candidate["DPS"],
                    "dps_rank": candidate["DPS排名"],
                    "dps_rank_total": len(rows),
                    "total": total_text,
                    "total_rank": total_rank_number,
                    "total_rank_total": total_rank_total,
                    "detail": " / ".join(
                        f"{key} {candidate[key]}"
                        for key in ("持续", "初动", "回转", "部署费用", "职业")
                        if candidate.get(key)
                    ),
                }
            )
        payload = {
            "title": operator,
            "count": len(candidates),
            "shown": len(shown),
            "truncated": len(candidates) > len(shown),
            "skills": skills,
            "stale": stale,
            "updated": updated,
        }
        try:
            image = await asyncio.wait_for(
                self._render("dps_skills.html", payload),
                timeout=45,
            )
        except Exception as exc:
            logger.warning("[ark-dps] Skills rendering failed: %s", exc)
            image = None
        return image, fallback, f"{operator} · 技能对比"

    async def _dps_card(self, operator: str, skill: str = "", compact: bool = False):
        """Resolve a query and render its unique result.

        Args:
            operator: Operator name or fragment.
            skill: Optional skill number or name fragment.
            compact: Treat ``operator`` as the no-space chat form and split it
                against the ranking rows.

        Returns:
            Image path, fallback text and resolved title.
        """
        if not operator.strip():
            return await self._dps_notice(
                "缺少干员名",
                "用法：/arkdps <干员> [技能序号或技能名片段]",
                hint="例：arkdps 新约能天使 3",
            )
        try:
            data = await asyncio.wait_for(dps_tool.load_rows(), timeout=65)
            rows = data["rows"]
            if compact:
                result = dps_tool.query_compact(rows, operator)
            else:
                result = dps_tool.query(rows, operator, skill)
                if not result["candidates"] and not skill:
                    result = dps_tool.query_compact(rows, operator)
            stale = "（站点刷新失败，以下使用过期缓存）\n" if data["stale"] else ""
            updated = datetime.fromtimestamp(data["fetched_at"]).strftime(
                "%Y-%m-%d %H:%M"
            )
            if not result["candidates"]:
                text = (
                    stale
                    + f"没在 ark-dps 榜上找到「{operator}」，请检查干员名和技能。"
                )
                return await self._dps_notice(
                    "未找到干员",
                    f"没在 ark-dps 榜上找到「{operator}」，请检查干员名和技能。",
                    hint="可以先只输入干员名，看看它有哪些技能上过榜。",
                    stale=data["stale"],
                    updated=updated,
                    fallback=text,
                )
            if result["matched"] is None:
                text = (
                    stale
                    + "找到多个候选，请指定完整干员名和技能：\n"
                    + "\n".join(
                        f"{r['干员']}：DPS {r['DPS']} / 排名 {r['DPS排名']} / {len(rows)}"
                        for r in result["candidates"][:6]
                    )
                )
                return await self._dps_skills(
                    operator,
                    result["candidates"],
                    rows,
                    stale=data["stale"],
                    updated=updated,
                    fallback=text,
                )
            row = result["matched"]
            name, skill_label = self._dps_name_parts(row["干员"])
            title = f"{name} · {skill_label}"
            total_text, total_rank = dps_tool.total_damage_ranks(rows).get(
                row["干员"], (row["总伤"], "—")
            )
            text = (
                stale
                + title
                + "\n"
                + " / ".join(f"{key} {row[key]}" for key in dps_tool.COLUMNS[1:])
                + f" / 共 {len(rows)} 条"
            )
            try:
                image = await asyncio.wait_for(
                    self._render(
                        "dps.html",
                        {
                            "dps": row,
                            "title": title,
                            "total": len(rows),
                            "total_text": total_text,
                            "total_rank": total_rank,
                            "updated": updated,
                            "stale": data["stale"],
                        },
                    ),
                    timeout=45,
                )
            except Exception as exc:
                logger.warning("[ark-dps] Card rendering failed: %s", exc)
                image = None
            return image, text, title
        except Exception as exc:
            logger.warning("[ark-dps] Query failed: %s", exc)
            return await self._dps_notice(
                "查询失败",
                "查 DPS 的站点现在连不上，稍后再试。",
                hint="恢复后会重新抓取，过期缓存最多保留 12 小时。",
                fallback="查 DPS 的站点现在连不上，稍后再试。",
            )

    # ── helpers ───────────────────────────────────────────────────────────

    def _secretary_mode(self) -> str:
        """Map the configured assistant-artwork label to an asset mode.

        Returns:
            One of the ``secretary_portrait`` mode strings.
        """
        mapping = {
            "精一立绘": "elite1",
            "精二立绘": "elite2",
            "当前时装": "skin",
            "随机图池": "random",
        }
        return mapping.get(str(self.config.get("secretary_art") or ""), "elite1")


    @staticmethod
    def _args(event: AstrMessageEvent) -> list[str]:
        """Return the arguments that follow the command name.

        Args:
            event: Incoming message event.

        Returns:
            Whitespace separated argument tokens, excluding the command itself.
        """
        tokens = (event.message_str or "").strip().split()
        return tokens[1:] if len(tokens) > 1 else []


    async def _flush_pending_sign_pushes(self) -> None:
        """一次性补发签到图：读 pending_sign_push.json 里的 user_key 列表，发完删文件。"""
        path = Path(get_astrbot_plugin_data_path()) / PLUGIN_NAME / "pending_sign_push.json"
        if not path.exists():
            return
        await asyncio.sleep(20)
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            keys = raw.get("users") if isinstance(raw, dict) else raw
            keys = [str(k) for k in (keys or [])]
            users = await self.store.all_users()
            journal = self._read_sign_journal()
            day = datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()
            rec = (journal.get(day) or {})
            lines_by_user = rec.get("users") or {}
            mys_by_user = await self._miyoushe_lines_by_user()
            sent = []
            for key in keys:
                user = users.get(key)
                if not user:
                    continue
                lines = list(lines_by_user.get(key) or [])
                target = self._private_umo(key, user)
                mys = mys_by_user.get(target, [])
                merged = lines + mys
                await self._notify_daily_sign(key, user, day, merged)
                if mys and target:
                    await self._notify_mys_hint_once(target)
                sent.append(key)
            path.unlink(missing_ok=True)
            logger.info("[补发] 签到图已补发: %s", sent)
        except Exception:  # noqa: BLE001
            logger.warning("[补发] 签到图补发失败", exc_info=True)

    async def _notify_mys_hint_once(self, target: str) -> bool:
        """私聊发「已兼容米游社签到」提示：每个用户只发一次，成功后才记下来。"""
        if not target:
            return False
        flag = Path(get_astrbot_plugin_data_path()) / PLUGIN_NAME / "mys_user_notice.json"
        try:
            data = json.loads(flag.read_text(encoding="utf-8")) if flag.exists() else {}
            sent_targets = set(str(x) for x in (data.get("targets") or []))
        except Exception:  # noqa: BLE001
            sent_targets = set()
        if target in sent_targets:
            return False
        ok = await self._notify(
            target,
            "已兼容米游社签到：私聊机器人发 /mys绑定 扫码登录，"
            "之后每天与森空岛同一轮自动签到；"
            "扫码时页面显示「原神」不用担心，那是米哈游通行证统一登录，原神 / 星穹铁道 / 绝区零 都能签；"
            "若没有米游社请忽略此消息。",
        )
        if ok:
            sent_targets.add(target)
            try:
                flag.parent.mkdir(parents=True, exist_ok=True)
                flag.write_text(
                    json.dumps({"targets": sorted(sent_targets)}, ensure_ascii=False),
                    encoding="utf-8",
                )
            except Exception:  # noqa: BLE001 - 记录失败只影响下次是否重发
                logger.warning("[mys] 私聊提示记录写入失败", exc_info=True)
        return ok

    async def _notify_mys_compat(self) -> None:
        """启动后给已订阅签到的群发一次「米游社签到已兼容」提示。"""
        flag = Path(get_astrbot_plugin_data_path()) / PLUGIN_NAME / "mys_compat_notice.json"
        try:
            if flag.exists():
                return
            await asyncio.sleep(20)  # 等各适配器连接稳定
            try:
                groups = await self.store.list_sign_groups()
            except Exception:  # noqa: BLE001
                groups = []
            umos = [str(g.get("umo") or "") for g in groups if g.get("umo")]
            if not umos:
                return
            text = (
                "📣 群签到推送已开启\n"
                "私聊机器人发 /mys绑定 扫码登录米游社（会出二维码），之后每天 0 点左右自动签到\n"
                "已兼容米游社签到"
            )
            sent = 0
            for umo in umos:
                if await self._notify(umo, text):
                    sent += 1
                await asyncio.sleep(1.5)
            logger.info("[mys] 兼容提示已发送 %d/%d 个群", sent, len(umos))
            if sent:
                flag.parent.mkdir(parents=True, exist_ok=True)
                flag.write_text(
                    json.dumps({"sent": sent, "targets": umos, "at": datetime.now().isoformat()}, ensure_ascii=False),
                    encoding="utf-8",
                )
        except Exception:  # noqa: BLE001 - 通知失败不影响主流程
            logger.warning("[mys] 兼容提示发送失败", exc_info=True)

    async def _notify(
        self,
        umo: str,
        text: str,
        image: Path | str | None = None,
        mention: str | None = None,
    ) -> bool:
        """Send a message to a session outside the current event flow.

        Args:
            umo: Unified message origin of the target session.
            text: Message text.
            image: Optional image appended after the text; a ``str`` is a remote
                URL, otherwise a local file path.
            mention: Platform user id to @ before the text. Only meaningful in a
                group session; callers decide whether to pass it.
        """
        chain: list[Any] = []
        if mention:
            chain.append(At(qq=mention))
        chain.append(Plain(text))
        try:
            if image is not None:
                try:
                    chain.append(
                        Image.fromURL(image)
                        if isinstance(image, str)
                        else Image.fromFileSystem(str(image))
                    )
                except Exception as exc:  # noqa: BLE001 - drop the image, keep the text
                    logger.warning("图片构造失败，仅发送文本 (%s): %s", umo, exc)
            sent = await self.context.send_message(umo, MessageChain(chain))
            return sent is not False
        except Exception as exc:  # noqa: BLE001 - never let delivery break a job
            logger.warning("发送消息失败 (%s): %s", umo, exc)
            return False

    def _roster_qq(self, openid: str) -> str:
        """Map a Sūyóu openid to its migrated QQ number when available."""
        if not openid or not SUYOU_ROSTER_DB.exists():
            return ""
        try:
            con = sqlite3.connect(SUYOU_ROSTER_DB)
            try:
                row = con.execute(
                    "select qq from persons where openid=? and status='bound' limit 1",
                    (str(openid),),
                ).fetchone()
            finally:
                con.close()
        except sqlite3.Error:
            return ""
        return str(row[0]) if row and row[0] else ""

    def _roster_openid(self, qq: str) -> str:
        """Map a migrated QQ number to its Sūyóu openid when available."""
        if not qq or not SUYOU_ROSTER_DB.exists():
            return ""
        try:
            con = sqlite3.connect(SUYOU_ROSTER_DB)
            try:
                row = con.execute(
                    "select openid from persons where qq=? and status='bound' limit 1",
                    (str(qq),),
                ).fetchone()
            finally:
                con.close()
        except sqlite3.Error:
            return ""
        return str(row[0]) if row and row[0] else ""


    def _load_welcome_seen(self) -> set[str]:
        """Load the set of private chats already greeted."""
        try:
            raw = json.loads(self._welcome_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return set()
        return {str(item) for item in raw if item} if isinstance(raw, list) else set()

    def _save_welcome_seen(self, seen: set[str]) -> None:
        """Persist the greeted private-chat keys."""
        try:
            self._welcome_path.parent.mkdir(parents=True, exist_ok=True)
            self._welcome_path.write_text(
                json.dumps(sorted(seen), ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except OSError:
            logger.warning("Failed to save welcome state", exc_info=True)

    @filter.event_message_type(filter.EventMessageType.PRIVATE_MESSAGE)
    async def private_welcome(self, event: AstrMessageEvent):
        """Greet a new private chat with a binding QR and daily sign-in hint."""
        if not event.is_private_chat():
            return
        raw = (event.get_message_str() or "").strip()
        command = raw.lstrip("/!！.。,，、").strip()
        if command.startswith(("ark", "bind", "whoami", "unbind")):
            return
        platform = str(getattr(event, "get_platform_name", lambda: "")() or "")
        key = f"{platform}:{event.get_sender_id()}"
        seen = self._load_welcome_seen()
        if key in seen:
            return
        seen.add(key)
        self._save_welcome_seen(seen)

        resolved = await self._resolve_binding(event)
        yield event.plain_result(
            WELCOME_TEXT
            if not resolved
            else "欢迎回来。每天发送 `/ark签到` 即可签到，发送 `/ark订阅签到` 可开启群内签到通知。"
        )
        if not resolved:
            async for result in self.bind_by_qr(event):
                yield result
        event.stop_event()


    # ── account commands ──────────────────────────────────────────────────

    @filter.on_decorating_result()
    async def strip_image_mentions(self, event: AstrMessageEvent) -> None:
        """Keep image replies image-only, dropping @ and caption text."""
        result = event.get_result()
        if not result or not result.chain:
            return
        if any(isinstance(component, Image) for component in result.chain):
            result.chain = [
                component
                for component in result.chain
                if isinstance(component, Image)
            ]

    @filter.command("ark帮助")
    async def show_help(self, event: AstrMessageEvent):
        """Show the plugin command overview as a card."""
        image = await self._render("help.html", {"sections": HELP_SECTIONS})
        if image is None:
            yield event.plain_result(HELP_TEXT)
            return
        yield event.chain_result([Image.fromFileSystem(str(image))])

    @filter.command("arkmaa")
    async def maa_download(self, event: AstrMessageEvent):
        """Return the mirror site's current stable full Windows x64 package."""
        try:
            info = await self._maa_mirror.latest(
                str(self.config.get("asset_proxy_url") or "")
            )
            text = f"MAA {info['version']} · Windows x64 稳定版\n{info['filename']}\n镜像下载：{info['url']}\n来源：{MIRROR_PAGE}"
            if info.get("sha256"):
                text += "\nSHA256：" + info["sha256"]
        except Exception as exc:
            logger.warning("MAA mirror lookup failed: %s", type(exc).__name__)
            text = "暂时无法取得最新下载直链，请打开镜像页面查看：\n" + MIRROR_PAGE
        yield event.plain_result(text)

    @filter.command("ark海嗣")
    async def seaborn_gif(self, event: AstrMessageEvent):
        """Send one of the two bundled original animated GIFs at random."""
        folder = Path(__file__).parent / "assets" / "seaborn"
        files = [
            path
            for path in (folder / "blue.gif", folder / "gray.gif")
            if path.is_file()
        ]
        if not files:
            yield event.plain_result("海嗣动图素材暂时不可用。")
            return
        yield event.image_result(str(random.choice(files)))

    @filter.command("ark区", alias={"ark锁区", "ark赛博锁区"})
    async def lock_zone_meme(self, event: AstrMessageEvent):
        """Send the two bundled 赛博锁区 stickers."""
        folder = Path(__file__).parent / "assets" / "qu"
        # 静态图与动图都收：把 QQ 里的原表情（gif / png / webp）丢进这个目录即可。
        files = sorted(
            path
            for path in folder.iterdir()
            if path.is_file() and path.suffix.lower() in {".png", ".gif", ".webp", ".apng"}
        )
        if not files:
            yield event.plain_result("锁区表情包暂时不可用。")
            return
        yield event.chain_result(
            [Image.fromFileSystem(str(path)) for path in files]
        )

    @filter.command("ark插件仓库")
    async def repo_link(self, event: AstrMessageEvent):
        """Return the plugin repository with mainland-friendly mirror nodes."""
        yield event.plain_result(
            f"罗德岛终端 · 插件仓库（v{PLUGIN_VERSION}）\n"
            f"GitHub 直连：{REPO_URL}\n"
            f"镜像节点：{REPO_MIRROR}\n"
            f"源码包直链：{REPO_ZIP}\n"
            "本插件纯公益，禁止售卖；任何收费代装、收费代挂都不是本人。"
        )


    async def _recall(self, event: AstrMessageEvent, message_id: int | None) -> None:
        """Best effort recall of a previously sent message.

        Args:
            event: Message event that carries the platform client.
            message_id: Platform message id; ignored when ``None``.
        """
        if not message_id or event.get_platform_name() != "aiocqhttp":
            return
        try:
            await event.bot.delete_msg(message_id=message_id)
        except Exception as exc:  # noqa: BLE001 - recall is best effort
            logger.debug("撤回消息失败 (%s): %s", message_id, exc)


    @staticmethod
    def _parse_index(raw: str) -> int | None:
        """Parse a 1-based index supplied by the user.

        Args:
            raw: Raw argument text.

        Returns:
            Zero-based index, or ``None`` when the input is not a positive int.
        """
        try:
            value = int(str(raw).strip())
        except (TypeError, ValueError):
            return None
        return value - 1 if value >= 1 else None

    # ── data queries ──────────────────────────────────────────────────────

    async def _player_data(self, user, binding, *, include_rogue=False):
        uid = str(binding.get("uid") or "")
        locks = getattr(self, "_query_locks", None)
        if locks is None:
            self._query_locks = locks = {}
        async with locks.setdefault(uid, asyncio.Lock()):
            started = time.monotonic()
            data = await self._player_data_uncached(
                user, binding, include_rogue=include_rogue
            )
            logger.info(
                "[QueryTiming] player query completed in %.2fs",
                time.monotonic() - started,
            )
            return data

    async def _player_data_uncached(
        self,
        user: dict[str, Any],
        binding: dict[str, Any],
        *,
        include_rogue: bool = False,
    ) -> dict[str, Any]:
        """Fetch the in-game snapshot for a role, reusing a short lived cache.

        Args:
            user: Stored user record holding the passport token.
            binding: Binding entry identifying the role.

        Returns:
            The ``data`` section of the player info response.

        Raises:
            SklandError: When the credential is rejected or the request fails.
        """
        uid = str(binding.get("uid") or "")
        ttl = int(self.config.get("data_ttl", 300) or 300)
        now = time.time()
        cached = self._player_cache.get(uid)
        if (
            cached
            and cached[0] > now
            and (not include_rogue or "rogueCareerMap" in cached[1])
        ):
            return cached[1]
        credentials = getattr(self, "_credential_cache", None)
        if credentials is None:
            self._credential_cache = credentials = {}
        token = str(user.get("token") or "")
        credential_key = (uid, token)
        stored_credential = credentials.get(credential_key)
        if stored_credential and stored_credential[0] > now:
            cred = stored_credential[1]
        else:
            cred = await self.skland.get_credential(
                await self.skland.get_authorization(token)
            )
            if len(credentials) > 100:
                credentials.clear()
            credentials[credential_key] = (now + 600, cred)
        data = (
            dict(cached[1])
            if cached and cached[0] > now
            else await self.skland.get_player_info(cred, uid)
        )
        if include_rogue:
            topic_ids = list(
                dict.fromkeys(
                    str(record.get("rogueId"))
                    for record in (data.get("rogue") or {}).get("records") or []
                    if record.get("rogueId")
                )
            )
            careers = {}
            for offset in range(0, len(topic_ids), 3):
                batch = topic_ids[offset : offset + 3]
                results = await asyncio.gather(
                    *(
                        self.skland.get_rogue_info(cred, uid, topic_id)
                        for topic_id in batch
                    ),
                    return_exceptions=True,
                )
                for topic_id, result in zip(batch, results, strict=True):
                    node = None
                    if isinstance(result, dict):
                        career = result.get("career") or {}
                        value = career.get("node")
                        if (
                            isinstance(value, int)
                            and not isinstance(value, bool)
                            and value >= 0
                        ):
                            if value > 0 or result.get("all") is not None:
                                node = value
                    else:
                        logger.warning(
                            "Rogue career request failed for %s: %s",
                            topic_id,
                            type(result).__name__,
                        )
                    history = (
                        (result.get("history") or {})
                        if isinstance(result, dict)
                        else {}
                    )
                    scores = [
                        score
                        for score in [
                            history.get("score"),
                            *(
                                run.get("score")
                                for run in history.get("records") or []
                                if isinstance(run, dict)
                            ),
                        ]
                        if isinstance(score, int)
                        and not isinstance(score, bool)
                        and score >= 0
                    ]
                    bp_level = history.get("bpLevel")
                    careers[topic_id] = {
                        "node": node,
                        "clearInfo": (
                            (result.get("career") or {}).get("clearInfo") or {}
                        )
                        if isinstance(result, dict)
                        else {},
                        "best_score": max(scores) if scores else None,
                        "bp_level": (
                            bp_level
                            if isinstance(bp_level, int)
                            and not isinstance(bp_level, bool)
                            and bp_level >= 0
                            else None
                        ),
                        # Keep the history block: mode/modeGrade carry the
                        # highest cleared difficulty shown on the card.
                        "history": history,
                    }
            data["rogueCareerMap"] = careers
        self._player_cache[uid] = (now + ttl, data)
        return data

    async def _report_query_error(self, event: AstrMessageEvent, exc: Exception) -> str:
        """Turn a query failure into a user facing message.

        An expired credential is treated as a terminal state: the binding is
        removed so the user is asked to re-authenticate instead of hitting the
        same error forever.

        Args:
            event: Incoming message event identifying the caller.
            exc: The raised error.

        Returns:
            Message text to send back.
        """
        text = str(exc)
        if any(marker in text for marker in AUTH_ERROR_MARKERS):
            # Skland can return auth-like text for transient risk control or
            # rate limiting. Never delete the binding automatically; the user
            # can re-run `/ark绑定` if the credential is really dead.
            logger.warning("Credential rejected (%s); keeping binding", text[:200])
            return (
                "森空岛拒绝了这次请求（可能是临时风控/限流）。"
                "绑定不会被自动清除，请稍后重试；"
                "如果一直失败，再发送 `/ark绑定` 重新扫码。"
            )
        if any(marker.lower() in text.lower() for marker in RATE_LIMIT_MARKERS):
            # 网关限流：退避重试已经在客户端做过一次，到这里说明还没缓过来。
            logger.warning("Rate limited (%s); keeping binding", text[:120])
            return (
                "森空岛这会儿在限流（临时风控），请求被挡回来了。\n"
                "绑定和记录都没动，过一两分钟再发一次就行；"
                "刚连着发过排名/便签的时候最容易触发。"
            )
        logger.warning("Query failed: %s", text[:200])
        return f"查询失败：{text}"

    @filter.command("ark便签")
    async def show_note(self, event: AstrMessageEvent):
        """Show the account overview card."""
        resolved = await self._resolve_binding(event)
        if not resolved:
            yield event.plain_result(NO_BINDING_TEXT)
            return
        user, binding = resolved
        try:
            data = await self._player_data(user, binding)
        except SklandError as exc:
            yield event.plain_result(await self._report_query_error(event, exc))
            return
        note = build_note_context(
            data,
            secretary_mode=self._secretary_mode(),
            binding_uid=binding.get("uid"),
            total_override=self._prts_total,
        )
        image = await self._render("note.html", {"note": note})
        if image is None:
            yield event.plain_result(self._note_text(note))
            return
        yield event.chain_result([Image.fromFileSystem(str(image))])

    @staticmethod
    def _note_text(note: dict[str, Any]) -> str:
        """Build the plain text fallback for the note card.

        Args:
            note: Context produced by ``build_note_context``.

        Returns:
            Multi-line summary text.
        """
        return "\n".join(
            [
                f"{note['nickname'] or '未知博士'} · 等级 {note['level']}",
                f"UID：{note.get('uid') or '未知'}",
                f"入职日期：{note['register_date']}",
                f"主线进度：{note['main_stage']}",
                f"干员 / 时装：{note['char_count']} / {note['skin_count']}",
                f"精二干员：{note['elite2_count']} 位",
                f"专三技能：{note['mastery3_count']} 个",
                f"总收集模组：{note['module_count']} 个",
                f"STAGE 3 模组：{note['module_stage3_count']} 个",
                f"拥有模组干员：{note['module_operator_count']} 位",
                f"助理 {note['secretary']['name']}：潜能 {note['secretary']['potential_level'] or '未知'}；{note['secretary']['mastery_text']}；{note['secretary']['module_text']}",
                *(
                    f"支援 {op['name']}：潜能 {op['potential_level'] or '未知'}；{op['mastery_text']}；{op['module_text']}"
                    for op in note["assist"]
                ),
                f"理智：{note['sanity']['current']} / {note['sanity']['max']}"
                f"（{note['sanity']['remaining_text']}）",
                f"每日任务：{note['daily']['current']} / {note['daily']['total']}",
                f"每周任务：{note['weekly']['current']} / {note['weekly']['total']}",
                f"剿灭合成玉：{note['campaign']['current']} / {note['campaign']['total']}",
                f"数据时间：{note['data_time']}",
            ]
        )

    @filter.command("ark理智")
    async def show_sanity(self, event: AstrMessageEvent):
        """Show the sanity card."""
        resolved = await self._resolve_binding(event)
        if not resolved:
            yield event.plain_result(NO_BINDING_TEXT)
            return
        user, binding = resolved
        try:
            data = await self._player_data(user, binding)
        except SklandError as exc:
            yield event.plain_result(await self._report_query_error(event, exc))
            return
        sanity = build_sanity_context(data)
        image = await self._render("sanity.html", {"sanity": sanity})
        if image is None:
            yield event.plain_result(
                f"理智：{sanity['current']} / {sanity['max']}"
                f"（{sanity['remaining_text']}）\n"
                f"数据时间：{sanity['data_time']}"
            )
            return
        yield event.chain_result([Image.fromFileSystem(str(image))])

    # ── sign-in and subscriptions ─────────────────────────────────────────


    @staticmethod
    def _sign_line(binding: dict[str, Any], result: SignInResult) -> str:
        """Format one sign-in outcome without the reward list.

        Failures are logged server-side but not shown to the user.

        Args:
            binding: Stored binding dictionary.
            result: Sign-in outcome.

        Returns:
            One short status segment, or an empty string for a failure.
        """
        name = str(binding.get("nick_name") or result.nickname or "未知角色")
        prefix = f"【{result.game}】" if result.game else ""
        if result.success:
            return f"{prefix}{name}：签到成功"
        if "重复" in result.error or "已签到" in result.error:
            return f"{prefix}{name}：今日已签到"
        logger.info("[签到] %s %s 失败: %s", result.game, name, result.error)
        return ""

    @classmethod
    def _sign_summary(
        cls, results: list[tuple[dict[str, Any], SignInResult]]
    ) -> str:
        """Join both games' successful outcomes into one notification line.

        Args:
            results: ``(binding, result)`` pairs for one account.

        Returns:
            A single line such as ``【明日方舟】A：签到成功 · 【终末地】B：签到成功``.
        """
        segments = [
            cls._sign_line(binding, result) for binding, result in results
        ]
        segments = [segment for segment in segments if segment]
        return " · ".join(segments) if segments else "没有签到成功的角色。"

    @filter.command("ark签到")
    async def do_sign(self, event: AstrMessageEvent):
        """Run the Skland attendance sign-in for every bound role."""
        user_key = await self._user_key(event)
        user = await self.store.get_user(user_key)
        if not user or not (
            user.get("bindings") or user.get("endfield_roles")
        ):
            yield event.plain_result(NO_BINDING_TEXT)
            return
        try:
            authorization = await self.skland.get_authorization(
                str(user.get("token") or "")
            )
            cred = await self.skland.get_credential(authorization)
        except SklandError as exc:
            yield event.plain_result(await self._report_query_error(event, exc))
            return
        await self._refresh_binding_names(user_key, user, cred)
        results: list[tuple[dict[str, Any], SignInResult]] = []
        for binding in user.get("bindings") or []:
            try:
                result = await self.skland.sign_arknights(
                    cred, self._to_binding(binding)
                )
            except SklandError as exc:
                result = SignInResult(
                    success=False,
                    nickname=str(binding.get("nick_name") or ""),
                    error=str(exc),
                )
            results.append((binding, result))
        roles = await self._endfield_roles_for(user_key, user, cred)
        for role in roles:
            try:
                result = await self.skland.sign_endfield(cred, role)
            except SklandError as exc:
                result = SignInResult(
                    success=False,
                    nickname=str(role.get("nick_name") or ""),
                    error=str(exc),
                    game="终末地",
                )
            results.append((role, result))
        lines = [self._sign_summary(results)]
        try:
            image = render_sign_picture(
                "森空岛签到结果", lines, self._sign_journal_path().parent
            )
            yield event.image_result(str(image))
        except Exception as exc:
            logger.warning("Sign picture failed: %s", type(exc).__name__)
            yield event.plain_result("\n".join(lines))

    @filter.command("ark订阅理智")
    async def subscribe_sanity(self, event: AstrMessageEvent):
        """Enable sanity-full notifications for the caller's current session."""
        user_key = await self._user_key(event)
        if not await self.store.get_user(user_key):
            yield event.plain_result(NO_BINDING_TEXT)
            return
        await self.store.set_sanity_sub(
            user_key, event.unified_msg_origin, True
        )
        minutes = max(10, int(self.config.get("sanity_poll_interval", 20) or 20))
        where = "本群" if not event.is_private_chat() else "私聊"
        yield event.plain_result(
            f"已开启理智回满提醒，每 {minutes} 分钟检查一次，回满后会推送到{where}。\n"
            "发送 `/ark取消订阅理智` 可关闭。"
        )

    @filter.command("ark取消订阅理智")
    async def unsubscribe_sanity(self, event: AstrMessageEvent):
        """Disable sanity-full notifications for the caller."""
        await self.store.set_sanity_sub(await self._user_key(event), "", False)
        yield event.plain_result("已关闭理智回满提醒。")

    @filter.command("ark订阅签到")
    async def subscribe_sign(self, event: AstrMessageEvent):
        """Subscribe the current group to automatic sign-in results."""
        group_id = event.get_group_id()
        if not group_id:
            yield event.plain_result("请在群聊中使用该指令。")
            return
        await self.store.set_sign_group(group_id, event.unified_msg_origin, True)
        yield event.plain_result("已开启本群的自动签到结果通知。")

    @filter.command("ark取消订阅签到")
    async def unsubscribe_sign(self, event: AstrMessageEvent):
        """Unsubscribe the current group from automatic sign-in results."""
        group_id = event.get_group_id()
        if not group_id:
            yield event.plain_result("请在群聊中使用该指令。")
            return
        await self.store.set_sign_group(group_id, "", False)
        yield event.plain_result("已关闭本群的自动签到通知。")

    async def _endfield_roles_for(
        self,
        user_key: str,
        user: dict[str, Any],
        cred: Any,
    ) -> list[dict[str, Any]]:
        """Refresh the stored Endfield roles before signing.

        The binding list is the only source of Endfield roles, so a role
        created after binding would otherwise never get signed. Refreshing on
        every run keeps late registrations working without a re-bind.

        Args:
            user_key: Platform user identifier, used for logging.
            user: Stored user record.
            cred: Skland credential used to read the binding list.

        Returns:
            The freshly fetched roles, or the stored roles when the refresh
            fails.
        """
        stored = list(user.get("endfield_roles") or [])
        try:
            fresh = await self.skland.get_endfield_roles(cred)
        except SklandError as exc:
            logger.warning("[终末地] %s 角色列表刷新失败: %s", user_key, exc)
            return stored
        if fresh != stored:
            user["endfield_roles"] = fresh
            await self.store.set_endfield_roles(user_key, fresh)
            logger.info("[终末地] %s 角色列表已刷新: %d 个", user_key, len(fresh))
        return fresh


    async def _sign_in_user(
        self, user_key: str, user: dict[str, Any]
    ) -> list[tuple[dict[str, Any], SignInResult]]:
        """Sign in every role of one account.

        Args:
            user_key: Platform user identifier, used for logging.
            user: Stored user record.

        Returns:
            One ``(binding, result)`` pair per role; empty when the stored
            credential is no longer valid.
        """
        try:
            authorization = await self.skland.get_authorization(
                str(user.get("token") or "")
            )
            cred = await self.skland.get_credential(authorization)
        except SklandError as exc:
            logger.warning("[自动签到] %s 凭证失效，跳过: %s", user_key, exc)
            return []
        await self._refresh_binding_names(user_key, user, cred)
        results: list[tuple[dict[str, Any], SignInResult]] = []
        for binding in user.get("bindings") or []:
            try:
                result = await self.skland.sign_arknights(
                    cred, self._to_binding(binding)
                )
            except SklandError as exc:
                result = SignInResult(
                    success=False,
                    nickname=str(binding.get("nick_name") or ""),
                    error=str(exc),
                )
            results.append((binding, result))
        roles = await self._endfield_roles_for(user_key, user, cred)
        for role in roles:
            try:
                result = await self.skland.sign_endfield(cred, role)
            except SklandError as exc:
                result = SignInResult(
                    success=False,
                    nickname=str(role.get("nick_name") or ""),
                    error=str(exc),
                    game="终末地",
                )
            results.append((role, result))
        return results

    def _sign_journal_path(self) -> Path:
        return Path(self.store._resolve_path()).with_name("sign_history.json")

    def _read_sign_journal(self) -> dict:
        path = self._sign_journal_path()
        if not path.exists():
            return {}
        return json.loads(path.read_text(encoding="utf-8-sig"))

    def _write_sign_journal(self, journal: dict) -> None:
        path = self._sign_journal_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        journal = dict(sorted(journal.items())[-14:])
        temp = path.with_suffix(".tmp")
        temp.write_text(
            json.dumps(journal, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        temp.replace(path)

    async def _recover_sign_job(self) -> None:
        now = datetime.now(ZoneInfo("Asia/Shanghai"))
        hour, minute = self._parse_sign_time(self.config.get("sign_time", "00:05"))
        if (now.hour, now.minute) >= (hour, minute):
            await self._auto_sign_job()

    async def _miyoushe_lines_by_user(self) -> dict[str, list[str]]:
        """给每个绑定了米游社 Cookie 的会话签一遍，返回 {umo: 结果行}。

        米游社插件里每位用户私聊 /mys绑定 <Cookie> 后各存一份；这里通过
        star_registry 拿它的实例，调 do_sign_all_bound()。没装、没人绑定或
        执行失败时返回空字典，不影响森空岛签到本身。
        """
        try:
            stars = self.context.get_all_stars()
        except Exception:  # noqa: BLE001
            return {}
        inst = None
        for meta in stars or []:
            if getattr(meta, "name", "") == "astrbot_plugin_miyoushe_sign":
                inst = getattr(meta, "star_cls", None)
                break
        if inst is None:
            return {}
        try:
            mapping = await inst.do_sign_all_bound()
        except Exception:  # noqa: BLE001
            logger.warning("[AutoSign] 米游社签到合并失败", exc_info=True)
            return {}
        if not isinstance(mapping, dict):
            return {}
        try:
            bindings = inst._load_users()
        except Exception:  # noqa: BLE001
            bindings = {}
        out: dict[str, list[str]] = {}
        for umo, lines in mapping.items():
            cookie = str(((bindings or {}).get(umo) or {}).get("cookie") or "")
            nick = await asyncio.to_thread(self._miyoushe_nickname, cookie) if cookie else ""
            plain: list[str] = []
            for line in lines or []:
                text = self._plain_sign_line(str(line))
                if not text.strip():
                    continue
                # 图里只放「结果行」（绿色）；标题行/分隔线不画，提示语放在图后。
                if text.startswith(("【米游社每日签到】", "──", "【")):
                    continue
                plain.append(f"{nick}：{text}" if nick else text)
            out[str(umo)] = plain
        return out

    @staticmethod
    def _miyoushe_nickname(cookie: str) -> str:
        """从 Cookie 里的 stuid 查米游社昵称，失败返回空串。"""
        try:
            import urllib.request

            parts = dict(
                piece.strip().split("=", 1)
                for piece in str(cookie or "").split(";")
                if "=" in piece
            )
            uid = parts.get("stuid") or parts.get("ltuid") or ""
            if not uid:
                return ""
            req = urllib.request.Request(
                f"https://bbs-api.miyoushe.com/user/api/getUserFullInfo?uid={uid}",
                headers={
                    "User-Agent": "okhttp/4.8.0",
                    "x-rpc-app_version": "2.62.2",
                    "x-rpc-client_type": "2",
                    "Referer": "https://www.miyoushe.com/",
                },
            )
            with urllib.request.urlopen(req, timeout=8) as resp:
                data = json.loads(resp.read())
            info = (data.get("data") or {}).get("user_info") or {}
            return str(info.get("nickname") or "")
        except Exception:  # noqa: BLE001 - 昵称拿不到就不显示
            return ""

    @staticmethod
    def _plain_sign_line(line: str) -> str:
        """去掉 emoji：签到图用的 CJK 字体没有 emoji 字形，会渲染成方框。"""
        table = {
            "✅ ": "√ ", "✅": "√",
            "⏭️ ": "√ ", "⏭": "√",
            "⚠️ ": "! ", "⚠": "!",
            "❌ ": "× ", "❌": "×",
            "💡 ": "· ",
        }
        out = line.strip()
        for src, dst in table.items():
            out = out.replace(src, dst)
        return out

    async def _auto_sign_job(self) -> None:
        """Resume today's sign-ins and retry only undelivered summaries."""
        async with self._sign_lock:
            day = datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()
            journal = self._read_sign_journal()
            record = journal.setdefault(day, {"users": {}, "delivered": []})
            users = await self.store.all_users()
            if not users:
                return
            # 米游社签到和森空岛签到同一轮跑：按用户各签各的，结果并进各自的私信图。
            mys_by_user = await self._miyoushe_lines_by_user()
            for user_key, user in users.items():
                if user_key in record["users"]:
                    continue
                try:
                    results = await self._sign_in_user(user_key, user)
                    segments = [
                        self._sign_line(binding, result)
                        for binding, result in results
                    ]
                    segments = [segment for segment in segments if segment]
                    lines = (
                        [" · ".join(segments)]
                        if segments
                        else ["没有签到成功的角色。"]
                    )
                except Exception as exc:
                    logger.warning("[AutoSign] account failed (%s)", type(exc).__name__)
                    lines = ["签到请求失败，需稍后核查。"]
                record["users"][user_key] = lines
                self._write_sign_journal(journal)
                config = getattr(self, "config", None)
                notifier = getattr(self, "_notify_daily_sign", None)
                if notifier and (
                    config is None or bool(config.get("sign_dm_notify", True))
                ):
                    try:
                        target = self._private_umo(user_key, user)
                        mys_lines = mys_by_user.get(target, [])
                        merged_lines = lines + mys_lines
                        await notifier(user_key, user, day, merged_lines)
                        if mys_lines and target:
                            await self._notify_mys_hint_once(target)
                    except Exception as exc:
                        logger.warning(
                            "[AutoSign] DM summary failed: %s", type(exc).__name__
                        )
                await asyncio.sleep(3 + random.random() * 3)
            groups = await self.store.list_sign_groups()
            heading = f"森空岛自动签到结果 · {day}\n"
            from .core.sign_groups import group_sign_destinations

            group_checks = []
            destinations = await group_sign_destinations(
                self.context,
                users,
                record["users"],
                groups,
                heading,
                diagnostics=group_checks,
            )
            record["group_checks"] = group_checks
            self._write_sign_journal(journal)
            for umo, text in destinations:
                if not umo or umo in record["delivered"]:
                    continue
                # 米游社是私聊绑定的个人账号，只并进私信图，不进群图。

                try:
                    title, _, body = text.partition("\n")
                    picture = render_sign_picture(
                        title, body.splitlines(), self._sign_journal_path().parent
                    )
                except Exception as exc:
                    logger.warning("Sign picture failed: %s", type(exc).__name__)
                    picture = None
                delivered = (
                    await self._notify(umo, "", image=picture)
                    if picture
                    else await self._notify(umo, text)
                )
                if delivered:
                    record["delivered"].append(umo)
                    self._write_sign_journal(journal)
                    logger.info("[AutoSign] daily summary delivered: date=%s", day)

    def _private_umo(self, user_key: str, user: dict[str, Any]) -> str:
        """Derive a private session origin from the stored binding session.

        Args:
            user_key: Platform user identifier.
            user: Stored user record.

        Returns:
            A ``FriendMessage`` origin when the stored session is a group, or
            the original origin for webchat/private sessions; empty if unknown.
        """
        umo = str(user.get("umo") or "")
        platform = umo.split(":", 1)[0] if umo else ""
        if platform == "webchat":
            return umo
        # A Sūyóu session already contains the openid, not the legacy QQ
        # number.  Preserve it; a group session needs its private openid.
        if platform.startswith("suyou"):
            if ":FriendMessage:" in umo:
                return umo
            openid = self._roster_openid(str(user_key))
            if not openid and not str(user_key).isdigit():
                openid = str(user_key)
            return (
                f"{platform}:FriendMessage:{openid}" if openid else ""
            )
        # The old NapCat platform is disabled after the Sūyóu migration.  If
        # this user has a bound openid, deliver through the new QQ-official
        # platform instead of repeatedly trying a dead session.
        if platform in {"", "default", "default1", "222"}:
            openid = self._roster_openid(str(user_key))
            if openid:
                return f"suyou_1906525149:FriendMessage:{openid}"
            return ""
        if not umo:
            return ""
        return f"{platform}:FriendMessage:{user_key}"

    async def _notify_daily_sign(
        self,
        user_key: str,
        user: dict[str, Any],
        day: str,
        lines: list[str],
    ) -> None:
        """Send the daily sign-in summary to the bound user privately.

        Args:
            user_key: Platform user identifier.
            user: Stored user record.
            day: ISO date of the sign-in run.
            lines: Per-role result lines, including Endfield entries.
        """
        if not lines:
            return
        target = self._private_umo(user_key, user)
        if not target:
            return
        title = f"森空岛自动签到结果 · {day}"
        try:
            picture = render_sign_picture(
                title,
                lines,
                self._sign_journal_path().parent,
            )
        except Exception as exc:
            logger.warning("Sign picture failed: %s", type(exc).__name__)
            picture = None
        if picture:
            delivered = await self._notify(target, "", image=picture)
        else:
            delivered = await self._notify(target, title + "\n" + "\n".join(lines))
        if not delivered:
            logger.warning("[AutoSign] daily summary DM failed: user=%s", user_key)

    async def _sanity_poll_job(self) -> None:
        """Notify subscribers whose sanity has just reached the cap.

        Each subscriber is notified at most once per fill-up; the flag resets as
        soon as sanity drops below the cap again.
        """
        for sub in await self.store.list_sanity_subs():
            user_key = str(sub.get("user_key") or "")
            umo = str(sub.get("umo") or "")
            user = await self.store.get_user(user_key)
            if not user or not umo:
                continue
            bindings = user.get("bindings") or []
            binding = next(
                (
                    b
                    for b in bindings
                    if str(b.get("uid")) == str(user.get("primary_uid"))
                ),
                bindings[0] if bindings else None,
            )
            if not binding:
                continue
            try:
                data = await self._player_data(user, binding)
            except SklandError as exc:
                logger.warning("[理智轮询] %s 查询失败: %s", user_key, exc)
                continue

            sanity = build_sanity_context(data)
            if sanity["full"]:
                if self._sanity_notified.get(user_key):
                    continue
                self._sanity_notified[user_key] = True
                # A bare "sanity is full" says nothing in a group, so the role
                # is named and the subscriber is mentioned.
                nick = str(binding.get("nick_name") or "")
                notice = (
                    f"理智已回满（{sanity['current']} / {sanity['max']}），记得清体力。"
                )
                await self._notify(
                    umo,
                    f"{nick} 的{notice}" if nick else notice,
                    mention=user_key if ":GroupMessage:" in umo else None,
                )
            else:
                self._sanity_notified[user_key] = False
            await asyncio.sleep(3 + random.random() * 3)

    # ── operator queries ──────────────────────────────────────────────────

    @filter.command("ark干员列表")
    async def show_roster(self, event: AstrMessageEvent):
        """Show the owned-operator roster card."""
        resolved = await self._resolve_binding(event)
        if not resolved:
            yield event.plain_result(NO_BINDING_TEXT)
            return
        user, binding = resolved
        try:
            data = await self._player_data(user, binding)
        except SklandError as exc:
            yield event.plain_result(await self._report_query_error(event, exc))
            return
        char_info = data.get("charInfoMap") or {}
        groups = group_operators(
            data.get("chars") or [], char_info, data.get("equipmentInfoMap") or {}
        )
        roster = build_roster_context(
            groups, char_info, total_override=self._prts_total
        )
        image = await self._render("operator_list.html", {"roster": roster})
        if image is None:
            summary = "、".join(
                f"{group['profession_cn']} {len(group['operators'])}"
                for group in groups
            )
            names = list(
                dict.fromkeys(
                    op["name"] for group in groups for op in group["operators"]
                )
            )[:20]
            fallback = (
                f"已持有 {roster['owned']} / {roster['total']}\n{summary}\n"
                + "、".join(names)
            )
            yield event.plain_result(fallback[:499] + "…")
            return
        yield event.chain_result([Image.fromFileSystem(str(image))])

    @filter.command("ark干员", alias={"ark面板"})
    async def show_operator(self, event: AstrMessageEvent):
        """Show the detail card for one owned operator."""
        args = self._args(event)
        if not args:
            yield event.plain_result(
                "用法：/ark干员 <干员名>\n"
                "例如：/ark干员 阿米娅\n"
                "发送 `/ark干员列表` 可查看已持有的干员。"
            )
            return
        name = " ".join(args).strip()
        resolved = await self._resolve_binding(event)
        if not resolved:
            yield event.plain_result(NO_BINDING_TEXT)
            return
        user, binding = resolved
        try:
            data = await self._player_data(user, binding)
        except SklandError as exc:
            yield event.plain_result(await self._report_query_error(event, exc))
            return
        operator = find_operator(
            data.get("chars") or [], data.get("charInfoMap") or {}, name
        )
        if operator is None:
            yield event.plain_result(
                f"未找到干员「{name}」。发送 `/ark干员列表` 可查看已持有的干员。"
            )
            return
        context = build_operator_context(operator, data.get("equipmentInfoMap") or {})
        image = await self._render("operator.html", {"op": context})
        if image is None:
            yield event.plain_result(self._operator_text(context))
            return
        yield event.chain_result([Image.fromFileSystem(str(image))])

    @staticmethod
    def _operator_text(context: dict[str, Any]) -> str:
        """Build the plain text fallback for the operator card.

        Args:
            context: Context produced by ``build_operator_context``.

        Returns:
            Multi-line summary text.
        """
        lines = [
            f"{context['name']} {'★' * context['stars']} · {context['profession_cn']}",
            f"等级 {context['level']} · 精英 {context['elite']} · "
            f"潜能 {context['potential']} · 信赖 {context['favor']}%",
        ]
        if context["skills"]:
            lines.append(
                "技能："
                + "、".join(
                    f"{index} "
                    + (
                        f"专精{skill['specialize']}"
                        if skill["specialize"]
                        else "未专精"
                    )
                    for index, skill in enumerate(context["skills"], 1)
                )
            )
        if context["equips"]:
            lines.append(
                "模组："
                + "、".join(
                    f"{equip['name']} Lv.{equip['level']}"
                    for equip in context["equips"]
                )
            )
        return "\n".join(lines)

    # ── daily play ────────────────────────────────────────────────────────

    @staticmethod
    def _lines(pairs: list[tuple[str, str]]) -> str:
        """Join label/value pairs into a plain text fallback block.

        Args:
            pairs: Label and value pairs.

        Returns:
            One line per pair.
        """
        return "\n".join(f"{label}：{value}" for label, value in pairs)

    async def _daily_data(
        self, event: AstrMessageEvent, *, include_rogue: bool = False
    ):
        """Resolve the caller's binding and fetch the player snapshot.

        Args:
            event: Incoming message event.

        Yields:
            A single-element tuple carrying either an error message or the data.
        """
        resolved = await self._resolve_binding(event)
        if not resolved:
            return None, NO_BINDING_TEXT
        user, binding = resolved
        try:
            data = (
                await self._player_data(user, binding, include_rogue=True)
                if include_rogue
                else await self._player_data(user, binding)
            )
        except SklandError as exc:
            return None, await self._report_query_error(event, exc)
        return data, None

    @filter.command("ark基建")
    async def show_building(self, event: AstrMessageEvent):
        """Show the base (基建) card."""
        data, error = await self._daily_data(event)
        if error:
            yield event.plain_result(error)
            return
        context = build_building_context(data)
        image = await self._render("building.html", {"building": context})
        if image is None:
            yield event.plain_result(
                self._lines(
                    [
                        (
                            "无人机",
                            f"{context['labor']['value']} / {context['labor']['max']}",
                        ),
                        (
                            "线索",
                            f"持有 {context['clue']['own']}，已收 {context['clue']['received']}",
                        ),
                        ("线索板", "、".join(context["clue"]["board"]) or "无"),
                        (
                            "设施",
                            "、".join(
                                f"{item['name']}{len(item['slots'])}"
                                for item in context["facilities"]
                            ),
                        ),
                    ]
                )
            )
            return
        yield event.chain_result([Image.fromFileSystem(str(image))])

    @filter.command("ark剿灭")
    async def show_campaign(self, event: AstrMessageEvent):
        """Show the annihilation (剿灭作战) card."""
        data, error = await self._daily_data(event)
        if error:
            yield event.plain_result(error)
            return
        context = build_campaign_context(data)
        image = await self._render("campaign.html", {"campaign": context})
        if image is None:
            yield event.plain_result(
                self._lines(
                    [
                        (
                            "本周合成玉",
                            f"{context['reward']['current']} / {context['reward']['total']}",
                        ),
                        ("已满击杀", f"{context['cleared']} / {context['total']}"),
                    ]
                    + [
                        (record["name"], f"{record['max_kills']} 杀")
                        for record in context["records"]
                    ]
                )
            )
            return
        yield event.chain_result([Image.fromFileSystem(str(image))])

    @filter.command("ark肉鸽")
    async def show_rogue(self, event: AstrMessageEvent):
        """Show the integrated-strategies (集成战略) card."""
        data, error = await self._daily_data(event, include_rogue=True)
        if error:
            yield event.plain_result(error)
            return
        context = build_rogue_context(data)
        image = await self._render("rogue.html", {"rogue": context})
        if image is None:
            yield event.plain_result(
                self._lines(
                    [
                        (
                            theme["name"]
                            + " · 最高通关 "
                            + (theme["highest_difficulty"] or "未提供"),
                            f"累计节点 {theme['nodes'] if theme['nodes'] is not None else '未提供'} · 通关次数 {theme['clears'] if theme['clears'] is not None else '未提供'} · 收藏品 {theme['relics']} · 投资 {theme['bank']}",
                        )
                        for theme in context["themes"]
                    ]
                )
                or "暂无集成战略记录"
            )
            return
        yield event.chain_result([Image.fromFileSystem(str(image))])

    @filter.command("ark任务")
    async def show_task(self, event: AstrMessageEvent):
        """Show the routine (任务进度) card."""
        data, error = await self._daily_data(event)
        if error:
            yield event.plain_result(error)
            return
        context = build_task_context(data)
        image = await self._render("task.html", {"task": context})
        if image is None:
            yield event.plain_result(
                self._lines(
                    [
                        (
                            "每日任务",
                            f"{context['daily']['current']} / {context['daily']['total']}",
                        ),
                        (
                            "每周任务",
                            f"{context['weekly']['current']} / {context['weekly']['total']}",
                        ),
                        (
                            "剿灭合成玉",
                            f"{context['campaign']['current']} / {context['campaign']['total']}",
                        ),
                        (
                            "数据增补仪",
                            f"{context['tower_lower']['current']} / {context['tower_lower']['total']}",
                        ),
                        (
                            "数据增补条",
                            f"{context['tower_higher']['current']} / {context['tower_higher']['total']}",
                        ),
                    ]
                )
            )
            return
        yield event.chain_result([Image.fromFileSystem(str(image))])

    @filter.command("ark公招")
    async def show_recruit(self, event: AstrMessageEvent):
        """Show the recruitment (公开招募) slot card."""
        data, error = await self._daily_data(event)
        if error:
            yield event.plain_result(error)
            return
        context = build_recruit_context(data)
        image = await self._render("recruit.html", {"recruit": context})
        if image is None:
            yield event.plain_result(
                self._lines(
                    [
                        (
                            f"栏位 {slot['index']}",
                            slot["remaining_text"] or slot["state_cn"],
                        )
                        for slot in context["slots"]
                    ]
                )
                or "没有读取到公开招募栏位"
            )
            return
        yield event.chain_result([Image.fromFileSystem(str(image))])

    # ── garrison protocol ─────────────────────────────────────────────────


    @staticmethod
    def _supports_merged_forward(event: AstrMessageEvent) -> bool:
        """Only go-cqhttp style adapters can send a merged forward message."""
        platform = str(getattr(event, "get_platform_name", lambda: "")() or "")
        return platform == "aiocqhttp"


    async def _caller_uid(self, event: AstrMessageEvent) -> str:
        """Resolve the caller's primary binding uid, if any."""
        resolved = await self._resolve_binding(event)
        if not resolved:
            return ""
        return str(resolved[1].get("uid") or "")


    async def _group_member_qq_ids(
        self, event: AstrMessageEvent, group_id: str
    ) -> set[str]:
        """Read QQ numbers from OneBot's group member list when available."""
        ids: set[str] = set()
        bot = getattr(event, "bot", None)
        api = getattr(bot, "api", None) if bot is not None else None
        if api is None or not hasattr(api, "call_action"):
            return ids
        try:
            data = await api.call_action(
                "get_group_member_list", group_id=int(group_id)
            )
        except Exception as exc:  # noqa: BLE001 - platform may not support it
            logger.debug("[卫戍群排名] 群成员列表不可用: %s", exc)
            return ids
        for member in data or []:
            uid = member.get("user_id") or member.get("uin")
            if uid:
                ids.add(str(uid))
        return ids

    def _roster_group_keys(self, group_id: str) -> tuple[set[str], set[str]]:
        """Read QQ numbers and openids seen in this group from the roster."""
        qq_ids: set[str] = set()
        openids: set[str] = set()
        path = Path(get_astrbot_plugin_data_path()) / "suyou_bind" / "persons.db"
        if not path.exists():
            return qq_ids, openids
        try:
            con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        except sqlite3.Error:
            return qq_ids, openids
        try:
            marker = f":{group_id}"
            for qq, openid, umo in con.execute(
                "select qq, openid, umo from persons"
            ):
                if not umo or not str(umo).endswith(marker):
                    continue
                if qq:
                    qq_ids.add(str(qq))
                if openid:
                    openids.add(str(openid))
        except sqlite3.Error as exc:
            logger.debug("[卫戍群排名] 名册读取失败: %s", exc)
        finally:
            con.close()
        return qq_ids, openids

    def _session_sender_keys(self, event: AstrMessageEvent) -> set[str]:
        """Read every sender seen in this session from AstrBot's own store.

        企业机器人（qq_official）拿不到群成员列表，名册里的 umo 又是数字
        QQ 群号；而 ``umo_senders`` 记录的是本会话发过言的 sender_id
        （qq_official 下就是 openid），正好能和绑定库的 key 对上。
        """
        umo = str(getattr(event, "unified_msg_origin", "") or "")
        if not umo:
            return set()
        db = Path(get_astrbot_data_path()) / "data_v4.db"
        if not db.exists():
            return set()
        keys: set[str] = set()
        try:
            con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
            try:
                for (sender,) in con.execute(
                    "select sender_id from umo_senders where umo=?", (umo,)
                ):
                    if sender:
                        keys.add(str(sender))
            finally:
                con.close()
        except sqlite3.Error as exc:
            logger.debug("[卫戍群排名] 读取会话发言人失败: %s", exc)
        return keys


    async def _group_name_bridge_keys(self, group_id: str) -> set[str]:
        """Bridge a group member's nickname to the binding of the same person.

        群里只给 openid，同一个人私聊绑定时用的是另一个 openid，两者对不上就整行
        缺失；名册（persons.db）里有「昵称 → 森空岛 uid」，用昵称精确匹配一次就
        能把这类人接回来。同名多义、uid 对不上绑定的一律跳过。
        """
        if not group_id:
            return set()
        db = Path(get_astrbot_data_path()) / "data_v4.db"
        roster = Path(get_astrbot_plugin_data_path()) / "suyou_bind" / "persons.db"
        if not db.exists() or not roster.exists():
            return set()
        senders: list[tuple[str, str]] = []
        try:
            con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
            try:
                senders = [
                    (str(sid or ""), str(name or ""))
                    for sid, name in con.execute(
                        "select sender_id, sender_name from umo_senders"
                        " where umo like ?",
                        (f"%:{group_id}",),
                    )
                ]
            finally:
                con.close()
        except sqlite3.Error as exc:
            logger.debug("[卫戍群排名] 读取群昵称失败: %s", exc)
            return set()
        if not senders:
            return set()
        persons: list[tuple[str, str]] = []
        try:
            con = sqlite3.connect(f"file:{roster}?mode=ro", uri=True)
            try:
                persons = [
                    (str(name or ""), str(uid or ""))
                    for name, uid in con.execute(
                        "select name, skland_uid from persons"
                        " where skland_uid is not null and skland_uid != ''"
                    )
                ]
            finally:
                con.close()
        except sqlite3.Error as exc:
            logger.debug("[卫戍群排名] 读取名册昵称失败: %s", exc)
            return set()
        try:
            users = await self.store.all_users()
        except Exception as exc:  # noqa: BLE001 - scope is best effort
            logger.debug("[卫戍群排名] 读取绑定库失败: %s", exc)
            return set()
        uid_owner: dict[str, str] = {}
        for key, user in (users or {}).items():
            for binding in user.get("bindings") or []:
                uid = str(binding.get("uid") or "")
                if uid:
                    uid_owner.setdefault(uid, str(key))
        # 只有「发言者本人就已经绑定」才不需要桥；群昵称对应的另一个人要接回来。
        return name_bridge_keys(senders, persons, uid_owner, set(users or {}))

    async def _binding_group_keys(self, group_id: str) -> set[str]:
        """Store keys whose bind session was this group.

        企业机器人（qq_official）拿不到群成员列表，而绑完就再没发过言的人也不在
        ``umo_senders`` 里；此时「绑定发生在哪个群」是唯一还可信的归属证据。
        """
        if not group_id:
            return set()
        try:
            users = await self.store.all_users()
        except Exception as exc:  # noqa: BLE001 - scope is best effort
            logger.debug("[卫戍群排名] 读取绑定库失败: %s", exc)
            return set()
        return binding_group_keys(users, group_id)

    def _group_sender_keys(self, group_id: str) -> set[str]:
        """Every sender ever seen in this group, any platform instance.

        ``_session_sender_keys`` 只查当前 umo；同一个群换了平台实例（NapCat 与
        官方机器人并存）就查不到更早的发言，这里按群号把所有 umo 都收进来。
        """
        if not group_id:
            return set()
        db = Path(get_astrbot_data_path()) / "data_v4.db"
        if not db.exists():
            return set()
        rows: list[tuple[str, str]] = []
        try:
            con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
            try:
                rows = list(
                    con.execute(
                        "select sender_id, umo from umo_senders where umo like ?",
                        (f"%:{group_id}",),
                    )
                )
            finally:
                con.close()
        except sqlite3.Error as exc:
            logger.debug("[卫戍群排名] 读取群发言人失败: %s", exc)
            return set()
        return group_sender_keys(rows, group_id)

    def _owner_qq_lookup(self) -> dict[str, str]:
        """Map openid -> QQ number from the Sūyóu roster, when present.

        Enterprise-QQ bindings are keyed by openid, which is a 32-char hex
        string; the roster keeps the human-facing QQ number next to it.
        """
        path = Path(get_astrbot_plugin_data_path()) / "suyou_bind" / "persons.db"
        if not path.exists():
            return {}
        try:
            con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        except sqlite3.Error:
            return {}
        try:
            return {
                str(openid): str(qq)
                for qq, openid in con.execute(
                    "select qq, openid from persons where qq is not null and openid is not null"
                )
            }
        except sqlite3.Error as exc:
            logger.debug("[卫戍排名] 名册读取失败: %s", exc)
            return {}
        finally:
            con.close()

    @staticmethod
    def _owner_label(owner: str, qq_map: dict[str, str]) -> tuple[str, bool]:
        """Turn a store key into a displayable QQ/id and whether it is a QQ."""
        if not owner:
            return "", False
        if owner.isdigit() and len(owner) <= 12:
            return owner, True
        mapped = qq_map.get(owner)
        if mapped:
            return mapped, True
        return (owner[:8] + "…" if len(owner) > 10 else owner), False


    # ── headhunting ───────────────────────────────────────────────────────


    # ── announcements ─────────────────────────────────────────────────────


    # ── 数据源选择、失败重试与降级 ────────────────────────────────────────

    def _is_excluded(self, title: str) -> bool:
        """Report whether a title matches the configured exclusion keywords.

        Args:
            title: Announcement title.

        Returns:
            ``True`` when the title contains any configured keyword.
        """
        raw = str(self.config.get("feed_exclude_keywords") or "")
        keywords = [part.strip() for part in raw.split(",") if part.strip()]
        if not keywords:
            return False
        return any(keyword in (title or "") for keyword in keywords)

    def _filter_pushable(
        self,
        records: list[dict[str, Any]],
        watermark: int,
        now: float,
        window: int,
    ) -> list[dict[str, Any]]:
        """Select the records worth pushing.

        A record qualifies when it is newer than the watermark, falls inside the
        age window, and is not excluded by keyword. Filtering happens here rather
        than at the source so both sources behave identically.

        Args:
            records: Candidate records, newest first.
            watermark: Newest timestamp already pushed.
            now: Current unix time.
            window: Maximum age in seconds.

        Returns:
            The records to push, newest first.
        """
        return [
            item
            for item in records
            if int(item["ts"]) > watermark
            and 0 < now - int(item["ts"]) <= window
            and not self._is_excluded(str(item.get("title") or ""))
        ]


    async def _source_records(self) -> list[dict[str, Any]]:
        """Fetch records from the active source.

        The self-hosted source is preferred. A failed poll is retried on the
        configured schedule, and only when every retry fails does the plugin
        degrade to the website source and tell the subscribers. While degraded
        it re-probes the self-hosted source on each poll and switches back as
        soon as that source recovers.

        Returns:
            Records to push, newest first.

        Raises:
            AnnounceError: When the website source itself cannot be read.
        """
        configured = str(self.config.get("feed_source") or "selfhosted")
        state = await self.store.feed_state()

        if configured == "official":
            return await self._announce_records()

        if state["active"] == "official":
            # Degraded: the probe is cheap and the payload is cached upstream, so
            # it runs on every poll; any failure just keeps serving the website.
            try:
                records = await self._feed.fetch()
            except FeedError:
                return await self._announce_records()
            if records and all(item.get("stale") for item in records):
                return await self._announce_records()
            await self.store.set_feed_active("")
            await self._notify_feed_subscribers("自建公告源已恢复，推送切回自建源。")
            return records

        delays = self._feed_retry_delays()
        last_error = "未知错误"
        for attempt in range(len(delays) + 1):
            try:
                records = await self._feed.fetch()
            except FeedError as exc:
                last_error = str(exc)
            else:
                if not (records and all(item.get("stale") for item in records)):
                    return records
                last_error = "自建源数据过期"

            if attempt < len(delays):
                logger.warning(
                    "[公告轮询] 自建源第 %d 次失败（%s），%.0f 分钟后重试",
                    attempt + 1,
                    last_error,
                    delays[attempt],
                )
                await asyncio.sleep(delays[attempt] * 60)

        # Every attempt failed: degrade, and say so exactly once.
        await self.store.set_feed_active("official")
        await self._notify_feed_subscribers(
            f"自建公告源连续 {len(delays) + 1} 次获取失败，已自动降级到官网公告源。\n"
            f"原因：{last_error}"
        )
        return await self._announce_records()

    async def _list_for_command(self) -> list[dict[str, Any]]:
        """List announcements for an interactive command.

        Unlike the push job this never retries with delays — a user waiting on a
        command must not be blocked for minutes — and it reads the same source
        the pushes use, so the ids it matches are the ids the pushes announce.

        Returns:
            Records, newest first.

        Raises:
            FeedError: When the self-hosted source is unavailable.
            AnnounceError: When the website source cannot be read.
        """
        configured = str(self.config.get("feed_source") or "selfhosted")
        if configured == "official":
            return await self._announce_records()
        state = await self.store.feed_state()
        if state["active"] == "official":
            return await self._announce_records()
        try:
            records = await self._feed.fetch()
        except FeedError:
            return await self._announce_records()
        if records and all(item.get("stale") for item in records):
            return await self._announce_records()
        return records


    async def _health_watch_job(self) -> None:
        """Warn the operator privately when the self-hosted source goes bad.

        The service keeps serving its last good payload when a refresh fails, so
        a dead credential is invisible from the feed itself for up to
        ``stale_minutes``. This probes the service's health endpoint instead and
        reports to ``health_watch_umo`` once per incident, then confirms recovery
        once. Empty ``health_watch_umo`` disables it.
        """
        umo = str(self.config.get("health_watch_umo") or "").strip()
        if not umo:
            return
        if str(self.config.get("feed_source") or "selfhosted") == "official":
            # The user pinned the website source; the self-hosted service is not
            # on the delivery path, so its health is not worth waking them for.
            return

        try:
            data = await self._feed.health()
        except FeedError as exc:
            self._health_failures += 1
            if (
                not self._health_alerted
                and self._health_failures >= HEALTH_WATCH_FAILURES
            ):
                self._health_alerted = True
                await self._notify(
                    umo,
                    f"⚠️ 自建公告源健康检查连续 {self._health_failures} 次失败：{exc}\n"
                    "公告推送可能已在重试或降级到官网源。",
                )
            return

        last_error = str(data.get("last_error") or "")
        stale = bool(data.get("stale"))
        if stale or last_error:
            self._health_failures += 1
            if not self._health_alerted and (
                stale or self._health_failures >= HEALTH_WATCH_FAILURES
            ):
                self._health_alerted = True
                await self._notify(
                    umo,
                    f"⚠️ 自建公告源异常：{last_error or '服务端缓存已过期，且长时间未能刷新'}\n"
                    f"（已连续 {self._health_failures} 次检查异常。"
                    "重跑 /opt/arksource/scripts/login.py 可恢复凭证。）",
                )
            return

        self._health_failures = 0
        if self._health_alerted:
            self._health_alerted = False
            await self._notify(umo, "✅ 自建公告源已恢复正常。")


    # ── 漏写唤醒前缀直接执行 ───────────────────────────────────────────────
    # 群聊里指令必须带唤醒前缀（本部署为 ~）。用户漏写时 AstrBot 不会唤醒
    # 事件，CommandFilter 因 is_at_or_wake_command 为假而全部跳过，于是消息
    # 落到主管道被 LLM 答成"我没有这个功能"。这里在最后拦一刀，按正常指令
    # 参数解析后直接执行；例如 `/ark绑定` 会直接发登录二维码。
    #
    # 命令名不手写：扫描本模块已注册的 CommandFilter（含 alias），避免以后
    # 新增指令后清单漂移。因此本处理器必须是类的最后一个方法。
    _HINT_HANDLERS: dict[str, tuple[Any, CommandFilter]] = {}
    for _md in star_handlers_registry.get_handlers_by_event_type(
        EventType.AdapterMessageEvent, only_activated=False
    ):
        # 处理函数已按功能拆到 handlers/*，所以按「包名前缀」而不是模块名匹配。
        if not str(_md.handler_module_path or "").startswith(__package__ or __name__):
            continue
        for _f in _md.event_filters:
            if not isinstance(_f, CommandFilter):
                continue
            for _name in (_f.command_name, *_f.alias):
                _HINT_HANDLERS.setdefault(_name.lower(), (_md, _f))
    _HINT_CMDS = tuple(sorted(_HINT_HANDLERS))

    @filter.regex(
        re.compile(
            r"^(?:~|～)?[/!！.。,，、]?\s*(?:"
            + "|".join(re.escape(_c) for _c in _HINT_CMDS)
            + r")(?:\s.*)?$",
            re.IGNORECASE,
        ),
        priority=100,
    )
    async def missing_prefix_hint(self, event: AstrMessageEvent):
        """Route any ``ark...`` message, with or without a prefix or @."""
        # 已经唤醒（~ 前缀 / @机器人）或消息 @ 了别人时让路：前者交给正常
        # CommandFilter，后者本来就不是在叫机器人，抢着执行会打扰群聊。
        if getattr(event, "is_at_or_wake_command", False):
            return
        if any(isinstance(seg, At) for seg in event.get_messages()):
            return
        if "".join(
            seg.text for seg in event.get_messages() if isinstance(seg, Plain)
        ).lstrip().startswith(("~", "～")):
            return
        raw = "".join(
            seg.text for seg in event.get_messages() if isinstance(seg, Plain)
        ).strip()
        # Wake prefixes may be present depending on the adapter; normalize them
        # instead of requiring the caller to know which one this platform uses.
        raw = raw.lstrip("~～").strip()
        cmd = re.sub(r"^[/!！.。,，、]+", "", raw).strip()
        cmd = re.split(r"\s+", cmd, maxsplit=1)[0].lower()
        entry = self._HINT_HANDLERS.get(cmd)
        if entry is None:
            return
        # 拦下这条消息，避免被主管道 LLM 或重复的 CommandFilter 抢答
        event.stop_event()
        handler_md, command_filter = entry
        stripped = re.sub(r"^[/!！.。,，、]+\s*", "", raw).strip()
        remainder = stripped[len(cmd) :].strip()
        args = [part for part in re.split(r"\s+", remainder) if part]
        try:
            params = command_filter.validate_and_convert_params(
                args, command_filter.handler_params
            )
        except ValueError as exc:
            yield event.plain_result(str(exc))
            return
        handler = handler_md.handler
        bound = (
            handler.__get__(self, type(self))
            if hasattr(handler, "__get__")
            else handler
        )
        async for result in call_handler(event, bound, **params):
            yield result
