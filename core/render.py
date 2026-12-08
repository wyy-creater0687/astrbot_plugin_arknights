"""HTML to image rendering built on Playwright and Jinja2.

Templates reference local assets with an ``__ASSET__/`` prefix, which is
resolved to a data URI before rendering so no ``file://`` resolution is needed
inside the browser. A single Chromium instance is reused across renders.

This is an independent implementation; it intentionally does not derive from the
AGPL-licensed renderers in other plugins.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import mimetypes
import re
import time
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote, urlsplit

import jinja2
from astrbot.api import logger

from .easter_eggs import decorate_html

ASSET_PATTERN = re.compile(r"__ASSET__/([A-Za-z0-9_./-]+)")
CACHE_MAX_AGE_SECONDS = 300

# 只对这些「代下」镜像做健康度熔断：raw.githubusercontent 和 jsdelivr 在国内
# 经常整体不可达，游戏自己的 CDN 偶尔抖动不该被我们拉黑。
MIRROR_HOSTS = frozenset(
    {
        "raw.githubusercontent.com",
        "cdn.jsdelivr.net",
        "data.jsdelivr.com",
        "torappu.prts.wiki",
    }
)
MIRROR_BLOCK_SECONDS = 600

# Identical cards requested again within this window reuse the previous image.
RENDER_CACHE_TTL = 90.0
# JPEG cards keep QQ uploads small.  82 is still clean for the 1000px CSS
# layout at 1.5x, while cutting the multi-megabyte long cards substantially.
JPEG_QUALITY = 82

# Per-card decoration themes, keyed by template file name. The renderer injects
# the class so neither the templates' call sites nor main.py has to track it.
CARD_THEMES: dict[str, str] = {
    "help.html": "t-help",
    "note.html": "t-profile",
    "dps.html": "t-profile",
    "dps_notice.html": "t-profile",
    "dps_skills.html": "t-dps",
    "sanity.html": "t-sanity",
    "operator.html": "t-operator",
    "gacha.html": "t-gacha",
    "gacha_current.html": "t-gacha",
    "announce.html": "t-announce",
    "announce_detail.html": "t-announce",
    "building.html": "t-building",
    "task.html": "t-task",
    "campaign.html": "t-campaign",
    "recruit.html": "t-recruit",
    "rogue.html": "t-rogue",
    "operator_list.html": "t-roster",
}

# Preferred device pixel ratio, and Chromium's hard screenshot texture limit.
# 1.5x is still crisp on phones but uses ~44% less raster memory than 2x.
DEVICE_SCALE_FACTOR = 1.5
MAX_TEXTURE_PX = 16384
# Very tall cards are the main memory spike on small VPS instances.  Rendering
# them at 1x keeps 1000 CSS px of width (still readable on phones) while
# avoiding a multi-thousand-pixel RGBA screenshot at 1.5x.
TALL_PAGE_CSS_HEIGHT = 4000

# Above this a card is a narrow, multi-megabyte sliver that QQ refuses to
# upload anyway, so such announcements are sent as their original artwork
# instead of a composite card.
MAX_CARD_PX = 30000

# 每个模板最近一次测得的 CSS 高度。长卡片（战绩长图、干员图鉴）第一次按 1.5x
# 渲染后发现过高又要整轮重渲染，记住高度后第二次起直接 1x。
TEMPLATE_HEIGHT_MEMO: dict[str, float] = {}


def _capture_is_usable(path: Path) -> bool:
    """Check that a screenshot actually produced a decodable-sized file.

    Args:
        path: File the screenshot was written to.

    Returns:
        ``True`` when the file exists and is non-empty.
    """
    try:
        return path.is_file() and path.stat().st_size > 0
    except OSError:
        return False


class Renderer:
    """Render Jinja2 templates to image cards."""

    def __init__(
        self,
        templates_dir: Path,
        cache_dir: Path,
        timeout_ms: int = 30000,
        proxy_url: str = "",
        max_concurrent: int = 2,
    ) -> None:
        """Initialize the renderer.

        Args:
            templates_dir: Directory containing the HTML templates and assets.
            cache_dir: Directory that receives the rendered images.
            timeout_ms: Per render timeout in milliseconds.
            proxy_url: Optional proxy for public image downloads.
            max_concurrent: 同时渲染的卡片数上限。Chromium 每开一个 page 都要
                几十 MB 内存，2C2G 机器上不设上限时几条指令同时来就会把内存打满；
                超出的请求在这里排队，而不是一起压内存。
        """
        self.templates_dir = Path(templates_dir)
        self.cache_dir = Path(cache_dir)
        self.timeout_ms = timeout_ms
        self.proxy_url = proxy_url.strip()
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self._env = jinja2.Environment(
            loader=jinja2.FileSystemLoader(str(self.templates_dir)),
            autoescape=True,
        )
        self._lock = asyncio.Lock()
        self._playwright: Any = None
        self._browser: Any = None
        self._image_cache: dict[str, tuple[bytes, str]] = {}
        self._render_cache: dict[str, tuple[float, Path]] = {}
        self._mirror_attempts: dict[str, list[str]] = {}
        self._basename_index = None
        self._index_lock = asyncio.Lock()
        self._image_slots = asyncio.Semaphore(24)
        # 渲染并发闸门：默认 2，跟着配置项 render_concurrency 走。
        limit = 2 if max_concurrent is None else int(max_concurrent)
        self._render_slots = asyncio.Semaphore(max(1, limit))
        # 镜像站健康度：raw.githubusercontent / jsdelivr 在国内经常整体不可达，
        # 每张图都去等一次 12 秒超时会让整张卡慢到几十秒。连续失败两次就把这个
        # 源停用十分钟，后面的图直接跳过它。
        self._host_failures: dict[str, int] = {}
        self._host_block_until: dict[str, float] = {}
        self._portrait_bounds: dict[str, tuple] = {}
        self._portrait_focus: dict[str, float] = {}

    async def start(self) -> bool:
        """Launch the shared browser instance.

        Returns:
            ``True`` when a browser is available, ``False`` otherwise.
        """
        async with self._lock:
            if self._browser is not None:
                return True
            try:
                from playwright.async_api import async_playwright
            except ImportError:
                logger.error("未安装 playwright，图片渲染不可用")
                return False
            try:
                self._playwright = await async_playwright().start()
                self._browser = await self._playwright.chromium.launch()
                return True
            except Exception as exc:  # noqa: BLE001 - degrade to text output
                logger.error(
                    "启动 Chromium 失败（是否已执行 playwright install chromium?）: %s",
                    exc,
                )
                await self._stop_locked()
                return False

    async def close(self) -> None:
        """Shut the browser down and release Playwright."""
        async with self._lock:
            await self._stop_locked()

    async def prewarm_avatars(self, store, client) -> None:
        """Warm bound accounts' avatar cache without blocking plugin startup.

        Args:
            store: Read-only binding store interface.
            client: Skland client used to fetch current owned operators.
        """
        from .assets import char_avatar

        context = None
        try:
            users = await store.all_users()
            if not users or not await self.start():
                return
            context = await self._browser.new_context(
                **({"proxy": {"server": self.proxy_url}} if self.proxy_url else {})
            )
            slots = asyncio.Semaphore(6)

            async def warm_route(route):
                async with slots:
                    await self._cached_image_route(route)

            await context.route("**/*", warm_route)
            for user in users.values():
                try:
                    authorization = await asyncio.wait_for(
                        client.get_authorization(user["token"]), 30
                    )
                    credential = await asyncio.wait_for(
                        client.get_credential(authorization), 30
                    )
                except Exception as exc:
                    logger.warning(
                        "Avatar warmup authorization failed: %s", type(exc).__name__
                    )
                    continue
                for binding in user.get("bindings") or []:
                    page = None
                    try:
                        data = await asyncio.wait_for(
                            client.get_player_info(credential, str(binding["uid"])), 40
                        )
                        urls = {
                            char_avatar(str(char["charId"]))
                            for char in data.get("chars") or []
                            if char.get("charId")
                        }
                        page = await context.new_page()
                        await page.set_content(
                            "".join(f'<img src="{url}">' for url in urls),
                            wait_until="domcontentloaded",
                        )
                        await page.wait_for_function(
                            "() => Array.from(document.images).every(img => img.complete)",
                            timeout=180000,
                        )
                        missing = await page.evaluate(
                            "() => Array.from(document.images).filter(img => !img.naturalWidth).length"
                        )
                        if missing:
                            # A partially warmed cache is normal when a few
                            # CDN avatars are unavailable; this is not a render
                            # failure and should not spam the warning log.
                            logger.debug("Avatar warmup missed %s images", missing)
                    except Exception as exc:
                        logger.warning("Avatar warmup failed: %s", type(exc).__name__)
                    finally:
                        if page is not None:
                            try:
                                await page.close()
                            except Exception as exc:
                                logger.warning(
                                    "Avatar warmup page cleanup failed: %s",
                                    type(exc).__name__,
                                )
        except Exception as exc:
            logger.warning("Avatar warmup failed: %s", type(exc).__name__)
        finally:
            if context is not None:
                try:
                    await context.close()
                except Exception as exc:
                    logger.warning(
                        "Avatar warmup context cleanup failed: %s", type(exc).__name__
                    )

    async def _stop_locked(self) -> None:
        """Tear down browser and playwright; caller must hold the lock."""
        if self._browser is not None:
            try:
                await self._browser.close()
            except Exception as exc:  # noqa: BLE001 - shutdown must not raise
                logger.debug("关闭浏览器失败: %s", exc)
            self._browser = None
        if self._playwright is not None:
            try:
                await self._playwright.stop()
            except Exception as exc:  # noqa: BLE001 - shutdown must not raise
                logger.debug("停止 playwright 失败: %s", exc)
            self._playwright = None

    def _prune_cache(self) -> None:
        """Delete rendered images older than the cache window."""
        cutoff = time.time() - CACHE_MAX_AGE_SECONDS
        try:
            for path in self.cache_dir.glob("render_*.[jp][pn]g"):
                if path.stat().st_mtime < cutoff:
                    path.unlink(missing_ok=True)
            for path in (self.cache_dir / "public_assets").glob("*.failed"):
                if path.stat().st_mtime < cutoff:
                    path.unlink(missing_ok=True)
            files = sorted(
                (self.cache_dir / "public_assets").glob("*.bin"),
                key=lambda f: f.stat().st_mtime,
            )
            total = sum(f.stat().st_size for f in files)
            while files and (len(files) > 2048 or total > 256 * 1024 * 1024):
                oldest = files.pop(0)
                total -= oldest.stat().st_size
                oldest.unlink(missing_ok=True)
        except OSError as exc:
            logger.debug("清理渲染缓存失败: %s", exc)

    def _inline_assets(self, html: str) -> str:
        """Replace ``__ASSET__/`` references with base64 data URIs.

        Args:
            html: Rendered template HTML.

        Returns:
            HTML with local asset references inlined.
        """
        root = self.templates_dir.resolve()

        def replace(match: re.Match[str]) -> str:
            candidate = (root / match.group(1)).resolve()
            if root not in candidate.parents or not candidate.is_file():
                return match.group(0)
            try:
                mime = (
                    mimetypes.guess_type(candidate.name)[0]
                    or "application/octet-stream"
                )
                encoded = base64.b64encode(candidate.read_bytes()).decode()
            except OSError as exc:
                logger.debug("内联资源失败 (%s): %s", candidate, exc)
                return match.group(0)
            return f"data:{mime};base64,{encoded}"

        return ASSET_PATTERN.sub(replace, html)

    def _mirror_blocked(self, url: str) -> bool:
        """Whether this host was blocked after repeated failures."""
        host = urlsplit(url).hostname or ""
        if host not in MIRROR_HOSTS:
            return False
        return self._host_block_until.get(host, 0.0) > time.time()

    def _note_mirror(self, url: str, ok: bool) -> None:
        """Track mirror health and park an unreachable host for a while."""
        host = urlsplit(url).hostname or ""
        if host not in MIRROR_HOSTS:
            return
        if ok:
            self._host_failures[host] = 0
            return
        fails = self._host_failures.get(host, 0) + 1
        self._host_failures[host] = fails
        if fails >= 2 and self._host_block_until.get(host, 0.0) <= time.time():
            self._host_block_until[host] = time.time() + MIRROR_BLOCK_SECONDS
            logger.info("镜像 %s 连续失败，暂停使用 %d 秒", host, MIRROR_BLOCK_SECONDS)

    async def _public_image_candidates(self, url, route):
        """Resolve public mirrors, using a seven-day basename index.

        Args:
            url: Original image URL.
            route: Playwright route for bounded index downloads.

        Returns:
            Ordered download URLs.
        """
        urls = [url]
        resource = "https://cdn.jsdelivr.net/gh/yuanyan3060/ArknightsGameResource@main"
        if url.startswith("https://torappu.prts.wiki/assets/"):
            path = unquote(urlsplit(url).path).removeprefix("/assets/")
            name = Path(path).name
            if path.startswith("char_portrait/"):
                urls.insert(0, f"{resource}/portrait/{quote(name)}")
            elif path.startswith("char_avatar/"):
                urls.insert(
                    0,
                    f"https://cdn.jsdelivr.net/gh/Aceship/Arknight-Images@main/avatars/{quote(name)}",
                )
                # Some forms only ship an elite-2 avatar, such as medic Amiya.
                urls.append(
                    f"https://torappu.prts.wiki/assets/char_avatar/{quote(Path(name).stem)}_2.png"
                )
            else:
                async with self._index_lock:
                    if self._basename_index is None:
                        self._basename_index = {}
                        index_path = (
                            self.cache_dir / "public_assets/basename_index.json"
                        )
                        try:
                            if (
                                index_path.is_file()
                                and time.time() - index_path.stat().st_mtime < 7 * 86400
                            ):
                                self._basename_index = json.loads(
                                    index_path.read_text(encoding="utf-8")
                                )
                            else:
                                index_url = "https://data.jsdelivr.com/v1/packages/gh/yuanyan3060/ArknightsGameResource@main"
                                if not self._mirror_blocked(index_url):
                                    response = await route.request.frame.page.context.request.get(
                                        index_url,
                                        timeout=6000,
                                    )
                                    self._note_mirror(
                                        index_url, response.status == 200
                                    )
                                    if response.status != 200:
                                        raise ValueError(
                                            f"Index HTTP {response.status}"
                                        )
                                payload = await response.json()
                                pending = [("", payload.get("files", []))]
                                while pending:
                                    prefix, files = pending.pop()
                                    for entry in files:
                                        relative = prefix + entry["name"]
                                        if entry["type"] == "directory":
                                            pending.append(
                                                (relative + "/", entry.get("files", []))
                                            )
                                        else:
                                            self._basename_index.setdefault(
                                                entry["name"], []
                                            ).append(relative)
                                index_path.parent.mkdir(parents=True, exist_ok=True)
                                temporary = index_path.with_suffix(
                                    f".{uuid.uuid4().hex}.tmp"
                                )
                                temporary.write_text(
                                    json.dumps(self._basename_index), encoding="utf-8"
                                )
                                temporary.replace(index_path)
                        except Exception as exc:
                            logger.warning("Public asset index unavailable: %s", exc)
                urls.extend(
                    f"{resource}/{quote(relative)}"
                    for relative in self._basename_index.get(name, [])
                )
        for candidate in list(urls):
            match = re.match(
                r"https://cdn\.jsdelivr\.net/gh/([^/]+)/([^@/]+)@([^/]+)/(.*)",
                candidate,
            )
            if match:
                owner, repo, ref, path = match.groups()
                urls.append(
                    f"https://raw.githubusercontent.com/{owner}/{repo}/{ref}/{path}"
                )
        return urls

    async def _cached_image_route(self, route) -> None:
        request = route.request
        if request.resource_type != "image" or not request.url.startswith("https://"):
            await route.continue_()
            return
        cached = self._image_cache.get(request.url)
        asset_dir = self.cache_dir / "public_assets"
        public_asset = request.url.startswith(
            (
                "https://cdn.jsdelivr.net/gh/",
                "https://torappu.prts.wiki/assets/",
            )
        )
        disk = asset_dir / (hashlib.sha256(request.url.encode()).hexdigest() + ".bin")
        failed_disk = disk.with_suffix(".failed")
        if not cached and public_asset and failed_disk.is_file():
            try:
                if time.time() - failed_disk.stat().st_mtime < CACHE_MAX_AGE_SECONDS:
                    await route.abort()
                    return
            except OSError as exc:
                logger.warning("Failed to read public image failure cache: %s", exc)
        if not cached and public_asset and disk.is_file():
            try:
                if time.time() - disk.stat().st_mtime < 7 * 86400:
                    header, body = disk.read_bytes().split(b"\n", 1)
                    cached = (body, header.decode("ascii"))
            except (OSError, ValueError, UnicodeError):
                pass
        try:
            if cached:
                body, content_type = cached
            else:
                async with self._image_slots:
                    urls = await self._public_image_candidates(request.url, route)
                    attempts = []
                    self._mirror_attempts[request.url] = attempts
                    body = b""
                    for url in urls:
                        if self._mirror_blocked(url):
                            attempts.append(f"{url}: skipped(host blocked)")
                            continue
                        try:
                            response = await route.fetch(url=url, timeout=6000)
                            attempts.append(f"{url}: HTTP {response.status}")
                            content_type = response.headers.get(
                                "content-type", "image/png"
                            ).split(";")[0]
                            if response.status == 200 and content_type.startswith(
                                "image/"
                            ):
                                body = await response.body()
                                self._note_mirror(url, True)
                                break
                            self._note_mirror(url, False)
                        except Exception as exc:
                            attempts.append(f"{url}: {type(exc).__name__}")
                            self._note_mirror(url, False)
                            continue
                    if not body:
                        logger.warning("Public image download failed: %s", request.url)
                        if public_asset:
                            try:
                                asset_dir.mkdir(exist_ok=True)
                                failed_disk.touch()
                            except OSError as exc:
                                logger.warning(
                                    "Failed to cache public image failure: %s", exc
                                )
                        await route.abort()
                        return
                if public_asset and len(body) <= 4_000_000:
                    try:
                        asset_dir.mkdir(exist_ok=True)
                        temporary = disk.with_suffix(f".{uuid.uuid4().hex}.tmp")
                        temporary.write_bytes(
                            content_type.encode("ascii") + b"\n" + body
                        )
                        temporary.replace(disk)
                        failed_disk.unlink(missing_ok=True)
                    except OSError:
                        pass
            if (
                any(part in request.url for part in ("/skin/", "/char_portrait/"))
                and request.url not in self._portrait_bounds
            ):
                try:
                    from io import BytesIO

                    from PIL import Image as RasterImage

                    with RasterImage.open(BytesIO(body)) as portrait:
                        if portrait.width * portrait.height <= 20_000_000:
                            alpha = portrait.convert("RGBA").getchannel("A")
                            bounds = alpha.point(
                                lambda value: 255 if value > 24 else 0
                            ).getbbox()
                            if bounds:
                                self._portrait_bounds[request.url] = (
                                    *bounds,
                                    portrait.width,
                                    portrait.height,
                                )
                                left, top, right, bottom = bounds
                                solid = alpha.point(
                                    lambda value: 255 if value > 180 else 0
                                ).crop(bounds)
                                density = sum(solid.histogram()[128:]) / max(
                                    1, solid.width * solid.height
                                )
                                # Sparse artwork often has a weapon or cape pulling its
                                # canvas center away from the upper-body silhouette.
                                if density < 0.5:
                                    upper = solid.crop(
                                        (
                                            0,
                                            0,
                                            solid.width,
                                            max(1, int(solid.height * 0.15)),
                                        )
                                    ).resize((100, 20))
                                    weights = [
                                        sum(upper.getpixel((x, y)) for y in range(20))
                                        for x in range(100)
                                    ]
                                    total = sum(weights)
                                    if total:
                                        center = (
                                            sum(
                                                (x + 0.5) * value
                                                for x, value in enumerate(weights)
                                            )
                                            / total
                                            / 100
                                        )
                                        center = max(
                                            0.3, min(0.7, 0.5 + (center - 0.5) * 1.5)
                                        )
                                        self._portrait_focus[request.url] = (
                                            left + (right - left) * center
                                        )

                except Exception:
                    pass
            if len(body) <= 4_000_000:
                if len(self._image_cache) >= 256:
                    self._image_cache.pop(next(iter(self._image_cache)))
                self._image_cache[request.url] = (body, content_type)
            await route.fulfill(body=body, content_type=content_type)
        except Exception:
            try:
                await route.abort()
            except Exception:
                pass

    async def _fit_secretary_artwork(self, page) -> None:
        image = page.locator(".assistant-art img")
        if await image.count() != 1:
            return
        url = await image.get_attribute("src")
        bounds = self._portrait_bounds.get(url or "")
        box = await page.locator(".assistant-art").bounding_box()
        if not bounds or not box:
            return
        left, top, right, bottom, width, height = bounds
        # Fill the assistant panel with the visible artwork rather than shrinking
        # the character to preserve wide scenery or transparent canvas margins.
        scale = max(
            max(1, box["width"] - 16) / max(1, right - left),
            max(1, box["height"] - 16) / max(1, bottom - top),
        )
        focus = self._portrait_focus.get(url or "", (left + right) / 2)
        horizontal = max(
            box["width"] - 8 - right * scale,
            min(8 - left * scale, box["width"] / 2 - focus * scale),
        )
        style = {
            "position": "absolute",
            "inset": "auto",
            "padding": "0",
            "maxWidth": "none",
            "width": f"{width * scale}px",
            "height": f"{height * scale}px",
            "left": f"{horizontal}px",
            "top": f"{8 - top * scale}px",
        }
        await image.evaluate(
            "(element, style) => Object.assign(element.style, style)", style
        )

    async def _shared_browser_context(self, scale: float):
        """按缩放比例复用浏览器上下文，省掉每张卡片一次 new_context 的开销。"""
        cached = getattr(self, "_ctx", None)
        if cached is not None and getattr(self, "_ctx_scale", None) == scale:
            return cached
        if cached is not None:
            try:
                await cached.close()
            except Exception as exc:  # noqa: BLE001
                logger.debug("关闭旧上下文失败: %s", exc)
        options = {"device_scale_factor": scale, "viewport": {"width": 1000, "height": 800}}
        if self.proxy_url:
            options["proxy"] = {"server": self.proxy_url}
        self._ctx = await self._browser.new_context(**options)
        self._ctx_scale = scale
        return self._ctx

    async def _load_card_page(self, context, html, timeout_ms=None):
        await context.route("**/*", self._cached_image_route)
        page = await context.new_page()
        await page.set_content(
            html, wait_until="domcontentloaded", timeout=self.timeout_ms
        )
        await page.evaluate(
            "timeout => Promise.race([Promise.all(Array.from(document.images).map(img => img.complete ? null : new Promise(resolve => { img.onload = resolve; img.onerror = resolve; }))), new Promise(resolve => setTimeout(resolve, timeout))])",
            timeout_ms or 25000,
        )
        await self._fit_secretary_artwork(page)
        return page

    async def render_html(
        self, template_name: str, data: dict[str, Any]
    ) -> Path | None:
        """Render a card, waiting for a free slot when too many run at once."""
        async with self._render_slots:
            return await self._render_html_inner(template_name, data)

    async def _render_html_inner(
        self, template_name: str, data: dict[str, Any]
    ) -> Path | None:
        """Render a template to an image file.

        Args:
            template_name: Template filename relative to ``templates_dir``.
            data: Variables passed to the template.

        Returns:
            Path of the rendered image, or ``None`` when rendering failed. The
            caller is expected to fall back to a text reply.
        """
        try:
            # the decoration theme follows the template, so callers only supply
            # their own data
            render_data = dict(data or {})
            render_data["card_class"] = CARD_THEMES.get(template_name, "")
            html = self._inline_assets(
                self._env.get_template(template_name).render(**render_data)
            )
        except Exception as exc:  # noqa: BLE001 - template errors degrade to text
            logger.error("渲染模板 %s 失败: %s", template_name, exc)
            return None

        cache_key = hashlib.sha1(html.encode("utf-8")).hexdigest()
        cached = self._render_cache.get(cache_key)
        if cached and cached[0] > time.time() and cached[1].exists():
            return cached[1]

        if not await self.start():
            return None

        self._prune_cache()
        memo_height = TEMPLATE_HEIGHT_MEMO.get(template_name, 0.0)
        start_at_one_x = bool(
            memo_height
            and (
                memo_height > TALL_PAGE_CSS_HEIGHT
                or memo_height * DEVICE_SCALE_FACTOR > MAX_TEXTURE_PX
            )
        )
        scale = 1 if start_at_one_x else DEVICE_SCALE_FACTOR
        output = self.cache_dir / f"render_{uuid.uuid4().hex[:8]}.jpg"
        page = None
        context = None
        try:
            context = await self._shared_browser_context(DEVICE_SCALE_FACTOR if not start_at_one_x else 1)
            page = await self._load_card_page(
                context, html, 115000 if template_name == "operator_list.html" else None
            )
            # Chromium caps screenshots at 16384px of texture, so a tall page
            # rendered at 1.5x would be silently truncated past ~10922 CSS px.
            # Measure first and drop to 1x when the page is too tall, or when a
            # card is simply long enough to threaten memory on a small VPS.
            box = await page.locator("body > *").first.bounding_box()
            if box:
                TEMPLATE_HEIGHT_MEMO[template_name] = float(box["height"])
            if box and (
                box["height"] > TALL_PAGE_CSS_HEIGHT
                or box["height"] * DEVICE_SCALE_FACTOR > MAX_TEXTURE_PX
            ):
                logger.info(
                    "页面高度 %.0fpx，降级为 1x 渲染以控制内存和图片体积",
                    box["height"],
                )
                await page.close()
                context = await self._shared_browser_context(1)
                page = await self._load_card_page(
                    context,
                    html,
                    115000 if template_name == "operator_list.html" else None,
                )
                box = await page.locator("body > *").first.bounding_box()
            if box and box["height"] > MAX_CARD_PX:
                logger.info(
                    "页面高度 %.0fpx 超过卡片上限 %.0fpx，改发原图",
                    box["height"],
                    MAX_CARD_PX,
                )
                return None
            if box:
                await page.set_viewport_size(
                    {"width": int(box["width"]) + 2, "height": int(box["height"]) + 2}
                )
                await page.screenshot(
                    path=str(output),
                    clip=box,
                    type="jpeg",
                    quality=JPEG_QUALITY,
                )
            else:
                await page.screenshot(
                    path=str(output),
                    full_page=True,
                    type="jpeg",
                    quality=JPEG_QUALITY,
                )
            failed = await page.evaluate(
                "() => Array.from(document.images).filter(img => img.naturalWidth === 0).map(img => img.src)"
            )
            image_count = await page.locator("img").count()
            if image_count and len(failed) > image_count / 2:
                logger.warning(
                    "Card images failed (%s/%s): %s; mirror attempts: %s",
                    len(failed),
                    image_count,
                    failed[:3],
                    {url: self._mirror_attempts.get(url, []) for url in failed[:3]},
                )
            if not _capture_is_usable(output):
                logger.error(
                    "渲染 %s 产出空文件（高度 %.0fpx），回退为文字",
                    template_name,
                    box["height"] if box else 0,
                )
                output.unlink(missing_ok=True)
                return None
            self._render_cache[cache_key] = (
                time.time() + RENDER_CACHE_TTL,
                output,
            )
            if len(self._render_cache) > 64:
                for key in list(self._render_cache)[:32]:
                    self._render_cache.pop(key, None)
            return output
        except Exception as exc:  # noqa: BLE001 - degrade to text output
            logger.error("渲染 %s 截图失败: %s", template_name, exc)
            return None
        finally:
            if page is not None:
                try:
                    await page.close()
                except Exception as exc:  # noqa: BLE001
                    logger.debug("关闭页面失败: %s", exc)
            # 上下文是跨渲染复用的，不在这里关闭；浏览器重启时会随之重建。
