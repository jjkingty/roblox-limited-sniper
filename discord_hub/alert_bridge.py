import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import socket
import time
from typing import Any, Awaitable, Callable

import aiohttp
import discord

from rolimons import (
    ALLOWED_CLASSIC_ASSET_TYPES,
    BANNED_ASSET_TYPES,
    DEMAND_LABELS,
    ROLIMONS_ITEM_DETAILS_URL,
    _is_junk_unvalued_name,
    compute_max_buy_price,
    is_eligible_classic_catalog_item,
)

from discord_hub.config import DiscordHubConfig

log = logging.getLogger("discord_hub.alerts")

CATALOG_DETAILS_URL = "https://catalog.roblox.com/v1/catalog/items/details"


@dataclass(frozen=True)
class PublicTarget:
    asset_id: int
    name: str
    asset_type: int
    rap: int
    value: int
    clean_baseline: int
    max_alert_price: int
    applied_discount_pct: float
    demand: int
    favorite_count: int = 0


@dataclass(frozen=True)
class DealAlert:
    asset_id: int
    name: str
    listed_price: int
    rolimons_value: int
    rap: int
    clean_baseline: int
    discount_pct: float
    demand: int
    catalog_url: str
    detected_at: datetime


def demand_label(demand: int) -> str:
    if demand == -1:
        return "Liquid Classic (Unvalued)"
    return DEMAND_LABELS.get(demand, "Unknown")


def build_deal_embed(
    alert: DealAlert,
    *,
    is_pro: bool,
    free_delay_seconds: float = 90.0,
) -> discord.Embed:
    """
    Constructs a clean, zero-secret deal embed with public market fields only.
    Never includes cookies, personal usernames, or gamepass links.
    """
    val_str = f"{alert.rolimons_value:,} R$" if alert.rolimons_value > 0 else "Unvalued"
    rap_str = f"{alert.rap:,} R$" if alert.rap > 0 else "N/A"

    if is_pro:
        title = f"⚡ {alert.name}"
        color = discord.Color.from_rgb(34, 197, 94)  # Emerald green
        footer_text = "Sniper Pro Instant Alert (0s delay) • Zero-Cookie Public Feed"
    else:
        title = f"🎯 {alert.name}"
        color = discord.Color.from_rgb(56, 189, 248)  # Sky blue
        footer_text = (
            f"Free Delayed Alert (~{int(free_delay_seconds)}s delay) • "
            "Check #pricing-and-upgrades for instant 0s Pro alerts"
        )

    embed = discord.Embed(
        title=title,
        url=alert.catalog_url,
        color=color,
        timestamp=alert.detected_at,
    )
    embed.add_field(name="Listed Price", value=f"**{alert.listed_price:,} R$**", inline=True)
    embed.add_field(name="Discount", value=f"**-{alert.discount_pct:.1f}%**", inline=True)
    embed.add_field(name="Demand", value=demand_label(alert.demand), inline=True)
    embed.add_field(name="Rolimon's Value", value=val_str, inline=True)
    embed.add_field(name="RAP", value=rap_str, inline=True)
    embed.add_field(name="Direct Catalog Link", value=f"[Open on Roblox]({alert.catalog_url})", inline=True)
    embed.set_footer(text=footer_text)
    return embed


class DealAlertRouter:
    """
    Routes detected deals:
    - Instantly (0s) to Pro subscribers (#pro-instant-alerts)
    - After a configurable delay (default 90s) to Free users (#free-deal-alerts)
    """

    def __init__(
        self,
        *,
        send_pro: Callable[[DealAlert], Awaitable[None]],
        send_free: Callable[[DealAlert], Awaitable[None]],
        free_delay_seconds: float = 90.0,
    ) -> None:
        self._send_pro = send_pro
        self._send_free = send_free
        self.free_delay_seconds = free_delay_seconds
        self._delayed_tasks: set[asyncio.Task[Any]] = set()

    async def route(self, alert: DealAlert) -> None:
        # 1. Instant 0s dispatch to Pro channel
        await self._send_pro(alert)

        # 2. Scheduled delayed dispatch to Free channel (non-blocking)
        task = asyncio.create_task(self._dispatch_free_after_delay(alert))
        self._delayed_tasks.add(task)
        task.add_done_callback(self._delayed_tasks.discard)

    async def _dispatch_free_after_delay(self, alert: DealAlert) -> None:
        try:
            if self.free_delay_seconds > 0:
                await asyncio.sleep(self.free_delay_seconds)
            await self._send_free(alert)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning("Delayed free alert dispatch failed for %s: %s: %s", alert.name, type(exc).__name__, exc)

    async def shutdown(self) -> None:
        for task in list(self._delayed_tasks):
            task.cancel()
        if self._delayed_tasks:
            await asyncio.gather(*self._delayed_tasks, return_exceptions=True)
        self._delayed_tasks.clear()


def evaluate_catalog_item_for_alert(
    *,
    catalog_item: dict[str, Any],
    target: PublicTarget | None,
    now: datetime | None = None,
) -> DealAlert | None:
    """
    Pure, zero-I/O deal evaluation reusing the classic allowlist rules.
    Strictly enforces non-UGC, non-Face (18/79), and known wearable AssetTypeId.
    """
    if target is None:
        return None

    ok, _ = is_eligible_classic_catalog_item(catalog_item)
    if not ok:
        return None

    asset_type = catalog_item.get("assetType")
    if asset_type is None or asset_type in BANNED_ASSET_TYPES or asset_type not in ALLOWED_CLASSIC_ASSET_TYPES:
        return None

    lowest_price = catalog_item.get("lowestPrice") or catalog_item.get("lowestResalePrice")
    if not lowest_price or int(lowest_price) <= 0:
        return None

    price = int(lowest_price)
    if price > target.max_alert_price or target.clean_baseline <= 0:
        return None

    discount_pct = (1.0 - (price / target.clean_baseline)) * 100.0
    if discount_pct <= 0:
        return None

    return DealAlert(
        asset_id=target.asset_id,
        name=target.name,
        listed_price=price,
        rolimons_value=target.value,
        rap=target.rap,
        clean_baseline=target.clean_baseline,
        discount_pct=discount_pct,
        demand=target.demand,
        catalog_url=f"https://www.roblox.com/catalog/{target.asset_id}",
        detected_at=now or datetime.now(timezone.utc),
    )


class ZeroCookieAlertBridge:
    """
    100% cookie-free public Classic Limited market scanner.
    Uses guest CSRF on catalog.roblox.com + public Rolimon's itemdetails.
    NEVER reads or sends .ROBLOSECURITY and runs completely isolated from the local auto-buyer.
    """

    def __init__(
        self,
        config: DiscordHubConfig,
        router: DealAlertRouter,
    ) -> None:
        self.config = config
        self.router = router
        self._session: aiohttp.ClientSession | None = None
        self._guest_csrf: str = ""
        self._targets: dict[int, PublicTarget] = {}
        self._meta_cache_path: Path = self.config.db_path.parent / "catalog_meta_cache.json"
        self._catalog_meta_cache: dict[int, dict[str, Any]] = self._load_meta_cache()
        self._price_cooldowns: dict[int, tuple[int, float]] = {}
        self._backoff_until: float = 0.0
        self._429_streak: int = 0
        self._stop_event = asyncio.Event()
        self._runner_task: asyncio.Task[Any] | None = None

        # Telemetry for #owner-logs health checks
        self.sweeps_completed: int = 0
        self.alerts_emitted: int = 0
        self.last_refresh_at: datetime | None = None

    @property
    def target_count(self) -> int:
        return len(self._targets)

    def _load_meta_cache(self) -> dict[int, dict[str, Any]]:
        try:
            if not self._meta_cache_path.exists():
                return {}
            raw = json.loads(self._meta_cache_path.read_text(encoding="utf-8"))
            saved_at = float(raw.get("saved_at", 0.0))
            if (time.time() - saved_at) > 86_400:  # 24h TTL
                return {}
            items = raw.get("items", {})
            return {int(k): v for k, v in items.items() if isinstance(v, dict)}
        except Exception:
            return {}

    def _save_meta_cache(self) -> None:
        try:
            self._meta_cache_path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "saved_at": time.time(),
                "items": {str(k): v for k, v in self._catalog_meta_cache.items()},
            }
            self._meta_cache_path.write_text(json.dumps(payload), encoding="utf-8")
        except Exception as exc:
            log.debug("Failed saving catalog meta cache: %s", exc)

    async def start(self) -> None:
        if self._runner_task is not None and not self._runner_task.done():
            return
        self._stop_event.clear()
        connector = aiohttp.TCPConnector(
            limit=30,
            family=socket.AF_INET,
            ttl_dns_cache=300,
            keepalive_timeout=60,
            enable_cleanup_closed=True,
        )
        timeout = aiohttp.ClientTimeout(total=self.config.feed_request_timeout_seconds)
        # ZERO Cookie header — strictly public guest session
        self._session = aiohttp.ClientSession(
            connector=connector,
            timeout=timeout,
            headers={
                "Accept": "application/json",
                "Content-Type": "application/json",
                "User-Agent": "RobloxClassicAlertHub/1.0",
            },
        )
        self._runner_task = asyncio.create_task(self._run_loop(), name="zero-cookie-alert-bridge")

    async def stop(self) -> None:
        self._stop_event.set()
        if self._runner_task is not None:
            self._runner_task.cancel()
            await asyncio.gather(self._runner_task, return_exceptions=True)
            self._runner_task = None
        await self.router.shutdown()
        if self._session is not None:
            await self._session.close()
            self._session = None

    async def _guest_post_catalog(self, asset_ids: list[int]) -> tuple[int, Any]:
        assert self._session is not None
        if time.monotonic() < self._backoff_until:
            return 429, {}

        payload = {"items": [{"itemType": "Asset", "id": aid} for aid in asset_ids]}

        for attempt in range(2):
            headers = {"X-CSRF-TOKEN": self._guest_csrf} if self._guest_csrf else {}
            try:
                async with self._session.post(CATALOG_DETAILS_URL, json=payload, headers=headers) as resp:
                    if resp.status == 403 and resp.headers.get("x-csrf-token"):
                        self._guest_csrf = resp.headers["x-csrf-token"]
                        continue
                    if resp.status == 429:
                        self._429_streak += 1
                        retry_after = resp.headers.get("Retry-After") or resp.headers.get("retry-after")
                        if retry_after and retry_after.replace(".", "", 1).isdigit():
                            delay = max(float(retry_after), 15.0)
                        else:
                            delay = min(15.0 * (2 ** (self._429_streak - 1)), 60.0)
                        self._backoff_until = time.monotonic() + delay
                        log.warning("Zero-cookie catalog HTTP 429 — cooling down %.1fs (streak=%d)", delay, self._429_streak)
                        return 429, {}
                    if resp.status == 200:
                        self._429_streak = 0
                    try:
                        data = await resp.json(content_type=None)
                    except Exception:
                        data = await resp.text()
                    return resp.status, data
            except aiohttp.ServerDisconnectedError:
                if attempt == 0:
                    continue
                raise
        return 429, {}

    async def refresh_allowlist(self) -> int:
        assert self._session is not None
        async with self._session.get(ROLIMONS_ITEM_DETAILS_URL) as resp:
            if resp.status != 200:
                raise RuntimeError(f"Rolimon's public API returned HTTP {resp.status}")
            payload = await resp.json(content_type=None)

        if not isinstance(payload, dict) or not payload.get("success"):
            raise RuntimeError("Rolimon's itemdetails response missing success flag")

        raw_items: dict[str, list[Any]] = payload.get("items", {})
        candidates: dict[int, dict[str, Any]] = {}

        for aid_str, meta in raw_items.items():
            aid = int(aid_str)
            name = str(meta[0])
            rap = int(meta[2]) if meta[2] and meta[2] > 0 else 0
            value = int(meta[3]) if meta[3] and meta[3] > 0 else 0
            demand = int(meta[5])
            projected = int(meta[7]) == 1

            # Strict trap exclusion: never alert on projected items
            if projected:
                continue

            is_valued_tier = demand >= self.config.feed_min_demand
            is_unvalued = demand == -1
            if not is_valued_tier and not is_unvalued:
                continue
            if is_unvalued and _is_junk_unvalued_name(name):
                continue

            clean_baseline, max_alert_price, disc = compute_max_buy_price(
                rap=rap,
                value=value,
                demand=demand,
                min_discount_pct=self.config.feed_min_discount_pct,
                lower_demand_discount_pct=self.config.feed_lower_demand_discount_pct,
                max_price_per_snipe=self.config.feed_max_baseline,
            )
            if clean_baseline < self.config.feed_min_baseline or max_alert_price <= 0:
                continue
            if is_valued_tier and clean_baseline > self.config.feed_max_baseline:
                continue
            if is_unvalued and clean_baseline > self.config.feed_max_unvalued_baseline:
                continue

            candidates[aid] = {
                "name": name,
                "rap": rap,
                "value": value,
                "demand": demand,
                "clean_baseline": clean_baseline,
                "max_alert_price": max_alert_price,
                "discount": disc,
                "is_valued_tier": is_valued_tier,
            }

        missing_ids = [aid for aid in candidates if aid not in self._catalog_meta_cache]
        fetched_any = False
        idx = 0
        while idx < len(missing_ids) and not self._stop_event.is_set():
            chunk = missing_ids[idx : idx + 120]
            if time.monotonic() < self._backoff_until:
                wait_s = max(1.0, self._backoff_until - time.monotonic())
                await asyncio.sleep(wait_s)
                continue

            status, data = await self._guest_post_catalog(chunk)
            if status == 429:
                wait_s = max(15.0, self._backoff_until - time.monotonic())
                await asyncio.sleep(wait_s)
                continue
            if status != 200 or not isinstance(data, dict):
                raise RuntimeError(f"Guest catalog metadata verification failed (HTTP {status})")

            returned = {it["id"]: it for it in data.get("data", []) if "id" in it}
            for aid in chunk:
                it = returned.get(aid)
                if not it:
                    self._catalog_meta_cache[aid] = {"eligible": False}
                    continue
                ok, _ = is_eligible_classic_catalog_item(it)
                self._catalog_meta_cache[aid] = {
                    "eligible": ok,
                    "assetType": int(it["assetType"]) if ok else None,
                    "favoriteCount": int(it.get("favoriteCount") or 0),
                }
            fetched_any = True
            idx += 120
            if idx < len(missing_ids):
                await asyncio.sleep(3.5)

        if fetched_any:
            self._save_meta_cache()

        valued_list: list[PublicTarget] = []
        unvalued_list: list[PublicTarget] = []

        for aid, cand in candidates.items():
            meta = self._catalog_meta_cache.get(aid)
            if not meta or not meta.get("eligible"):
                continue
            favs = int(meta.get("favoriteCount") or 0)
            if not cand["is_valued_tier"] and favs < self.config.feed_min_unvalued_favorites:
                continue

            target = PublicTarget(
                asset_id=aid,
                name=cand["name"],
                asset_type=int(meta["assetType"]),
                rap=cand["rap"],
                value=cand["value"],
                clean_baseline=cand["clean_baseline"],
                max_alert_price=cand["max_alert_price"],
                applied_discount_pct=cand["discount"],
                demand=cand["demand"],
                favorite_count=favs,
            )
            if cand["is_valued_tier"]:
                valued_list.append(target)
            else:
                unvalued_list.append(target)

        valued_list.sort(key=lambda t: (t.demand, t.favorite_count), reverse=True)
        unvalued_list.sort(key=lambda t: t.favorite_count, reverse=True)
        slots = max(0, self.config.feed_max_targets - len(valued_list))
        selected = valued_list + unvalued_list[:slots]

        self._targets = {t.asset_id: t for t in selected}
        self.last_refresh_at = datetime.now(timezone.utc)
        log.info(
            "Zero-cookie alert allowlist ready: %d targets (%d valued + %d top unvalued)",
            len(self._targets),
            len(valued_list),
            min(len(unvalued_list), slots),
        )
        return len(self._targets)

    async def poll_once(self) -> int:
        if not self._targets or time.monotonic() < self._backoff_until:
            return 0

        ids = list(self._targets.keys())
        alerts_this_sweep = 0
        now_mono = time.monotonic()

        for i in range(0, len(ids), 120):
            if self._stop_event.is_set() or time.monotonic() < self._backoff_until:
                break
            chunk = ids[i : i + 120]
            try:
                status, data = await self._guest_post_catalog(chunk)
            except Exception as exc:
                log.warning("Zero-cookie batch poll error (%s): %s", type(exc).__name__, str(exc) or "timeout")
                continue

            if status == 429:
                break
            if status != 200 or not isinstance(data, dict):
                continue

            for item in data.get("data", []):
                aid = item.get("id")
                target = self._targets.get(aid)
                if not target:
                    continue

                lp = item.get("lowestPrice") or item.get("lowestResalePrice")
                if lp and int(lp) > 0:
                    cd = self._price_cooldowns.get(aid)
                    if cd and (now_mono >= cd[1] or int(lp) > cd[0]):
                        self._price_cooldowns.pop(aid, None)

                alert = evaluate_catalog_item_for_alert(catalog_item=item, target=target)
                if alert is None:
                    continue

                cd = self._price_cooldowns.get(aid)
                if cd and alert.listed_price >= cd[0] and now_mono < cd[1]:
                    continue

                # Cooldown for 5 minutes at this price (bypassed if price drops lower; cleared if it rises)
                self._price_cooldowns[aid] = (alert.listed_price, now_mono + 300.0)
                self.alerts_emitted += 1
                alerts_this_sweep += 1
                await self.router.route(alert)

            if i + 120 < len(ids):
                await asyncio.sleep(self.config.feed_batch_stagger_seconds)

        self.sweeps_completed += 1
        return alerts_this_sweep

    async def _run_loop(self) -> None:
        next_refresh = 0.0
        while not self._stop_event.is_set():
            now_mono = time.monotonic()
            if now_mono >= next_refresh or not self._targets:
                try:
                    await self.refresh_allowlist()
                    next_refresh = time.monotonic() + self.config.feed_allowlist_refresh_seconds
                except Exception as exc:
                    log.warning(
                        "Zero-cookie allowlist refresh failed (%s: %s) — retrying in 30s",
                        type(exc).__name__,
                        str(exc) or "timeout",
                    )
                    try:
                        await asyncio.wait_for(self._stop_event.wait(), timeout=30.0)
                        break
                    except asyncio.TimeoutError:
                        continue

            try:
                await self.poll_once()
            except Exception as exc:
                log.warning("Zero-cookie sweep error (%s): %s", type(exc).__name__, exc)

            wait_s = max(self.config.feed_poll_interval_seconds, self._backoff_until - time.monotonic())
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=wait_s)
                break
            except asyncio.TimeoutError:
                pass
