"""GarrisonMixin：从 main.py 拆出的处理函数。"""

from __future__ import annotations

from ..core.constants import (  # noqa: F401
    BOND_RANK_CACHE_TTL,
    BOND_RANK_DEFAULT,
    BOND_RANK_MAX,
    GARRISON_PAGE_SIZE,
    GARRISON_SINGLE_PAGE_LIMIT,
    NO_BINDING_TEXT,
    PLUGIN_NAME,
    RANK_CACHE_VERSION,
)
from ..core.garrison import GarrisonClient
from ..core.garrison import RANK_FETCH_BUDGET
from ..core.garrison import drop_unbound_rows
from ..core.garrison import rank_due_uids
from ..core.garrison import GarrisonError
from ..core.garrison import MAX_HISTORY
from ..core.garrison import build_context
from ..core.garrison import build_maps
from ..core.garrison import bond_leaderboard_entries
from ..core.garrison import difficulty_label
from ..core.garrison import build_note_context as build_garrison_note_context
from ..core.garrison import advance_streak
from ..core.garrison import winrate_rows
from ..core.garrison import WINRATE_MIN_RATE
from ..core.garrison import WINRATE_MIN_GAMES
from ..core.garrison import current_streak
from ..core.garrison import current_loss_streak
from ..core.garrison import advance_loss_streak
from ..core.garrison import streak_board_rows
from ..core.garrison import game_bond_rows
from ..core.garrison import strategy_stats
from ..core.garrison import strategy_leaderboard_rows
from ..core.garrison import strategy_board_target
from ..core.garrison import strategy_player_rows
from ..core.garrison import wilson_lower_bound
from ..core.garrison import WILSON_Z
from ..core.garrison import game_full_bonds
from ..core.garrison import bond_display_text
from ..core.garrison import NON_STACK_BOND_NAMES
from ..core.garrison import SUNT_BOND_NAME
from ..core.garrison import normalize_bond_entry
from ..core.garrison import _game_stamp
from ..core.garrison import _only_difficulty
from ..core.garrison import ULTIMATE_DIFFICULTY
from ..core.garrison import ULTIMATE_MODE
from ..core.garrison import archive_bond_maxima
from ..core.garrison import BOND_ARCHIVE_PER_BOND
from ..core.garrison import BOND_ARCHIVE_TOP_MAX
from ..core.garrison import merge_bond_archive
from ..core.garrison import merge_rows_with_archive
from ..core.garrison import is_own_command_name
from ..core.garrison import extract_mention_ids
from ..core.garrison import mode_label
from ..core.garrison import parse_bond_command
from ..core.garrison import player_bond_games
from ..core.garrison import strip_mention_markup
from ..core.skland import SklandError
from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent
from astrbot.api.event import filter
from astrbot.api.message_components import At
from astrbot.api.message_components import Image
from astrbot.api.message_components import Node
from astrbot.api.message_components import Nodes
from astrbot.api.message_components import Plain
from astrbot.core.utils.astrbot_path import get_astrbot_data_path
from astrbot.core.utils.astrbot_path import get_astrbot_plugin_data_path
from datetime import datetime
from pathlib import Path
from typing import Any
import asyncio
import json
import random
import re
import sqlite3
import time

# 盟约战绩查询的入口正则（AstrBot RegexFilter 用 search 匹配）：
# 必须覆盖 @ 放在榜后 / 名字放在榜后的写法，否则事件根本不会进处理器。
BOND_GAME_QUERY_RE = re.compile(
    r"(?:盟约|排行榜|排行|榜)(?:\s*@\S+|\s+[^\s]{1,20}|<[^>]+>)?\s*$"
    r"|(?:第\s*)?(?:\d+|[零〇一二两三四五六七八九十百]+)\s*(?:名次|名|位)?\s*$"
)


class GarrisonMixin:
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

    def _bond_archive_path(self) -> Path:
        """File archiving per-game bond layers so old highs never fall off."""
        return self._garrison_rank_path.with_name("garrison_bond_archive.json")

    def _load_bond_archive(self) -> dict[str, Any]:
        """Load the bond archive; a missing or broken file starts empty."""
        try:
            data = json.loads(self._bond_archive_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _save_bond_archive(self, archive: dict[str, Any]) -> None:
        """Persist the bond archive next to the rank cache."""
        try:
            path = self._bond_archive_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(
                json.dumps(archive, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except OSError:
            logger.warning("Failed to save garrison bond archive", exc_info=True)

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

    async def _garrison_rank_topup(self) -> None:
        """Refresh a few ranking rows in the background so commands stay fast.

        Runs every five minutes and skips while a card is rendering: on a 2-core
        box Chromium already owns one core, and 森空岛 限流也要避开。
        """
        while True:
            await asyncio.sleep(300)
            renderer = getattr(self, "_renderer", None)
            lock = getattr(renderer, "_lock", None)
            if renderer is not None and lock is not None and lock.locked():
                continue
            try:
                await self._collect_garrison_rank(budget=3)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - 后台任务不能把插件带崩
                logger.debug("[卫戍排名] 后台补刷失败: %s", exc)

    async def _collect_garrison_rank(
        self,
        force: bool = False,
        owner_keys: set[str] | None = None,
        ttl: int | None = None,
        requester_uid: str = "",
        budget: int | None = None,
    ) -> tuple[list[dict[str, Any]], int]:
        """Collect trophy totals for stored Arknights bindings.

        Args:
            force: Refresh every entry even when the cache is still fresh.
            owner_keys: When given, only bindings owned by these store keys
                (QQ numbers / openids) are considered — this is how the group
                ranking narrows the pool to the current group.
            ttl: Uniform cache lifetime in seconds. When omitted each row uses
                its own activity tier (20 分钟 / 3 小时 / 24 小时).
            requester_uid: The caller's own role; refreshed first so「我刚打完」
                is visible immediately.
            budget: Maximum roles to refresh in this call; defaults to
                :data:`RANK_FETCH_BUDGET`. ``None`` with ``force`` refreshes all.

        Returns:
            Ordered rows and the refresh timestamp.
        """
        cache = self._load_garrison_rank()
        now = int(time.time())
        scoped = {
            uid: row
            for uid, row in cache.items()
            if owner_keys is None or str(row.get("owner") or "") in owner_keys
        }
        if force and budget is None:
            due = list(scoped)
        else:
            due = rank_due_uids(
                scoped,
                now,
                budget=int(budget if budget is not None else RANK_FETCH_BUDGET),
                requester_uid=requester_uid,
                ttl_override=ttl,
            )
        due_set = set(due)
        rows: dict[str, dict[str, Any]] = {
            uid: row for uid, row in scoped.items() if uid not in due_set
        }
        stale: dict[str, dict[str, Any]] = {
            uid: scoped[uid] for uid in due if uid in scoped
        }

        users = await self.store.all_users()
        if owner_keys is not None:
            users = {
                key: value for key, value in users.items() if key in owner_keys
            }
        else:
            # 全量采集顺手清掉「已解绑但还留在缓存里」的角色：只按 owner 过滤
            # 不够，解绑后那行会永远挂在榜上。
            rows, stale = drop_unbound_rows(rows, stale, users)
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
            pending = [
                binding
                for binding in (user.get("bindings") or [])
                if str(binding.get("uid") or "")
                and (str(binding["uid"]) not in rows or str(binding["uid"]) in due_set)
            ]
            if not pending:
                # 这个人的角色这轮都不需要重采，别再去换凭证浪费两次请求。
                return
            try:
                cred = await crawl_credential(str(user.get("token") or ""))
            except SklandError as exc:
                logger.debug("[卫戍排名] 凭证失效: %s", exc)
                return
            for binding in pending:
                uid = str(binding.get("uid") or "")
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
                # 连胜榜用：只算多人终极（MULTI + ABYSS），从最近一把往回数，赢一把加一，
                # 遇败归零；其它难度/独立模拟不参与，既不加长也不打断。
                streak, last_game = current_streak(records)
                # 连败榜用：同样只算多人终极（MULTI + ABYSS），从最近一把往回数，
                # 输一把加一，遇胜归零；其它难度/独立模拟不参与。
                loss_streak, last_loss = current_loss_streak(records)
                # 生涯多人场次/胜场：胜率榜要「完整」数据，森空岛只有这里给。
                # 窗口明细最多 100 局，算不出完整胜率。
                career_multi: list[int] = [0, 0]
                try:
                    career = await self.skland.get_garrison_career(cred, uid)
                    if isinstance(career, dict) and career:
                        career_multi = [
                            int(career.get("totalMultiBattleCnt") or 0),
                            int(career.get("totalMultiBattleWinCnt") or 0),
                        ]
                except SklandError:
                    career_multi = [0, 0]
                # 窗口内的逐局胜负，供跨 100 局窗口续算连胜（见 advance_streak）
                series = sorted(
                    (
                        (int(_game_stamp(record)), int(record.get("completeState") or 0) == 1)
                        for record in _only_difficulty(
                            records, ULTIMATE_DIFFICULTY, ULTIMATE_MODE
                        )
                    ),
                    key=lambda item: -item[0],
                )
                maps = build_maps(resource)
                rows[uid] = {
                    "uid": uid,
                    "owner": owner,
                    "name": str(binding.get("nick_name") or uid),
                    "trophy": max(trophies) if trophies else 0,
                    "records": len(records),
                    "streak": streak,
                    "last_game": last_game,
                    "loss_streak": loss_streak,
                    "loss_last_game": last_loss,
                    "updated_at": now,
                    "v": RANK_CACHE_VERSION,
                    "avatar": avatar,
                    # 排行榜按「单盟约单局」排名：这里存该角色每一局多人终极
                    # （联合模拟 · 终极难度）的全部盟约层数，同一角色多局可以
                    # 各自上榜，不合并、不去重。
                    "games": game_bond_rows(records, maps),
                    # 策略榜：按策略记胜场 / 总场次（多人终极，含失败局）。
                    # 旧版缓存没有这个字段，靠 RANK_CACHE_VERSION 升级后重采补齐。
                    "strategy_stats": strategy_stats(records, maps),
                    "career_multi": career_multi,
                    "_streak_series": series,
                }

        await asyncio.gather(
            *(fetch_user(owner, user) for owner, user in users.items()),
            return_exceptions=True,
        )
        # 森空岛只给最近 100 局：用缓存里上一轮的 anchor 把连胜续上，
        # 否则 100 连胜以上的人永远只能显示 100。
        for uid, row in rows.items():
            series = row.pop("_streak_series", None)
            if not series:
                continue
            prev = cache.get(uid) or {}
            streak, anchor = advance_streak(
                int(prev.get("streak") or 0),
                int(prev.get("streak_anchor") or 0),
                series,
            )
            row["streak"] = streak
            row["streak_anchor"] = anchor
            if anchor:
                row["last_game"] = anchor
            loss_streak, loss_anchor = advance_loss_streak(
                int(prev.get("loss_streak") or 0),
                int(prev.get("loss_streak_anchor") or 0),
                series,
            )
            row["loss_streak"] = loss_streak
            row["loss_streak_anchor"] = loss_anchor
            if loss_anchor:
                row["loss_last_game"] = loss_anchor
        for uid, row in stale.items():
            rows.setdefault(uid, row)
        merged = dict(cache)
        merged.update(rows)
        self._save_garrison_rank(merged)
        # 每一局只在这 100 局窗口里存在；归档一份，打出过高层的局被挤出窗口
        # 之后盟约榜仍然能看到它。
        try:
            archive = self._load_bond_archive()
            # 归档只留各盟约榜前 N 名（默认 50、上限 50，与榜单 BOND_RANK_MAX 一致）；
            # 用全量缓存行（merged）参与排名，才能和榜单看到的前 N 名一致。
            per_bond = int(
                self.config.get("bond_archive_per_bond", BOND_ARCHIVE_PER_BOND)
                or BOND_ARCHIVE_PER_BOND
            )
            per_bond = max(1, min(per_bond, BOND_ARCHIVE_TOP_MAX))
            added = merge_bond_archive(
                archive, list(merged.values()), per_bond=per_bond
            )
            # 即使没有新增局，裁剪也可能删掉掉出前 N 的旧记录，所以总是保存。
            self._save_bond_archive(archive)
        except Exception:  # noqa: BLE001 - 归档失败不影响本次查询
            logger.warning("Failed to update garrison bond archive", exc_info=True)
        ordered = sorted(
            rows.values(),
            key=lambda row: (int(row.get("trophy") or 0), int(row.get("records") or 0)),
            reverse=True,
        )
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
            uid = str(binding.get("uid") or "")
            resource, records = await GarrisonClient(self.skland).fetch(cred, uid)
        except (SklandError, GarrisonError) as exc:
            return None, await self._report_query_error(event, exc)
        # 生涯汇总（总场次/胜场）只在便签用；失败不影响战绩本身。
        career: dict[str, Any] = {}
        try:
            career = await self.skland.get_garrison_career(cred, uid)
        except SklandError:
            career = {}
        return (resource, records, data, career), None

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
        resource, records, data = payload[:3]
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
        resource, records, data = payload[:3]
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

    @filter.regex(
        re.compile(
            r"^[/!！.。,，、]?\s*(?:~|～)?\s*"
            r"(?:ark卫戍战绩|ark卫戍记录|ark卫戍)(\d+)\s*$",
            re.IGNORECASE,
        )
    )
    async def show_garrison_tight(self, event: AstrMessageEvent):
        """Allow ``/ark卫戍战绩20`` without a space before the count."""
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
        resource, records, data = payload[:3]
        career = payload[3] if len(payload) > 3 else {}
        await self._gamedata.ensure()
        uid = str((data.get("status") or {}).get("uid") or "")
        best_records = self._load_garrison_best()
        historical_best = best_records.get(uid, 0) if uid else 0
        archived_games = (self._load_bond_archive().get(uid) or {}).get("games") or []
        note = build_garrison_note_context(
            resource,
            records,
            data,
            self._gamedata.char_names,
            historical_best=historical_best,
            career=career,
            archive_max=archive_bond_maxima(archived_games) or None,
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
                f"仅多人终极（联合模拟 · 终极难度） · 赢一把 +1，断一把归零 · 共 {active_total} 个角色在榜"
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

    @filter.command("连胜榜", alias={"ark连胜榜", "卫戍连胜榜", "ark卫戍连胜榜"})
    async def show_streak_rank(self, event: AstrMessageEvent):
        """Show the live garrison win-streak board (终极模拟 only).

        Only 终极模拟 (``modeDifficulty == ABYSS``) games are counted, the same
        tier the bond rankings use. Only bindings whose newest counted game is
        a win make it onto the board: the streak is counted backwards from the
        latest record, so a single defeat resets it to 0 and drops that role off
        until it wins again.
        """
        rows, updated = await self._collect_garrison_rank(
            requester_uid=await self._caller_uid(event)
        )
        # 旧缓存（v4 及更早）里的 streak 是所有难度混算的结果，刷新失败的账号
        # 会带着旧值留在 rows 里；连胜口径自 v5 起固定为多人终极。注意不能按
        # RANK_CACHE_VERSION 过滤：v9 只是给策略榜加了 strategy_stats，旧 v8 行的
        # streak 仍然有效，按当前版本过滤会把整榜打空。
        active = streak_board_rows(rows, key="streak")
        if not active:
            yield event.plain_result(
                "现在没有人在连胜中。\n"
                "连胜榜只算多人终极（联合模拟 · 终极难度）：最近一把多人终极还在赢才算，"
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

    async def _emit_loss_streak_rank(
        self,
        event: AstrMessageEvent,
        entries: list[dict[str, Any]],
        active_total: int,
        updated: int,
    ):
        """Render the loss-streak board, falling back to plain text."""
        for row in entries:
            last = int(row.get("loss_last_game") or 0)
            row["last_text"] = (
                datetime.fromtimestamp(last).strftime("%m-%d %H:%M") if last else "—"
            )
        context = {
            "entries": entries,
            "total": active_total,
            "updated": datetime.fromtimestamp(updated).strftime("%m-%d %H:%M"),
            "title": "卫戍协议 · 连败榜",
            "subtitle": (
                f"仅多人终极（联合模拟 · 终极难度） · 输一把 +1，赢一把归零 · 共 {active_total} 个角色在榜"
            ),
        }
        image = await self._render("garrison_loss_streak.html", {"rank": context})
        if image is None:
            lines = [f"{context['title']}（共 {active_total} 个角色）"]
            lines += [
                f"{row['rank']}. {row['name']} · {row['loss_streak']} 连败"
                for row in entries
            ]
            yield event.plain_result("\n".join(lines))
            return
        yield event.chain_result([Image.fromFileSystem(str(image))])

    @filter.command("连败榜", alias={"ark连败榜", "卫戍连败榜", "ark卫戍连败榜"})
    async def show_loss_streak_rank(self, event: AstrMessageEvent):
        """Show the live garrison loss-streak board (多人终极 only).

        与连胜榜对称：只统计多人终极（联合模拟 · 终极难度；独立模拟不参与），
        从每个绑定角色最近一把往回数，输一把 +1，遇到一场胜利就归零；只列出至少
        1 连败的角色，同连败时最近刚输的排前面。
        """
        rows, updated = await self._collect_garrison_rank(
            requester_uid=await self._caller_uid(event)
        )
        # 同连胜榜：连败口径自 v5 起固定为多人终极，不能随 RANK_CACHE_VERSION 升级而清空。
        active = streak_board_rows(rows, key="loss_streak")
        if not active:
            yield event.plain_result(
                "现在没有人在连败中。\n"
                "连败榜只算多人终极（联合模拟 · 终极难度）：最近一把多人终极输了才算，"
                "输一把算 1 连败，赢一把立刻归零。"
            )
            return
        # 连败数优先；同连败的按最近一把的时间排，刚输的在前。
        active.sort(
            key=lambda row: (
                int(row.get("loss_streak") or 0),
                int(row.get("loss_last_game") or 0),
            ),
            reverse=True,
        )
        entries = self._garrison_rank_entries(
            active, await self._caller_uid(event), limit=40
        )
        async for result in self._emit_loss_streak_rank(
            event, entries, len(active), updated
        ):
            yield result

    async def _emit_winrate_rank(
        self,
        event: AstrMessageEvent,
        entries: list[dict[str, Any]],
        active_total: int,
        updated: int,
        min_games: int,
    ):
        """Render the ultimate-mode win-rate board, falling back to text."""
        for row in entries:
            last = int(row.get("last_game") or 0)
            row["last_text"] = (
                datetime.fromtimestamp(last).strftime("%m-%d %H:%M") if last else "—"
            )
        context = {
            "entries": entries,
            "total": active_total,
            "min_games": min_games,
            "min_rate": WINRATE_MIN_RATE,
            "updated": datetime.fromtimestamp(updated).strftime("%m-%d %H:%M"),
            "title": "卫戍协议 · 胜率榜",
            "subtitle": (
                f"多人 · 完整生涯（森空岛生涯按模式拆分，不按难度） · "
                f"胜率 = 胜场 ÷ 场次 · 至少 {min_games} 局且胜率 > "
                f"{WINRATE_MIN_RATE:g}% 才上榜 · 共 {active_total} 个角色"
            ),
        }
        image = await self._render("garrison_winrate.html", {"rank": context})
        if image is None:
            lines = [f"{context['title']}（共 {active_total} 个角色）"]
            lines += [
                f"{row['rank']}. {row['name']} · {row['rate']}%"
                f"（{row['wins']}/{row['total']} 场）"
                for row in entries
            ]
            yield event.plain_result("\n".join(lines))
            return
        yield event.chain_result([Image.fromFileSystem(str(image))])

    @filter.command(
        "胜率榜",
        alias={"ark胜率榜", "卫戍胜率榜", "ark卫戍胜率榜"},
    )
    async def show_winrate_rank(self, event: AstrMessageEvent):
        """Show the ultimate-mode win-rate board."""
        rows, updated = await self._collect_garrison_rank(
            requester_uid=await self._caller_uid(event)
        )
        ranked = winrate_rows(
            rows,
            min_games=WINRATE_MIN_GAMES,
            min_rate=WINRATE_MIN_RATE,
        )
        if not ranked:
            yield event.plain_result(
                f"还没有人达到「{WINRATE_MIN_GAMES} 局且胜率 > "
                f"{WINRATE_MIN_RATE:g}%」，胜率榜暂时是空的。"
            )
            return
        # 不看名次上限：胜率过线的全部上榜。
        entries = self._garrison_rank_entries(ranked, await self._caller_uid(event))
        async for result in self._emit_winrate_rank(
            event, entries, len(ranked), updated, WINRATE_MIN_GAMES
        ):
            yield result

    async def _emit_strategy_rank(
        self,
        event: AstrMessageEvent,
        entries: list[dict[str, Any]],
        active_total: int,
        updated: int,
    ):
        """Render the strategy board ranked by Wilson lower bound, with text fallback."""
        context = {
            "entries": entries,
            "total": active_total,
            "updated": datetime.fromtimestamp(updated).strftime("%m-%d %H:%M"),
            "title": "卫戍协议 · 策略榜",
            "subtitle": (
                "仅多人终极（联合模拟 · 终极难度） · 各绑定角色最近 100 局 · "
                f"按 Wilson 得分下限排名（z = {WILSON_Z}） · 共 {active_total} 个策略"
            ),
        }
        image = await self._render("garrison_strategy.html", {"rank": context})
        if image is None:
            lines = [f"{context['title']}（共 {active_total} 个策略）"]
            lines += [
                f"{row['rank']}. {row['name']} · 下限 {row['lower']:.2f}%"
                f"（{row['wins']}/{row['total']} 场 · 胜率 {row['rate']:.1f}%）"
                for row in entries
            ]
            yield event.plain_result("\n".join(lines))
            return
        yield event.chain_result([Image.fromFileSystem(str(image))])

    @filter.command(
        "策略榜",
        alias={"ark策略榜", "卫戍策略榜", "ark卫戍策略榜"},
    )
    async def show_strategy_rank(self, event: AstrMessageEvent):
        """Show strategy ranking by Wilson score lower bound (多人终极).

        w = 该策略胜场数，n = 该策略总场次（含失败局），z = 1.96：

        下限 = (w + z^2/2)/(n + z^2)
             - z/(n + z^2) * sqrt(w(n-w)/n + z^2/4)

        只有多人终极（联合模拟 · 终极难度）进入统计，每个绑定角色取最近
        100 局；小样本策略会被下限自然压低，避免「一局全胜」霸榜。
        """
        rows, updated = await self._collect_garrison_rank(
            requester_uid=await self._caller_uid(event)
        )
        ranked = strategy_leaderboard_rows(rows)
        if not ranked:
            yield event.plain_result(
                "还没有可统计的策略数据。\n"
                "策略榜只算多人终极（联合模拟 · 终极难度）最近 100 局，"
                "等绑定角色完成一次采集后再试。"
            )
            return
        entries = self._garrison_rank_entries(ranked, "")
        async for result in self._emit_strategy_rank(
            event, entries, len(ranked), updated
        ):
            yield result

    async def _emit_strategy_player_rank(
        self,
        event: AstrMessageEvent,
        strategy_name: str,
        entries: list[dict[str, Any]],
        updated: int,
    ):
        """Render one strategy's per-role Wilson board, with text fallback."""
        for row in entries:
            last = int(row.get("last_game") or 0)
            row["last_text"] = (
                datetime.fromtimestamp(last).strftime("%m-%d %H:%M")
                if last
                else "—"
            )
        total_games = sum(int(row.get("total") or 0) for row in entries)
        total_wins = sum(int(row.get("wins") or 0) for row in entries)
        overall_lower = (
            round(wilson_lower_bound(total_wins, total_games) * 100.0, 2)
            if total_games
            else 0.0
        )
        context = {
            "entries": entries,
            "total": len(entries),
            "strategy_name": strategy_name,
            "total_wins": total_wins,
            "total_games": total_games,
            "overall_lower": f"{overall_lower:.2f}",
            "updated": datetime.fromtimestamp(updated).strftime("%m-%d %H:%M"),
            "title": f"卫戍协议 · {strategy_name}策略榜",
            "subtitle": (
                "仅多人终极（联合模拟 · 终极难度） · 各绑定角色最近 100 局 · "
                f"按「{strategy_name}」Wilson 得分下限排名（z = {WILSON_Z}） · "
                f"共 {len(entries)} 个角色"
            ),
        }
        image = await self._render(
            "garrison_strategy_players.html", {"rank": context}
        )
        if image is None:
            lines = [
                f"{context['title']}（{total_wins} 胜 / {total_games} 场 · "
                f"全服下限 {overall_lower:.2f}%）"
            ]
            lines += [
                f"{row['rank']}. {row['name']} · 下限 {row['lower']:.2f}%"
                f"（{row['wins']}/{row['total']} 场 · 胜率 {row['rate']:.1f}%）"
                for row in entries
            ]
            yield event.plain_result("\n".join(lines))
            return
        yield event.chain_result([Image.fromFileSystem(str(image))])

    @filter.regex(re.compile(r"策略榜\s*$"))
    async def show_strategy_player_rank(self, event: AstrMessageEvent):
        """Show one strategy's complete player board.

        `二重奏策略榜` (or the alias `复奏策略榜`) lists every bound role that
        played that strategy in its latest 100 multi-ultimate games, ranked by
        the role's own Wilson lower bound for that strategy. The overall board
        (`策略榜` and its ark/卫戍 aliases) remains owned by the registered
        :meth:`show_strategy_rank` command.
        """
        raw_text = event.get_message_str().strip()
        if is_own_command_name(raw_text, getattr(self, "_HINT_HANDLERS", {})):
            return
        strategy_name = strategy_board_target(raw_text)
        if not strategy_name:
            return
        rows, updated = await self._collect_garrison_rank(
            requester_uid=await self._caller_uid(event)
        )
        ranked = strategy_player_rows(rows, strategy_name)
        if not ranked:
            known = sorted(
                {
                    str(name)
                    for row in rows
                    for name in (row.get("strategy_stats") or {})
                    if str(name)
                }
            )
            explicit = bool(
                getattr(event, "is_at_or_wake_command", False)
            ) or raw_text.lstrip().startswith(("/", "!", "！", "~", "～"))
            if strategy_name not in known and not explicit:
                return
            if strategy_name not in known:
                names = "、".join(known[:12]) or "（暂无）"
                yield event.plain_result(
                    f"没有叫「{strategy_name}」的策略数据。\n"
                    f"可用的策略：{names} 等 {len(known)} 个。\n"
                    "用法：`策略榜` 看总榜，`二重奏策略榜` 看单个策略。"
                )
            else:
                yield event.plain_result(
                    f"暂时没有「{strategy_name}」的多人终极战绩，"
                    "等绑定角色完成一次采集后再试。"
                )
            return
        entries = self._garrison_rank_entries(
            ranked, await self._caller_uid(event)
        )
        async for result in self._emit_strategy_player_rank(
            event, strategy_name, entries, updated
        ):
            yield result

    @filter.command(
        "ark卫戍总排名",
        alias={"ark卫戍排名", "ark卫戍总榜", "ark卫戍奖杯排名", "ark卫戍排行"},
    )
    async def show_garrison_rank(self, event: AstrMessageEvent):
        """Show the trophy ranking across every stored binding."""
        rows, updated = await self._collect_garrison_rank(
            requester_uid=await self._caller_uid(event)
        )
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
                "卫戍群排名只能在群聊里用。想看全量排行用 `/ark卫戍总排名`。"
            )
            return
        qq_ids = await self._group_member_qq_ids(event, group_id)
        roster_qqs, roster_openids = self._roster_group_keys(group_id)
        owner_keys = (
            qq_ids
            | roster_qqs
            | roster_openids
            | self._session_sender_keys(event)
            | self._group_sender_keys(group_id)
            | await self._binding_group_keys(group_id)
        )
        owner_keys |= await self._group_name_bridge_keys(group_id)
        if not owner_keys:
            yield event.plain_result(
                "没拿到本群成员信息（群成员接口、名册、绑定记录都没有），暂时算不了群排名。"
            )
            return
        # 分层刷新：热号 20 分钟、温号 3 小时、冷号 24 小时，单次最多重采
        # RANK_FETCH_BUDGET 个，发起人自己那行优先。
        rows, updated = await self._collect_garrison_rank(
            owner_keys=owner_keys, requester_uid=await self._caller_uid(event)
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

    @filter.regex(BOND_GAME_QUERY_RE)
    async def show_garrison_bond_game(self, event: AstrMessageEvent):
        """盟约榜战绩卡：支持按全榜名次、角色名/QQ 号或 @ 成员查询单局战绩。

        三种写法（QQ 群只需 @ 机器人触发，不用 @ 别人）：
        * 「炎 第一」「炎榜 1」「炎盟约 一」→ 全榜第 1 名的单局卡；
        * 「炎榜 挽月」「炎榜 挽月 第二」→ 按角色名 / QQ 号指定的人；
        * @某人 + 盟约 + 名次 → 先核对 TA 是否全榜第 N 名，否则按 TA 个人第 N 局。
        实时最近 100 局与历史归档一起参与排名，归档局卡上标「归档」。
        """
        woken = bool(getattr(event, "is_at_or_wake_command", False))
        raw_text = (
            event.get_message_str() if hasattr(event, "get_message_str") else ""
        ) or ""
        if not woken:
            # QQ 官方机器人的「@机器人」事件会丢掉消息里 @ 的其他人；但全量群消息
            # （没 @ 机器人）会正常带 At 组件。所以允许「不 @ 机器人，直接 @ 对方 +
            # 盟约榜」：只要有真实 @ 他人就继续，没有就退场，不抢普通聊天。
            try:
                segments = event.get_messages()
            except Exception:  # noqa: BLE001
                segments = []
            self_id = ""
            try:
                self_id = str(event.get_self_id() or "").strip().lower()
            except Exception:  # noqa: BLE001
                self_id = ""
            has_other_at = False
            for segment in segments or []:
                if not isinstance(segment, At):
                    continue
                qq_value = str(getattr(segment, "qq", "") or "").strip().lower()
                if qq_value and qq_value not in {"qq_official", "all", "everyone", self_id}:
                    has_other_at = True
                    break
            if not has_other_at:
                return
        targets, cleaned = await self._bond_query_targets(event, raw_text)
        if not woken and not targets:
            return
        known = set(self._load_garrison_bonds())
        query = parse_bond_command(cleaned, known)
        if query is None and targets:
            # @ 了某人时只写盟约名（如「@雨璇 莱塔尼亚」）默认看 TA 的个人第 1 局；
            # 没 @ 人时裸盟约名仍然不响应，避免打扰普通聊天。
            bare_text = str(cleaned or "").strip()
            force_bare = False
            while True:
                stripped = re.sub(r"[\s,，]*(?:刷新|同步)\s*$", "", bare_text).strip()
                if stripped == bare_text:
                    break
                force_bare = True
                bare_text = stripped
            bare_text = re.sub(r"^[\s/!！.。,，、~～]+", "", bare_text).strip()
            while bare_text.startswith("@"):
                bare_text = re.sub(r"^@\S+\s*", "", bare_text).strip()
            bare_text = re.sub(r"^ark", "", bare_text, flags=re.IGNORECASE).strip()
            if bare_text in known:
                query = {
                    "bond": bare_text,
                    "rank": 1,
                    "name": "",
                    "suffix": "",
                    "force": force_bare,
                    "intent": "record_global",
                    "leaderboard_form": False,
                }
        if query is None:
            return
        bond = str(query["bond"])
        intent = str(query.get("intent") or "")
        rank = query.get("rank")
        name = str(query.get("name") or "").strip()
        if not targets and intent == "leaderboard":
            return
        if not targets and intent == "record_person" and not name:
            return
        logger.debug(
            "[盟约战绩] targets=%r cleaned=%r query=%r",
            targets,
            cleaned[:120],
            query,
        )
        caller_uid = await self._caller_uid(event)
        if query.get("force"):
            yield event.plain_result(
                "正在强制刷新最新战绩（重采全部绑定角色，稍等十几秒）…"
            )
            try:
                await self._collect_garrison_rank(
                    force=True,
                    requester_uid=caller_uid,
                    ttl=BOND_RANK_CACHE_TTL,
                )
            except Exception as exc:  # noqa: BLE001 - 刷新失败时退回旧缓存
                logger.debug("[盟约战绩] 强制刷新失败: %s", exc)

        cache = self._load_garrison_rank()
        archive = self._load_bond_archive()
        all_rows = [item for item in cache.values() if isinstance(item, dict)]
        merged_all = merge_rows_with_archive(all_rows, archive)
        global_entries = bond_leaderboard_entries(merged_all, bond)
        global_total = len(global_entries)
        # 「在榜」= 盟约榜前 BOND_RANK_MAX（50）名内；个人最高但掉出前 50 的
        # 归档记录（便签历史最高用）不再作为在榜战绩展示。
        board_entries = global_entries[:BOND_RANK_MAX]
        board_total = len(board_entries)

        if targets:
            if rank is None and not query.get("suffix") and not name:
                return
            rank = int(rank or 1)
            if rank < 1:
                return
            rows, owner_keys, matched_user_keys = await self._resolve_target_rows(
                event, targets
            )
            row = rows[0] if rows else None
            now = int(time.time())
            stale = row is None or now - int(row.get("updated_at") or 0) >= 300
            if owner_keys and stale and not query.get("force"):
                try:
                    await self._collect_garrison_rank(
                        force=True,
                        owner_keys=owner_keys,
                        requester_uid=caller_uid,
                    )
                except Exception as exc:  # noqa: BLE001
                    logger.debug("[盟约战绩] 刷新目标战绩失败: %s", exc)
                rows, owner_keys, matched_user_keys = await self._resolve_target_rows(
                    event, targets
                )
                row = rows[0] if rows else None
                if row is not None:
                    cache = self._load_garrison_rank()
                    archive = self._load_bond_archive()
                    all_rows = [
                        item for item in cache.values() if isinstance(item, dict)
                    ]
                    merged_all = merge_rows_with_archive(all_rows, archive)
                    global_entries = bond_leaderboard_entries(merged_all, bond)
                    global_total = len(global_entries)
                    board_entries = global_entries[:BOND_RANK_MAX]
                    board_total = len(board_entries)
            if row is None:
                yield event.plain_result(
                    "没有找到这位成员绑定的森空岛角色，或该角色还没有卫戍协议数据。\n"
                    "请让 TA 先发送 `/ark绑定` 完成绑定；如果已经绑定，稍后再试一次。"
                )
                return
            uid = str(row.get("uid") or "")
            live_row = cache.get(uid) or row
            display_name = str(row.get("name") or uid)
            # 只看该角色在「该盟约前 50 名」榜内的记录；个人最高若在榜外不展示。
            onboard = [
                entry
                for entry in board_entries
                if str(entry[0].get("uid") or "") == uid
            ]
            total = len(onboard)
            selected: tuple[dict[str, Any], dict[str, Any]] | None = None
            rank_scope = ""
            if 1 <= rank <= board_total:
                global_row, global_game, global_hit = board_entries[rank - 1]
                if str(global_row.get("uid") or "") == uid:
                    selected = (global_game, global_hit)
                    rank_scope = "全榜"
            if selected is None:
                if rank > total:
                    if not total:
                        yield event.plain_result(
                            f"{display_name} 目前不在「{bond}」盟约榜前 {BOND_RANK_MAX} 名内，"
                            "没有在榜的局。"
                        )
                        return
                    other_name = ""
                    if 1 <= rank <= board_total:
                        other_name = str(board_entries[rank - 1][0].get("name") or "")
                    prefix = (
                        f"{bond}盟约榜全榜第 {rank} 名是 {other_name}，不是 TA；"
                        if other_name
                        else ""
                    )
                    yield event.plain_result(
                        prefix
                        + f"TA 在「{bond}」盟约榜前 {BOND_RANK_MAX} 内共有 {total} 局在榜记录，"
                        f"没有个人第 {rank} 局。"
                    )
                    return
                selected = (onboard[rank - 1][1], onboard[rank - 1][2])
                rank_scope = "个人"
            game, hit = selected
            selected_global = (
                rank
                if rank_scope == "全榜"
                else next(
                    (
                        index
                        for index, (entry_row, entry_game, _entry_hit) in enumerate(
                            board_entries, 1
                        )
                        if str(entry_row.get("uid") or "") == uid
                        and int(entry_game.get("ts") or 0) == int(game.get("ts") or 0)
                    ),
                    0,
                )
            )
            if rank_scope == "全榜":
                total = board_total
            live_ts = {
                int(item.get("ts") or 0) for item in (live_row.get("games") or [])
            }
            archived = int(game.get("ts") or 0) not in live_ts
            async for result in self._emit_bond_game_card(
                event,
                row=row,
                game=game,
                hit=hit,
                bond=bond,
                rank=rank,
                total=total,
                rank_scope=rank_scope,
                selected_global=selected_global,
                global_total=global_total,
                archived=archived,
            ):
                yield result
            return

        # ── 没有 @ 人：按角色名 / QQ 号查某个人，或直接按全榜名次查 ──────────
        if intent == "record_person" and name:
            qq_map = self._owner_qq_lookup()
            matches = self._match_bond_player_rows(merged_all, name, qq_map)
            if not matches:
                yield event.plain_result(
                    f"没有找到叫「{name}」的绑定角色。可以写森空岛角色名（如 挽月#7436）"
                    "或 QQ 号；也可以直接按全榜名次查，例如 `炎 第一`。"
                )
                return
            if len(matches) > 1:
                preview = "、".join(
                    str(item.get("name") or item.get("uid") or "")
                    for item in matches[:5]
                )
                yield event.plain_result(
                    f"匹配到多个角色：{preview}。请写完整森空岛角色名或 QQ 号。"
                )
                return
            row = matches[0]
            uid = str(row.get("uid") or "")
            rank = int(rank or 1)
            onboard = [
                entry
                for entry in board_entries
                if str(entry[0].get("uid") or "") == uid
            ]
            total = len(onboard)
            display_name = str(row.get("name") or uid)
            if not total:
                yield event.plain_result(
                    f"{display_name} 目前不在「{bond}」盟约榜前 {BOND_RANK_MAX} 名内，"
                    "没有在榜的局。"
                )
                return
            if rank > total:
                yield event.plain_result(
                    f"{display_name} 在「{bond}」盟约榜前 {BOND_RANK_MAX} 内共有 {total} 局在榜记录，"
                    f"没有个人第 {rank} 局。"
                )
                return
            game, hit = onboard[rank - 1][1], onboard[rank - 1][2]
            selected_global = next(
                (
                    index
                    for index, (entry_row, entry_game, _entry_hit) in enumerate(
                        board_entries, 1
                    )
                    if str(entry_row.get("uid") or "") == uid
                    and int(entry_game.get("ts") or 0) == int(game.get("ts") or 0)
                ),
                0,
            )
            live_row = cache.get(uid) or row
            live_ts = {
                int(item.get("ts") or 0) for item in (live_row.get("games") or [])
            }
            archived = int(game.get("ts") or 0) not in live_ts
            async for result in self._emit_bond_game_card(
                event,
                row=row,
                game=game,
                hit=hit,
                bond=bond,
                rank=rank,
                total=total,
                rank_scope="个人",
                selected_global=selected_global,
                global_total=global_total,
                archived=archived,
            ):
                yield result
            return

        # record_global：炎 第一 / 炎榜 1 / 炎盟约 一 → 全榜第 N 名的单局卡
        rank = int(rank or 1)
        if not board_entries:
            yield event.plain_result(f"「{bond}」盟约榜暂时没有记录。")
            return
        if rank > board_total:
            yield event.plain_result(
                f"「{bond}」盟约榜只展示前 {BOND_RANK_MAX} 名，没有第 {rank} 名"
                f"（全榜共 {global_total} 条记录）。"
            )
            return
        global_row, game, hit = board_entries[rank - 1]
        uid = str(global_row.get("uid") or "")
        row = cache.get(uid) or global_row
        live_row = cache.get(uid) or global_row
        live_ts = {
            int(item.get("ts") or 0) for item in (live_row.get("games") or [])
        }
        archived = int(game.get("ts") or 0) not in live_ts
        async for result in self._emit_bond_game_card(
            event,
            row=row,
            game=game,
            hit=hit,
            bond=bond,
            rank=rank,
            total=board_total,
            rank_scope="全榜",
            selected_global=rank,
            global_total=global_total,
            archived=archived,
        ):
            yield result

    @staticmethod
    def _match_bond_player_rows(
        rows: list[dict[str, Any]] | None,
        name: str,
        qq_map: dict[str, str] | None = None,
    ) -> list[dict[str, Any]]:
        """Find bound roles by 森空岛角色名（可省 #数字）/ QQ 号 / owner。"""
        needle = str(name or "").strip().lstrip("@").strip()
        if not needle:
            return []
        low = needle.lower()
        qq_map = qq_map or {}
        exact: list[dict[str, Any]] = []
        partial: list[dict[str, Any]] = []
        seen: set[str] = set()
        for row in rows or []:
            if not isinstance(row, dict):
                continue
            uid = str(row.get("uid") or "")
            if uid and uid in seen:
                continue
            role_name = str(row.get("name") or "").strip()
            base = re.sub(r"#\d+$", "", role_name).strip()
            owner = str(row.get("owner") or "").strip()
            mapped_qq = str(qq_map.get(owner) or "").strip()
            aliases = {
                alias
                for alias in (role_name, base, owner, mapped_qq)
                if alias
            }
            if any(alias.lower() == low for alias in aliases):
                exact.append(row)
                if uid:
                    seen.add(uid)
            elif low in role_name.lower() or low in base.lower():
                partial.append(row)
                if uid:
                    seen.add(uid)
        return exact or partial

    async def _emit_bond_game_card(
        self,
        event: AstrMessageEvent,
        *,
        row: dict[str, Any],
        game: dict[str, Any],
        hit: dict[str, Any],
        bond: str,
        rank: int,
        total: int,
        rank_scope: str,
        selected_global: int,
        global_total: int,
        archived: bool,
    ):
        """Render one game record as the 盟约战绩 card (with text fallback)."""
        uid = str(row.get("uid") or "")
        display_name = str(row.get("name") or uid)
        raw_detail = game.get("detail") if isinstance(game.get("detail"), dict) else None
        has_detail = raw_detail is not None
        if raw_detail is not None:
            detail = dict(raw_detail)
            detail_bonds = []
            for entry in detail.get("bonds") or []:
                if not isinstance(entry, dict):
                    continue
                shaped = dict(normalize_bond_entry(entry))
                shaped["activate"] = bool(entry.get("activate", True))
                detail_bonds.append(shaped)
            detail["bonds"] = detail_bonds
            if not detail.get("title"):
                detail["title"] = "模拟成功" if game.get("success") else "模拟失败"
            detail["success"] = bool(detail.get("success", game.get("success")))
        else:
            legacy_bonds = []
            # 旧归档的 bonds 可能只剩「上榜的那个盟约」；优先用 full_bonds 展示
            # 这一局原本的全部盟约（副盟约）。
            for entry in game_full_bonds(game):
                shaped = dict(normalize_bond_entry(entry))
                shaped["activate"] = True
                legacy_bonds.append(shaped)
            detail = {
                "title": "模拟成功" if game.get("success") else "模拟失败",
                "success": bool(game.get("success")),
                "pass_round": None,
                "mode": mode_label(game.get("modeType")),
                "band_icon": "",
                "strategy_name": str(game.get("strategy") or ""),
                "difficulty": difficulty_label(game.get("modeDifficulty")),
                "version": "",
                "start": str(game.get("start") or ""),
                "duration": "",
                "trophy_before": None,
                "trophy_after": None,
                "kill_cnt": None,
                "coin_cost": None,
                "squad": [],
                "bonds": legacy_bonds,
            }
        qq_map = self._owner_qq_lookup()
        owner_text, owner_is_qq = self._owner_label(
            str(row.get("owner") or ""), qq_map
        )
        context = {
            "title": "卫戍协议 · 盟约战绩",
            "bond_name": bond,
            "bond_display": str(hit.get("display") or ""),
            "bond_kind": str(hit.get("kind") or ""),
            "ordinal": rank,
            "total": total,
            "rank_scope": rank_scope,
            "global_ordinal": selected_global,
            "global_total": global_total,
            "player": {
                "name": display_name,
                "uid": uid,
                "uid_tail": uid[-4:] if len(uid) > 4 else uid,
                "avatar": str(row.get("avatar") or ""),
                "owner": owner_text,
                "owner_is_qq": owner_is_qq,
            },
            "archived": archived,
            "has_detail": has_detail,
            "game": detail,
            "note": "仅多人终极（联合模拟 · 终极难度） · 按该盟约层数从高到低 · 只展示前50名在榜 · 含历史归档",
        }
        image = await self._render("garrison_bond_game.html", {"bond_game": context})
        if image is not None:
            yield event.chain_result([Image.fromFileSystem(str(image))])
            return
        lines = [
            (
                f"{display_name} · {bond}盟约榜 · 全榜第 {rank} 名 / 共 {total} 条"
                if rank_scope == "全榜"
                else f"{display_name} · {bond}盟约榜 · TA榜内第 {rank} 名 / 共 {total} 局"
                + (f"（全榜第 {selected_global} 名）" if selected_global else "")
            )
            + (" · 归档" if archived else ""),
            f"{detail.get('title')} · {detail.get('pass_round') or '-'} "
            f"{detail.get('mode')} · {detail.get('strategy_name') or '—'} · "
            f"{detail.get('difficulty')} · {detail.get('start')} · "
            f"{detail.get('duration') or '-'}",
        ]
        if detail.get("squad"):
            lines.append(
                "阵容："
                + "、".join(
                    f"{unit.get('name')}({unit.get('roman')})"
                    for unit in detail["squad"]
                )
            )
        else:
            lines.append("（旧归档未保存干员阵容与通关层数）")
        lines.append(
            "核心盟约："
            + " / ".join(bond_display_text(b) for b in detail.get("bonds") or [])
        )
        yield event.plain_result("\n".join(lines))

    def _extract_bond_mentions(
        self,
        event: AstrMessageEvent,
        raw_text: str,
    ) -> tuple[list[tuple[str, str]], str]:
        """Read non-bot mentions from At components, native mentions and markup."""
        found: list[tuple[str, str]] = []
        self_id = ""
        get_self = getattr(event, "get_self_id", None)
        if callable(get_self):
            try:
                self_id = str(get_self() or "").strip().lower()
            except Exception:  # noqa: BLE001
                self_id = ""

        def add(mention_id: Any, name: Any = "") -> None:
            value = str(mention_id or "").strip().lstrip("!")
            if not value:
                return
            low = value.lower()
            if low in {"all", "everyone", "qq_official"}:
                return
            if self_id and low == self_id:
                return
            if any(item[0].lower() == low for item in found):
                return
            found.append((value, str(name or "")))

        try:
            segments = event.get_messages()
        except Exception:  # noqa: BLE001
            segments = []
        for segment in segments or []:
            if isinstance(segment, At):
                add(getattr(segment, "qq", ""), getattr(segment, "name", ""))

        raw_message = getattr(
            getattr(event, "message_obj", None), "raw_message", None
        )
        for mention in getattr(raw_message, "mentions", None) or []:
            if isinstance(mention, dict):
                if mention.get("is_you") or mention.get("bot"):
                    continue
                add(
                    mention.get("member_openid")
                    or mention.get("id")
                    or mention.get("user_openid"),
                    mention.get("member_nickname") or mention.get("username") or "",
                )
            else:
                if getattr(mention, "is_you", False) is True or getattr(
                    mention, "bot", False
                ) is True:
                    continue
                add(
                    getattr(mention, "member_openid", None)
                    or getattr(mention, "id", None)
                    or getattr(mention, "user_openid", None),
                    getattr(mention, "member_nickname", "")
                    or getattr(mention, "username", "")
                    or "",
                )
        raw_data = getattr(raw_message, "raw_data", None)
        if isinstance(raw_data, dict):
            for mention in raw_data.get("mentions") or []:
                if not isinstance(mention, dict):
                    continue
                if mention.get("is_you") or mention.get("bot"):
                    continue
                add(
                    mention.get("member_openid") or mention.get("id"),
                    mention.get("member_nickname") or mention.get("username") or "",
                )
        for mention_id in extract_mention_ids(raw_text):
            add(mention_id)
        return found, strip_mention_markup(raw_text)

    async def _bond_name_map(self, event: AstrMessageEvent) -> dict[str, str]:
        """Display name -> store key, for @昵称 that arrives as plain text."""
        mapping: dict[str, str] = {}
        umo = str(getattr(event, "unified_msg_origin", "") or "")
        db = Path(get_astrbot_data_path()) / "data_v4.db"
        if umo and db.exists():
            try:
                con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
                try:
                    rows = list(
                        con.execute(
                            "select sender_id, sender_name from umo_senders where umo=?",
                            (umo,),
                        )
                    )
                finally:
                    con.close()
            except sqlite3.Error:
                rows = []
            for sender_id, sender_name in rows:
                name = str(sender_name or "").strip()
                sid = str(sender_id or "").strip()
                if name and sid:
                    mapping.setdefault(name, sid)
        roster = Path(get_astrbot_plugin_data_path()) / "suyou_bind" / "persons.db"
        if roster.exists():
            try:
                con = sqlite3.connect(f"file:{roster}?mode=ro", uri=True)
                try:
                    rows = list(
                        con.execute(
                            "select name, skland_nick, qq, openid from persons"
                        )
                    )
                finally:
                    con.close()
            except sqlite3.Error:
                rows = []
            for name, skland_nick, qq, openid in rows:
                key = str(openid or qq or "").strip()
                if not key:
                    continue
                for candidate in (name, skland_nick):
                    token = str(candidate or "").strip()
                    if token:
                        mapping.setdefault(token, key)
        try:
            users = await self.store.all_users()
        except Exception:  # noqa: BLE001
            users = {}
        for user_key, user in (users or {}).items():
            for binding in (user or {}).get("bindings") or []:
                nick = str(binding.get("nick_name") or "").strip()
                if not nick:
                    continue
                mapping.setdefault(nick, str(user_key))
                short = re.sub(r"#\d+$", "", nick).strip()
                if short:
                    mapping.setdefault(short, str(user_key))
        return mapping

    async def _bond_query_targets(
        self,
        event: AstrMessageEvent,
        raw_text: str,
    ) -> tuple[list[tuple[str, str]], str]:
        """Resolve the @-ed member, including plain ``@昵称`` fallbacks."""
        found, cleaned = self._extract_bond_mentions(event, raw_text)
        if found:
            return found, cleaned
        mapping = await self._bond_name_map(event)
        if not mapping:
            return found, cleaned
        names = sorted(mapping, key=len, reverse=True)
        changed = True
        while changed:
            changed = False
            match = re.match(r"^\s*@([^\s@，,：:]+)\s*", cleaned)
            if match and match.group(1) in mapping:
                found.append((mapping[match.group(1)], match.group(1)))
                cleaned = cleaned[match.end() :].strip()
                changed = True
        if not found:
            # 只有不以盟约名开头时才按「开头是名字」兜底，避免把「炎 第一」
            # 这类全榜名次查询误当成某位叫「炎」的成员。
            try:
                known_bonds = set(self._load_garrison_bonds())
            except Exception:  # noqa: BLE001
                known_bonds = set()
            if not any(cleaned.startswith(bond) for bond in known_bonds):
                for name in names:
                    if cleaned.startswith(name):
                        rest = cleaned[len(name) :].lstrip(" \t,，:：·-—")
                        if rest:
                            found.append((mapping[name], name))
                            cleaned = rest
                        break
        return found, cleaned

    def _bond_roster_keys(self, target_id: str) -> list[str]:
        """QQ <-> openid bridges from the Sūyóu roster (persons.db)."""
        path = Path(get_astrbot_plugin_data_path()) / "suyou_bind" / "persons.db"
        if not path.exists():
            return []
        value = str(target_id or "").strip()
        if not value:
            return []
        keys: list[str] = []
        try:
            con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
            try:
                rows = list(
                    con.execute(
                        "select qq, openid from persons where qq=? or upper(openid)=upper(?)",
                        (value, value),
                    )
                )
            finally:
                con.close()
        except sqlite3.Error:
            return []
        for qq, openid in rows:
            for key in (qq, openid):
                token = str(key or "").strip()
                if token and token.lower() not in {
                    item.lower() for item in keys
                }:
                    keys.append(token)
        return keys

    async def _resolve_target_rows(
        self,
        event: AstrMessageEvent,
        targets: list[tuple[str, str]],
    ) -> tuple[list[dict[str, Any]], set[str], list[str]]:
        """Map mentioned ids/names to cached garrison rows (primary role first)."""
        cache = self._load_garrison_rank()
        try:
            users = await self.store.all_users()
        except Exception:  # noqa: BLE001
            users = {}
        users = users or {}
        user_by_lower = {
            str(key).lower(): (str(key), value) for key, value in users.items()
        }
        rows_by_owner: dict[str, list[dict[str, Any]]] = {}
        for item in cache.values():
            if not isinstance(item, dict):
                continue
            owner = str(item.get("owner") or "").strip().lower()
            if owner:
                rows_by_owner.setdefault(owner, []).append(item)

        for mention_id, _name in targets:
            target = str(mention_id or "").strip()
            if not target:
                continue
            keys = [target]
            for extra in self._bond_roster_keys(target):
                if extra.lower() not in {item.lower() for item in keys}:
                    keys.append(extra)
            matched_user_keys: list[str] = []
            for key in keys:
                hit = user_by_lower.get(key.lower())
                if hit and hit[0] not in matched_user_keys:
                    matched_user_keys.append(hit[0])

            candidates: list[dict[str, Any]] = []
            seen_uids: set[str] = set()

            def push(candidate: dict[str, Any] | None) -> None:
                if not isinstance(candidate, dict):
                    return
                uid = str(candidate.get("uid") or "")
                if uid and uid not in seen_uids:
                    seen_uids.add(uid)
                    candidates.append(candidate)

            for user_key in matched_user_keys:
                user = users.get(user_key) or {}
                primary = str(user.get("primary_uid") or "")
                if primary and primary in cache:
                    push(cache[primary])
                for binding in user.get("bindings") or []:
                    uid = str(binding.get("uid") or "")
                    if uid in cache:
                        push(cache[uid])
            for key in keys:
                for candidate in rows_by_owner.get(key.lower(), []):
                    push(candidate)
            if candidates:
                owner_keys: set[str] = set()
                for candidate in candidates:
                    if candidate.get("owner"):
                        owner_keys.add(str(candidate["owner"]))
                owner_keys.update(keys)
                owner_keys.update(matched_user_keys)
                return candidates, owner_keys, matched_user_keys
        return [], set(), []

    @filter.regex(
        r"^.*?(?:ark)?([^\s\[\]@:：/]+?)(?:排行榜|排行|榜)(?:\s*(\d+))?$"
    )
    async def show_garrison_bond_rank(self, event: AstrMessageEvent):
        """Rank single games by one bond's own layer / level.

        群里直接发 `迅捷排行榜` / `迅捷排行` / `迅捷榜` 都出图（带不带 `ark`
        前缀都行）；尾随数字放宽条数，如 `/ark维多利亚排行榜 20`。只比目标
        盟约自己的层数：不求和、不分组、不按角色去重，同一角色有几局够格就
        有几行。零层盟约（调和 / 独行 / 协防干员等）也收录，不显示数字、按
        对局时间由近到远；绝技按结算阵容的精锐干员数分 I / II 两级。
        """
        raw_text = event.get_message_str().strip()
        # 「策略榜」以及「二重奏策略榜」这类单策略榜不是盟约榜；总榜交给已注册
        # 指令，单策略榜交给 show_strategy_player_rank，正则这边直接退场。
        if re.search(r"策略榜\s*$", raw_text):
            return
        # 消息里 @ 了别的成员时交给单人战绩查询（@某人 炎 第一 / 炎榜 1 …）；
        # 不在这里把「炎榜 1」当成「盟约榜只展示前 1 名」。
        mention_targets, _cleaned = self._extract_bond_mentions(event, raw_text)
        if mention_targets:
            return
        # 「炎 第一 / 炎榜 1 / 炎榜 挽月 / 炎盟约 一」等单局战绩查询交给
        # show_garrison_bond_game；只有排行榜形式的「炎排行榜 20 / 炎榜」留在这里。
        routed = parse_bond_command(
            strip_mention_markup(raw_text), set(self._load_garrison_bonds())
        )
        if routed is not None and routed.get("intent") != "leaderboard":
            return
        # 结尾加「刷新 / 同步」强制重采，和抽卡分析的习惯一致。
        force = any(word in raw_text for word in ("刷新", "同步"))
        text = re.sub(r"\s*(刷新|同步)\s*$", "", raw_text).strip()
        match = re.search(
            r"(?:ark)?([^\s\[\]@:：/]+?)(?:排行榜|排行|榜)(?:\s*(\d+))?$", text
        )
        if not match:
            return
        # 「连胜榜」「卫戍连胜榜」本身就是本插件的指令名（@filter.command
        # 注册表），会被「xx榜」正则再抓一次，多回一句「没有叫连胜的盟约榜」。
        # 这类消息让给 CommandFilter，正则这边直接退场。
        if is_own_command_name(text, getattr(self, "_HINT_HANDLERS", {})):
            return
        bond = match.group(1).strip().rstrip("的")
        limit = max(
            1, min(int(match.group(2) or BOND_RANK_DEFAULT), BOND_RANK_MAX)
        )
        # 不带 ark 的裸「xx排行榜」只有在 xx 是已知盟约时才响应，
        # 免得群友随口一句「这排行榜」也被当成命令。但如果是明确 @ 了机器人
        # 却报了个不认识的名字，给出可用列表——否则消息会掉到 LLM 那边，
        # 被回一句「没有这个指令」，看起来像功能不存在。
        known = set(self._load_garrison_bonds())
        explicit = event.is_at_or_wake_command
        if not explicit and (not known or bond not in known):
            return
        if known and bond not in known and "ark" not in text.lower():
            names = "、".join(sorted(known)[:8])
            yield event.plain_result(
                f"没有叫「{bond}」的盟约榜。\n"
                f"可用的盟约：{names} 等 {len(known)} 个。\n"
                "用法：`叙拉古榜`（前 10）、`叙拉古排行榜 20`（前 20）、`叙拉古榜 刷新`；"
                "`叙拉古 第一` / `叙拉古榜 1` 查全榜第 1 名的单局战绩"
            )
            return
        cache = self._load_garrison_rank()
        if not any(
            int(row.get("v") or 0) >= RANK_CACHE_VERSION or row.get("games")
            for row in cache.values()
        ):
            # 旧缓存没有逐局明细，这一发会把所有绑定角色重采一遍，先说一声。
            yield event.plain_result(
                "首次生成盟约榜，正在拉取绑定角色的战绩，大概几秒…"
            )
        elif force or any(
            int(time.time()) - int(row.get("updated_at") or 0)
            >= BOND_RANK_CACHE_TTL
            for row in cache.values()
        ):
            # 战绩是刚打的就要能立刻上榜，这一发会重采，先说一声。
            yield event.plain_result(
                "正在刷新最新战绩（分批采，几秒就好）；这期间别连发，免得撞上森空岛限流。"
            )
        rows, updated = await self._collect_garrison_rank(
            force=force,
            ttl=BOND_RANK_CACHE_TTL,
            requester_uid=await self._caller_uid(event),
        )
        # 记下「接口这次真的返回了」的局，用于区分归档补进来的老局：归档行在
        # 卡片上排原位（不单独挪到后面），只多一个「归档」角标。
        live_ts = {
            int(game.get("ts") or 0)
            for row in rows
            for game in row.get("games") or []
            if game.get("success") is True
        }
        # 当前 100 局 ∪ 历史归档：老的高分局被挤出 100 局窗口后依然在榜上。
        rows = merge_rows_with_archive(rows, self._load_bond_archive())
        seen: list[str] = []
        picked: list[tuple[dict[str, Any], dict[str, Any], dict[str, Any]]] = []
        for row in rows:
            for game in row.get("games") or []:
                if game.get("success") is not True:
                    continue
                bonds = [
                    normalize_bond_entry(entry)
                    for entry in game_full_bonds(game)
                ]
                for entry in bonds:
                    name = str(entry.get("name") or "")
                    if name and name not in seen:
                        seen.append(name)
                # 只认这一个盟约自己的层数：不求和、不分组、不按角色去重，
                # 同一角色有几局够格就有几行。
                # 零层盟约（layer=0）同样算上榜记录，不再按 layer>0 过滤。
                hit = next((b for b in bonds if b.get("name") == bond), None)
                if hit:
                    picked.append((row, game, hit))
        if not picked:
            names = sorted(known) or seen
            hint = "、".join(names[:20]) or "（还没有采集到盟约表）"
            yield event.plain_result(
                f"没有查到「{bond}」的盟约记录。\n"
                f"当前出现过的盟约：{hint}\n"
                "先发一次 `/ark卫戍总排名` 刷新数据，再试这个榜。"
            )
            return
        # 普通叠层按层数降序；绝技 layer 是等级（2=II 在 1=I 前）；零层盟约
        # layer 全是 0，自然落到「同值按对局时间由近到远」。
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
                normalize_bond_entry(bond_row)
                for bond_row in game_full_bonds(game)
                if bond_row.get("name") != bond
            ]
            owner_text, owner_is_qq = self._owner_label(
                str(row.get("owner") or ""), qq_map
            )
            entries.append(
                {
                    "rank": index,
                    "name": str(row.get("name") or uid),
                    "uid": uid,
                    "uid_tail": uid[-4:] if len(uid) > 4 else uid,
                    "owner": owner_text,
                    "owner_is_qq": owner_is_qq,
                    "avatar": str(row.get("avatar") or ""),
                    "strategy": str(game.get("strategy") or ""),
                    "strategy_icon": str(game.get("strategy_icon") or ""),
                    "main": hit,
                    "others": others,
                    "time": str(game.get("start") or ""),
                    # 接口这次没返回这局（已滑出最近 100 局），是靠归档补回来的
                    "archived": int(game.get("ts") or 0) not in live_ts,
                    "is_me": bool(caller_uid and uid == caller_uid),
                    "tone": "1" if index == 1 else ("23" if index <= 3 else ""),
                }
            )
        context = {
            "title": "卫戍协议 · 盟约排行榜",
            "bond_name": bond,
            "note": (
                "仅多人终极（联合模拟 · 终极难度） · 按结算阵容的精锐干员数分级："
                "2~4 名精锐为 I，5 名及以上为 II · 同一角色多局可重复上榜"
                if bond == SUNT_BOND_NAME
                else (
                    "仅多人终极（联合模拟 · 终极难度） · 该盟约不显示层数，按对局时间由近到远 · 同一角色多局可重复上榜"
                    if bond in NON_STACK_BOND_NAMES
                    else "仅多人终极（联合模拟 · 终极难度） · 只看该盟约自己的层数，同一角色多局可重复上榜"
                )
            ),
            "entries": entries,
            "total": len(entries),
            "updated": datetime.fromtimestamp(updated).strftime("%Y-%m-%d %H:%M"),
        }
        image = await self._render("garrison_bond_rank.html", {"rank": context})
        if image is None:
            lines = [f"{bond}榜 · 共 {len(entries)} 局"]
            lines.extend(
                f"{row['rank']}. {row['name']} · {bond_display_text(row['main'])}"
                f"（{row['time']}） · uid {row['uid']}"
                for row in entries
            )
            yield event.plain_result("\n".join(lines))
            return
        yield event.chain_result([Image.fromFileSystem(str(image))])
