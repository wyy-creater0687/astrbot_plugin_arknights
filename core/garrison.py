"""Garrison protocol (卫戍协议) battle-record query.

The module has two halves, mirroring ``core/gacha.py``:

* Pure mapping and context builders that shape the ``guide/resource`` and
  ``history-log`` payloads into template data. They take plain dicts so they can
  be unit tested against captured payloads.
* :class:`GarrisonClient`, which fetches the two signed endpoints through a
  :class:`~core.skland.SklandClient`.

This module never imports ``astrbot``; the display names come straight from the
payloads and the plugin's own character table.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from .constants import RANK_CACHE_VERSION
from .skland import Credential, SklandClient

# Display label tables, read out of the official guide tool's bundle.
MODE_LABELS = {"MULTI": "联合模拟", "SINGLE": "独立模拟", "LOCAL": "本地模拟"}
DIFFICULTY_LABELS = {
    "FUNNY": "标准模拟",
    "NORMAL": "险境模拟",
    "HARD": "绝境模拟",
    "ABYSS": "终极模拟",
    "FAST": "快速模拟",
}

# ``chessLevel`` is 1..6; index 0 holds the fallback for a missing level.
ROMAN = ("0", "I", "II", "III", "IV", "V", "VI", "VII", "VIII")

# 常用盟约 / 常用策略 / 近 10 局总层 以及 `/ark<盟约>排行榜` 只统计「多人终极」：
# 联合模拟（``modeType = MULTI``）+ 终极难度（``modeDifficulty = ABYSS``）。
# 独立模拟（``SINGLE``）是另一套难度（规程等级 N）；接口里规程等级 16~20
# 也带 ``modeDifficulty = ABYSS``，只按难度筛会把独立模拟混进多人终极的榜。
ULTIMATE_DIFFICULTY = "ABYSS"
ULTIMATE_MODE = "MULTI"
# 单人「规程等级」的取值范围；接口给过 20 就是满级。
SINGLE_LEVEL_MAX = 20

MAX_RECORDS = 15
MAX_SUCCESS = 15
MAX_HISTORY = 100


class GarrisonError(Exception):
    """Raised when a garrison query cannot produce a result."""


def mode_label(value: Any) -> str:
    """Map a ``modeType`` code to its display label.

    Args:
        value: Raw ``modeType`` value.

    Returns:
        The label, the raw value when unknown, or ``"-"`` when empty.
    """
    return MODE_LABELS.get(str(value or ""), str(value or "") or "-")


def difficulty_label(value: Any) -> str:
    """Map a ``modeDifficulty`` code to its display label.

    Args:
        value: Raw ``modeDifficulty`` value.

    Returns:
        The label, the raw value when unknown, or ``"-"`` when empty.
    """
    return DIFFICULTY_LABELS.get(str(value or ""), str(value or "") or "-")


def roman_level(value: Any) -> str:
    """Render a chess level as a Roman numeral.

    Args:
        value: ``chessLevel`` value.

    Returns:
        Roman numeral clamped to the supported range, ``"0"`` when absent.
    """
    try:
        level = int(value or 0)
    except (TypeError, ValueError):
        level = 0
    return ROMAN[min(max(level, 0), len(ROMAN) - 1)]


def format_ts(value: Any) -> str:
    """Format a unix timestamp as a short local ``MM-DD HH:MM`` string.

    Args:
        value: Unix timestamp; invalid values yield ``"-"``.

    Returns:
        Formatted timestamp or ``"-"``.
    """
    try:
        return datetime.fromtimestamp(int(value)).strftime("%m-%d %H:%M")
    except (TypeError, ValueError, OSError, OverflowError):
        return "-"


def build_maps(resource: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    """Index the guide resource so ids can be shown as names.

    Args:
        resource: The ``guide/resource`` ``data`` payload.

    Returns:
        Mapping with ``bands``, ``bonds``, ``chars`` and ``items`` keyed by id.
    """
    resource = resource or {}

    def index(items: Any, key: str) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for item in items or []:
            if isinstance(item, dict) and item.get(key):
                out[str(item[key])] = item
        return out

    return {
        "bands": index(resource.get("strategies"), "strategyId"),
        "bonds": index(resource.get("bonds"), "bondId"),
        "chars": index(resource.get("chars"), "charId"),
        "items": index(resource.get("items"), "itemId"),
    }


def pick_char(maps: dict[str, Any], chess: dict[str, Any]) -> dict[str, Any]:
    """Resolve a chess piece to its portrait, Roman level and equip icons.

    ``chessInfo`` already carries ``charId`` and ``charName``; the resource only
    supplies the portrait and the equip icons.

    Args:
        maps: Indexed resource tables from :func:`build_maps`.
        chess: One ``chessSquad`` entry.

    Returns:
        Template-ready unit with ``avatar``, ``roman``, ``level`` and ``equips``.
    """
    chess = chess or {}
    info = chess.get("chessInfo") or {}
    char_id = str(info.get("charId") or chess.get("charId") or "")
    char = maps["chars"].get(char_id, {})
    equips = []
    for equip in chess.get("equips") or []:
        raw = maps["items"].get(str(equip.get("equipId") or ""), {})
        icon = str(raw.get("iconUrl") or "")
        if icon:
            equips.append({"icon": icon})
    # ``chessLevel`` comes from the payload, so treat it like ``roman_level``
    # does: a non-numeric value must not raise outside the command's guard.
    try:
        level = int(info.get("chessLevel") or 0)
    except (TypeError, ValueError):
        level = 0
    return {
        "name": str(info.get("charName") or char.get("name") or char_id),
        "avatar": str(char.get("avatarUrl") or char.get("halfBodyUrl") or ""),
        "roman": roman_level(level),
        "level": level,
        "equips": equips,
    }


def _duration(end_ts: Any, start_ts: Any) -> str:
    """Format the game duration from its unix timestamps.

    Args:
        end_ts: ``gameEndTs``.
        start_ts: ``gameStartTs``.

    Returns:
        ``"X分YY秒"``, or ``"-"`` when the timestamps are unusable.
    """
    try:
        seconds = max(0, int(end_ts or 0) - int(start_ts or 0))
    except (TypeError, ValueError):
        return "-"
    return f"{seconds // 60}分{seconds % 60:02d}秒" if seconds else "-"


def prepare_record(record: dict[str, Any], maps: dict[str, Any]) -> dict[str, Any]:
    """Shape one history record for the template.

    Args:
        record: One ``data.records`` entry.
        maps: Indexed resource tables from :func:`build_maps`.

    Returns:
        Template-ready game with badge, mode, strategy, squad, bonds and footer.
    """
    band = maps["bands"].get(str(record.get("bandId") or ""), {})
    bonds = []
    for bond in record.get("bondInfo") or []:
        raw = maps["bonds"].get(str(bond.get("bondId") or ""), {})
        bonds.append(
            {
                "name": str(raw.get("name") or bond.get("bondId") or ""),
                "icon": str(raw.get("iconUrl") or ""),
                "layer": bond.get("layer") or 0,
                "activate": bool(bond.get("activate")),
            }
        )
    bonds.sort(key=lambda item: (-item["activate"], -item["layer"]))

    squad = [pick_char(maps, chess) for chess in record.get("chessSquad") or []]
    squad.sort(key=lambda unit: -unit["level"])

    success = int(record.get("completeState") or 0) == 1
    return {
        "success": success,
        # The badge always states the outcome; the payload's ``title`` is empty
        # in practice and must never replace it.
        "title": "模拟成功" if success else "模拟失败",
        "pass_round": record.get("passRound") or 0,
        "mode": mode_label(record.get("modeType")),
        "band_icon": str(band.get("iconUrl") or ""),
        "strategy_name": str(band.get("name") or record.get("bandId") or ""),
        "difficulty": difficulty_label(record.get("modeDifficulty")),
        "version": str(record.get("versionId") or ""),
        "start": format_ts(record.get("gameStartTs")),
        "duration": _duration(record.get("gameEndTs"), record.get("gameStartTs")),
        "trophy_before": record.get("trophyBefore"),
        "trophy_after": record.get("trophyAfter"),
        "kill_cnt": record.get("killCnt"),
        "coin_cost": record.get("coinCost"),
        "squad": squad,
        "bonds": bonds,
    }


def _game_stamp(record: dict[str, Any]) -> int:
    """Return the most reliable timestamp of one history record."""
    for key in ("gameEndTs", "gameStartTs"):
        try:
            value = int(record.get(key) or 0)
        except (TypeError, ValueError):
            continue
        if value:
            return value
    return 0


def current_streak(
    records: list[dict[str, Any]],
    *,
    difficulty: str | None = ULTIMATE_DIFFICULTY,
    mode: str | None = ULTIMATE_MODE,
) -> tuple[int, int]:
    """Count the caller's current win streak in a garrison history log.

    The streak is read from the newest game backwards and stops at the first
    loss, so a single defeat resets it to zero — that is exactly the rule the
    streak board shows. Only ``completeState == 1`` counts as a win.

    Only 多人终极 is counted by default: 联合模拟 (``modeType == "MULTI"``) at
    终极难度 (``modeDifficulty == "ABYSS"``), the same games the bond rankings
    and the note card use. 独立模拟（规程等级 N）虽然也带 ABYSS 难度码，但属于另一套
    难度，不算在内。Games of other tiers are skipped entirely — they neither
    extend nor break the streak, and the returned timestamp is the newest
    counted game rather than the newest game in the log.

    Args:
        records: Raw ``data.records`` entries from the history log.
        difficulty: Tier to count; defaults to 终极难度 (``ABYSS``). ``None``
            counts every tier (and every mode).
        mode: Mode to count; defaults to 联合模拟 (``MULTI``). Ignored when
            ``difficulty`` is ``None``.

    Returns:
        Pair of ``(streak, newest_ts)``. ``streak`` is 0 when the newest
        counted game was a loss or no game of that tier exists; ``newest_ts``
        is 0 when nothing was counted.
    """
    counted = _only_difficulty(records, difficulty, mode if difficulty else None)
    ordered = sorted(counted, key=_game_stamp, reverse=True)
    streak = 0
    for record in ordered:
        if int(record.get("completeState") or 0) != 1:
            break
        streak += 1
    return streak, (_game_stamp(ordered[0]) if ordered else 0)


def advance_streak(
    prev_streak: int,
    prev_anchor: int,
    series: list[tuple[int, bool]],
) -> tuple[int, int]:
    """Carry a win streak across the 100-game window.

    森空岛只回最近 100 局，连胜超过 100 局时窗口里根本装不下，单纯「从最新
    往回数」最多只能数到 100。这里用上一次采集留下的锚点续算：

    * 锚点（上次数到的「最新一局」）还在本次窗口里：锚点之后新增的胜局直接
      加到旧连胜上；如果中间夹了输局，连胜按输局之后重新算。
    * 锚点已经滚出窗口，但本次窗口满 100 局且全胜：说明这段时间一局没输，
      旧连胜直接 +100（窗口里没有一局被重复计数，锚点比窗口最老局还老）。

    Args:
        prev_streak: 上次记录的连胜数。
        prev_anchor: 上次记录的锚点（那一局的 ts），0 表示没有。
        series: 本次窗口内的 ``(ts, 是否胜利)``，按 ts 降序，只含终极模拟。

    Returns:
        ``(streak, anchor)``，anchor 是本次窗口最新一局的时间。
    """
    if not series:
        return max(0, int(prev_streak or 0)), int(prev_anchor or 0)

    latest = int(series[0][0])
    win_run = 0
    for _ts, win in series:
        if not win:
            break
        win_run += 1

    index = next(
        (i for i, (ts, _win) in enumerate(series) if int(ts) == int(prev_anchor or 0)),
        None,
    )
    if index is not None:
        # 锚点之后（比锚点新）的局全是胜局 -> 续上旧连胜
        if all(win for _ts, win in series[:index]):
            return max(0, int(prev_streak or 0)) + index, latest
        return win_run, latest

    # 锚点不在窗口里：只有「满窗口全胜」才能确认连胜没断，按 100 局续一次
    if prev_streak and len(series) >= 100 and win_run == len(series):
        return int(prev_streak) + len(series), latest
    return win_run, latest


def current_loss_streak(
    records: list[dict[str, Any]],
    *,
    difficulty: str | None = ULTIMATE_DIFFICULTY,
    mode: str | None = ULTIMATE_MODE,
) -> tuple[int, int]:
    """Count the caller's current losing streak in a garrison history log.

    与 :func:`current_streak` 对称：只算多人终极（联合模拟 ``MULTI`` + 终极难度
    ``ABYSS``），从最近一把往回数，输一把 +1，遇到一场胜利就归零；其它难度 /
    独立模拟的局不参与，既不加长也不打断。``completeState == 1`` 才算胜利。

    Args:
        records: Raw ``data.records`` entries from the history log.
        difficulty: Tier to count; defaults to 终极难度 (``ABYSS``). ``None``
            counts every tier (and every mode).
        mode: Mode to count; defaults to 联合模拟 (``MULTI``). Ignored when
            ``difficulty`` is ``None``.

    Returns:
        Pair of ``(loss_streak, newest_ts)``. ``loss_streak`` is 0 when the
        newest counted game was a win or no game of that tier exists;
        ``newest_ts`` is 0 when nothing was counted.
    """
    counted = _only_difficulty(records, difficulty, mode if difficulty else None)
    ordered = sorted(counted, key=_game_stamp, reverse=True)
    streak = 0
    for record in ordered:
        if int(record.get("completeState") or 0) == 1:
            break
        streak += 1
    return streak, (_game_stamp(ordered[0]) if ordered else 0)


def advance_loss_streak(
    prev_streak: int,
    prev_anchor: int,
    series: list[tuple[int, bool]],
) -> tuple[int, int]:
    """Carry a losing streak across the 100-game window (mirror of advance_streak).

    * 锚点还在本次窗口里：锚点之后新增的局若全是败局，就加到旧连败上；中间只要
      出现一场胜利，连败按胜利之后重新算。
    * 锚点已经滚出窗口，但本次窗口满 100 局且全败：说明这段时间一场没赢，
      旧连败直接 +100（窗口里没有一局被重复计数）。

    Args:
        prev_streak: 上次记录的连败数。
        prev_anchor: 上次记录的锚点（那一局的 ts），0 表示没有。
        series: 本次窗口内的 ``(ts, 是否胜利)``，按 ts 降序，只含多人终极。

    Returns:
        ``(streak, anchor)``，anchor 是本次窗口最新一局的时间。
    """
    if not series:
        return max(0, int(prev_streak or 0)), int(prev_anchor or 0)

    latest = int(series[0][0])
    loss_run = 0
    for _ts, win in series:
        if win:
            break
        loss_run += 1

    index = next(
        (i for i, (ts, _win) in enumerate(series) if int(ts) == int(prev_anchor or 0)),
        None,
    )
    if index is not None:
        # 锚点之后（比锚点新）的局全是败局 -> 续上旧连败
        if all(not win for _ts, win in series[:index]):
            return max(0, int(prev_streak or 0)) + index, latest
        return loss_run, latest

    # 锚点不在窗口里：只有「满窗口全败」才能确认连败没断，按 100 局续一次
    if prev_streak and len(series) >= 100 and loss_run == len(series):
        return int(prev_streak) + len(series), latest
    return loss_run, latest


def build_user(
    player_info: dict[str, Any] | None,
    maps: dict[str, Any],
    char_names: dict[str, str] | None,
) -> dict[str, Any]:
    """Build the account header from the ``player/info`` payload.

    The assistant operator name prefers the guide resource, then falls back to
    the plugin's own character table because basic operators such as Amiya are
    absent from the guide.

    Args:
        player_info: The ``player/info`` ``data`` payload.
        maps: Indexed resource tables from :func:`build_maps`.
        char_names: ``id -> name`` table from ``core.gamedata``.

    Returns:
        Template-ready user bar.
    """
    status = (player_info or {}).get("status") or {}
    secretary = status.get("secretary") or {}
    char_id = str(secretary.get("charId") or "")
    char = maps["chars"].get(char_id, {})
    char_names = char_names or {}
    return {
        "uid": str(status.get("uid") or ""),
        "name": str(status.get("name") or ""),
        "level": status.get("level") or "",
        "avatar": (status.get("avatar") or {}).get("url") or "",
        "secretary_name": str(char.get("name") or char_names.get(char_id) or char_id),
        "secretary_icon": str(char.get("avatarUrl") or ""),
    }


def build_context(
    resource: dict[str, Any] | None,
    records: list[dict[str, Any]] | None,
    player_info: dict[str, Any] | None,
    char_names: dict[str, str] | None,
    limit: int = MAX_RECORDS,
    success_only: bool = False,
    offset: int = 0,
) -> dict[str, Any]:
    """Build the template context for the recent-games card.

    Args:
        resource: The ``guide/resource`` ``data`` payload.
        records: The ``history-log`` records, newest first.
        player_info: The ``player/info`` ``data`` payload.
        char_names: ``id -> name`` table from ``core.gamedata``.
        limit: Maximum number of games to show.
        success_only: Keep only completed runs and use the success limit.
        offset: Skip this many (filtered) records before slicing.

    Returns:
        Context dict with ``season_name``, ``version``, ``phase_name``,
        ``heading``, ``user`` and ``records``.
    """
    maps = build_maps(resource)
    seasons = (resource or {}).get("seasons") or []
    season = seasons[0] if seasons else {}
    version_info = (resource or {}).get("versionInfo") or {}
    raw_records = list(records or [])
    if success_only:
        raw_records = [
            record
            for record in raw_records
            if int(record.get("completeState") or 0) == 1
        ]
        limit = min(limit, MAX_SUCCESS)
    offset = max(0, offset)
    records_shaped = [
        prepare_record(record, maps)
        for record in raw_records[offset : offset + limit]
    ]
    version = str(version_info.get("versionId") or "")
    if not version and records_shaped:
        version = str(records_shaped[0].get("version") or "")
    heading = (
        f"成功战绩 · 最近 {len(records_shaped)} 局"
        if success_only
        else f"最近战绩 · {len(records_shaped)} 局"
    )
    return {
        "season_name": str(season.get("name") or ""),
        "version": version or "-",
        "phase_name": str(version_info.get("phaseName") or ""),
        "heading": heading,
        # Keep one full-width game per row so the operator portraits stay
        # readable; the card is intentionally a tall image.
        "compact": False,
        "user": build_user(player_info, maps, char_names),
        # Keyed "records" rather than "items" because Jinja resolves
        # ``garrison.items`` to the dict's own ``.items`` method.
        "records": records_shaped,
    }


def _safe_int(value: Any) -> int:
    """Read an integer from a payload field, defaulting to zero."""
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


WINRATE_MIN_GAMES = 10
WINRATE_MIN_RATE = 20.0


def winrate_rows(
    rows: list[dict[str, Any]] | None,
    *,
    min_games: int = WINRATE_MIN_GAMES,
    min_rate: float = 0.0,
    difficulty: str | None = ULTIMATE_DIFFICULTY,
    mode: str | None = "MULTI",
) -> list[dict[str, Any]]:
    """Rank roles by ultimate-mode win rate.

    森空岛只回最近 100 局明细，所以胜率是「该角色窗口内终极模拟的通关率」；
    生涯胜率在 ``career`` 里，但那是所有模式混在一起、且没有逐局明细，不能用。

    Args:
        rows: ``garrison_rank`` shaped rows, each carrying ``games``.
        min_games: 少于这个场次不参与排名，避免 1 局 100% 霸榜。
        min_rate: 胜率低于这个百分数的不上榜（默认 0 = 不过滤）。
        difficulty: 只统计这一档；默认终极模拟。
        mode: 只统计这种模式；默认 ``MULTI``（联合模拟 / 多人）。旧缓存没有
            该字段的局会被跳过，等分层刷新重采后自然补齐。

    Returns:
        每行附带 ``wins`` / ``total`` / ``rate``，按胜率、场次、胜场降序。
    """
    ranked: list[dict[str, Any]] = []
    for row in rows or []:
        # 完整生涯（多人）优先：森空岛只按模式拆分，不按难度。
        career = row.get("career_multi") or []
        if isinstance(career, list) and len(career) == 2 and int(career[0] or 0) > 0:
            total = int(career[0])
            wins = int(career[1])
            rate = _percent(wins, total)
            if total < min_games or (min_rate and rate <= min_rate):
                continue
            ranked.append({**row, "wins": wins, "total": total,
                           "rate": rate, "scope": "career"})
            continue

        games = []
        for game in row.get("games") or []:
            tier = str(game.get("modeDifficulty") or "")
            if difficulty and tier and tier != difficulty:
                continue
            if difficulty and not tier:
                # 老缓存没有难度字段，无法确认是不是终极，先不算。
                continue
            if mode and str(game.get("modeType") or "") != mode:
                continue
            games.append(game)
        total = len(games)
        if total < min_games:
            continue
        wins = sum(1 for game in games if game.get("success") is True)
        rate = _percent(wins, total)
        if min_rate and rate <= min_rate:
            continue
        ranked.append(
            {
                **row,
                "wins": wins,
                "total": total,
                "rate": _percent(wins, total),
                "scope": "window",
            }
        )
    ranked.sort(
        key=lambda row: (row["rate"], row["total"], row["wins"]),
        reverse=True,
    )
    return ranked


def _percent(pass_count: int, total: int) -> float:
    """Return a rounded pass percentage for bars and labels."""
    return round(pass_count / total * 100, 1) if total else 0.0


def build_note_context(
    resource: dict[str, Any] | None,
    records: list[dict[str, Any]] | None,
    player_info: dict[str, Any] | None,
    char_names: dict[str, str] | None,
    historical_best: int = 0,
    career: dict[str, Any] | None = None,
    archive_max: dict[str, int] | None = None,
) -> dict[str, Any]:
    """Build the Stronghold Protocol summary (卫戍便签) context.

    ``career`` 来自 ``/api/ms/.../garrison/info``：森空岛只回最近 100 局明细，
    生涯总场次/胜场只能从这里拿。缺失时便签退回「只统计窗口内 100 局」的旧版。
    """
    maps = build_maps(resource)
    raw_records = [record for record in (records or []) if isinstance(record, dict)]
    total = len(raw_records)
    passed = [
        record
        for record in raw_records
        if _safe_int(record.get("completeState")) == 1
    ]
    pass_count = len(passed)
    # The history endpoint only returns the latest 100 records; a full page
    # means there may be older games, so show "100+".
    total_display = f"{total}+" if total >= 100 else str(total)
    trophies = [
        _safe_int(record.get("trophyAfter"))
        for record in raw_records
        if record.get("trophyAfter") is not None
    ]
    trophy = max(trophies) if trophies else 0
    # The original history endpoint stores the solo difficulty tier in the
    # ``mode`` label (e.g. "难度等级15").  Take the highest one as the best
    # independent-simulation record.
    solo_levels: list[int] = []
    for record in raw_records:
        if str(record.get("modeType") or "") != "SINGLE":
            continue
        match = re.search(
            r"(?:规程等级|难度等级)\s*(\d+)",
            str(record.get("mode") or ""),
        )
        if match:
            solo_levels.append(int(match.group(1)))
    # 生涯接口把单人最高规程等级放在 career.mode 里（如「规程等级16」）；
    # 历史记录里的 mode 字段只有老接口才有，两条路都认。
    if isinstance(career, dict):
        match = re.search(r"(?:规程等级|难度等级)\s*(\d+)", str(career.get("mode") or ""))
        if match:
            solo_levels.append(int(match.group(1)))
    best_solo_level = max(solo_levels) if solo_levels else 0
    historical_best = max(0, _safe_int(historical_best))
    if historical_best > SINGLE_LEVEL_MAX:
        # 旧版本用「奖杯/10」兜底写进过 garrison_best.json（能到 83、122），当脏数据丢弃
        historical_best = 0
    best_level = min(SINGLE_LEVEL_MAX, max(best_solo_level, historical_best))
    best_label = "规程等级"
    kills = sum(_safe_int(record.get("killCnt")) for record in raw_records)
    coins = sum(_safe_int(record.get("coinCost")) for record in raw_records)

    difficulty_order = ("FUNNY", "NORMAL", "HARD", "ABYSS")
    mode_order = ("MULTI", "SINGLE", "LOCAL")

    def collect(key: str, order: tuple[str, ...], labeler) -> list[dict[str, Any]]:
        buckets: dict[str, dict[str, Any]] = {}
        for record in raw_records:
            raw_key = str(record.get(key) or "")
            bucket = buckets.setdefault(
                raw_key,
                {"label": labeler(raw_key), "pass": 0, "total": 0},
            )
            bucket["total"] += 1
            if _safe_int(record.get("completeState")) == 1:
                bucket["pass"] += 1
        ordered = [
            buckets.pop(name)
            for name in order
            if name in buckets
        ]
        ordered.extend(buckets.values())
        for row in ordered:
            row["rate"] = _percent(row["pass"], row["total"])
            row["bar"] = min(100.0, max(0.0, row["rate"]))
        return ordered

    starts = [
        _safe_int(record.get("gameStartTs"))
        for record in raw_records
        if record.get("gameStartTs")
    ]
    start_text = format_ts(min(starts)) if starts else "-"
    end_text = format_ts(max(starts)) if starts else "-"
    seasons = (resource or {}).get("seasons") or []
    season = seasons[0] if seasons else {}
    version_info = (resource or {}).get("versionInfo") or {}

    career_block: dict[str, Any] = {}
    if isinstance(career, dict) and career:
        multi_cnt = _safe_int(career.get("totalMultiBattleCnt"))
        multi_win = _safe_int(career.get("totalMultiBattleWinCnt"))
        single_cnt = _safe_int(career.get("totalSingleBattleCnt"))
        single_win = _safe_int(career.get("totalSingleBattleWinCnt"))
        if multi_cnt or single_cnt:
            career_block = {
                "multi": (multi_cnt, multi_win, _percent(multi_win, multi_cnt)),
                "single": (single_cnt, single_win, _percent(single_win, single_cnt)),
            }

    modes_career: list[dict[str, Any]] = []
    if career_block:
        modes_career = [
            {
                "label": "联合模拟",
                "win": career_block["multi"][1],
                "total": career_block["multi"][0],
                "rate": career_block["multi"][2],
                "bar": career_block["multi"][2],
            },
            {
                "label": "独立模拟",
                "win": career_block["single"][1],
                "total": career_block["single"][0],
                "rate": career_block["single"][2],
                "bar": career_block["single"][2],
            },
        ]

    return {
        "career": career_block,
        "modes_career": modes_career,
        "season_name": str(season.get("name") or ""),
        "version": str(version_info.get("versionId") or "-"),
        "phase_name": str(version_info.get("phaseName") or ""),
        "user": build_user(player_info, maps, char_names),
        "total": total,
        "total_display": total_display,
        "pass": pass_count,
        "pass_rate": _percent(pass_count, total),
        "trophy": trophy,
        "best_level": best_level,
        "best_label": best_label,
        "kills": kills,
        "coins": coins,
        "start": start_text,
        "end": end_text,
        "difficulties": collect("modeDifficulty", difficulty_order, difficulty_label),
        "modes": collect("modeType", mode_order, mode_label),
        # 最近 100 局的盟约 / 策略偏好与总层走势：便签下半部分的三块内容。
        # 超过 100 局的最高层只在本地归档里，命中时卡片上打 *。
        "common_bonds": summarize_bonds(raw_records, maps, archive_max=archive_max),
        "bond_hint": (
            f"近 {total_display} 局 · 仅终极模拟 · * 为超过 100 局的历史最高"
            if archive_max
            else f"近 {total_display} 局 · 仅终极模拟"
        ),
        "common_strategies": summarize_strategies(raw_records, maps),
        "recent_layers": recent_layer_series(raw_records, maps),
    }


def _bond_row(raw: dict[str, Any], layer: int) -> dict[str, Any]:
    """Shape one bond into the name/icon/layer tuple the templates use."""
    return {
        "name": str(raw.get("name") or ""),
        "icon": str(raw.get("iconUrl") or ""),
        "layer": layer,
    }


def _only_difficulty(
    records: list[dict[str, Any]] | None,
    difficulty: str | None,
    mode: str | None = None,
) -> list[dict[str, Any]]:
    """Keep only records of one difficulty tier (``ABYSS`` = 终极难度).

    ``mode`` further restricts ``modeType`` (``MULTI`` = 联合模拟 / 多人,
    ``SINGLE`` = 独立模拟). 独立模拟的「规程等级 16~20」在接口里同样带
    ``modeDifficulty=ABYSS``，所以「终极模拟」的统计必须同时限定
    ``modeType == "MULTI"``，否则会把单人的规程等级算进来。
    """
    rows = [record for record in (records or []) if isinstance(record, dict)]
    if difficulty:
        rows = [
            record
            for record in rows
            if str(record.get("modeDifficulty") or "") == difficulty
        ]
    if mode:
        rows = [
            record
            for record in rows
            if str(record.get("modeType") or "") == mode
        ]
    return rows


def _bond_layers(record: dict[str, Any], maps: dict[str, Any]) -> list[dict[str, Any]]:
    """Return one record's active bonds sorted by layer, highest first."""
    rows = []
    for bond in record.get("bondInfo") or []:
        layer = _safe_int(bond.get("layer"))
        if layer <= 0:
            continue
        raw = maps["bonds"].get(str(bond.get("bondId") or ""), {})
        rows.append(_bond_row(raw, layer))
    rows.sort(key=lambda item: -item["layer"])
    return rows


def archive_bond_maxima(
    games: list[dict[str, Any]] | None,
) -> dict[str, int]:
    """Highest layer ever archived for each bond.

    森空岛逐局明细只回最近 100 局，超过窗口的最高层只在本地归档里。这里把归档
    压成「盟约名 → 历史最高层」，供便签判断哪一项要打 * 。

    Args:
        games: Archived games of one role (``bonds`` already shaped).

    Returns:
        Mapping of bond name to the highest layer ever seen for it.
    """
    best: dict[str, int] = {}
    for game in games or []:
        if str((game or {}).get("modeType") or "") != ULTIMATE_MODE:
            continue
        for bond in (game or {}).get("bonds") or []:
            name = str(bond.get("name") or "")
            if not name:
                continue
            layer = _safe_int(bond.get("layer"))
            if layer > best.get(name, 0):
                best[name] = layer
    return best


def summarize_bonds(
    records: list[dict[str, Any]] | None,
    maps: dict[str, Any],
    limit: int = 5,
    *,
    difficulty: str | None = ULTIMATE_DIFFICULTY,
    mode: str | None = ULTIMATE_MODE,
    archive_max: dict[str, int] | None = None,
) -> list[dict[str, Any]]:
    """Rank the bonds a player actually stacked, by games played.

    Args:
        records: Raw history records, newest first.
        maps: Indexed resource tables from :func:`build_maps`.
        limit: How many bonds to keep.
        difficulty: Only count games of this tier; defaults to 终极模拟.
        archive_max: Per-bond highest layer from the local archive. When it beats
            the 100-game window the historical value wins and the row is marked
            ``lifetime=True`` so the card can add a footnote marker.

    Returns:
        Rows with ``name``, ``icon``, ``games``, ``max_layer``, ``share`` and
        ``lifetime``.
    """
    stats: dict[str, dict[str, Any]] = {}
    for record in _only_difficulty(records, difficulty, mode):
        seen: set[str] = set()
        for bond in record.get("bondInfo") or []:
            bond_id = str(bond.get("bondId") or "")
            layer = _safe_int(bond.get("layer"))
            if not bond_id or bond_id in seen or layer <= 0:
                continue
            seen.add(bond_id)
            raw = maps["bonds"].get(bond_id, {})
            item = stats.setdefault(
                bond_id,
                {
                    "name": str(raw.get("name") or bond_id),
                    "icon": str(raw.get("iconUrl") or ""),
                    "games": 0,
                    "max_layer": 0,
                },
            )
            item["games"] += 1
            item["max_layer"] = max(item["max_layer"], layer)
    ordered = sorted(
        stats.values(), key=lambda item: (-item["games"], -item["max_layer"])
    )[:limit]
    top = max((item["games"] for item in ordered), default=0)
    for item in ordered:
        item["share"] = round(item["games"] / top * 100, 1) if top else 0.0
        item["lifetime"] = False
        if archive_max:
            best = int(archive_max.get(item["name"]) or 0)
            if best > int(item["max_layer"] or 0):
                item["max_layer"] = best
                item["lifetime"] = True
    return ordered


def summarize_strategies(
    records: list[dict[str, Any]] | None,
    maps: dict[str, Any],
    limit: int = 6,
    *,
    difficulty: str | None = ULTIMATE_DIFFICULTY,
    mode: str | None = ULTIMATE_MODE,
) -> list[dict[str, Any]]:
    """Rank the strategies (``bandId``) a player used, with win rates.

    Args:
        records: Raw history records, newest first.
        maps: Indexed resource tables from :func:`build_maps`.
        limit: How many strategies to keep.
        difficulty: Only count games of this tier; defaults to 终极模拟.

    Returns:
        Rows with ``name``, ``initiator``, ``icon``, ``games``, ``wins``,
        ``rate`` and ``tone``.
    """
    stats: dict[str, dict[str, Any]] = {}
    for record in _only_difficulty(records, difficulty, mode):
        band_id = str(record.get("bandId") or "")
        if not band_id:
            continue
        raw = maps["bands"].get(band_id, {})
        item = stats.setdefault(
            band_id,
            {
                "name": str(raw.get("name") or band_id),
                "initiator": str(raw.get("initiatorName") or ""),
                "icon": str(
                    raw.get("iconUrl") or raw.get("initiatorIconUrl") or ""
                ),
                "games": 0,
                "wins": 0,
            },
        )
        item["games"] += 1
        if _safe_int(record.get("completeState")) == 1:
            item["wins"] += 1
    ordered = sorted(
        stats.values(), key=lambda item: (-item["games"], -item["wins"])
    )[:limit]
    for item in ordered:
        item["rate"] = _percent(item["wins"], item["games"])
        item["tone"] = (
            "good" if item["rate"] >= 70 else ("bad" if item["rate"] < 50 else "mid")
        )
    return ordered


def recent_layer_series(
    records: list[dict[str, Any]] | None,
    maps: dict[str, Any],
    limit: int = 10,
    *,
    width: int = 812,
    height: int = 170,
    pad_left: int = 26,
    pad_right: int = 26,
    pad_top: int = 26,
    pad_bottom: int = 34,
    difficulty: str | None = ULTIMATE_DIFFICULTY,
    mode: str | None = ULTIMATE_MODE,
) -> list[dict[str, Any]]:
    """Build the "last N games" total-layer series, oldest first.

    A game's total is the sum of every bond layer it stacked, which is the
    number the in-game overlay shows next to the stack. Each point also carries
    its pixel position inside the plot so the template can draw the polyline and
    absolutely position the labels.

    Args:
        records: Raw history records, newest first.
        maps: Indexed resource tables from :func:`build_maps`.
        limit: How many games to keep.
        width: Plot width in pixels.
        height: Plot height in pixels.
        pad_left: Left inner padding.
        pad_right: Right inner padding.
        pad_top: Top inner padding.
        pad_bottom: Bottom inner padding.

    Returns:
        Points with ``value`` (the lead bond's layer), ``bond_name``,
        ``success``, ``main_icon``, ``ratio``, ``x``, ``y`` and ``bonds``.
    """
    picked = _only_difficulty(records, difficulty, mode)[: max(0, limit)]
    series = []
    for record in reversed(picked):
        bonds = _bond_layers(record, maps)
        main = bonds[0] if bonds else {"name": "", "icon": "", "layer": 0}
        series.append(
            {
                # 折线只画这一局层数最高的那个盟约，不再把所有盟约相加。
                "value": int(main["layer"]),
                "bond_name": main["name"],
                "success": _safe_int(record.get("completeState")) == 1,
                "main_name": main["name"],
                "main_icon": main["icon"],
                "bonds": bonds[:3],
            }
        )
    top = max((point["value"] for point in series), default=0)
    count = len(series)
    span = max(1, width - pad_left - pad_right)
    plot_h = max(1, height - pad_top - pad_bottom)
    for index, point in enumerate(series):
        point["ratio"] = (point["value"] / top) if top else 0.0
        if count == 1:
            point["x"] = pad_left + span / 2
        else:
            point["x"] = pad_left + span * index / (count - 1)
        point["y"] = pad_top + plot_h * (1 - point["ratio"])
        point["x"] = round(point["x"], 1)
        point["y"] = round(point["y"], 1)
        point["label_x"] = round(point["x"], 1)
        point["label_y"] = round(point["y"] - 20, 1)
        point["icon_y"] = round(point["y"] + 9, 1)
    return series


def game_bond_rows(
    records: list[dict[str, Any]] | None,
    maps: dict[str, Any],
    *,
    difficulty: str | None = ULTIMATE_DIFFICULTY,
    mode: str | None = ULTIMATE_MODE,
) -> list[dict[str, Any]]:
    """Flatten one role's games into per-game bond rows.

    Each row keeps every stacked bond of that single game, so a ranking can be
    built for one bond alone (``/ark维多利亚排行榜``) without adding bonds
    together, and without collapsing a player's several games into one entry.

    Args:
        records: Raw history records, newest first.
        maps: Indexed resource tables from :func:`build_maps`.
        difficulty: Only keep games of this tier; defaults to 终极模拟.

    Returns:
        Rows with ``bonds`` (every stacked bond), ``strategy``,
        ``strategy_icon``, ``success``, ``start`` and ``ts``.
    """
    rows: list[dict[str, Any]] = []
    for record in _only_difficulty(records, difficulty, mode):
        bonds = _bond_layers(record, maps)
        if not bonds:
            continue
        band = maps["bands"].get(str(record.get("bandId") or ""), {})
        rows.append(
            {
                "bonds": bonds,
                "strategy": str(band.get("name") or ""),
                "strategy_icon": str(band.get("iconUrl") or ""),
                "success": _safe_int(record.get("completeState")) == 1,
                "start": format_ts(record.get("gameStartTs")),
                "ts": _safe_int(record.get("gameStartTs")),
                # 胜率榜要按「多人 / 单人」分开算，明细里必须带上模式与难度。
                "modeType": str(record.get("modeType") or ""),
                "modeDifficulty": str(record.get("modeDifficulty") or ""),
            }
        )
    return rows


def best_bond_game(
    records: list[dict[str, Any]] | None,
    maps: dict[str, Any],
    *,
    difficulty: str | None = ULTIMATE_DIFFICULTY,
    mode: str | None = ULTIMATE_MODE,
) -> dict[str, Any] | None:
    """Pick one role's highest total-layer game and its lead bond.

    Args:
        records: Raw history records, newest first.
        maps: Indexed resource tables from :func:`build_maps`.
        difficulty: Only consider games of this tier; defaults to 终极模拟.

    Returns:
        The best game's ``total``, ``main`` bond, top three ``bonds`` and the
        run metadata, or ``None`` when no record stacked a layer.
    """
    best: dict[str, Any] | None = None
    for record in _only_difficulty(records, difficulty, mode):
        if not isinstance(record, dict):
            continue
        bonds = _bond_layers(record, maps)
        total = sum(bond["layer"] for bond in bonds)
        if not bonds or (best is not None and total <= best["total"]):
            continue
        band = maps["bands"].get(str(record.get("bandId") or ""), {})
        best = {
            "total": total,
            "main": bonds[0],
            "bonds": bonds[:3],
            "success": _safe_int(record.get("completeState")) == 1,
            "strategy": str(band.get("name") or ""),
            "strategy_icon": str(band.get("iconUrl") or ""),
            "mode": mode_label(record.get("modeType")),
            "difficulty": difficulty_label(record.get("modeDifficulty")),
            "start": format_ts(record.get("gameStartTs")),
        }
    return best


class GarrisonClient:
    """Fetches garrison resource and history through a ``SklandClient``."""

    def __init__(self, skland: SklandClient) -> None:
        """Initialize the client.

        Args:
            skland: Shared Skland client used for the signed requests.
        """
        self.skland = skland

    async def fetch(
        self,
        cred: Credential,
        uid: str,
        resource: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        """Fetch the guide resource and the role's recent history.

        Args:
            cred: Skland credential pair.
            uid: Role uid.
            resource: Already-fetched guide resource. The table is identical for
                every account, so a caller collecting many roles can pass one
                copy and skip one request per role.

        Returns:
            Pair of the guide ``resource`` payload and the history ``records``.

        Raises:
            GarrisonError: When the guide reports no active season.
            SklandError: When a signed request fails.
        """
        if resource is None:
            resource = await self.skland.get_garrison_resource(cred)
        seasons = resource.get("seasons") or []
        season_id = str(seasons[0].get("seasonId") or "") if seasons else ""
        if not season_id:
            raise GarrisonError("未查询到卫戍协议赛季信息")
        records = await self.skland.get_garrison_history_log(cred, uid, season_id)
        return resource, records

def drop_unbound_rows(
    rows: dict[str, dict[str, Any]],
    stale: dict[str, dict[str, Any]],
    users: dict[str, dict[str, Any]],
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    """Drop cached ranking rows whose uid no longer belongs to any binding.

    Args:
        rows: Fresh cache rows keyed by uid.
        stale: Cache rows that need refreshing, keyed by uid.
        users: Binding-store snapshot (``umo -> user``).

    Returns:
        ``(rows, stale)`` with unbound uids removed.
    """
    live = {
        str(binding.get("uid"))
        for user in users.values()
        for binding in (user.get("bindings") or [])
        if binding.get("uid")
    }
    return (
        {uid: row for uid, row in rows.items() if uid in live},
        {uid: row for uid, row in stale.items() if uid in live},
    )

# ── 群排名范围 ────────────────────────────────────────────────────────────
# 「群里绑定过的都要上榜」：绑定时所在的会话是最可靠的归属证据。企业机器人
# 拿不到群成员列表，绑完一直不发言的人也不在发言人表里，只靠发言记录会漏。


def umo_group_id(umo: str) -> str:
    """Return the group id of a group session, or ``""`` for anything else.

    群号必须整段相等，且会话类型必须是 ``GroupMessage``：只做字符串后缀比较
    会把「私聊 userid 恰好等于群号」的情况也算成本群成员。

    Args:
        umo: Unified message origin such as ``platform:GroupMessage:123``.

    Returns:
        The group id, or an empty string when this is not a group session.
    """
    parts = str(umo or "").split(":")
    if len(parts) >= 3 and parts[1] == "GroupMessage":
        return parts[2]
    return ""


def name_bridge_keys(
    senders: list[tuple[str, str]],
    persons: list[tuple[str, str]],
    uid_owner: dict[str, str],
    known: set[str],
) -> set[str]:
    """Bridge a group member to the binding of the same person, by nickname.

    企业机器人在群里只给 openid，同一个人在私聊里绑定用的是另一个 openid，两者
    对不上就会整行缺失。名册里有「昵称 → 森空岛 uid」，用昵称做一次精确匹配就
    能把这类人接回来。宁可少收也不错收：昵称在名册里重复、uid 没有对应绑定、
    或者这个人本来就已经被直接识别出来，一律跳过。

    Args:
        senders: ``(sender_id, sender_name)`` pairs seen in this group.
        persons: ``(nickname, skland_uid)`` pairs from the roster.
        uid_owner: Mapping of skland uid to the store key that bound it.
        known: Store keys that are already bound; a sender in this set needs
            no bridge, because their own row is already in scope.

    Returns:
        Additional store keys to include in the group scope.
    """
    by_name: dict[str, list[str]] = {}
    for name, uid in persons or []:
        if name and uid:
            by_name.setdefault(str(name), []).append(str(uid))
    extra: set[str] = set()
    for sender, name in senders or []:
        sender = str(sender or "")
        if not sender or sender in known:
            continue
        uids = by_name.get(str(name or ""))
        if not uids or len(uids) != 1:
            continue
        owner = str(uid_owner.get(uids[0]) or "")
        if owner and owner != sender:
            extra.add(owner)
    return extra


def binding_group_keys(users: dict[str, Any], group_id: str) -> set[str]:
    """Return store keys whose binding session belongs to this group.

    Args:
        users: Store mapping of owner key to user record.
        group_id: Group id of the current chat.

    Returns:
        Owner keys whose recorded bind session is in that group.
    """
    if not group_id:
        return set()
    return {
        str(key)
        for key, user in (users or {}).items()
        if umo_group_id(str((user or {}).get("umo") or "")) == group_id
    }


def group_sender_keys(rows: list[tuple[str, str]], group_id: str) -> set[str]:
    """Return every sender id seen in this group, across platform instances.

    Args:
        rows: ``(sender_id, umo)`` pairs from AstrBot's sender table.
        group_id: Group id of the current chat.

    Returns:
        Sender ids whose session belongs to the group.
    """
    if not group_id:
        return set()
    return {
        str(sender)
        for sender, umo in (rows or [])
        if sender and umo_group_id(str(umo)) == group_id
    }


# 分层新鲜度：按「这个人上一把多久之前」决定多久重采一次。
# 实测 54 个角色里 24 小时内打过球的只有一半，其余一天以上不动，
# 全量重采等于每隔几分钟把没变化的人再问一遍。
RANK_TIER_HOT_SECONDS = 20 * 60      # 24 小时内打过：20 分钟
RANK_TIER_WARM_SECONDS = 3 * 3600     # 7 天内打过：3 小时
RANK_TIER_COLD_SECONDS = 24 * 3600    # 更久 / 没记录：一天
RANK_FETCH_BUDGET = 8                 # 单次指令最多重采几个角色
RANK_REQUESTER_FRESH_SECONDS = 300    # 发起人自己的行，5 分钟内不再重复采


def rank_row_ttl(row: dict[str, Any], now: int) -> int:
    """Return how long this cached row stays fresh, based on its activity.

    Args:
        row: One cached ranking row.
        now: Current UNIX timestamp.

    Returns:
        TTL in seconds for this row.
    """
    last_game = int(row.get("last_game") or 0)
    if not last_game:
        return RANK_TIER_COLD_SECONDS
    idle = now - last_game
    if idle <= 24 * 3600:
        return RANK_TIER_HOT_SECONDS
    if idle <= 7 * 24 * 3600:
        return RANK_TIER_WARM_SECONDS
    return RANK_TIER_COLD_SECONDS


def rank_due_uids(
    rows: dict[str, dict[str, Any]],
    now: int,
    budget: int = RANK_FETCH_BUDGET,
    requester_uid: str = "",
    ttl_override: int | None = None,
) -> list[str]:
    """Pick which uids to refresh in this call, oldest first.

    Args:
        rows: Cache keyed by uid.
        now: Current UNIX timestamp.
        budget: Maximum number of uids to refresh.
        requester_uid: Always refreshed first when it is older than
            :data:`RANK_REQUESTER_FRESH_SECONDS`.
        ttl_override: Uniform TTL; skips the activity tiers when given.

    Returns:
        Uids to refresh, requester first, then oldest-first.
    """
    due: list[tuple[int, str]] = []
    for uid, row in rows.items():
        age = now - int(row.get("updated_at") or 0)
        ttl = int(ttl_override) if ttl_override is not None else rank_row_ttl(row, now)
        if int(row.get("v") or 0) < RANK_CACHE_VERSION or age >= ttl:
            due.append((int(row.get("updated_at") or 0), uid))
    due.sort()
    picked = [uid for _, uid in due[: max(0, int(budget))]]
    if requester_uid and requester_uid not in picked:
        row = rows.get(requester_uid)
        if row is not None and now - int(row.get("updated_at") or 0) >= RANK_REQUESTER_FRESH_SECONDS:
            picked.insert(0, requester_uid)
            del picked[budget:]
    return picked


# ── 盟约榜历史归档 ────────────────────────────────────────────────────────
# 森空岛只回最近 100 局，打出高分的那局被挤出窗口后就会从盟约榜上消失。
# 这里把每次采集到的逐局盟约按 uid 归档，让「曾经上榜」的记录长期留在榜上。
#
# 口径（2026-12-24 起）：
# * 只收「多人终极（MULTI + ABYSS）+ 通关」的局：输局、独立模拟和其它难度的局
#   不进归档，旧归档里这类条目也会被清掉。
# * 归档保留两类盟约记录（N = bond_archive_per_bond，默认 50）：
#   1) 「该盟约榜前 N 名」：层数降序、同层数新的在前（和榜单上限 BOND_RANK_MAX 一致）；
#   2) 「每个角色在该盟约上的自身最高」：即使掉出全榜前 N 也要留着，
#      卫戍便签的「常用盟约 · 最高」要读归档算历史最高（超过 100 局窗口时打 *）。
#   其余盟约记录删除；一局的所有盟约记录都被删光，就把整局删掉。
# * 排名用「全部缓存角色的逐局数据 ∪ 归档」一起算，和榜单看到的前 N 名一致；
#   自身最高只算能归档的局（多人终极 + 通关），同层数取更新的那局。
BOND_ARCHIVE_PER_BOND = 50
BOND_ARCHIVE_TOP_MAX = 50
BOND_ARCHIVE_VERSION = 2


def _bond_layer_of(game: dict[str, Any], bond_name: str) -> int:
    for bond in game.get("bonds") or []:
        if bond.get("name") == bond_name:
            return int(bond.get("layer") or 0)
    return 0


def _is_archivable_game(game: dict[str, Any]) -> bool:
    """归档资格：多人终极 + 通关 + 至少一条层数 > 0 的盟约。"""
    if str(game.get("modeType") or "") != ULTIMATE_MODE:
        return False
    if str(game.get("modeDifficulty") or "") != ULTIMATE_DIFFICULTY:
        return False
    if game.get("success") is not True:
        return False
    return any(int(bond.get("layer") or 0) > 0 for bond in game.get("bonds") or [])


def _is_rankable_game(game: dict[str, Any]) -> bool:
    """能上盟约榜的局：多人终极（输赢都上，有层数就参与排名）。"""
    return (
        str(game.get("modeType") or "") == ULTIMATE_MODE
        and str(game.get("modeDifficulty") or "") == ULTIMATE_DIFFICULTY
        and any(int(bond.get("layer") or 0) > 0 for bond in game.get("bonds") or [])
    )


def _prune_archive_to_top(
    archive: dict[str, Any],
    live_rows: list[dict[str, Any]] | None = None,
    top_n: int = BOND_ARCHIVE_PER_BOND,
) -> int:
    """按「各盟约榜前 top_n 名 ∪ 每个角色自身最高」裁剪归档（就地修改），返回删掉的记录条数。

    对局池 = ``live_rows`` 里每一局可上盟约榜的局（多人终极，输赢都算）∪ 归档里
    的有效局，同 ``(uid, ts)`` 去重。每个盟约保留：

    * 全榜前 ``top_n`` 名（层数降序、同层数新的在前、再按 uid）；
    * 每个角色在该盟约的自身最高局（只算可归档局：多人终极 + 通关；同层数取更新的），
      即使它不在全榜前 ``top_n``——卫戍便签的历史最高要用。

    其余盟约记录删掉；一局的盟约记录全被删光就把整局删掉。非多人终极 / 非 ABYSS /
    非通关的归档条目也在这里一并清理。
    """
    limit = max(1, int(top_n or BOND_ARCHIVE_PER_BOND))
    # 1) 对局池
    pool: dict[tuple[str, int], dict[str, Any]] = {}
    for row in live_rows or []:
        uid = str(row.get("uid") or "")
        if not uid:
            continue
        for game in row.get("games") or []:
            ts = int(game.get("ts") or 0)
            if ts and _is_rankable_game(game):
                pool[(uid, ts)] = game
    for uid, bucket in (archive or {}).items():
        if not isinstance(bucket, dict):
            continue
        for game in bucket.get("games") or []:
            ts = int(game.get("ts") or 0)
            if ts and _is_archivable_game(game):
                pool[(str(uid), ts)] = game

    # 2) 每个盟约各自排前 limit 名；并记录每个角色在该盟约的自身最高（可归档局）
    ranked: dict[str, list[tuple[int, int, str]]] = {}
    personal: dict[str, dict[str, tuple[int, int]]] = {}
    for (uid, ts), game in pool.items():
        archivable = _is_archivable_game(game)
        for bond in game.get("bonds") or []:
            name = str(bond.get("name") or "")
            layer = _safe_int(bond.get("layer"))
            if not name or layer <= 0:
                continue
            ranked.setdefault(name, []).append((-layer, -ts, uid))
            if archivable:
                key = (-layer, -ts)
                cur = personal.setdefault(name, {}).get(uid)
                if cur is None or key < cur:
                    personal[name][uid] = key
    keep: dict[str, set[tuple[str, int]]] = {}
    for name, entries in ranked.items():
        entries.sort()
        kept = {(uid, -neg_ts) for _neg_layer, neg_ts, uid in entries[:limit]}
        # 每个角色在该盟约上的自身最高也留着（卫戍便签要拿它算历史最高）
        for uid, (_neg_layer, neg_ts) in personal.get(name, {}).items():
            kept.add((uid, -neg_ts))
        keep[name] = kept

    # 3) 裁剪归档：只留仍在对应盟约前 limit 名的盟约记录
    removed = 0
    for uid in list((archive or {}).keys()):
        bucket = archive.get(uid)
        if not isinstance(bucket, dict):
            removed += 1
            continue
        kept_games: list[dict[str, Any]] = []
        for game in bucket.get("games") or []:
            if not _is_archivable_game(game):
                removed += 1
                continue
            ts = int(game.get("ts") or 0)
            bonds = game.get("bonds") or []
            kept_bonds = [
                bond
                for bond in bonds
                if int(bond.get("layer") or 0) > 0
                and (str(uid), ts) in keep.get(str(bond.get("name") or ""), set())
            ]
            if len(kept_bonds) != len(bonds):
                removed += max(1, len(bonds) - len(kept_bonds))
            if kept_bonds:
                if len(kept_bonds) != len(bonds):
                    game = dict(game)
                    game["bonds"] = kept_bonds
                kept_games.append(game)
        if kept_games:
            bucket["games"] = kept_games
        else:
            del archive[uid]
    return removed


def merge_bond_archive(
    archive: dict[str, Any],
    rows: list[dict[str, Any]],
    *,
    per_bond: int = BOND_ARCHIVE_PER_BOND,
) -> int:
    """把本次采集的逐局盟约并进归档，并按各盟约榜前 N 名裁剪，返回新增局数。

    只收多人终极（``MULTI + ABYSS``）且通关的局；独立模拟、其它难度、输局、
    旧归档里没有模式字段的局一律不进归档（已有脏数据会被清掉）。合并后按
    「缓存里全部角色的逐局数据 ∪ 归档」重排各盟约榜：保留榜单前 ``per_bond`` 名，
    以及每个角色在每个盟约上的自身最高局（卫戍便签要用），其余归档记录删除。

    Args:
        archive: 归档数据，会被就地修改；键是 uid。
        rows: ``garrison_rank`` 形状的行，每行带 ``games`` 明细（传全量缓存行，
            排名才等于榜单；只传本次刷新的行也行，但旧行要已在归档里）。
        per_bond: 每个盟约榜保留前多少名（默认 50）。

    Returns:
        新归档进去的局数（已存在的同 ts 不重复计入）。
    """
    added = 0
    for row in rows:
        uid = str(row.get("uid") or "")
        if not uid:
            continue
        bucket = archive.get(uid)
        if not isinstance(bucket, dict):
            bucket = archive[uid] = {"games": []}
        bucket["name"] = str(row.get("name") or bucket.get("name") or uid)
        bucket["avatar"] = str(row.get("avatar") or bucket.get("avatar") or "")
        bucket["owner"] = str(row.get("owner") or bucket.get("owner") or "")
        games = bucket.setdefault("games", [])
        # 清掉旧归档里不是多人终极的局（独立模拟 / 其它难度 / 无模式字段的旧数据）
        games = [game for game in games if _is_archivable_game(game)]
        bucket["games"] = games
        seen = {int(game.get("ts") or 0) for game in games}
        for game in row.get("games") or []:
            ts = int(game.get("ts") or 0)
            if not ts or ts in seen:
                continue
            # 只收通关的多人终极局：输局、独立模拟、其它难度都不进榜。
            if not _is_archivable_game(game):
                continue
            games.append(
                {
                    key: game.get(key)
                    for key in (
                        "ts",
                        "start",
                        "strategy",
                        "strategy_icon",
                        "success",
                        "bonds",
                        "modeType",
                        "modeDifficulty",
                    )
                }
            )
            seen.add(ts)
            added += 1
    _prune_archive_to_top(archive, rows, per_bond)
    return added


def archive_rows(archive: dict[str, Any]) -> list[dict[str, Any]]:
    """把归档还原成 ``garrison_rank`` 行形状，供盟约榜合并使用。"""
    out: list[dict[str, Any]] = []
    for uid, bucket in (archive or {}).items():
        if not isinstance(bucket, dict):
            continue
        games = [
            game
            for game in bucket.get("games") or []
            if str(game.get("modeType") or "") == ULTIMATE_MODE
        ]
        if not games:
            continue
        out.append(
            {
                "uid": str(uid),
                "name": str(bucket.get("name") or uid),
                "avatar": str(bucket.get("avatar") or ""),
                "owner": str(bucket.get("owner") or ""),
                "games": games,
                "archived": True,
            }
        )
    return out


def merge_rows_with_archive(
    rows: list[dict[str, Any]], archive: dict[str, Any]
) -> list[dict[str, Any]]:
    """当前 100 局 ∪ 归档：同 uid 按 ts 去重，实时数据优先。"""
    merged: dict[str, dict[str, Any]] = {}
    for row in archive_rows(archive):
        merged[row["uid"]] = row
    for row in rows:
        uid = str(row.get("uid") or "")
        base = merged.get(uid)
        if base is None:
            merged[uid] = dict(row)
            continue
        live = list(row.get("games") or [])
        seen = {int(game.get("ts") or 0) for game in live}
        extra = [g for g in base.get("games") or [] if int(g.get("ts") or 0) not in seen]
        out = dict(row)
        out["games"] = live + extra
        merged[uid] = out
    return list(merged.values())


# ── 指令名与盟约名的消歧 ────────────────────────────────────────────────────
# 「xx榜」既是盟约榜的裸写法（叙拉古榜），也可能撞上本插件自己的指令名
# （连胜榜）。AstrBot 会把同一条消息同时喂给 CommandFilter 和这个正则，于是
# 发「/连胜榜」会先出图、再补一句"没有叫连胜的盟约榜"。这里把消息归一成
# 首个 token，交给调用方比对已注册指令表后让路。

def command_key(text: str) -> str:
    """把 ``/连胜榜 20`` 归一成 ``连胜榜``（去唤醒符/前缀/参数，转小写）。"""
    body = re.sub(r"^[~～/!！.。,，、\s]+", "", (text or "").strip())
    parts = body.split()
    return parts[0].lower() if parts else ""


def is_own_command_name(text: str, known: Any) -> bool:
    """``text`` 是否就是本插件已注册的指令名（含漏写 ark 前缀的写法）。"""
    key = command_key(text)
    if not key:
        return False
    if key in known:
        return True
    return f"ark{key}" in known
