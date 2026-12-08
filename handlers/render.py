"""RenderMixin：从 main.py 拆出的处理函数。"""

from __future__ import annotations

from ..core.constants import (  # noqa: F401
    PLUGIN_NAME,
    PLUGIN_VERSION,
)
from ..core.feed import _body_html
from ..core.render import Renderer
from astrbot.api import logger
from astrbot.core.utils.astrbot_path import get_astrbot_plugin_data_path
from pathlib import Path
from typing import Any
import asyncio
import html as html_module


class RenderMixin:
    def _render_concurrency(self) -> int:
        """同时渲染上限，夹在 1~8 之间（配置项 render_concurrency）。"""
        try:
            value = int(self.config.get("render_concurrency", 2) or 2)
        except (TypeError, ValueError):
            value = 2
        return max(1, min(value, 8))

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
                max_concurrent=self._render_concurrency(),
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
