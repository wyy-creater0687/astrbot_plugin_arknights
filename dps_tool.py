"""Rendered ark-dps ranking, queries and a twelve-hour disk cache."""

import asyncio
import json
import re
import time
from pathlib import Path

from astrbot.api import logger
from bs4 import BeautifulSoup

COLUMNS = "干员 DPS 总伤 质量 持续 初动 回转 部署费用 模组 DPH 攻击间隔 目标数 目标选取 用法 计算条件 计算方式 职业 上线时间 DPS排名".split()
TTL = 12 * 3600
# After a failed scrape, wait before trying again so a slow/down site cannot
# make every DPS query pay for the timeout.
RETRY_COOLDOWN = 10 * 60
_refresh_lock = asyncio.Lock()
_background_refresh: asyncio.Task | None = None


def parse_rank_html(html: str) -> list[dict]:
    """Parse the first ranking table.

    Args:
        html: Rendered page HTML.

    Returns:
        Rows keyed by the fixed Chinese column names.

    Raises:
        ValueError: The table is missing, incomplete or too small.
    """
    table = BeautifulSoup(html, "lxml").find("table")
    if table is None or len(table.select("thead th")) < 10:
        raise ValueError("排行榜表头不足 10 列")
    rows = []
    for tr in table.select("tbody tr"):
        cells = tr.find_all("td", recursive=False)
        if not cells:
            continue
        if len(cells) != len(COLUMNS):
            raise ValueError("排行榜数据列数发生变化")
        rows.append(
            dict(
                zip(
                    COLUMNS,
                    (
                        re.sub(r"\s+", " ", td.get_text(" ", strip=True)).strip()
                        for td in cells
                    ),
                    strict=True,
                )
            )
        )
    if len(rows) < 50:
        raise ValueError("排行榜数据不足 50 行")
    return rows


async def fetch_rank_table() -> list[dict]:
    """Fetch the rendered ranking with a bounded wait.

    The site is occasionally very slow, so this runs on the background refresh
    path where a 20-40 second wait does not delay a user reply.

    Returns:
        Validated ranking rows.
    """
    async def scrape():
        html = await _fetch_html_http()
        if html:
            rows = parse_rank_html(html)
            if rows:
                logger.info("[ark-dps] HTTP 抓取成功，解析 %d 行", len(rows))
                return rows
        logger.info("[ark-dps] HTTP 抓取无效，回退浏览器渲染")
        return await _fetch_with_browser()

    return await asyncio.wait_for(scrape(), timeout=60)


async def _fetch_html_http() -> str:
    """Fetch the server-rendered HTML without launching a browser.

    ark-dps.com 是 SSR 的，首屏就带完整排名表格（≈284 行），直接取 HTML
    比整页渲染快一个数量级，也不会因为内存紧张把 Chromium 拖崩。

    Returns:
        Page HTML, or an empty string when the request failed.
    """
    try:
        import httpx
    except ImportError:
        return ""
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
        ),
        "Accept-Language": "zh-CN,zh;q=0.9",
        "Accept": "text/html,application/xhtml+xml",
    }
    try:
        async with httpx.AsyncClient(
            timeout=25.0, follow_redirects=True, headers=headers
        ) as client:
            resp = await client.get("https://ark-dps.com/")
            if resp.status_code == 200 and "table" in resp.text:
                return resp.text
            logger.warning("[ark-dps] HTTP 状态异常: %s", resp.status_code)
    except Exception as exc:  # noqa: BLE001 - fall back to browser
        logger.warning("[ark-dps] HTTP 抓取失败: %s", type(exc).__name__)
    return ""


async def _fetch_with_browser() -> list[dict]:
    """Fallback: render the page in Chromium and parse the DOM."""
    from playwright.async_api import async_playwright

    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        try:
            page = await browser.new_page()
            await page.route(
                "**/*",
                lambda route: (
                    route.abort()
                    if route.request.resource_type in {"image", "font", "media"}
                    else route.continue_()
                ),
            )
            await page.goto(
                "https://ark-dps.com/",
                wait_until="domcontentloaded",
                timeout=25000,
            )
            try:
                await page.wait_for_selector("table tbody tr", timeout=15000)
            except Exception:
                pass
            await page.wait_for_timeout(800)
            return parse_rank_html(await page.content())
        finally:
            await browser.close()


def query(rows, operator: str, skill: str | None = None) -> dict:
    """Find every matching operator and optional skill without guessing.

    Args:
        rows: Parsed ranking rows.
        operator: Operator name or a name fragment.
        skill: Optional skill number or skill-name fragment.

    Returns:
        Candidates and the matched row only when exactly one remains.
    """
    operator = re.sub(r"\s+", "", operator)
    skill = re.sub(r"\s+", "", skill or "")
    candidates = []
    for row in rows:
        name = re.sub(r"\s+", "", row["干员"])
        parts = re.fullmatch(r"(.*?)([123])(.*)", name)
        operator_name, number, skill_name = parts.groups() if parts else (name, "", "")
        if (
            operator
            and operator in operator_name
            and (
                not skill
                or (number == skill if skill.isdigit() else skill in skill_name)
            )
        ):
            candidates.append(row)
    return {
        "candidates": candidates,
        "matched": candidates[0] if len(candidates) == 1 else None,
    }


def query_compact(rows, text: str) -> dict:
    """Resolve a query typed without spaces, e.g. ``新约能天使3技能``.

    The chat form often glues the operator, the skill number and the word
    ``技能`` together. Splitting that reliably is impossible without the
    ranking rows, so this helper tries the literal query first, then a
    trailing skill number, then the longest known operator prefix.

    Args:
        rows: Parsed ranking rows.
        text: Everything after the command name.

    Returns:
        The same shape as ``query``; empty candidates when nothing matches.
    """
    text = re.sub(r"\s+", "", text or "")
    result = query(rows, text, "")
    if result["candidates"]:
        return result
    parts = re.fullmatch(r"(.*?)([123])(?:技能)?", text)
    if parts:
        result = query(rows, parts.group(1), parts.group(2))
        if result["candidates"]:
            return result
    names = {re.sub(r"[123].*$", "", row["干员"]).strip() for row in rows}
    for name in sorted(names, key=len, reverse=True):
        if name and text.startswith(name) and len(text) > len(name):
            result = query(rows, name, text[len(name) :])
            if result["candidates"]:
                return result
    return {"candidates": [], "matched": None}


def parse_total_damage(text: str) -> int | None:
    """Parse a 总伤 cell, which may be a lower bound or ``不适用``.

    Args:
        text: Raw cell value such as ``143323``, ``≥65274`` or ``不适用``.

    Returns:
        The number used for ranking, or ``None`` when the skill has no single
        total damage figure.
    """
    match = re.fullmatch(r"[≥>]?\s*(\d[\d,]*)", (text or "").strip())
    if not match:
        return None
    return int(match.group(1).replace(",", ""))


def total_damage_ranks(rows) -> dict[str, tuple[str, str]]:
    """Rank every row by 总伤, because the site only publishes a DPS rank.

    Skills with ``不适用`` have no comparable number, so they are placed after
    the ranked ones and keep an em dash instead of a rank. The denominator is
    every skill in the table, matching the site's own DPS-rank denominator.

    Args:
        rows: Parsed ranking rows.

    Returns:
        Mapping of row name to ``(display text, rank text)``; rank text looks
        like ``"3 / 284"`` or ``"—"``.
    """
    ranked = []
    for row in rows:
        value = parse_total_damage(row.get("总伤", ""))
        if value is not None:
            ranked.append((value, row["干员"]))
    ranked.sort(key=lambda item: -item[0])
    first_rank = {}
    for position, (value, _) in enumerate(ranked, start=1):
        first_rank.setdefault(value, position)
    total = len(rows)
    result = {}
    for row in rows:
        text = (row.get("总伤") or "").strip() or "不适用"
        value = parse_total_damage(text)
        result[row["干员"]] = (
            text,
            f"{first_rank[value]} / {total}" if value is not None else "—",
        )
    return result


def _read_cache(path: Path) -> dict | None:
    """Read and validate a cached ranking file.

    Args:
        path: Cache file path.

    Returns:
        The cache payload, or ``None`` when it is missing or malformed.
    """
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if (
        isinstance(data, dict)
        and isinstance(data.get("fetched_at"), (int, float))
        and isinstance(data.get("rows"), list)
        and len(data["rows"]) >= 50
        and all(
            isinstance(row, dict)
            and all(isinstance(row.get(key), str) for key in COLUMNS)
            for row in data["rows"]
        )
    ):
        return data
    return None


def _write_cache(path: Path, data: dict) -> None:
    """Persist a ranking payload atomically, ignoring write failures."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        temporary.replace(path)
    except OSError as exc:
        logger.warning("[ark-dps] Failed to persist cache: %s", exc)


def _retry_path(path: Path) -> Path:
    """Return the sidecar file that records the last failed refresh."""
    return path.with_name("retry_at.json")


def _read_retry(path: Path) -> float:
    """Return the timestamp of the last failed refresh, or ``0``."""
    try:
        data = json.loads(_retry_path(path).read_text(encoding="utf-8"))
        value = data.get("failed_at")
        return float(value) if isinstance(value, (int, float)) else 0.0
    except (OSError, ValueError, TypeError):
        return 0.0


def _write_retry(path: Path) -> None:
    """Record a failed refresh so the next query does not retry immediately."""
    try:
        retry = _retry_path(path)
        retry.parent.mkdir(parents=True, exist_ok=True)
        retry.write_text(
            json.dumps({"failed_at": time.time()}), encoding="utf-8"
        )
    except OSError as exc:
        logger.debug("[ark-dps] Failed to record retry time: %s", exc)


def _clear_retry(path: Path) -> None:
    """Remove the failure marker after a successful refresh."""
    _retry_path(path).unlink(missing_ok=True)


async def _refresh(path: Path, *, force: bool) -> dict:
    """Refresh the cache once, sharing the result with concurrent callers.

    Args:
        path: Cache file path.
        force: Ignore an existing retry cooldown.

    Returns:
        The cached or freshly fetched payload with a ``stale`` flag.

    Raises:
        Exception: When no cache exists and the refresh fails.
    """
    requested_at = time.time()
    async with _refresh_lock:
        cached = _read_cache(path)
        if cached and cached["fetched_at"] >= requested_at:
            return {**cached, "stale": False}
        if (
            cached
            and not force
            and time.time() - _read_retry(path) < RETRY_COOLDOWN
        ):
            return {**cached, "stale": True}
        try:
            rows = await fetch_rank_table()
        except Exception as exc:
            _write_retry(path)
            if cached:
                logger.warning(
                    "[ark-dps] Refresh failed; using expired cache: %s", exc
                )
                return {**cached, "stale": True}
            raise
        data = {"fetched_at": time.time(), "rows": rows}
        _write_cache(path, data)
        _clear_retry(path)
        return {**data, "stale": False}


def _schedule_background_refresh(path: Path) -> None:
    """Refresh a stale cache in the background without delaying a reply."""
    global _background_refresh
    if _background_refresh is not None and not _background_refresh.done():
        return

    async def run() -> None:
        try:
            await _refresh(path, force=False)
        except Exception as exc:  # noqa: BLE001 - background best effort
            logger.warning("[ark-dps] Background refresh failed: %s", exc)

    _background_refresh = asyncio.create_task(run())


async def load_rows(force_refresh=False):
    """Return cached ranking rows, refreshing a stale cache in the background.

    A query never waits for a slow site when any cache exists: the expired rows
    are returned immediately and a background refresh updates them for the next
    query. Only a missing cache (first use) waits for the network.

    Args:
        force_refresh: Await a refresh even if the cache is still fresh.

    Returns:
        A dictionary containing rows, fetched_at and stale.
    """
    from astrbot.api.star import StarTools

    path = (
        Path(StarTools.get_data_dir("astrbot_plugin_arknights"))
        / "ark_dps"
        / "rank.json"
    )
    cached = _read_cache(path)
    now = time.time()
    if cached and not force_refresh:
        if 0 <= now - cached["fetched_at"] < TTL:
            return {**cached, "stale": False}
        if now - _read_retry(path) >= RETRY_COOLDOWN:
            _schedule_background_refresh(path)
        return {**cached, "stale": True}
    return await _refresh(path, force=True)
