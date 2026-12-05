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

from . import dps_tool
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
    build_note_context as build_garrison_note_context,
    current_streak,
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

PLUGIN_NAME = "astrbot_plugin_arknights"
PLUGIN_VERSION = "1.1.5"

# 插件仓库（自建定制版）。国内直连 GitHub 常常超时，所以网页访问走 gh-proxy
# 镜像节点，源码包直链走 ghfast（该节点只代理 raw/archive，不代理仓库网页）。
REPO_SLUG = "wyy-creater0687/astrbot_plugin_arknights"
REPO_URL = f"https://github.com/{REPO_SLUG}"
REPO_MIRROR = f"https://gh-proxy.com/{REPO_URL}"
REPO_ZIP = f"https://ghfast.top/{REPO_URL}/archive/refs/heads/main.zip"

# 卫戍排名缓存的 schema 版本。v2 起每条记录多存角色头像；v3 起把「叠层最高
# 一局」换成「每一局终极模拟的盟约明细」（games），供单盟约排行榜逐局排名；
# v4 起再存最近连胜（streak）与最近一把的时间戳（last_game），供连胜榜使用；
# v5 起连胜只算终极模拟（ABYSS），旧缓存里的 streak 是全部难度混算的，必须重采。
# 卫戍战绩分页：30 局以内一张长图（模板 30 行仍在截图上限内），
# 超过 30 局每 20 局一张图；支持合并转发的适配器再包成一条聊天记录。
GARRISON_SINGLE_PAGE_LIMIT = 30
GARRISON_PAGE_SIZE = 20

RANK_CACHE_VERSION = 5

# 主盟约叠层榜默认展示前 10 名；`ark<盟约>排行榜 20` 可以放宽，上限防止出图爆炸。
BOND_RANK_DEFAULT = 10
BOND_RANK_MAX = 50
# 盟约榜的缓存有效期。原来跟奖杯榜共用 6 小时缓存，用户刚打完一局高层数要等
# 很久才上榜，会以为自己的成绩根本没被统计到；这里单独压到 15 分钟。
BOND_RANK_CACHE_TTL = 15 * 60

# How often the health watchdog probes the self-hosted service, and how many
# consecutive bad observations it takes to raise an alert. The service writes
# `last_error` on the very first failed refresh but only flips `stale` after
# `stale_minutes`, so watching `last_error` catches a dead credential far sooner;
# requiring several consecutive hits rides out a transient network blip.
HEALTH_WATCH_MINUTES = 5
HEALTH_WATCH_FAILURES = 3

# Seconds the QR code stays valid, and how often it is polled.
QR_TIMEOUT = 120
QR_POLL_INTERVAL = 2

QR_PROMPT = """请使用「森空岛」APP 扫描二维码完成登录

1. 打开森空岛 APP
2. 点击右上角「+」→「扫一扫」
3. 扫描下方二维码并确认登录

二维码 2 分钟内有效；登录成功、超时或被拒后会自动撤回。"""

# Appended to the QR prompt when binding is started in a group chat.
GROUP_QR_WARNING = (
    "\n\n群聊中扫码请注意：二维码等同于登录凭证，不要转发给他人。\n"
    "谁先扫码，TA 的森空岛账号就会绑定到发起指令的这个人名下。"
)

NO_BINDING_TEXT = "你还没有绑定账号。发送 `ark绑定` 扫码登录即可。"

WELCOME_TEXT = (
    "欢迎使用罗德岛终端。\n"
    "直接扫描下方二维码绑定森空岛。\n"
    "每天发送 `ark签到` 即可签到，发送 `ark订阅签到` 可开启群内签到通知。"
)

# Sūyóu (QQ official) uses openids; the bind plugin keeps the openid -> QQ map.
SUYOU_ROSTER_DB = Path(
    r"C:\Users\wuxim\data\plugin_data\suyou_bind\persons.db"
)

# Substrings that indicate the stored passport token is no longer usable.
# Do not include a bare HTTP 403 here: Skland also uses 403 for permission and
# rate-limit responses, and deleting the binding on those would be destructive.
AUTH_ERROR_MARKERS = ("未登录", "登录失效", "凭证失效", "失效", "过期", "unauthorized", "401")

# 森空岛限流时网关可能直接回 405 / 429，或者给出「请求过多」这类文案。这类失败
# 退避重试一下通常就过，不该让用户以为插件坏了，更不该清掉绑定。
RATE_LIMIT_MARKERS = (
    "405",
    "429",
    "请求过多",
    "请求频繁",
    "风控",
    "限流",
    "too many requests",
    "rate limit",
)

# How many source images to forward when a card cannot be rendered; the rest are
# reachable through `ark公告 <编号>`.
_MAX_FALLBACK_IMAGES = 6

# Every command is namespaced with ark so that it can never collide with the
# Endfield plugin (which registers bare 理智 / 便签 / 签到 / 扫码绑定 ... and a
# permissive "xx面板" regex). Keep this prefix on every command.
CMD_PREFIX = "ark"

HELP_TEXT = """罗德岛终端 · 明日方舟助手

所有指令以 `ark` 开头，避免与终末地插件（zmd）的同名指令冲突。

【账号绑定】
ark绑定              使用森空岛 APP 扫码登录（唯一登录方式）
ark绑定列表          查看所有绑定账号
ark切换绑定 <序号>    切换主账号
ark删除绑定 <序号>    解绑指定账号

【数据查询】
ark便签              账号总览
ark理智              理智与回满时间
ark干员列表          已持有干员图鉴
ark干员 <干员名>      单个干员详情

【DPS 查询】
arkdps <干员>        DPS / 总伤 / 榜单排名（出图）
arkdps <干员> <技能> 指定技能序号或技能名片段，如 arkdps 能天使 3

【日常玩法】
ark基建              基建设施与干员心情
ark剿灭              剿灭作战与本周合成玉
ark肉鸽              集成战略收藏品与投资
ark任务              每日/每周任务与周常奖励
ark公招              公开招募栏位状态

【卫戍协议】
ark卫戍战绩 [局数]   默认 15 局；数字前空格可省；30 局以内一张长图，超过每 20 局一张
ark卫戍成功          卫戍协议最近 15 局成功战绩（出图）
ark卫戍便签          卫戍协议统计便签（出图）
ark卫戍总排名        所有绑定角色的卫戍奖杯排行（出图）
ark卫戍群排名        本群成员的卫戍奖杯排行（出图）
连胜榜              卫戍协议连胜榜：@机器人说「连胜榜」即可，只算终极模拟，赢一把 +1，断一把归零
ark<盟约>排行榜 [数量]  单个盟约的叠层排行，写「排行榜/排行/榜」都行，默认前 10，结尾加「刷新」强制重采（出图）

【官方公告】
ark公告              公告列表（`ark公告 <编号>` 看正文）
ark订阅公告 / ark取消订阅公告  新公告推送到当前会话

【抽卡】
ark当期抽卡记录      当期卡池抽卡记录（出图）
ark抽卡分析          抽卡统计与出货分析（出图；加“同步”强制刷新）

【签到与提醒】
ark签到              森空岛签到（明日方舟 + 终末地·测试）
ark订阅理智 / ark取消订阅理智  理智回满推送
ark订阅签到 / ark取消订阅签到  群内签到结果通知

【下载与彩蛋】
/arkmaa              MAA 最新稳定版 Windows x64 镜像下载
/ark海嗣             随机发送海嗣动图
/ark插件仓库         罗德岛终端 GitHub 仓库（附国内镜像节点）

账号凭证仅保存在本机，且不会在任何回复中回显。

本插件纯公益，禁止售卖。遇到收费代装、收费代挂的一律不是本人，别付钱。

群聊直接发送以 ark 开头的指令即可，不用 @ 机器人；斜杠可加可不加。
"""

# Structured copy of HELP_TEXT used by the rendered help card.
HELP_SECTIONS = [
    {
        "title": "下载与彩蛋",
        "items": [
            {"cmd": "/arkmaa", "desc": "MAA 最新稳定版 Windows x64 镜像下载"},
            {"cmd": "/ark海嗣", "desc": "随机发送海嗣动图"},
            {"cmd": "/ark插件仓库", "desc": "罗德岛终端 GitHub 仓库（附国内镜像节点）"},
        ],
    },
    {
        "title": "账号绑定",
        "items": [
            {"cmd": "ark绑定", "desc": "森空岛 APP 扫码登录（唯一登录方式）"},
            {"cmd": "ark绑定列表", "desc": "查看所有绑定账号"},
            {"cmd": "ark切换绑定 <序号>", "desc": "切换主账号"},
            {"cmd": "ark删除绑定 <序号>", "desc": "解绑指定账号"},
        ],
    },
    {
        "title": "数据查询",
        "items": [
            {"cmd": "ark便签", "desc": "账号总览"},
            {"cmd": "ark理智", "desc": "理智与回满时间"},
            {"cmd": "ark干员列表", "desc": "已持有干员图鉴"},
            {"cmd": "ark干员 <干员名>", "desc": "单个干员详情"},
        ],
    },
    {
        "title": "DPS 查询",
        "items": [
            {"cmd": "arkdps <干员>", "desc": "DPS / 总伤 / 榜单排名（出图）"},
            {
                "cmd": "arkdps <干员> <技能>",
                "desc": "指定技能序号或技能名片段，如 arkdps 能天使 3",
            },
        ],
    },
    {
        "title": "日常玩法",
        "items": [
            {"cmd": "ark基建", "desc": "基建设施与干员心情"},
            {"cmd": "ark剿灭", "desc": "剿灭作战与本周合成玉"},
            {"cmd": "ark肉鸽", "desc": "集成战略收藏品与投资"},
            {"cmd": "ark任务", "desc": "每日/每周任务与周常奖励"},
            {"cmd": "ark公招", "desc": "公开招募栏位状态"},
        ],
    },
    {
        "title": "卫戍协议",
        "items": [
            {"cmd": "ark卫戍战绩 [局数]", "desc": "默认 15 局；数字前空格可省；30 局以内一张长图；超过 30 局每 20 局一张（可合并转发时合成一条聊天记录）"},
            {"cmd": "ark卫戍成功", "desc": "卫戍协议最近 15 局成功战绩（出图）"},
            {"cmd": "ark卫戍便签", "desc": "卫戍协议统计便签（出图）"},
            {"cmd": "ark卫戍总排名", "desc": "所有绑定角色的卫戍奖杯排行（出图，每次实时刷新）"},
            {"cmd": "ark卫戍群排名", "desc": "本群成员的卫戍奖杯排行（出图）"},
            {"cmd": "连胜榜", "desc": "卫戍协议连胜榜，@机器人直接说「连胜榜」；只算终极模拟，赢一把 +1，断一把归零（出图）"},
            {
                "cmd": "ark<盟约>排行榜 [数量]",
                "desc": "单个盟约的叠层排行，默认前 10；写「排行榜 / 排行 / 榜」都行，如 迅捷排行 20，结尾加「刷新」强制重采（出图）",
            },
        ],
    },
    {
        "title": "官方公告",
        "items": [
            {"cmd": "ark公告", "desc": "公告列表，可带编号看正文"},
            {"cmd": "ark订阅公告 / ark取消订阅公告", "desc": "新公告推送到当前会话"},
        ],
    },
    {
        "title": "抽卡",
        "items": [
            {"cmd": "ark当期抽卡记录", "desc": "当期卡池的抽卡记录（出图）"},
            {
                "cmd": "ark抽卡分析",
                "desc": "抽卡统计与出货分析（出图；加“同步”强制刷新）",
            },
        ],
    },
    {
        "title": "签到与提醒",
        "items": [
            {"cmd": "ark签到", "desc": "森空岛签到（明日方舟 + 终末地·测试）"},
            {"cmd": "ark订阅理智 / ark取消订阅理智", "desc": "理智回满推送到当前会话"},
            {"cmd": "ark订阅签到 / ark取消订阅签到", "desc": "群内签到结果通知"},
        ],
    },
]


@register(PLUGIN_NAME, "Coe", "罗德岛终端", PLUGIN_VERSION)
class ArknightsPlugin(Star):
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
                {"arkmaa", "ark海嗣", "ark插件仓库", "连胜榜"}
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
        )
        # Launch Chromium during startup so the first card does not pay for it.
        self._render_warm_task = asyncio.create_task(self._renderer.start())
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
            )
            self.scheduler.add_job(
                self._recover_sign_job,
                IntervalTrigger(minutes=15),
                id="arknights_sign_delivery_recovery",
                replace_existing=True,
                max_instances=1,
                coalesce=True,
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
                "用法：arkdps <干员> [技能序号或技能名片段]",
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

    async def _render(self, template: str, data: dict[str, Any]) -> Path | None:
        """Render a card image.

        Args:
            template: Template filename inside the plugin's ``templates`` dir.
            data: Template variables.

        Returns:
            Path of the rendered image, or ``None`` when rendering is unavailable
            so the caller can fall back to text.
        """
        if self._renderer is None:
            cache_dir = (
                Path(get_astrbot_plugin_data_path()) / PLUGIN_NAME / "render_cache"
            )
            self._renderer = Renderer(
                self._templates_dir,
                cache_dir,
                int(self.config.get("render_timeout", 30000) or 30000),
                proxy_url=str(self.config.get("asset_proxy_url") or ""),
            )
        if self._base_css is None:
            try:
                self._base_css = (self._templates_dir / "base.css").read_text(
                    encoding="utf-8"
                )
            except OSError as exc:
                logger.error("读取 base.css 失败: %s", exc)
                self._base_css = ""
        payload: dict[str, Any] = {
            "base_css": self._base_css,
            "version": PLUGIN_VERSION,
        }
        payload.update(data)
        try:
            return await asyncio.wait_for(
                self._renderer.render_html(template, payload),
                timeout=120 if template == "operator_list.html" else 30,
            )
        except TimeoutError:
            logger.warning("Card rendering timed out: %s", template)
            return None

    async def _render_detail_card(
        self, item: dict[str, Any], detail: dict[str, Any], note: str
    ) -> tuple[Path | None, bool]:
        """Render a detail card, retrying with just the cover when too tall.

        Args:
            item: Announcement record (title, date, group labels).
            detail: Body payload with ``body_html``, ``text``, ``images`` and
                ``image_total``.
            note: Line appended to the trimmed card explaining what was left out.

        Returns:
            Pair ``(image, trimmed)``. ``image`` is the rendered path, or ``None``
            when even the cover-only card cannot be rendered. ``trimmed`` is
            ``True`` only when the cover-only retry produced that image; it is
            ``False`` when the first render succeeded, when no retry was
            attempted, or when the result is ``None``.
        """
        image = await self._render(
            "announce_detail.html", {"announce": {**item, **detail}}
        )
        images = detail.get("images") or []
        if image is not None or len(images) <= 1:
            return image, False
        total = len(images)
        image = await self._render(
            "announce_detail.html",
            {
                "announce": {
                    **item,
                    **detail,
                    "body_html": _body_html(str(detail.get("text") or ""), images[:1])
                    + f"<p>{html_module.escape(note)}</p>",
                    "image_total": total,
                }
            },
        )
        return image, image is not None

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

    @staticmethod
    def _qr_png(data: str) -> bytes:
        """Render arbitrary text as a PNG QR code.

        The Skland login URL uses the ``hypergryph://`` custom scheme, so it has
        to be shown as an image rather than sent as a link.

        Args:
            data: Payload to encode.

        Returns:
            PNG image bytes.
        """
        qr = qrcode.QRCode(box_size=8, border=2)
        qr.add_data(data)
        qr.make(fit=True)
        buffer = io.BytesIO()
        qr.make_image(fill_color="black", back_color="white").save(buffer, format="PNG")
        return buffer.getvalue()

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

    async def _user_key(self, event: AstrMessageEvent) -> str:
        """Resolve the binding-store key for this event.

        Native NapCat uses the QQ number directly.  The new QQ-official bot
        uses an openid, so fall back to the migrated roster mapping and reuse
        the existing QQ-keyed binding.
        """
        raw = str(event.get_sender_id())
        user = await self.store.get_user(raw)
        if user and user.get("bindings"):
            return raw
        qq = self._roster_qq(raw)
        if qq:
            mapped = await self.store.get_user(qq)
            if mapped and mapped.get("bindings"):
                return qq
        return raw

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
            else "欢迎回来。每天发送 `ark签到` 即可签到，发送 `ark订阅签到` 可开启群内签到通知。"
        )
        if not resolved:
            async for result in self.bind_by_qr(event):
                yield result
        event.stop_event()

    async def _resolve_binding(
        self, event: AstrMessageEvent
    ) -> tuple[dict[str, Any], dict[str, Any]] | None:
        """Look up the caller's current account and primary role.

        Args:
            event: Incoming message event.

        Returns:
            Tuple of the user record and the primary binding, or ``None`` when
            the caller has no usable binding.
        """
        user = await self.store.get_user(await self._user_key(event))
        if not user or not user.get("bindings"):
            return None
        primary = str(user.get("primary_uid") or "")
        binding = next(
            (b for b in user["bindings"] if str(b.get("uid")) == primary),
            user["bindings"][0],
        )
        return user, binding

    async def _complete_binding(
        self, user_key: str, token: str, umo: str = ""
    ) -> str | None:
        """Validate a passport token and persist the resulting bindings.

        The token is exercised through the real authorization chain rather than
        the lightweight account endpoint, so a token that cannot actually read
        game data is rejected up front.

        Args:
            user_key: Platform user identifier.
            token: Hypergryph passport token.
            umo: Session that initiated the binding, stored for later pushes.

        Returns:
            A user facing error message, or ``None`` on success.
        """
        try:
            authorization = await self.skland.get_authorization(token)
            cred = await self.skland.get_credential(authorization)
            bindings = await self.skland.get_binding_list(cred)
            endfield_roles = await self.skland.get_endfield_roles(cred)
        except SklandError as exc:
            return f"绑定失败：{exc}"
        if not bindings and not endfield_roles:
            return (
                "该账号下没有找到明日方舟或终末地角色，"
                "请确认已在森空岛绑定角色后重试。"
            )

        limit = int(self.config.get("max_bindings", 5) or 0)
        truncated = False
        if limit and len(bindings) > limit:
            bindings = bindings[:limit]
            truncated = True

        nickname = (
            bindings[0].nickname
            if bindings
            else str((endfield_roles[0] or {}).get("nick_name") or "")
        )
        await self.store.upsert_auth(
            user_key,
            token,
            nickname,
            [binding.to_dict() for binding in bindings],
            umo=umo,
            endfield_roles=endfield_roles,
        )
        suffix = f"（仅保留前 {limit} 个明日方舟角色）" if truncated else ""
        parts = []
        if bindings:
            parts.append(f"{len(bindings)} 个明日方舟角色")
        if endfield_roles:
            parts.append(f"{len(endfield_roles)} 个终末地角色")
        return (
            f"绑定成功，共 {'、'.join(parts)}{suffix}。\n"
            "已兼容终末地签到（测试）。"
        )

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

    @filter.command("ark绑定")
    async def bind_by_qr(self, event: AstrMessageEvent):
        """Bind an account by scanning a QR code with the Skland app."""
        if not event.is_private_chat():
            event.stop_event()
            yield event.plain_result(
                "为了保护账号隐私，群聊里不发送绑定二维码。\n"
                "请先添加机器人为好友，然后在私聊发送 `ark绑定` 完成绑定。"
            )
            return
        user_key = await self._user_key(event)
        try:
            qr = await self.hypergryph.create_qr()
        except HypergryphError as exc:
            yield event.plain_result(f"获取二维码失败：{exc}")
            return
        if not qr["scan_id"] or not qr["scan_url"]:
            yield event.plain_result("获取二维码失败，请稍后重试。")
            return

        # A QR code is a credential: in a group anyone reading the chat could
        # scan it first and bind their own account under the sender's id, so the
        # in-group copy says so plainly.
        prompt = QR_PROMPT
        if not event.is_private_chat():
            prompt += GROUP_QR_WARNING
        png = self._qr_png(qr["scan_url"])
        message_id = await self._send_qr_raw(event, png, prompt)
        # Start polling before yielding the fallback result.  The framework
        # consumes an async-generator handler only until its first result in
        # some paths; creating the task after ``yield`` left the QR displayed
        # but never polled, so a successful scan never completed the binding.
        task = asyncio.create_task(
            self._poll_qr_login(
                user_key,
                qr["scan_id"],
                event.unified_msg_origin,
                event,
                message_id,
            )
        )
        self._qr_tasks.add(task)
        task.add_done_callback(self._qr_tasks.discard)
        if message_id is None:
            yield event.chain_result(
                [
                    Plain(prompt),
                    Image.fromBytes(png),
                ]
            )
        else:
            # The QR goes out through the raw platform client, which bypasses
            # AstrMessageEvent.send() and therefore never sets _has_send_oper.
            # Without this the pipeline sees "woken by prefix, nothing sent" and
            # runs the LLM as well, so the group gets a QR plus a second reply.
            event.stop_event()

    async def _send_qr_raw(
        self, event: AstrMessageEvent, png: bytes, prompt: str
    ) -> int | None:
        """Send the QR image and its instructions through the platform client.

        Used to capture the platform message id so the QR can be recalled once it
        is no longer valid. Returns ``None`` when the platform does not support
        this, in which case the caller falls back to a normal reply.

        Args:
            event: Incoming message event.
            png: QR image bytes.
            prompt: Instruction text sent alongside the image.

        Returns:
            The platform message id, or ``None``.
        """
        try:
            if event.get_platform_name() != "aiocqhttp":
                return None
            payload = [
                {
                    "type": "image",
                    "data": {"file": f"base64://{base64.b64encode(png).decode()}"},
                },
                {"type": "text", "data": {"text": prompt}},
            ]
            group_id = event.get_group_id()
            if group_id:
                result = await event.bot.send_group_msg(
                    group_id=int(group_id), message=payload
                )
            else:
                result = await event.bot.send_private_msg(
                    user_id=int(event.get_sender_id()), message=payload
                )
            if result:
                return int(result.get("message_id"))
        except Exception as exc:  # noqa: BLE001 - fall back to a normal reply
            logger.warning("发送二维码失败，改用普通消息: %s", exc)
        return None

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

    async def _poll_qr_login(
        self,
        user_key: str,
        scan_id: str,
        umo: str,
        event: AstrMessageEvent,
        message_id: int | None,
    ) -> None:
        """Poll a QR login until it is confirmed, rejected or expires.

        Args:
            user_key: Platform user identifier.
            scan_id: QR session identifier.
            umo: Session used to deliver the result.
            event: Original event, used for recalling the QR message.
            message_id: Platform message id of the QR image, if known.
        """
        deadline = time.time() + QR_TIMEOUT
        try:
            while time.time() < deadline:
                await asyncio.sleep(QR_POLL_INTERVAL)
                try:
                    scan_code = await self.hypergryph.poll_qr(scan_id)
                except HypergryphError as exc:
                    await self._notify(umo, f"扫码登录失败：{exc}")
                    return
                if not scan_code:
                    continue
                try:
                    token = await self.hypergryph.get_token_by_scan_code(scan_code)
                except HypergryphError as exc:
                    await self._notify(umo, f"扫码登录失败：{exc}")
                    return
                result = await self._complete_binding(user_key, token, umo)
                await self._notify(umo, result or "扫码绑定成功。")
                return
            await self._notify(umo, "二维码已过期，请重新发送 `ark绑定`。")
        finally:
            await self._recall(event, message_id)

    @filter.command("ark绑定列表")
    async def list_bindings(self, event: AstrMessageEvent):
        """List every account bound by the caller."""
        user = await self.store.get_user(await self._user_key(event))
        if not user or not user.get("bindings"):
            yield event.plain_result(NO_BINDING_TEXT)
            return
        primary = str(user.get("primary_uid") or "")
        lines = [f"共 {len(user['bindings'])} 个绑定角色："]
        for index, binding in enumerate(user["bindings"], 1):
            uid = str(binding.get("uid") or "")
            mark = " ← 当前" if uid == primary else ""
            lines.append(
                f"{index}. {binding.get('nick_name') or '未知'} · "
                f"{binding.get('channel_name') or '未知服'} · uid ...{uid[-4:]}{mark}"
            )
        lines.append("使用 `ark切换绑定 <序号>` 或 `ark删除绑定 <序号>` 管理。")
        yield event.plain_result("\n".join(lines))

    @filter.command("ark切换绑定")
    async def switch_binding(self, event: AstrMessageEvent):
        """Switch the primary role used by data queries."""
        args = self._args(event)
        user_key = await self._user_key(event)
        user = await self.store.get_user(user_key)
        if not user or not user.get("bindings"):
            yield event.plain_result("你还没有绑定账号。")
            return
        index = self._parse_index(args[0] if args else "")
        if index is None or not 0 <= index < len(user["bindings"]):
            yield event.plain_result(
                f"序号无效。请使用 `ark绑定列表` 查看序号（1-{len(user['bindings'])}）。"
            )
            return
        target = user["bindings"][index]
        await self.store.set_primary(user_key, str(target.get("uid")))
        yield event.plain_result(f"已切换到 {target.get('nick_name') or '未知角色'}。")

    @filter.command("ark删除绑定")
    async def delete_binding(self, event: AstrMessageEvent):
        """Remove one bound role."""
        args = self._args(event)
        user_key = await self._user_key(event)
        user = await self.store.get_user(user_key)
        if not user or not user.get("bindings"):
            yield event.plain_result("你还没有绑定账号。")
            return
        index = self._parse_index(args[0] if args else "")
        if index is None or not 0 <= index < len(user["bindings"]):
            yield event.plain_result(
                f"序号无效。请使用 `ark绑定列表` 查看序号（1-{len(user['bindings'])}）。"
            )
            return
        target = user["bindings"][index]
        uid = str(target.get("uid"))
        await self.store.delete_binding(user_key, uid)
        remaining = await self.store.get_user(user_key)
        if not remaining:
            yield event.plain_result(
                f"已删除 {target.get('nick_name') or '该角色'}，你已没有绑定账号。"
            )
            return
        yield event.plain_result(f"已删除 {target.get('nick_name') or '该角色'}。")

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
            # can re-run `ark绑定` if the credential is really dead.
            logger.warning("Credential rejected (%s); keeping binding", text[:200])
            return (
                "森空岛拒绝了这次请求（可能是临时风控/限流）。"
                "绑定不会被自动清除，请稍后重试；"
                "如果一直失败，再发送 `ark绑定` 重新扫码。"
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
    def _to_binding(entry: dict[str, Any]) -> UserBinding:
        """Convert a stored binding record back into a ``UserBinding``.

        Args:
            entry: Stored binding dictionary.

        Returns:
            The equivalent binding object.
        """
        return UserBinding(
            uid=str(entry.get("uid") or ""),
            game_id=str(entry.get("game_id") or "1"),
            nickname=str(entry.get("nick_name") or ""),
            channel_name=str(entry.get("channel_name") or ""),
        )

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
            "发送 `ark取消订阅理智` 可关闭。"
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

    async def _refresh_binding_names(
        self,
        user_key: str,
        user: dict[str, Any],
        cred: Any,
    ) -> None:
        """Refresh stored Arknights nicknames from the current player profile."""
        names: dict[str, str] = {}
        for binding in user.get("bindings") or []:
            uid = str(binding.get("uid") or "")
            if not uid:
                continue
            try:
                info = await self.skland.get_player_info(cred, uid)
            except SklandError as exc:
                logger.debug("[签到] 刷新昵称失败 %s: %s", uid, exc)
                continue
            status = info.get("status") or {}
            name = str(status.get("name") or "").strip()
            if name:
                binding["nick_name"] = name
                names[uid] = name
        if names:
            await self.store.update_binding_names(user_key, names)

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

    async def _auto_sign_job(self) -> None:
        """Resume today's sign-ins and retry only undelivered summaries."""
        async with self._sign_lock:
            day = datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()
            journal = self._read_sign_journal()
            record = journal.setdefault(day, {"users": {}, "delivered": []})
            users = await self.store.all_users()
            if not users:
                return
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
                        await notifier(user_key, user, day, lines)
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
                "用法：ark干员 <干员名>\n"
                "例如：ark干员 阿米娅\n"
                "发送 `ark干员列表` 可查看已持有的干员。"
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
                f"未找到干员「{name}」。发送 `ark干员列表` 可查看已持有的干员。"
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

    def _load_garrison_best(self) -> dict[str, int]:
        """Return remembered best solo protocol levels keyed by role uid."""
        try:
            data = json.loads(self._garrison_best_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        if not isinstance(data, dict):
            return {}
        best: dict[str, int] = {}
        for uid, value in data.items():
            try:
                best[str(uid)] = int(value)
            except (TypeError, ValueError):
                continue
        return best

    def _save_garrison_best(self, best: dict[str, int]) -> None:
        """Persist remembered best solo protocol levels."""
        try:
            self._garrison_best_path.parent.mkdir(parents=True, exist_ok=True)
            self._garrison_best_path.write_text(
                json.dumps(best, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except OSError:
            logger.warning("Failed to save garrison best records", exc_info=True)

    def _load_garrison_rank(self) -> dict[str, dict[str, Any]]:
        """Return cached garrison trophy rows keyed by role uid."""
        try:
            data = json.loads(self._garrison_rank_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        if not isinstance(data, dict):
            return {}
        rows: dict[str, dict[str, Any]] = {}
        for uid, row in data.items():
            if isinstance(row, dict) and row.get("trophy") is not None:
                rows[str(uid)] = row
        return rows

    def _save_garrison_rank(self, rows: dict[str, dict[str, Any]]) -> None:
        """Persist the garrison trophy ranking cache."""
        try:
            self._garrison_rank_path.parent.mkdir(parents=True, exist_ok=True)
            self._garrison_rank_path.write_text(
                json.dumps(rows, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except OSError:
            logger.warning("Failed to save garrison rank cache", exc_info=True)

    def _garrison_bonds_file(self) -> Path:
        """File holding every bond name the guide exposes, for command parsing."""
        return (
            Path(get_astrbot_plugin_data_path())
            / PLUGIN_NAME
            / "garrison_bonds.json"
        )

    def _load_garrison_bonds(self) -> list[str]:
        """Return the cached bond-name list used to validate bare commands."""
        try:
            data = json.loads(self._garrison_bonds_file().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        if not isinstance(data, list):
            return []
        return [str(name) for name in data if str(name)]

    def _save_garrison_bonds(self, names: list[str]) -> None:
        """Persist the guide's bond names so bare commands can be validated."""
        try:
            path = self._garrison_bonds_file()
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(
                json.dumps(sorted(set(names)), ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except OSError:
            logger.warning("Failed to save garrison bond names", exc_info=True)

    # ── 奖杯显示覆盖（只改显示，不动森空岛数据）───────────────

    def _trophy_override_path(self) -> Path:
        return (
            Path(get_astrbot_plugin_data_path())
            / PLUGIN_NAME
            / "trophy_override.json"
        )

    def _load_trophy_override(self) -> dict[str, dict[str, Any]]:
        """Return ``{name: {"value": int, "active": bool}}``."""
        try:
            raw = json.loads(self._trophy_override_path().read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        if not isinstance(raw, dict):
            return {}
        targets = raw.get("targets")
        if isinstance(targets, dict):
            out: dict[str, dict[str, Any]] = {}
            for name, item in targets.items():
                if not isinstance(item, dict):
                    continue
                try:
                    value = int(item.get("value"))
                except (TypeError, ValueError):
                    continue
                out[str(name)] = {
                    "value": value,
                    "active": bool(item.get("active")),
                }
            return out
        # 旧格式（单目标）自动迁移
        name = str(raw.get("target") or "").strip()
        if not name:
            return {}
        try:
            value = int(raw.get("value"))
        except (TypeError, ValueError):
            return {}
        return {name: {"value": value, "active": bool(raw.get("enabled"))}}

    def _save_trophy_override(self, targets: dict[str, dict[str, Any]]) -> None:
        path = self._trophy_override_path()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(
                json.dumps({"targets": targets}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except OSError:
            logger.warning("Failed to save trophy override", exc_info=True)

    def _apply_trophy_override(
        self, rows: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """Override one character's displayed trophy count.

        只影响展示：缓存文件里仍是森空岛的真实数据；改值之后按新的奖杯数
        重新排名，其余行相对顺序保持稳定。
        """
        targets = self._load_trophy_override()
        if not targets:
            return rows
        out = []
        for row in rows:
            name = str(row.get("name") or "")
            base = re.sub(r"#\d+$", "", name).strip()
            hit = None
            for target, item in targets.items():
                if not item.get("active"):
                    continue
                if target in name or base == target:
                    hit = item
                    break
            if hit is not None:
                out.append(
                    {
                        **row,
                        "trophy": int(hit["value"]),
                        "trophy_overridden": True,
                    }
                )
            else:
                out.append(dict(row))
        return sorted(
            out,
            key=lambda row: (
                int(row.get("trophy") or 0),
                int(row.get("records") or 0),
            ),
            reverse=True,
        )

    @filter.llm_tool(name="garrison_trophy_override")
    async def garrison_trophy_override(
        self,
        event: AstrMessageEvent,
        action: str,
        value: int = 0,
        target: str = "",
    ):
        """调整卫戍排名里某个角色显示的奖杯数（仅管理员可用，不影响森空岛真实数据）。

        Args:
            action (str): "toggle" 在覆盖值与森空岛真实值之间来回切换；"set" 设置新的覆盖值（必须同时给出 value）。
            value (int): 仅 action="set" 时使用，要显示的奖杯数。
            target (str): 角色名，默认「爱卡队友牌」。

        Returns:
            str: 操作后的显示状态说明。
        """
        allowed = {"2966258135", "AC4951655ABFDE8295789753C99B560B"}
        sender = str(event.get_sender_id() or "")
        is_admin = False
        try:
            is_admin = bool(event.is_admin())
        except Exception:  # noqa: BLE001
            is_admin = False
        if sender not in allowed and not is_admin:
            logger.warning("[trophy] 非管理员尝试修改奖杯显示: %s", sender)
            return "只有管理员可以修改卫戍排名的奖杯显示。"

        targets = self._load_trophy_override()
        action = (action or "").strip().lower()
        name = (target or "爱卡队友牌").strip()

        if action == "list":
            if not targets:
                return "当前没有修改任何人的奖杯显示。"
            lines = [
                "%s：%s 杯（%s）"
                % (n, i["value"], "生效中" if i.get("active") else "已恢复真实值")
                for n, i in targets.items()
            ]
            return "当前覆盖状态：\n" + "\n".join(lines)

        if action == "set":
            if not value:
                return "需要先告诉我要显示的奖杯数（整数）。"
            targets[name] = {"value": int(value), "active": True}
            self._save_trophy_override(targets)
            return (
                f"已把「{name}」的奖杯显示改为 {value}（只改显示，森空岛数据未变），"
                "榜单会按新数值重排。"
            )

        if action == "toggle":
            item = targets.get(name)
            if item is None:
                # 允许只报名字就回退到默认那个人
                if not target and targets:
                    name = next(iter(targets))
                    item = targets[name]
            if item is None:
                return f"「{name}」还没设过覆盖值，先说一个你想显示的杯数。"
            item["active"] = not bool(item.get("active"))
            targets[name] = item
            self._save_trophy_override(targets)
            if item["active"]:
                return f"已恢复覆盖：「{name}」显示 {item['value']} 杯。"
            return f"已恢复真实数据：「{name}」现在显示森空岛实际奖杯。"

        return "未知操作，支持 set（改成多少）/ toggle（改回来）/ list（看当前）。"

    async def _collect_garrison_rank(
        self,
        force: bool = False,
        owner_keys: set[str] | None = None,
        ttl: int | None = None,
    ) -> tuple[list[dict[str, Any]], int]:
        """Collect trophy totals for stored Arknights bindings.

        Args:
            force: Refresh every entry even when the cache is still fresh.
            owner_keys: When given, only bindings owned by these store keys
                (QQ numbers / openids) are considered — this is how the group
                ranking narrows the pool to the current group.
            ttl: Cache lifetime in seconds; defaults to six hours. The bond
                ranking passes a short TTL so a game played minutes ago still
                shows up on its board.

        Returns:
            Ordered rows and the refresh timestamp.
        """
        cache = self._load_garrison_rank()
        now = int(time.time())
        ttl = int(ttl if ttl is not None else 6 * 3600)
        rows: dict[str, dict[str, Any]] = {}
        stale: dict[str, dict[str, Any]] = {}
        for uid, row in cache.items():
            owner = str(row.get("owner") or "")
            if owner_keys is not None and owner not in owner_keys:
                continue
            if not force and now - int(row.get("updated_at") or 0) < ttl and int(row.get("v") or 0) >= RANK_CACHE_VERSION:
                rows[uid] = row
            else:
                stale[uid] = row

        users = await self.store.all_users()
        if owner_keys is not None:
            users = {
                key: value for key, value in users.items() if key in owner_keys
            }
        # 全量排名要给每个绑定各发几个请求，并发压太高会撞上森空岛限流（用户
        # 看到的就是「请求失败: HTTP 405」）。凭证和 guide resource 都不再按账号
        # 重复取（它们本来就和账号无关），实际只剩一个 history-log，4 并发 +
        # 很小的抖动就够快，也不至于打满网关。
        semaphore = asyncio.Semaphore(4)
        bonds_written = False
        # 一次采集内共享的赛季资源表：所有账号拿到的是同一份，重复取纯属浪费。
        shared_resource: dict[str, Any] = {}
        resource_lock = asyncio.Lock()

        async def crawl_resource(cred) -> dict[str, Any] | None:
            """Fetch the guide resource once per crawl and share it."""
            if "data" in shared_resource:
                return shared_resource["data"]
            async with resource_lock:
                if "data" not in shared_resource:
                    try:
                        shared_resource["data"] = await self.skland.get_garrison_resource(
                            cred
                        )
                    except (SklandError, GarrisonError) as exc:
                        logger.debug("[卫戍排名] 赛季资源获取失败: %s", exc)
                        return None
                return shared_resource.get("data")

        credentials = getattr(self, "_credential_cache", None)
        if credentials is None:
            self._credential_cache = credentials = {}

        async def crawl_credential(token: str):
            """Reuse a credential for ten minutes instead of re-granting it."""
            key = ("", token)
            now_ts = time.time()
            stored = credentials.get(key)
            if stored and stored[0] > now_ts:
                return stored[1]
            cred = await self.skland.get_credential(
                await self.skland.get_authorization(token)
            )
            if len(credentials) > 200:
                credentials.clear()
            credentials[key] = (now_ts + 600, cred)
            return cred

        async def fetch_user(owner: str, user: dict[str, Any]) -> None:
            nonlocal bonds_written
            try:
                cred = await crawl_credential(str(user.get("token") or ""))
            except SklandError as exc:
                logger.debug("[卫戍排名] 凭证失效: %s", exc)
                return
            for binding in user.get("bindings") or []:
                uid = str(binding.get("uid") or "")
                if not uid or uid in rows:
                    continue
                async with semaphore:
                    # 每个账号之间错开一点，避免同时打满网关触发限流。
                    await asyncio.sleep(random.uniform(0.05, 0.2))
                    try:
                        resource = await crawl_resource(cred)
                        if resource is None:
                            resource, records = await GarrisonClient(
                                self.skland
                            ).fetch(cred, uid)
                        else:
                            _, records = await GarrisonClient(self.skland).fetch(
                                cred, uid, resource=resource
                            )
                    except (SklandError, GarrisonError) as exc:
                        logger.debug("[卫戍排名] %s 查询失败: %s", uid, exc)
                        continue
                    avatar = str((cache.get(uid) or {}).get("avatar") or "")
                    if not avatar:
                        # 头像几乎不变，缓存里有就不再请求 player/info。
                        try:
                            info = await self.skland.get_player_info(cred, uid)
                            avatar = str(
                                ((info or {}).get("status") or {})
                                .get("avatar", {})
                                .get("url")
                                or ""
                            )
                        except (SklandError, KeyError, TypeError, AttributeError) as exc:
                            logger.debug("[卫戍排名] %s 头像获取失败: %s", uid, exc)
                    if not bonds_written:
                        # 盟约全集只跟 guide resource 走，存一份给裸「xx排行榜」校验。
                        names = [
                            str(item.get("name") or "")
                            for item in (resource.get("bonds") or [])
                            if item.get("name")
                        ]
                        if names:
                            self._save_garrison_bonds(names)
                            bonds_written = True
                trophies = [
                    int(record.get("trophyAfter") or 0)
                    for record in records
                    if record.get("trophyAfter") is not None
                ]
                # 连胜榜用：只算终极模拟（ABYSS），从最近一把往回数，赢一把加一，
                # 遇败归零；其它难度不参与，既不加长也不打断。
                streak, last_game = current_streak(records)
                rows[uid] = {
                    "uid": uid,
                    "owner": owner,
                    "name": str(binding.get("nick_name") or uid),
                    "trophy": max(trophies) if trophies else 0,
                    "records": len(records),
                    "streak": streak,
                    "last_game": last_game,
                    "updated_at": now,
                    "v": RANK_CACHE_VERSION,
                    "avatar": avatar,
                    # 排行榜按「单盟约单局」排名：这里存该角色每一局终极模拟的
                    # 全部盟约层数，同一角色多局可以各自上榜，不合并、不去重。
                    "games": game_bond_rows(records, build_maps(resource)),
                }

        await asyncio.gather(
            *(fetch_user(owner, user) for owner, user in users.items()),
            return_exceptions=True,
        )
        for uid, row in stale.items():
            rows.setdefault(uid, row)
        merged = dict(cache)
        merged.update(rows)
        self._save_garrison_rank(merged)
        ordered = sorted(
            rows.values(),
            key=lambda row: (int(row.get("trophy") or 0), int(row.get("records") or 0)),
            reverse=True,
        )
        ordered = self._apply_trophy_override(ordered)
        return ordered, now

    async def _garrison_data(
        self, event: AstrMessageEvent
    ) -> tuple[tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any]] | None, str | None]:
        """Fetch the caller's raw garrison resource, records and player info."""
        resolved = await self._resolve_binding(event)
        if not resolved:
            return None, NO_BINDING_TEXT
        user, binding = resolved
        try:
            authorization = await self.skland.get_authorization(
                str(user.get("token") or "")
            )
            cred = await self.skland.get_credential(authorization)
            data = await self._player_data(user, binding)
            resource, records = await GarrisonClient(self.skland).fetch(
                cred, str(binding.get("uid") or "")
            )
        except (SklandError, GarrisonError) as exc:
            return None, await self._report_query_error(event, exc)
        return (resource, records, data), None

    async def _garrison_context(
        self,
        event: AstrMessageEvent,
        *,
        success_only: bool = False,
        limit: int = 15,
        offset: int = 0,
    ) -> tuple[dict[str, Any] | None, str | None]:
        """Fetch the caller's Stronghold Protocol card context."""
        payload, error = await self._garrison_data(event)
        if error or payload is None:
            return None, error
        resource, records, data = payload
        await self._gamedata.ensure()
        context = build_context(
            resource,
            records,
            data,
            self._gamedata.char_names,
            limit=limit,
            offset=offset,
            success_only=success_only,
        )
        return context, None

    @staticmethod
    def _garrison_text(context: dict[str, Any]) -> str:
        """Build the plain text fallback for a garrison card."""
        user = context["user"]
        lines = [
            f"卫戍协议战绩 · {context['heading']}",
            (
                f"uid {user['uid']} · Lv{user['level']} · {context['season_name']} · "
                f"{context['version']} · {context['phase_name']}"
                + (
                    f" · 助理 {user['secretary_name']}"
                    if user["secretary_name"]
                    else ""
                )
            ),
        ]
        for index, item in enumerate(context["records"], 1):
            lines.append(
                f"{index}. {item['title']} · 通关 {item['pass_round']} · "
                f"{item['mode']} · {item['strategy_name']} · {item['difficulty']}"
            )
            lines.append(
                f"   奖杯 {item['trophy_before']}→{item['trophy_after']} · "
                f"击杀 {item['kill_cnt']} · 金币 {item['coin_cost']}"
            )
        return "\n".join(lines)

    async def _show_garrison_card(
        self, event: AstrMessageEvent, *, success_only: bool = False
    ):
        """Render one garrison card and send it as an image."""
        context, error = await self._garrison_context(
            event, success_only=success_only
        )
        if error:
            yield event.plain_result(error)
            return
        if not context["records"]:
            yield event.plain_result(
                "没有查询到成功的卫戍协议战绩。"
                if success_only
                else "没有查询到卫戍协议战绩。"
            )
            return
        image = await self._render("garrison_recent.html", {"garrison": context})
        if image is None:
            yield event.plain_result(self._garrison_text(context))
            return
        yield event.chain_result([Image.fromFileSystem(str(image))])

    @filter.command(
        "ark卫戍战绩",
        alias={"ark卫戍", "ark卫戍记录"},
    )
    async def show_garrison(self, event: AstrMessageEvent, count: int = 0):
        """Show 15 games by default; up to 30 fit in one card, then 20 per page."""
        if count == 0:
            target = 15
        elif count < 0:
            yield event.plain_result("局数需在 1–100 之间。")
            return
        else:
            target = count

        if target > MAX_HISTORY:
            yield event.plain_result(
                "森空岛接口只提供最近 100 场记录，请重新发送（最多 100 局）。"
            )
            return
        if target > 50:
            yield event.plain_result("记录较多，生成可能有点慢，请稍等…")

        if target <= GARRISON_SINGLE_PAGE_LIMIT:
            context, error = await self._garrison_context(event, limit=target)
            if error:
                yield event.plain_result(error)
                return
            if not context["records"]:
                yield event.plain_result("没有查询到卫戍协议战绩。")
                return
            image = await self._render(
                "garrison_recent.html", {"garrison": context}
            )
            if image is None:
                yield event.plain_result(self._garrison_text(context))
                return
            yield event.chain_result([Image.fromFileSystem(str(image))])
            return

        payload, error = await self._garrison_data(event)
        if error or payload is None:
            yield event.plain_result(error or "查询失败")
            return
        resource, records, data = payload
        await self._gamedata.ensure()
        total = min(target, len(records))
        if total <= 0:
            yield event.plain_result("没有查询到卫戍协议战绩。")
            return
        # 超过单页上限：每 20 局一页。能否包成一条「聊天记录」看适配器，
        # QQ 官方接口不支持合并转发（发了是空白），所以按平台分流。
        pages: list = []
        for start in range(0, total, GARRISON_PAGE_SIZE):
            context = build_context(
                resource,
                records,
                data,
                self._gamedata.char_names,
                limit=GARRISON_PAGE_SIZE,
                offset=start,
            )
            end = start + len(context["records"])
            context["heading"] = (
                f"最近战绩 · 第 {start + 1}–{end} 局（共 {total} 局）"
            )
            image = await self._render(
                "garrison_recent.html", {"garrison": context}
            )
            if image is None:
                pages.append(Plain(self._garrison_text(context)))
            else:
                pages.append(Image.fromFileSystem(str(image)))
        if not pages:
            yield event.plain_result("没有查询到卫戍协议战绩。")
            return
        if self._supports_merged_forward(event):
            nodes = [
                Node(content=[page], name="卫戍战绩", uin="0")
                for page in pages
            ]
            yield event.chain_result([Nodes(nodes)])
            return
        yield event.chain_result(pages)

    @staticmethod
    def _supports_merged_forward(event: AstrMessageEvent) -> bool:
        """Only go-cqhttp style adapters can send a merged forward message."""
        platform = str(getattr(event, "get_platform_name", lambda: "")() or "")
        return platform == "aiocqhttp"

    @filter.regex(
        re.compile(
            r"^[/!！.。,，、]?\s*(?:~|～)?\s*"
            r"(?:ark卫戍战绩|ark卫戍记录|ark卫戍)(\d+)\s*$",
            re.IGNORECASE,
        )
    )
    async def show_garrison_tight(self, event: AstrMessageEvent):
        """Allow ``ark卫戍战绩20`` without a space before the count."""
        raw = event.get_message_str() if hasattr(event, "get_message_str") else ""
        match = re.match(
            r"^[/!！.。,，、]?\s*(?:~|～)?\s*"
            r"(?:ark卫戍战绩|ark卫戍记录|ark卫戍)(\d+)\s*$",
            raw or "",
            re.IGNORECASE,
        )
        if not match:
            return
        count = int(match.group(1))
        async for result in self.show_garrison(event, count=count):
            yield result

    @filter.command(
        "ark卫戍成功",
        alias={"ark卫戍成功战绩"},
    )
    async def show_garrison_success(self, event: AstrMessageEvent):
        """Show up to 15 of the most recent successful Stronghold games."""
        async for result in self._show_garrison_card(event, success_only=True):
            yield result

    @staticmethod
    def _garrison_note_text(note: dict[str, Any]) -> str:
        """Plain-text fallback for the Stronghold summary."""
        user = note["user"]
        lines = [
            f"卫戍便签 · {note['season_name']} {note['version']}",
            f"{user['name']} · uid {user['uid']} · Lv{user['level']}",
            f"总场数 {note['total_display']} · 通关 {note['pass']}（{note['pass_rate']:.1f}%）"
            f" · 奖杯 {note['trophy']} · 最佳记录 {note['best_label']} {note['best_level']}",
        ]
        if note["total"] >= 100:
            lines.append("森空岛接口只记录最近 100 场")
        for row in note["difficulties"]:
            lines.append(
                f"{row['label']}：{row['pass']}/{row['total']} "
                f"（{row['rate']:.1f}%）"
            )
        for row in note["modes"]:
            lines.append(
                f"{row['label']}：{row['pass']}/{row['total']} "
                f"（{row['rate']:.1f}%）"
            )
        lines.append(
            f"累计击杀 {note['kills']} · 累计花费 {note['coins']} 金币"
        )
        lines.append(f"记录区间 {note['start']} ~ {note['end']}")
        return "\n".join(lines)

    @filter.command(
        "ark卫戍便签",
        alias={"ark卫戍面板", "ark卫戍统计"},
    )
    async def show_garrison_note(self, event: AstrMessageEvent):
        """Show the Stronghold Protocol summary card."""
        payload, error = await self._garrison_data(event)
        if error or payload is None:
            yield event.plain_result(error or "查询失败")
            return
        resource, records, data = payload
        await self._gamedata.ensure()
        uid = str((data.get("status") or {}).get("uid") or "")
        best_records = self._load_garrison_best()
        historical_best = best_records.get(uid, 0) if uid else 0
        note = build_garrison_note_context(
            resource,
            records,
            data,
            self._gamedata.char_names,
            historical_best=historical_best,
        )
        if uid and note["best_level"] > historical_best:
            best_records[uid] = note["best_level"]
            self._save_garrison_best(best_records)
        if not note["total"]:
            yield event.plain_result("没有查询到卫戍协议战绩。")
            return
        image = await self._render("garrison_note.html", {"note": note})
        if image is None:
            yield event.plain_result(self._garrison_note_text(note))
            return
        yield event.chain_result([Image.fromFileSystem(str(image))])

    def _garrison_rank_entries(
        self,
        rows: list[dict[str, Any]],
        caller_uid: str,
        limit: int = 0,
    ) -> list[dict[str, Any]]:
        """Attach rank numbers and the caller marker to ranking rows."""
        if limit > 0:
            rows = rows[:limit]
        entries = []
        for index, row in enumerate(rows, 1):
            entries.append(
                {
                    **row,
                    "rank": index,
                    "is_me": bool(caller_uid and row.get("uid") == caller_uid),
                }
            )
        return entries

    async def _caller_uid(self, event: AstrMessageEvent) -> str:
        """Resolve the caller's primary binding uid, if any."""
        resolved = await self._resolve_binding(event)
        if not resolved:
            return ""
        return str(resolved[1].get("uid") or "")

    async def _emit_garrison_rank(
        self,
        event: AstrMessageEvent,
        entries: list[dict[str, Any]],
        updated: int,
        *,
        title: str,
        subtitle: str,
    ):
        """Render a garrison ranking card, falling back to plain text."""
        context = {
            "entries": entries,
            "total": len(entries),
            "updated": datetime.fromtimestamp(updated).strftime("%m-%d %H:%M"),
            "title": title,
            "subtitle": subtitle,
        }
        image = await self._render("garrison_rank.html", {"rank": context})
        if image is None:
            lines = [
                f"{title} · 共 {len(entries)} 个绑定角色",
                *[
                    f"{row['rank']}. {row['name']} · {row['trophy']} 杯"
                    for row in entries
                ],
            ]
            yield event.plain_result("\n".join(lines))
            return
        yield event.chain_result([Image.fromFileSystem(str(image))])

    async def _emit_streak_rank(
        self,
        event: AstrMessageEvent,
        entries: list[dict[str, Any]],
        active_total: int,
        updated: int,
    ):
        """Render the win-streak board, falling back to plain text."""
        for row in entries:
            last = int(row.get("last_game") or 0)
            row["last_text"] = (
                datetime.fromtimestamp(last).strftime("%m-%d %H:%M") if last else "—"
            )
        context = {
            "entries": entries,
            "total": active_total,
            "updated": datetime.fromtimestamp(updated).strftime("%m-%d %H:%M"),
            "title": "卫戍协议 · 连胜榜",
            "subtitle": (
                f"仅终极模拟 · 赢一把 +1，断一把归零 · 共 {active_total} 个角色在榜"
            ),
        }
        image = await self._render("garrison_streak.html", {"rank": context})
        if image is None:
            lines = [f"{context['title']}（共 {active_total} 个角色）"]
            lines += [
                f"{row['rank']}. {row['name']} · {row['streak']} 连胜"
                for row in entries
            ]
            yield event.plain_result("\n".join(lines))
            return
        yield event.chain_result([Image.fromFileSystem(str(image))])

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

    @filter.command("连胜榜", alias={"ark连胜榜", "卫戍连胜榜", "ark卫戍连胜榜"})
    async def show_streak_rank(self, event: AstrMessageEvent):
        """Show the live garrison win-streak board (终极模拟 only).

        Only 终极模拟 (``modeDifficulty == ABYSS``) games are counted, the same
        tier the bond rankings use. Only bindings whose newest counted game is
        a win make it onto the board: the streak is counted backwards from the
        latest record, so a single defeat resets it to 0 and drops that role off
        until it wins again.
        """
        rows, updated = await self._collect_garrison_rank(force=True)
        # 旧缓存（v4 及更早）里的 streak 是所有难度混算的结果，刷新失败的账号
        # 会带着旧值留在 rows 里；只认当前 schema 的条目，宁缺勿错。
        active = [
            row
            for row in rows
            if int(row.get("streak") or 0) >= 1
            and int(row.get("v") or 0) >= RANK_CACHE_VERSION
        ]
        if not active:
            yield event.plain_result(
                "现在没有人在连胜中。\n"
                "连胜榜只算终极模拟：最近一把终极作战还在赢才算，"
                "赢一把算 1 连胜，断一把立刻归零。"
            )
            return
        # 连胜数优先；同连胜的按最近一把的时间排，刚赢的在前。
        active.sort(
            key=lambda row: (int(row.get("streak") or 0), int(row.get("last_game") or 0)),
            reverse=True,
        )
        entries = self._garrison_rank_entries(
            active, await self._caller_uid(event), limit=40
        )
        async for result in self._emit_streak_rank(
            event, entries, len(active), updated
        ):
            yield result

    @filter.command(
        "ark卫戍总排名",
        alias={"ark卫戍排名", "ark卫戍总榜", "ark卫戍奖杯排名", "ark卫戍排行"},
    )
    async def show_garrison_rank(self, event: AstrMessageEvent):
        """Show the trophy ranking across every stored binding."""
        rows, updated = await self._collect_garrison_rank(force=True)
        if not rows:
            yield event.plain_result("没有查询到可排名的卫戍绑定角色。")
            return
        total_rows = len(rows)
        entries = self._garrison_rank_entries(
            rows, await self._caller_uid(event), limit=40
        )
        shown = f" · 展示前 {len(entries)} 名" if total_rows > len(entries) else ""
        subtitle = (
            f"共 {total_rows} 个绑定角色{shown} · 更新于 "
            f"{datetime.fromtimestamp(updated).strftime('%m-%d %H:%M')}"
        )
        async for item in self._emit_garrison_rank(
            event, entries, updated, title="卫戍奖杯总排名（前40）", subtitle=subtitle
        ):
            yield item

    @filter.command(
        "ark卫戍群排名",
        alias={"ark卫戍本群排名", "ark卫戍群排行"},
    )
    async def show_garrison_group_rank(self, event: AstrMessageEvent):
        """Show the trophy ranking limited to the current group's members."""
        group_id = str(event.get_group_id() or "")
        if not group_id:
            yield event.plain_result(
                "卫戍群排名只能在群聊里用。想看全量排行用 `ark卫戍总排名`。"
            )
            return
        qq_ids = await self._group_member_qq_ids(event, group_id)
        roster_qqs, roster_openids = self._roster_group_keys(group_id)
        owner_keys = (
            qq_ids
            | roster_qqs
            | roster_openids
            | self._session_sender_keys(event)
        )
        if not owner_keys:
            yield event.plain_result(
                "没拿到本群成员信息（群成员接口与名册都没有记录），暂时算不了群排名。"
            )
            return
        # 每次调用都实时拉取，保证排名与森空岛数据同步
        rows, updated = await self._collect_garrison_rank(
            force=True, owner_keys=owner_keys
        )
        if not rows:
            yield event.plain_result("本群还没有绑定森空岛账号的成员。")
            return
        entries = self._garrison_rank_entries(rows, await self._caller_uid(event))
        subtitle = (
            f"本群 {len(entries)} 个绑定角色 · 更新于 "
            f"{datetime.fromtimestamp(updated).strftime('%m-%d %H:%M')}"
        )
        async for item in self._emit_garrison_rank(
            event, entries, updated, title="卫戍奖杯群排名", subtitle=subtitle
        ):
            yield item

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

    @filter.regex(
        r"^.*?(?:ark)?([^\s\[\]@:：/]+?)(?:排行榜|排行|榜)(?:\s*(\d+))?$"
    )
    async def show_garrison_bond_rank(self, event: AstrMessageEvent):
        """Rank single games by one bond's own layer count.

        群里直接发 `迅捷排行榜` / `迅捷排行` / `迅捷榜` 都出图（带不带 `ark`
        前缀都行）；尾随数字放宽条数，如 `/ark维多利亚排行榜 20`。只比目标
        盟约自己的层数：不求和、不分组、不按角色去重，同一角色有几局够格就
        有几行。
        """
        if not event.is_at_or_wake_command:
            return
        raw_text = event.get_message_str().strip()
        # 结尾加「刷新 / 同步」强制重采，和抽卡分析的习惯一致。
        force = any(word in raw_text for word in ("刷新", "同步"))
        text = re.sub(r"\s*(刷新|同步)\s*$", "", raw_text).strip()
        match = re.search(
            r"(?:ark)?([^\s\[\]@:：/]+?)(?:排行榜|排行|榜)(?:\s*(\d+))?$", text
        )
        if not match:
            return
        bond = match.group(1).strip()
        limit = max(
            1, min(int(match.group(2) or BOND_RANK_DEFAULT), BOND_RANK_MAX)
        )
        # 不带 ark 的裸「xx排行榜」只有在 xx 是已知盟约时才响应，
        # 免得群友随口一句「这排行榜」也被当成命令。
        known = set(self._load_garrison_bonds())
        if known and bond not in known and "ark" not in text.lower():
            return
        cache = self._load_garrison_rank()
        if not any(
            int(row.get("v") or 0) >= RANK_CACHE_VERSION or row.get("games")
            for row in cache.values()
        ):
            # 旧缓存没有逐局明细，这一发会把所有绑定角色重采一遍，先说一声。
            yield event.plain_result(
                "首次生成盟约榜，正在拉取所有绑定角色的战绩，大概十几秒…"
            )
        elif force or any(
            int(time.time()) - int(row.get("updated_at") or 0)
            >= BOND_RANK_CACHE_TTL
            for row in cache.values()
        ):
            # 战绩是刚打的就要能立刻上榜，这一发会重采，先说一声。
            yield event.plain_result(
                "正在刷新最新战绩，最多一分钟；这期间别连发，免得撞上森空岛限流。"
            )
        rows, updated = await self._collect_garrison_rank(
            force=force, ttl=BOND_RANK_CACHE_TTL
        )
        seen: list[str] = []
        picked: list[tuple[dict[str, Any], dict[str, Any], dict[str, Any]]] = []
        for row in rows:
            for game in row.get("games") or []:
                bonds = game.get("bonds") or []
                for entry in bonds:
                    name = str(entry.get("name") or "")
                    if name and name not in seen:
                        seen.append(name)
                # 只认这一个盟约自己的层数：不求和、不分组、不按角色去重，
                # 同一角色有几局够格就有几行。
                hit = next((b for b in bonds if b.get("name") == bond), None)
                if hit and int(hit.get("layer") or 0) > 0:
                    picked.append((row, game, hit))
        if not picked:
            names = sorted(known) or seen
            hint = "、".join(names[:20]) or "（还没有采集到盟约表）"
            yield event.plain_result(
                f"没有查到「{bond}」的叠层记录。\n"
                f"当前出现过的盟约：{hint}\n"
                "先发一次 `ark卫戍总排名` 刷新数据，再试这个榜。"
            )
            return
        picked.sort(
            key=lambda item: (
                -int(item[2].get("layer") or 0),
                -int(item[1].get("ts") or 0),
            )
        )
        caller_uid = await self._caller_uid(event)
        qq_map = self._owner_qq_lookup()
        entries: list[dict[str, Any]] = []
        for index, (row, game, hit) in enumerate(picked[:limit], 1):
            uid = str(row.get("uid") or "")
            # 该局除目标盟约外的全部盟约，按层数降序，不做截断。
            others = [
                bond_row
                for bond_row in (game.get("bonds") or [])
                if bond_row.get("name") != bond
            ]
            owner_text, owner_is_qq = self._owner_label(
                str(row.get("owner") or ""), qq_map
            )
            entries.append(
                {
                    "rank": index,
                    "name": str(row.get("name") or uid),
                    "uid_tail": uid[-4:] if len(uid) > 4 else uid,
                    "owner": owner_text,
                    "owner_is_qq": owner_is_qq,
                    "avatar": str(row.get("avatar") or ""),
                    "strategy": str(game.get("strategy") or ""),
                    "strategy_icon": str(game.get("strategy_icon") or ""),
                    "main": hit,
                    "others": others,
                    "time": str(game.get("start") or ""),
                    "is_me": bool(caller_uid and uid == caller_uid),
                    "tone": "1" if index == 1 else ("23" if index <= 3 else ""),
                }
            )
        context = {
            "bond_name": bond,
            "entries": entries,
            "total": len(entries),
            "updated": datetime.fromtimestamp(updated).strftime("%Y-%m-%d %H:%M"),
        }
        image = await self._render("garrison_bond_rank.html", {"rank": context})
        if image is None:
            lines = [f"{bond}榜 · 共 {len(entries)} 局"]
            lines.extend(
                f"{row['rank']}. {row['name']} · {bond} {row['main']['layer']}"
                f"（{row['time']}）"
                for row in entries
            )
            yield event.plain_result("\n".join(lines))
            return
        yield event.chain_result([Image.fromFileSystem(str(image))])

    # ── headhunting ───────────────────────────────────────────────────────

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

    # ── announcements ─────────────────────────────────────────────────────

    async def _announce_records(self) -> list[dict[str, Any]]:
        """Fetch the official announcement list.

        Returns:
            Announcements newest first.

        Raises:
            AnnounceError: When the feed is unreachable.
        """
        return await self._announce.fetch()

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

    def _feed_retry_delays(self) -> list[float]:
        """Parse the retry schedule used after a self-hosted source failure.

        Returns:
            Delays in minutes, in order; empty when retries are disabled.
        """
        raw = str(self.config.get("feed_retry_delays") or "")
        delays: list[float] = []
        for part in raw.split(","):
            part = part.strip()
            if not part:
                continue
            try:
                delays.append(max(0.0, float(part)))
            except ValueError:
                continue
        return delays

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

    async def _notify_feed_subscribers(self, text: str) -> None:
        """Send a source-status notice to every announcement subscriber.

        Args:
            text: Notice body.
        """
        for sub in await self.store.list_announce_subs():
            umo = str(sub.get("umo") or "")
            if umo:
                await self._notify(umo, text)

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

    @filter.command("ark公告")
    async def show_announcements(self, event: AstrMessageEvent):
        """List official announcements, or show one by id."""
        args = self._args(event)
        try:
            records = await self._list_for_command()
        except (AnnounceError, FeedError) as exc:
            yield event.plain_result(f"公告获取失败：{exc}")
            return
        if not records:
            yield event.plain_result("没有获取到官方公告。")
            return

        if args and args[0].lstrip("#").isdigit():
            wanted = args[0].lstrip("#")
            target = next((item for item in records if item["id"] == wanted), None)
            if target is None:
                yield event.plain_result(f"没有找到编号为 {wanted} 的公告。")
                return
            if target.get("body_html") is not None:
                # Self-hosted ids are Skland post ids; the website detail route
                # only knows its own numeric cids and would 404.
                detail = {
                    "cid": target["id"],
                    "url": target.get("url", ""),
                    "body_html": target["body_html"],
                    "text": target.get("text", ""),
                    "images": target.get("images", []),
                    "image_total": target.get("image_total", 0),
                }
            else:
                try:
                    detail = await self._announce.fetch_detail(target["id"])
                except AnnounceError as exc:
                    yield event.plain_result(f"公告正文获取失败：{exc}")
                    return
            image, trimmed = await self._render_detail_card(
                target,
                detail,
                f"（共 {len(detail.get('images') or [])} 张图，此处仅显示首图）",
            )
            # The card is a rendered image, so a URL painted inside it cannot be
            # clicked. The original article link goes in the text instead.
            link = str(target.get("url") or "")
            if image is not None:
                segments: list[Any] = []
                if trimmed and link:
                    segments.append(Plain(f"原文：{link}"))
                segments.append(Image.fromFileSystem(str(image)))
                yield event.chain_result(segments)
                return
            urls = [str(u) for u in (detail.get("images") or [])[:_MAX_FALLBACK_IMAGES]]
            if urls:
                segments = [Plain(f"原文：{link}")] if link else []
                segments.append(Image.fromURL(urls[0]))
                yield event.chain_result(segments)
                for url in urls[1:]:
                    yield event.chain_result([Image.fromURL(url)])
                return
            # text fallback keeps the announcement readable without a browser
            yield event.plain_result(
                f"[{target['group_cn']}] {target['title']}\n"
                f"{target['date_text']} · 编号 {target['id']}"
                + (
                    f"\n（共 {detail['image_total']} 张配图）"
                    if detail["image_total"]
                    else ""
                )
                + f"\n\n{detail['text'][:1200]}"
            )
            return

        items = list(records[:15])
        # NOTE: the key must not be "items" — Jinja resolves announce.items to
        # the dict's own .items method and the loop then fails.
        context = {
            "records": items,
            "total": len(records),
            "activity_count": sum(1 for r in records if r["group"] == "ACTIVITY"),
            "system_count": sum(1 for r in records if r["group"] == "SYSTEM"),
        }
        image = await self._render("announce.html", {"announce": context})
        if image is None:
            yield event.plain_result(
                self._lines(
                    [
                        (
                            f"#{item['id']} [{item['group_cn']}] {item['title']}",
                            item["date_text"],
                        )
                        for item in items
                    ]
                )
            )
            return
        yield event.chain_result([Image.fromFileSystem(str(image))])

    @filter.command("ark订阅公告")
    async def subscribe_announce(self, event: AstrMessageEvent):
        """Enable new-announcement notifications for the caller's session."""
        await self.store.set_announce_sub(
            await self._user_key(event), event.unified_msg_origin, True
        )
        minutes = max(15, int(self.config.get("announce_poll_interval", 30) or 30))
        where = "本群" if not event.is_private_chat() else "私聊"
        yield event.plain_result(
            f"已订阅官方公告，每 {minutes} 分钟检查一次，有新公告会推送到{where}。\n"
            "发送 `ark取消订阅公告` 可关闭。"
        )

    @filter.command("ark取消订阅公告")
    async def unsubscribe_announce(self, event: AstrMessageEvent):
        """Disable new-announcement notifications for the caller."""
        await self.store.set_announce_sub(await self._user_key(event), "", False)
        yield event.plain_result("已取消公告订阅。")

    async def _announce_poll_job(self) -> None:
        """Push announcements published within the configured window.

        Freshness is decided by a persisted timestamp watermark plus an age
        window, not by a set of ids held in memory. A restart therefore neither
        re-sends what already went out nor drops what arrived while the bot was
        down, and an entry drifting across the feed boundary can never be
        announced months late.
        """
        subs = await self.store.list_announce_subs()
        if not subs:
            return
        try:
            records = await self._source_records()
        except AnnounceError as exc:
            logger.warning("[公告轮询] 获取失败: %s", exc)
            return
        if not records:
            return

        now = time.time()
        hours = max(1, int(self.config.get("announce_max_age_hours", 24) or 24))
        window = hours * 3600
        watermark = await self.store.announce_watermark()
        newest = max((int(item["ts"]) for item in records), default=0)

        if watermark == 0:
            # First poll ever: adopt the current newest without pushing, so
            # enabling the subscription does not replay the last day at once.
            if newest:
                await self.store.set_announce_watermark(newest)
            logger.info(
                "[公告轮询] 已初始化，当前 %d 条，水位线 %d", len(records), newest
            )
            return

        # The window is what keeps an entry sitting on the edge of the feed from
        # being announced months late; the watermark keeps a restart from
        # re-sending what already went out.
        fresh = self._filter_pushable(records, watermark, now, window)
        if not fresh:
            # Nothing went out, so nothing may move the watermark: advancing past
            # an entry the filters held back (outside the age window, excluded by
            # keyword, or future-dated) would drop it permanently.
            return
        # Only what was delivered may advance the watermark, and only as far as
        # the newest delivered entry — never to `newest` of the whole listing.
        await self.store.set_announce_watermark(max(int(item["ts"]) for item in fresh))

        # Announcements are mostly artwork, so a title-only push buries the
        # actual content. The first few are delivered as rendered cards (the
        # same card `ark公告 <编号>` returns) and the rest stay a text list.
        card_limit = max(0, int(self.config.get("announce_push_cards", 3) or 0))
        cards: list[tuple[dict[str, Any], Path | None, bool]] = []
        for item in fresh[:card_limit]:
            # The self-hosted source ships the body with the record, so there is
            # nothing to fetch; its ids are Skland post ids and would 404 against
            # the website's detail route.
            if item.get("body_html") is not None:
                detail = {
                    "cid": item["id"],
                    "url": item.get("url", ""),
                    "body_html": item["body_html"],
                    "text": item.get("text", ""),
                    "images": item.get("images", []),
                    "image_total": item.get("image_total", 0),
                }
            else:
                try:
                    detail = await self._announce.fetch_detail(item["id"])
                except AnnounceError as exc:
                    logger.warning("[公告轮询] %s 正文获取失败: %s", item["id"], exc)
                    cards.append((item, None, False))
                    continue
            image, trimmed = await self._render_detail_card(
                item,
                detail,
                f"（共 {len(detail.get('images') or [])} 张图，"
                "仅显示首图，完整内容见原文链接）",
            )
            cards.append((item, image, trimmed))

        text = "官方新公告\n\n" + "\n\n".join(
            f"[{item['group_cn']}] {item['title']}\n{item['date_text']}"
            for item in fresh
        )
        rest = len(fresh) - len(cards)
        if rest > 0:
            text += f"\n\n……另有 {rest} 条，发送 `ark公告` 查看全部"

        for sub in subs:
            umo = str(sub.get("umo") or "")
            if not umo:
                continue
            if not cards:
                await self._notify(umo, text)
                continue
            await self._notify(umo, "官方新公告")
            for item, image, trimmed in cards:
                header = f"[{item['group_cn']}] {item['title']}\n{item['date_text']}"
                link = str(item.get("url") or "")
                if image is None and item.get("images"):
                    # The card was too tall to be usable; the announcement is
                    # image-driven, so deliver the artwork itself.
                    urls = [str(u) for u in item["images"][:_MAX_FALLBACK_IMAGES]]
                    total = len(item["images"])
                    caption = header + f"\n（共 {total} 张，先发 {len(urls)} 张"
                    if total > len(urls) and link:
                        caption += "，其余见原文链接"
                    caption += "）"
                    if link:
                        caption += f"\n原文：{link}"
                    await self._notify(umo, caption, urls[0])
                    for url in urls[1:]:
                        await self._notify(umo, "", url)
                    continue
                if trimmed and link:
                    # A rendered card cannot carry a clickable link, so the
                    # original article URL has to travel as message text.
                    header += f"\n原文：{link}"
                await self._notify(umo, header, image)
            if rest > 0:
                await self._notify(umo, f"……另有 {rest} 条，发送 `ark公告` 查看全部")
        logger.info(
            "[公告轮询] 推送了 %d 条新公告（附带 %d 张卡片）", len(fresh), len(cards)
        )

    # ── 漏写唤醒前缀直接执行 ───────────────────────────────────────────────
    # 群聊里指令必须带唤醒前缀（本部署为 ~）。用户漏写时 AstrBot 不会唤醒
    # 事件，CommandFilter 因 is_at_or_wake_command 为假而全部跳过，于是消息
    # 落到主管道被 LLM 答成"我没有这个功能"。这里在最后拦一刀，按正常指令
    # 参数解析后直接执行；例如 `ark绑定` 会直接发登录二维码。
    #
    # 命令名不手写：扫描本模块已注册的 CommandFilter（含 alias），避免以后
    # 新增指令后清单漂移。因此本处理器必须是类的最后一个方法。
    _HINT_HANDLERS: dict[str, tuple[Any, CommandFilter]] = {}
    for _md in star_handlers_registry.get_handlers_by_event_type(
        EventType.AdapterMessageEvent, only_activated=False
    ):
        if _md.handler_module_path != __name__:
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
