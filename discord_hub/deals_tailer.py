import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
import logging
from pathlib import Path
import re
from typing import Any, Awaitable, Callable

import discord

from discord_hub.config import REPO_ROOT

log = logging.getLogger("discord_hub.jjs_snipes")

# Matches both v1 and v2 deals.log entries:
# [2026-12-09 14:26:14] [DRY RUN] WOULD SNIPE Item Name (12345) | ...
# [2026-12-09 14:26:14] [PURCHASED] Item Name (12345) | ...
_HEADER_RE = re.compile(
    r"^\[(?P<ts>[^\]]+)\]\s+\[(?P<kind>DRY RUN|PURCHASED)\]\s+(?:WOULD SNIPE\s+)?(?P<name>.+?)\s+\((?P<aid>\d+)\)\s+\|\s+(?P<body>.+)$"
)
_PRICE_RE = re.compile(r"(?:listed|price)=([\d,]+)\s*R\$")
_VALUE_RE = re.compile(r"value=([\d,]+)\s*R\$")
_RAP_RE = re.compile(r"rap=([\d,]+)\s*R\$")
_BASE_RE = re.compile(r"(?:clean_base|baseline)=([\d,]+)\s*R\$")
_DISC_RE = re.compile(r"\(-([\d.]+)%\)")
_LAT_RE = re.compile(r"(?:detect_latency|latency|total)=([\d.]+)\s*ms")
_VOL_RE = re.compile(r"7d_sales=(\d+)")


@dataclass(frozen=True)
class ParsedSnipeEvent:
    timestamp_str: str
    mode: str  # "DRY RUN" or "PURCHASED"
    item_name: str
    asset_id: int
    listed_price: int
    rolimons_value: int | None
    rap: int | None
    clean_baseline: int | None
    discount_pct: float
    latency_ms: float | None
    sales_7d: int | None
    catalog_url: str


def parse_deals_log_line(line: str) -> ParsedSnipeEvent | None:
    """
    Parses a [DRY RUN] or [PURCHASED] line from deals.log into a safe public event.
    Intentionally strips out seller IDs, personal Robux spent/balance, and session banners.
    """
    m = _HEADER_RE.match(line.strip())
    if not m:
        return None

    body = m.group("body")
    price_m = _PRICE_RE.search(body)
    disc_m = _DISC_RE.search(body)
    if not price_m or not disc_m:
        return None

    def _opt_int(pattern: re.Pattern[str]) -> int | None:
        found = pattern.search(body)
        return int(found.group(1).replace(",", "")) if found else None

    lat_m = _LAT_RE.search(body)
    aid = int(m.group("aid"))

    return ParsedSnipeEvent(
        timestamp_str=m.group("ts"),
        mode=m.group("kind"),
        item_name=m.group("name").strip(),
        asset_id=aid,
        listed_price=int(price_m.group(1).replace(",", "")),
        rolimons_value=_opt_int(_VALUE_RE),
        rap=_opt_int(_RAP_RE),
        clean_baseline=_opt_int(_BASE_RE),
        discount_pct=float(disc_m.group(1)),
        latency_ms=float(lat_m.group(1)) if lat_m else None,
        sales_7d=_opt_int(_VOL_RE),
        catalog_url=f"https://www.roblox.com/catalog/{aid}",
    )


def build_jjs_settings_embed(github_url: str) -> discord.Embed:
    """
    Public showcase card explaining JJ's live local sniper configuration.
    Contains ZERO cookies, ZERO personal Roblox usernames/IDs, and ZERO account balances.
    """
    embed = discord.Embed(
        title="⚙️ JJ's Live Sniper Setup & Settings",
        description=(
            "This channel streams live catches straight from JJ's own local instance of the "
            f"**[open-source Roblox Classic Limited Sniper]({github_url})**.\n"
            "*(Personal Robux balance, account IDs, and seller info are automatically stripped.)*"
        ),
        color=discord.Color.from_rgb(99, 102, 241),
        timestamp=datetime.now(timezone.utc),
    )
    embed.add_field(
        name="🎯 Target Allowlist",
        value="Dynamic **Top-240** Classic Roblox wearables (`23` Rolimon's valued `Normal+` + top liquid unvalued by favorites)",
        inline=False,
    )
    embed.add_field(
        name="📉 Discount Thresholds",
        value="`18%` off clean baseline (High/Amazing valued · ~23–28% off Value)\n`22%` off clean baseline (Normal valued & liquid unvalued)",
        inline=False,
    )
    embed.add_field(
        name="🛡️ Active Safety Filters",
        value="Classic Only (Zero UGC) · Zero Faces/DynamicHeads/Gears · Zero Projected · `>= 7` sales/7d · Anti-RAP-Spike `min(value, rap, 7d_median)`",
        inline=False,
    )
    embed.add_field(
        name="⚡ Performance & Guardrails",
        value="`1.6s` catalog poll · IPv4 hot TLS socket · `0` slow calls on buy path · Hard Reserve Floor + Per-Snipe Cap enabled",
        inline=False,
    )
    embed.set_footer(text="Want to run this exact setup yourself? Grab it free in #download-and-setup")
    return embed


def build_jjs_snipe_embed(event: ParsedSnipeEvent) -> discord.Embed:
    """
    Formats a parsed snipe from deals.log into a clean public #jjs-snipes showcase embed.
    """
    is_live = event.mode == "PURCHASED"
    if is_live:
        title = f"✅ LIVE SNIPE: {event.item_name}"
        color = discord.Color.from_rgb(34, 197, 94)
        mode_badge = "LIVE PURCHASE"
    else:
        title = f"🧪 DRY-RUN CATCH: {event.item_name}"
        color = discord.Color.from_rgb(56, 189, 248)
        mode_badge = "DRY RUN (Test Mode)"

    embed = discord.Embed(
        title=title,
        url=event.catalog_url,
        color=color,
        timestamp=datetime.now(timezone.utc),
    )
    embed.add_field(name="Mode", value=f"**{mode_badge}**", inline=True)
    embed.add_field(name="Spotted Price", value=f"**{event.listed_price:,} R$**", inline=True)
    embed.add_field(name="Discount", value=f"**-{event.discount_pct:.1f}%**", inline=True)

    if event.rolimons_value is not None:
        embed.add_field(name="Rolimon's Value", value=f"{event.rolimons_value:,} R$", inline=True)
    if event.rap is not None:
        embed.add_field(name="RAP", value=f"{event.rap:,} R$", inline=True)
    if event.clean_baseline is not None:
        embed.add_field(name="Clean Baseline", value=f"{event.clean_baseline:,} R$", inline=True)
    if event.sales_7d is not None:
        embed.add_field(name="7-Day Sales", value=f"{event.sales_7d} sales", inline=True)
    if event.latency_ms is not None:
        embed.add_field(name="Detection Latency", value=f"{event.latency_ms:.1f} ms", inline=True)

    embed.add_field(name="Catalog", value=f"[View Item on Roblox]({event.catalog_url})", inline=True)
    embed.set_footer(text=f"Logged at {event.timestamp_str} • Powered by JJ's Open-Source Limited Sniper")
    return embed


class DealsLogTailer:
    """
    Passively tails local deals.log every 2 seconds and forwards new [DRY RUN] / [PURCHASED]
    catches to #jjs-snipes without adding ANY latency or I/O to the personal sniper process.
    """

    def __init__(
        self,
        *,
        on_event: Callable[[ParsedSnipeEvent], Awaitable[None]],
        deals_log_path: Path | None = None,
        poll_seconds: float = 2.0,
    ) -> None:
        self._on_event = on_event
        self.deals_log_path = deals_log_path or (REPO_ROOT / "deals.log")
        self.poll_seconds = poll_seconds
        self._offset: int = 0
        self._stop_event = asyncio.Event()
        self._task: asyncio.Task[Any] | None = None

    async def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._stop_event.clear()
        # Start at EOF so restarts don't re-spam old history
        if self.deals_log_path.exists():
            self._offset = self.deals_log_path.stat().st_size
        else:
            self._offset = 0
        self._task = asyncio.create_task(self._watch_loop(), name="jjs-snipes-tailer")

    async def stop(self) -> None:
        self._stop_event.set()
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None

    async def poll_new_lines(self) -> list[ParsedSnipeEvent]:
        if not self.deals_log_path.exists():
            return []

        size = self.deals_log_path.stat().st_size
        if size < self._offset:
            # File was rotated or truncated
            self._offset = 0
        if size == self._offset:
            return []

        with self.deals_log_path.open("r", encoding="utf-8", errors="replace") as fh:
            fh.seek(self._offset)
            chunk = fh.read()
            self._offset = fh.tell()

        emitted: list[ParsedSnipeEvent] = []
        for raw_line in chunk.splitlines():
            event = parse_deals_log_line(raw_line)
            if event is not None:
                await self._on_event(event)
                emitted.append(event)
        return emitted

    async def _watch_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                await self.poll_new_lines()
            except Exception as exc:
                log.warning("deals.log tailer error (%s): %s", type(exc).__name__, exc)
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=self.poll_seconds)
                break
            except asyncio.TimeoutError:
                pass
