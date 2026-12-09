import asyncio
from collections import deque
import ctypes
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import logging
import os
from pathlib import Path
from statistics import median
import time
from typing import Any
import uuid

from client import RobloxClient
from config import BASE_DIR, SniperConfig
from notifier import DiscordNotifier
from rolimons import (
    ALLOWED_CLASSIC_ASSET_TYPES,
    BANNED_ASSET_TYPES,
    TargetItem,
    compute_max_buy_price,
    fetch_classic_allowlist,
)

try:
    import winsound
except ImportError:
    winsound = None  # type: ignore[assignment]

log = logging.getLogger("sniper.engine")

CATALOG_DETAILS_URL = "https://catalog.roblox.com/v1/catalog/items/details"
RESELLERS_URL_TMPL = "https://apis.roblox.com/marketplace-sales/v1/item/{collectible_item_id}/resellers?limit=10"
RESALE_DATA_URL_TMPL = "https://apis.roblox.com/marketplace-sales/v1/item/{collectible_item_id}/resale-data"
PURCHASE_URL_TMPL = "https://apis.roblox.com/marketplace-sales/v1/item/{collectible_item_id}/purchase-resale"


def can_afford_with_reserve(
    *,
    item_price: int,
    current_balance: int | None,
    min_robux_reserve: int,
    max_price_per_snipe: int,
    session_spent: int,
    max_spend_per_session: int,
    dry_run: bool,
) -> tuple[bool, str]:
    """
    NON-NEGOTIABLE financial guard evaluated before EVERY buy attempt:
    1. item_price <= MAX_PRICE_PER_SNIPE
    2. session_spent + item_price <= MAX_SPEND_PER_SESSION
    3. In LIVE mode: current_balance MUST be known (fail closed) AND
       (current_balance - item_price) >= MIN_ROBUX_RESERVE
    """
    if item_price <= 0:
        return False, "invalid item price"
    if item_price > max_price_per_snipe:
        return (
            False,
            f"price {item_price:,} R$ exceeds MAX_PRICE_PER_SNIPE ({max_price_per_snipe:,} R$)",
        )
    if session_spent + item_price > max_spend_per_session:
        return (
            False,
            f"exceeds MAX_SPEND_PER_SESSION ({session_spent:,} + {item_price:,} > {max_spend_per_session:,} R$)",
        )
    if not dry_run:
        if current_balance is None:
            return False, "live Robux balance unknown (fail closed to protect MIN_ROBUX_RESERVE)"
        remaining_after = current_balance - item_price
        if remaining_after < min_robux_reserve:
            return (
                False,
                f"reserve floor violation: ({current_balance:,} - {item_price:,}) = "
                f"{remaining_after:,} R$ < MIN_ROBUX_RESERVE ({min_robux_reserve:,} R$)",
            )
    return True, "ok"


def _set_console_title(title: str) -> None:
    if os.name == "nt":
        try:
            ctypes.windll.kernel32.SetConsoleTitleW(title)
        except Exception:
            pass


class LimitedSniper:
    def __init__(
        self,
        client: RobloxClient,
        config: SniperConfig,
        notifier: DiscordNotifier,
    ) -> None:
        self.client = client
        self.config = config
        self.notifier = notifier

        # Pre-computed in-memory allowlist (rebuilt on background 10m timer)
        self.targets: dict[int, TargetItem] = {}
        # Persistent catalog metadata cache (asset_id -> verified classic metadata) across 10m refreshes
        self._catalog_meta_cache: dict[int, dict[str, Any]] = {}
        self.session_spent: int = 0
        self._spend_lock = asyncio.Lock()
        self._in_flight: set[int] = set()
        # Tracks (asset_id, collectible_instance_id, price) already acted on
        self._seen_listings: set[tuple[int, str, int]] = set()
        # Background liquidity cache: asset_id -> (expires_at_monotonic, vol_7d, median_price_7d)
        self._liquidity_cache: dict[int, tuple[float, int, int]] = {}
        # Per-asset cooldown for already-checked spotted prices: asset_id -> (price, expires_at_monotonic)
        self._price_cooldowns: dict[int, tuple[int, float]] = {}
        # Concurrency cap & shared backoff for marketplace-sales endpoints (protects shared IP / Trade Bot)
        self._reseller_sem = asyncio.Semaphore(2)
        self._reseller_backoff_until: float = 0.0
        self._reseller_429_streak: int = 0
        # Live telemetry for status line (rolling 30s window)
        self._sweep_history: deque[tuple[float, int]] = deque()
        self._last_poll_ms: float = 0.0
        self._last_status_print: float = 0.0
        self._deals_spotted: int = 0
        self._deals_bought: int = 0

        deals_path = Path(self.config.deals_log_path)
        self._deals_log_path = deals_path if deals_path.is_absolute() else BASE_DIR / deals_path

    def _play_buy_chime(self) -> None:
        if not self.config.alert_sound_on_buy or winsound is None:
            return
        try:
            winsound.MessageBeep(winsound.MB_ICONASTERISK)
        except Exception:
            pass

    def _set_price_cooldown(self, asset_id: int, price: int, ttl_seconds: float) -> None:
        self._price_cooldowns[asset_id] = (price, time.monotonic() + ttl_seconds)

    def _trigger_reseller_backoff(self, headers: dict[str, str], context: str) -> None:
        now = time.monotonic()
        if now < self._reseller_backoff_until:
            return
        self._reseller_429_streak += 1
        retry_after = headers.get("Retry-After") or headers.get("retry-after")
        if retry_after and retry_after.replace(".", "", 1).isdigit():
            delay = max(float(retry_after), 5.0)
        else:
            delay = min(10.0 * (2 ** (self._reseller_429_streak - 1)), 60.0)
        self._reseller_backoff_until = now + delay
        log.warning(
            "Marketplace rate-limited (HTTP 429 on %s) — pausing reseller lookups for %.1fs",
            context,
            delay,
        )

    def _record_deal(self, line: str) -> None:
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with self._deals_log_path.open("a", encoding="utf-8") as fh:
            fh.write(f"[{timestamp}] {line}\n")

    def _liquidity_snapshot(self) -> dict[int, tuple[int, int]]:
        now = time.monotonic()
        return {
            aid: (vol, med)
            for aid, (exp, vol, med) in self._liquidity_cache.items()
            if exp > now
        }

    async def refresh_targets(self) -> None:
        new_targets = await fetch_classic_allowlist(
            self.client,
            self.config,
            liquidity_snapshot=self._liquidity_snapshot(),
            catalog_meta_cache=self._catalog_meta_cache,
        )
        if new_targets:
            self.targets = new_targets

    async def rolimons_refresh_loop(self, stop_event: asyncio.Event) -> None:
        while not stop_event.is_set():
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=self.config.rolimons_refresh_seconds)
                break
            except asyncio.TimeoutError:
                if self.client.is_challenge_paused():
                    continue
                try:
                    await self.refresh_targets()
                    await self.client.get_robux_balance()
                except Exception as exc:
                    log.warning(
                        "Background allowlist/balance refresh failed: %s: %s",
                        type(exc).__name__,
                        exc,
                    )

    async def _fetch_resale_median_background(
        self, target: TargetItem, *, force: bool = False
    ) -> tuple[int, int] | None:
        """
        BACKGROUND-ONLY liquidity & 7-day median price fetcher.
        NEVER called on the hot snipe/buy path!
        Updates self.targets[asset_id] in-memory with spike-resistant median_7d & liquid_ok.
        """
        if not target.collectible_item_id:
            return None

        now = time.monotonic()
        if not force:
            cached = self._liquidity_cache.get(target.asset_id)
            if cached and cached[0] > now:
                return cached[1], cached[2]

        url = RESALE_DATA_URL_TMPL.format(collectible_item_id=target.collectible_item_id)
        resp = await self.client.roblox_request("GET", url, require_csrf=False, retry_429=False)
        if resp.status == 429:
            self._trigger_reseller_backoff(resp.headers, f"resale-data for {target.name}")
            return None
        if resp.status != 200 or not isinstance(resp.data, dict):
            return None

        cutoff = datetime.now(timezone.utc) - timedelta(days=7)
        vol_7d = 0
        for pt in resp.data.get("volumeDataPoints") or []:
            dt = datetime.fromisoformat(pt["date"].replace("Z", "+00:00"))
            if dt >= cutoff:
                vol_7d += int(pt.get("value") or 0)

        recent_prices = [
            int(pt["value"])
            for pt in (resp.data.get("priceDataPoints") or [])
            if datetime.fromisoformat(pt["date"].replace("Z", "+00:00")) >= cutoff and pt.get("value")
        ]
        median_7d = int(median(recent_prices)) if recent_prices else target.clean_baseline

        self._liquidity_cache[target.asset_id] = (
            now + self.config.liquidity_cache_seconds,
            vol_7d,
            median_7d,
        )

        # Update pre-computed target entry in-memory so hot loop stays O(1)
        current = self.targets.get(target.asset_id)
        if current is not None:
            clean_baseline, max_buy_price, applied_discount = compute_max_buy_price(
                rap=current.rap,
                value=current.value,
                demand=current.demand,
                min_discount_pct=self.config.min_discount_pct,
                lower_demand_discount_pct=self.config.lower_demand_discount_pct,
                max_price_per_snipe=self.config.max_price_per_snipe,
                median_7d=median_7d,
            )
            self.targets[target.asset_id] = replace(
                current,
                median_7d=median_7d,
                vol_7d=vol_7d,
                clean_baseline=clean_baseline,
                max_buy_price=max_buy_price,
                applied_discount_pct=applied_discount,
                liquid_ok=(vol_7d >= self.config.min_sales_7d),
            )

        return vol_7d, median_7d

    async def liquidity_prewarm_loop(self, stop_event: asyncio.Event) -> None:
        """
        Gently pre-warms 7-day median price & volume for all allowlisted targets in the background
        so the buy path makes ZERO slow API calls, AND refreshes 1 item every 30s in steady state
        to keep the apis.roblox.com TLS socket permanently hot.
        """
        initial_logged = False
        while not stop_event.is_set():
            if not self.targets:
                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=1.0)
                    break
                except asyncio.TimeoutError:
                    continue

            now = time.monotonic()
            if self.client.is_challenge_paused():
                wait_for = min(self.client.challenge_remaining_seconds() + 1.0, 15.0)
                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=wait_for)
                    break
                except asyncio.TimeoutError:
                    continue

            if self._in_flight:
                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=1.0)
                    break
                except asyncio.TimeoutError:
                    continue

            if now < self._reseller_backoff_until:
                wait_for = max(2.0, self._reseller_backoff_until - now + 2.0)
                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=wait_for)
                    break
                except asyncio.TimeoutError:
                    continue

            uncached = [
                t
                for t in self.targets.values()
                if t.collectible_item_id
                and (t.asset_id not in self._liquidity_cache or self._liquidity_cache[t.asset_id][0] <= now)
            ]

            if uncached:
                # Prioritize unvalued items with the highest favoriteCount first so the
                # hottest liquid wearables (Shaggy, Snow Leopard Fedora, Hockey Mask, etc.)
                # verify and enter the active poll batches within the first 1-2 minutes.
                uncached.sort(
                    key=lambda t: (t.demand < self.config.min_demand, t.favorite_count),
                    reverse=True,
                )
                target = uncached[0]
                try:
                    await self._fetch_resale_median_background(target, force=False)
                except Exception as exc:
                    log.debug("Pre-warm error for %s: %s: %s", target.name, type(exc).__name__, exc)
                delay = self.config.prewarm_initial_delay_seconds
            else:
                if not initial_logged and self.targets:
                    initial_logged = True
                    passing = sum(1 for t in self.targets.values() if t.liquid_ok)
                    log.info(
                        "Background liquidity pre-warm complete: %d/%d liquid (>=%d sales/7d) — apis.roblox.com TLS keep-alive active",
                        passing,
                        len(self.targets),
                        self.config.min_sales_7d,
                    )

                candidates = [t for t in self.targets.values() if t.collectible_item_id]
                if candidates:
                    oldest = min(
                        candidates,
                        key=lambda t: self._liquidity_cache[t.asset_id][0]
                        if t.asset_id in self._liquidity_cache
                        else 0.0,
                    )
                    try:
                        await self._fetch_resale_median_background(oldest, force=True)
                    except Exception as exc:
                        log.debug("Keep-alive refresh error for %s: %s: %s", oldest.name, type(exc).__name__, exc)
                delay = self.config.prewarm_keepalive_seconds

            try:
                await asyncio.wait_for(stop_event.wait(), timeout=delay)
                break
            except asyncio.TimeoutError:
                pass

    def _chunk_target_ids(self) -> list[list[int]]:
        ids = [aid for aid, t in self.targets.items() if t.liquid_ok]
        size = self.config.batch_size
        return [ids[i : i + size] for i in range(0, len(ids), size)]

    def _record_sweep_metrics(self, item_count: int, elapsed_ms: float) -> tuple[float, float]:
        now = time.monotonic()
        self._last_poll_ms = elapsed_ms
        self._sweep_history.append((now, item_count))
        cutoff = now - 30.0
        while self._sweep_history and self._sweep_history[0][0] < cutoff:
            self._sweep_history.popleft()
        if len(self._sweep_history) >= 2:
            span = max(now - self._sweep_history[0][0], 0.5)
        else:
            span = max(self.config.poll_interval_seconds, 0.5)
        total_items = sum(c for _, c in self._sweep_history)
        checks_per_sec = total_items / span
        sweeps_per_sec = len(self._sweep_history) / span
        return checks_per_sec, sweeps_per_sec

    def _update_status_line(self, checks_per_sec: float, sweeps_per_sec: float, *, force: bool = False) -> None:
        now = time.monotonic()
        mode_tag = "DRY RUN" if self.config.dry_run else "LIVE"
        if self.client.is_challenge_paused():
            rem = int(self.client.challenge_remaining_seconds())
            status_line = (
                f"[{mode_tag} | PAUSED {rem}s] Challenge/BlockSession: {self.client.challenge_reason}"
            )
            _set_console_title(f"Roblox Sniper — {status_line}")
            if force or (now - self._last_status_print) >= self.config.status_print_interval_seconds:
                self._last_status_print = now
                log.warning(status_line)
            return

        active_targets = sum(1 for t in self.targets.values() if t.liquid_ok)
        warming = sum(1 for t in self.targets.values() if t.asset_id not in self._liquidity_cache)
        warm_note = f" (warming {warming})" if warming > 0 else ""
        bal_str = f"{self.client.robux_balance:,} R$" if self.client.robux_balance is not None else "unknown"
        status_line = (
            f"[{mode_tag}] Reserve: {self.config.min_robux_reserve:,} R$ | "
            f"Max/Snipe: {self.config.max_price_per_snipe:,} R$ | "
            f"Bal: {bal_str} | Targets: {active_targets}/{len(self.targets)}{warm_note} | "
            f"Checks/sec: {checks_per_sec:.1f} ({sweeps_per_sec:.2f} sweeps/s) | "
            f"Last: {self._last_poll_ms:.0f} ms"
        )
        _set_console_title(f"Roblox Sniper — {status_line}")
        if force or (now - self._last_status_print) >= self.config.status_print_interval_seconds:
            self._last_status_print = now
            log.info(status_line)

    async def poll_loop(self, stop_event: asyncio.Event) -> None:
        if not self.targets:
            await self.refresh_targets()

        log.info(
            "Starting sniper loop | mode=%s | targets=%d | batches=%d | reserve=%d R$ | "
            "max/snipe=%d R$ | session_cap=%d R$ | discount=%.0f%% (lower-demand=%.0f%%)",
            "DRY RUN" if self.config.dry_run else "LIVE",
            len(self.targets),
            len(self._chunk_target_ids()),
            self.config.min_robux_reserve,
            self.config.max_price_per_snipe,
            self.config.max_spend_per_session,
            self.config.min_discount_pct * 100.0,
            self.config.lower_demand_discount_pct * 100.0,
        )

        while not stop_event.is_set():
            if self.session_spent >= self.config.max_spend_per_session:
                log.warning(
                    "Session spend cap (%d R$) reached. Stopping monitor.",
                    self.config.max_spend_per_session,
                )
                stop_event.set()
                break

            if self.client.is_challenge_paused():
                self._update_status_line(0.0, 0.0)
                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=5.0)
                    break
                except asyncio.TimeoutError:
                    continue

            chunks = self._chunk_target_ids()
            if not chunks:
                log.warning("No eligible targets in allowlist; retrying in 10s.")
                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=10.0)
                    break
                except asyncio.TimeoutError:
                    continue

            sweep_items = 0
            sweep_start = time.perf_counter()
            for idx, chunk in enumerate(chunks):
                if stop_event.is_set() or self.client.is_challenge_paused():
                    break
                polled_count = await self._poll_batch(chunk, batch_index=idx + 1, total_batches=len(chunks))
                sweep_items += polled_count
                if idx < len(chunks) - 1 and self.config.batch_stagger_seconds > 0:
                    await asyncio.sleep(self.config.batch_stagger_seconds)

            sweep_ms = (time.perf_counter() - sweep_start) * 1000
            if sweep_items > 0:
                cps, sps = self._record_sweep_metrics(sweep_items, sweep_ms)
                self._update_status_line(cps, sps)

            try:
                await asyncio.wait_for(stop_event.wait(), timeout=self.config.poll_interval_seconds)
            except asyncio.TimeoutError:
                pass

    async def _poll_batch(self, asset_ids: list[int], batch_index: int, total_batches: int) -> int:
        detect_t0 = time.perf_counter()
        payload = {"items": [{"itemType": "Asset", "id": aid} for aid in asset_ids]}
        try:
            resp = await self.client.roblox_request(
                "POST",
                CATALOG_DETAILS_URL,
                json_body=payload,
                require_csrf=True,
                retry_disconnect=True,
            )
        except Exception as exc:
            err_msg = str(exc) or f"exceeded {self.config.request_timeout_seconds:.1f}s timeout"
            log.warning(
                "Batch %d/%d request error (%s): %s",
                batch_index,
                total_batches,
                type(exc).__name__,
                err_msg,
            )
            return 0

        if resp.status != 200 or not isinstance(resp.data, dict):
            if not self.client.is_challenge_paused():
                log.warning(
                    "Batch %d/%d returned HTTP %d [%0.1f ms]",
                    batch_index,
                    total_batches,
                    resp.status,
                    resp.elapsed_ms,
                )
            return 0

        items: list[dict[str, Any]] = resp.data.get("data", [])
        now = time.monotonic()

        for item in items:
            asset_id = item.get("id")
            target = self.targets.get(asset_id)
            if not target or not target.liquid_ok:
                continue

            # Fail-closed defense in depth on assetType
            asset_type = item.get("assetType")
            if (
                asset_type is None
                or asset_type in BANNED_ASSET_TYPES
                or asset_type not in ALLOWED_CLASSIC_ASSET_TYPES
            ):
                continue

            lowest_price = item.get("lowestPrice") or item.get("lowestResalePrice")
            collectible_item_id = item.get("collectibleItemId") or target.collectible_item_id

            if not lowest_price or lowest_price <= 0 or not collectible_item_id:
                continue

            lowest_price = int(lowest_price)

            # Clear cooldown once expired or once the old listing sells and price rises
            cooldown = self._price_cooldowns.get(asset_id)
            if cooldown:
                cooled_price, expires_at = cooldown
                if now >= expires_at or lowest_price > cooled_price:
                    self._price_cooldowns.pop(asset_id, None)
                    cooldown = None

            if lowest_price <= target.max_buy_price and asset_id not in self._in_flight:
                if now < self._reseller_backoff_until or self.client.is_challenge_paused():
                    continue

                if cooldown and lowest_price >= cooldown[0]:
                    continue

                # NON-NEGOTIABLE reserve floor & max price per snipe check (O(1), zero I/O)
                can_buy, reason = can_afford_with_reserve(
                    item_price=lowest_price,
                    current_balance=self.client.robux_balance,
                    min_robux_reserve=self.config.min_robux_reserve,
                    max_price_per_snipe=self.config.max_price_per_snipe,
                    session_spent=self.session_spent,
                    max_spend_per_session=self.config.max_spend_per_session,
                    dry_run=self.config.dry_run,
                )
                if not can_buy:
                    log.info("Skipping %s at %d R$: %s", target.name, lowest_price, reason)
                    self._set_price_cooldown(asset_id, lowest_price, 60.0)
                    continue

                self._in_flight.add(asset_id)
                asyncio.create_task(
                    self._execute_snipe(
                        target,
                        str(collectible_item_id),
                        lowest_price,
                        detect_t0=detect_t0,
                    )
                )

        return len(items)

    async def _execute_snipe(
        self,
        target: TargetItem,
        collectible_item_id: str,
        spotted_price: int,
        *,
        detect_t0: float | None = None,
    ) -> None:
        """
        HOT BUY PATH — ZERO slow API calls (no resale-data, no Rolimons, no catalog checks).
        Only fetches live /resellers over the pre-warmed TLS socket and fires /purchase-resale.
        """
        flow_start = detect_t0 if detect_t0 is not None else time.perf_counter()
        try:
            reseller_url = RESELLERS_URL_TMPL.format(collectible_item_id=collectible_item_id)
            async with self._reseller_sem:
                if time.monotonic() < self._reseller_backoff_until or self.client.is_challenge_paused():
                    return
                res_resp = await self.client.roblox_request(
                    "GET",
                    reseller_url,
                    require_csrf=False,
                    retry_429=False,
                    retry_disconnect=True,
                )

            if self.client.is_challenge_paused():
                return

            if res_resp.status == 429:
                self._trigger_reseller_backoff(res_resp.headers, f"resellers for {target.name}")
                return

            if res_resp.status != 200 or not isinstance(res_resp.data, dict):
                log.warning(
                    "Reseller fetch failed for %s (%d): HTTP %d [%0.1f ms]",
                    target.name,
                    target.asset_id,
                    res_resp.status,
                    res_resp.elapsed_ms,
                )
                return

            self._reseller_429_streak = 0

            listings = res_resp.data.get("data", [])
            if not listings:
                log.info("No active resellers left for %s [%0.1f ms]", target.name, res_resp.elapsed_ms)
                self._set_price_cooldown(target.asset_id, spotted_price, 20.0)
                return

            cheapest = min(listings, key=lambda x: x.get("price", float("inf")))
            exact_price = int(cheapest["price"])
            seller = cheapest.get("seller") or {}
            seller_id = int(seller["sellerId"])
            seller_type = str(seller.get("sellerType", "User"))
            collectible_product_id = str(cheapest["collectibleProductId"])
            collectible_instance_id = str(cheapest["collectibleItemInstanceId"])

            # Never try to buy our own listing
            if self.client.user_id is not None and seller_id == self.client.user_id:
                self._set_price_cooldown(target.asset_id, spotted_price, 60.0)
                return

            # Re-verify exact price against pre-computed threshold
            if exact_price > target.max_buy_price:
                log.info(
                    "Deal gone for %s: spotted %d R$, cheapest reseller now %d R$ [%0.1f ms]",
                    target.name,
                    spotted_price,
                    exact_price,
                    res_resp.elapsed_ms,
                )
                self._set_price_cooldown(target.asset_id, spotted_price, 20.0)
                return

            listing_key = (target.asset_id, collectible_instance_id, exact_price)
            if listing_key in self._seen_listings:
                self._set_price_cooldown(target.asset_id, spotted_price, 300.0)
                return
            self._seen_listings.add(listing_key)

            discount_pct = (1.0 - (exact_price / target.clean_baseline)) * 100.0
            val_str = f"{target.value:,} R$" if target.value > 0 else "Unvalued"
            rap_str = f"{target.rap:,} R$"
            vol_note = f" | 7d_sales={target.vol_7d}" if target.vol_7d is not None else ""

            # Dry-run / Alert branch (NEVER calls purchase endpoint)
            if self.config.dry_run:
                self._deals_spotted += 1
                self._set_price_cooldown(target.asset_id, spotted_price, 300.0)
                detect_ms = (time.perf_counter() - flow_start) * 1000
                summary = (
                    f"[DRY RUN] WOULD SNIPE {target.name} ({target.asset_id}) | "
                    f"listed={exact_price:,} R$ | value={val_str} | rap={rap_str} | "
                    f"clean_base={target.clean_baseline:,} R$ (-{discount_pct:.1f}%){vol_note} | "
                    f"detect_latency={detect_ms:.1f} ms | seller={seller_id} | "
                    f"https://www.roblox.com/catalog/{target.asset_id}"
                )
                log.info("=" * 78)
                log.info(summary)
                log.info("=" * 78)
                self._record_deal(summary)
                asyncio.create_task(
                    self.notifier.send_alert(
                        title="Deal Spotted (DRY RUN)",
                        asset_id=target.asset_id,
                        item_name=target.name,
                        price=exact_price,
                        baseline=target.clean_baseline,
                        rolimons_value=target.value,
                        rap=target.rap,
                        discount_pct=discount_pct,
                        latency_ms=detect_ms,
                        status_note=f"Dry run active — purchase endpoint NOT called. Seller `{seller_id}`{vol_note}.",
                        color=0x3498DB,
                    )
                )
                return

            # Atomically verify NON-NEGOTIABLE reserve floor & reserve spend before POST
            balance_reserved = False
            async with self._spend_lock:
                can_buy, reason = can_afford_with_reserve(
                    item_price=exact_price,
                    current_balance=self.client.robux_balance,
                    min_robux_reserve=self.config.min_robux_reserve,
                    max_price_per_snipe=self.config.max_price_per_snipe,
                    session_spent=self.session_spent,
                    max_spend_per_session=self.config.max_spend_per_session,
                    dry_run=False,
                )
                if not can_buy:
                    log.warning("ABORTED LIVE BUY for %s (%d R$): %s", target.name, exact_price, reason)
                    self._set_price_cooldown(target.asset_id, spotted_price, 60.0)
                    return
                self.session_spent += exact_price
                if self.client.robux_balance is not None:
                    self.client.robux_balance -= exact_price
                    balance_reserved = True

            # Execute collectibles resale purchase with strict price & seller guards
            purchase_url = PURCHASE_URL_TMPL.format(collectible_item_id=collectible_item_id)
            buy_payload = {
                "collectibleItemId": collectible_item_id,
                "collectibleProductId": collectible_product_id,
                "collectibleItemInstanceId": collectible_instance_id,
                "expectedCurrency": 1,
                "expectedPrice": exact_price,
                "expectedPurchaserId": str(self.client.user_id),
                "expectedPurchaserType": "User",
                "expectedSellerId": seller_id,
                "expectedSellerType": seller_type,
                "idempotencyKey": str(uuid.uuid4()),
            }
            try:
                buy_resp = await self.client.roblox_request(
                    "POST",
                    purchase_url,
                    json_body=buy_payload,
                    require_csrf=True,
                    retry_429=False,
                )
            except Exception:
                async with self._spend_lock:
                    self.session_spent -= exact_price
                    if balance_reserved and self.client.robux_balance is not None:
                        self.client.robux_balance += exact_price
                raise

            total_ms = (time.perf_counter() - flow_start) * 1000
            purchased = (
                buy_resp.status == 200
                and isinstance(buy_resp.data, dict)
                and (
                    buy_resp.data.get("purchased") is True
                    or str(buy_resp.data.get("purchaseResult", "")).lower() == "success"
                )
            )

            if purchased:
                self._deals_bought += 1
                self._set_price_cooldown(target.asset_id, spotted_price, 3.0)
                asyncio.create_task(self.client.get_robux_balance())
                self._play_buy_chime()
                summary = (
                    f"[PURCHASED] {target.name} ({target.asset_id}) | "
                    f"listed={exact_price:,} R$ | value={val_str} | rap={rap_str} | "
                    f"clean_base={target.clean_baseline:,} R$ (-{discount_pct:.1f}%){vol_note} | "
                    f"total={total_ms:.1f} ms | spent={self.session_spent:,}/{self.config.max_spend_per_session:,} R$ | "
                    f"https://www.roblox.com/catalog/{target.asset_id}"
                )
                log.info(summary)
                self._record_deal(summary)
                asyncio.create_task(
                    self.notifier.send_alert(
                        title="Limited Purchased!",
                        asset_id=target.asset_id,
                        item_name=target.name,
                        price=exact_price,
                        baseline=target.clean_baseline,
                        rolimons_value=target.value,
                        rap=target.rap,
                        discount_pct=discount_pct,
                        latency_ms=total_ms,
                        status_note=f"Purchased from seller `{seller_id}` (Session spent: {self.session_spent:,} R$)",
                        color=0x2ECC71,
                    )
                )
            else:
                async with self._spend_lock:
                    self.session_spent -= exact_price
                    if balance_reserved and self.client.robux_balance is not None:
                        self.client.robux_balance += exact_price
                self._set_price_cooldown(target.asset_id, spotted_price, 15.0)

                reason = (
                    buy_resp.data.get("errorMessage")
                    or buy_resp.data.get("purchaseResult")
                    or buy_resp.data.get("reason")
                    or buy_resp.data.get("errorMsg")
                    if isinstance(buy_resp.data, dict)
                    else str(buy_resp.data)
                )
                summary = (
                    f"[MISSED] {target.name} ({target.asset_id}) at {exact_price:,} R$ — "
                    f"HTTP {buy_resp.status} ({reason}) | total={total_ms:.1f} ms"
                )
                log.warning(summary)
                self._record_deal(summary)
                asyncio.create_task(
                    self.notifier.send_alert(
                        title="Snipe Missed",
                        asset_id=target.asset_id,
                        item_name=target.name,
                        price=exact_price,
                        baseline=target.clean_baseline,
                        rolimons_value=target.value,
                        rap=target.rap,
                        discount_pct=discount_pct,
                        latency_ms=total_ms,
                        status_note=f"Failed (HTTP {buy_resp.status}): `{reason}`",
                        color=0xE74C3C,
                    )
                )
        except Exception as exc:
            log.exception(
                "Unhandled error while sniping %s (%d): %s: %s",
                target.name,
                target.asset_id,
                type(exc).__name__,
                exc,
            )
        finally:
            self._in_flight.discard(target.asset_id)
