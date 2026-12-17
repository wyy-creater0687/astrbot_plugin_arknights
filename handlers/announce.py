"""AnnounceMixin：从 main.py 拆出的处理函数。"""

from __future__ import annotations

from ..core.constants import (  # noqa: F401
    _MAX_FALLBACK_IMAGES,
)
from ..core.announce import AnnounceError
from ..core.feed import FeedError
from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent
from astrbot.api.event import filter
from astrbot.api.message_components import Image
from astrbot.api.message_components import Plain
from pathlib import Path
from typing import Any
import time


class AnnounceMixin:
    async def _announce_records(self) -> list[dict[str, Any]]:
        """Fetch the official announcement list.

        Returns:
            Announcements newest first.

        Raises:
            AnnounceError: When the feed is unreachable.
        """
        return await self._announce.fetch()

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

    async def _notify_feed_subscribers(self, text: str) -> None:
        """Send a source-status notice to every announcement subscriber.

        Args:
            text: Notice body.
        """
        for sub in await self.store.list_announce_subs():
            umo = str(sub.get("umo") or "")
            if umo:
                await self._notify(umo, text)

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
            "发送 `/ark取消订阅公告` 可关闭。"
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
        # same card `/ark公告 <编号>` returns) and the rest stay a text list.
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
            text += f"\n\n……另有 {rest} 条，发送 `/ark公告` 查看全部"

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
                await self._notify(umo, f"……另有 {rest} 条，发送 `/ark公告` 查看全部")
        logger.info(
            "[公告轮询] 推送了 %d 条新公告（附带 %d 张卡片）", len(fresh), len(cards)
        )
