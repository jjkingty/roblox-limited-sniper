import asyncio
import logging
from dataclasses import dataclass
from typing import Any

from client import RobloxClient
from config import SniperConfig

log = logging.getLogger("sniper.rolimons")

ROLIMONS_ITEM_DETAILS_URL = "https://api.rolimons.com/items/v1/itemdetails"
CATALOG_DETAILS_URL = "https://catalog.roblox.com/v1/catalog/items/details"

ROBLOX_OFFICIAL_CREATOR_ID = 1
BANNED_ASSET_TYPES = frozenset({18, 79})  # 18 = Classic Face, 79 = DynamicHead
# Strict allowlist of non-face Classic Roblox wearable accessory AssetTypeIds (fail closed on unknown/gear/face)
ALLOWED_CLASSIC_ASSET_TYPES = frozenset({8, 41, 42, 43, 44, 45, 46, 47})
CLASSIC_LIMITED_RESTRICTIONS = frozenset({"Limited", "LimitedUnique"})
# Filter low-desirability promo/filler items from unvalued classic candidates (never applied to valued demand>=2)
JUNK_UNVALUED_KEYWORDS = (
    "egg",
    "noob assist",
    "noob attack",
    "chicken",
    "gucci",
    "nike",
    "vans",
    "nfl",
    "nba",
    "chipotle",
    "nerf",
)

DEMAND_LABELS = {
    -1: "Unassigned",
    0: "Terrible",
    1: "Low",
    2: "Normal",
    3: "High",
    4: "Amazing",
}


@dataclass(frozen=True)
class TargetItem:
    asset_id: int
    name: str
    asset_type: int
    collectible_item_id: str
    rap: int
    value: int
    median_7d: int | None
    vol_7d: int | None
    clean_baseline: int
    max_buy_price: int
    applied_discount_pct: float
    demand: int
    projected: bool
    favorite_count: int = 0
    liquid_ok: bool = True

    @property
    def baseline_price(self) -> int:
        return self.clean_baseline


def compute_clean_baseline(
    rap: int,
    value: int,
    median_7d: int | None = None,
) -> int:
    """
    Spike-resistant baseline:
      clean_rap_or_median = min(rap, median_7d) over positive values
      if Rolimon's value is assigned (>0): min(value, clean_rap_or_median)
      else: clean_rap_or_median
    """
    rap_candidates = [p for p in (rap, median_7d) if p is not None and p > 0]
    clean_rap_or_median = min(rap_candidates) if rap_candidates else 0
    if value > 0 and clean_rap_or_median > 0:
        return min(value, clean_rap_or_median)
    if value > 0:
        return value
    return clean_rap_or_median


def compute_max_buy_price(
    *,
    rap: int,
    value: int,
    demand: int,
    min_discount_pct: float,
    lower_demand_discount_pct: float,
    max_price_per_snipe: int,
    median_7d: int | None = None,
) -> tuple[int, int, float]:
    """
    Pre-calculates (clean_baseline, max_buy_price, applied_discount_pct).
    High/Amazing demand (>=3) uses min_discount_pct (default 0.18).
    Normal/unvalued lower-demand items (<3) use lower_demand_discount_pct (default 0.22).
    """
    clean_baseline = compute_clean_baseline(rap, value, median_7d)
    if clean_baseline <= 0:
        return 0, 0, 0.0
    discount = min_discount_pct if demand >= 3 else lower_demand_discount_pct
    raw_max = int(clean_baseline * (1.0 - discount))
    return clean_baseline, min(raw_max, max_price_per_snipe), discount


def is_eligible_classic_catalog_item(item: dict[str, Any]) -> tuple[bool, str]:
    """
    Strictly validates Roblox catalog item metadata (FAIL CLOSED):
    - Classic Roblox-created Limiteds ONLY (creatorTargetId == 1, creatorType == 'User', Limited/LimitedUnique)
    - Strict Face Ban (AssetTypeId 18 / 79) and fail-closed on missing or unknown AssetTypeId
    """
    creator_id = item.get("creatorTargetId")
    creator_type = item.get("creatorType")
    if creator_id != ROBLOX_OFFICIAL_CREATOR_ID or creator_type != "User":
        return False, "ugc_or_non_roblox_creator"

    restrictions = set(item.get("itemRestrictions") or [])
    if not (restrictions & CLASSIC_LIMITED_RESTRICTIONS):
        return False, "not_classic_limited"

    asset_type = item.get("assetType")
    if asset_type is None or not isinstance(asset_type, int):
        return False, "unknown_asset_type"
    if asset_type in BANNED_ASSET_TYPES:
        return False, f"banned_face_type_{asset_type}"
    if asset_type not in ALLOWED_CLASSIC_ASSET_TYPES:
        return False, f"disallowed_asset_type_{asset_type}"

    return True, "ok"


def _is_junk_unvalued_name(name: str) -> bool:
    lowered = name.lower()
    return any(kw in lowered for kw in JUNK_UNVALUED_KEYWORDS)


def filter_rolimons_candidates(
    raw_items: dict[str, list[Any]],
    config: SniperConfig,
    liquidity_snapshot: dict[int, tuple[int, int]] | None = None,
) -> tuple[dict[int, dict[str, Any]], dict[str, int]]:
    """
    Pure Rolimon's pre-filter (zero network calls):
    - Excludes projected items and explicitly excluded IDs.
    - Tier 1: All valued classics meeting demand >= config.min_demand within [min_baseline_value, max_baseline_value].
    - Tier 2 (if include_liquid_unvalued=True): Clean unvalued classics (demand == -1) within
      [min_baseline_value, max_unvalued_baseline], later ranked by Roblox favoriteCount & verified 7d volume.
    """
    excluded_set = set(config.excluded_asset_ids)
    candidates: dict[int, dict[str, Any]] = {}
    stats = {"projected": 0, "demand": 0, "range": 0, "excluded": 0, "junk": 0}

    for asset_id_str, meta in raw_items.items():
        asset_id = int(asset_id_str)
        if asset_id in excluded_set:
            stats["excluded"] += 1
            continue

        # Rolimon's array schema:
        # [0]name, [1]acronym, [2]rap, [3]value, [4]default_value,
        # [5]demand, [6]trend, [7]projected, [8]hyped, [9]rare
        name = str(meta[0])
        rap = int(meta[2]) if meta[2] and meta[2] > 0 else 0
        value = int(meta[3]) if meta[3] and meta[3] > 0 else 0
        demand = int(meta[5])
        projected = int(meta[7]) == 1

        if config.skip_projected and projected:
            stats["projected"] += 1
            continue

        meets_demand = demand >= config.min_demand
        is_unvalued_candidate = config.include_liquid_unvalued and demand == -1
        if not meets_demand and not is_unvalued_candidate:
            stats["demand"] += 1
            continue

        if is_unvalued_candidate and _is_junk_unvalued_name(name):
            stats["junk"] += 1
            continue

        snap = liquidity_snapshot.get(asset_id) if liquidity_snapshot else None
        median_7d = snap[1] if snap else None
        vol_7d = snap[0] if snap else None

        clean_baseline, max_buy_price, applied_discount = compute_max_buy_price(
            rap=rap,
            value=value,
            demand=demand,
            min_discount_pct=config.min_discount_pct,
            lower_demand_discount_pct=config.lower_demand_discount_pct,
            max_price_per_snipe=config.max_price_per_snipe,
            median_7d=median_7d,
        )
        if clean_baseline <= 0 or max_buy_price <= 0:
            stats["range"] += 1
            continue
        if config.min_baseline_value is not None and clean_baseline < config.min_baseline_value:
            stats["range"] += 1
            continue
        if meets_demand:
            if config.max_baseline_value is not None and clean_baseline > config.max_baseline_value:
                stats["range"] += 1
                continue
        else:
            if clean_baseline > config.max_unvalued_baseline:
                stats["range"] += 1
                continue

        candidates[asset_id] = {
            "asset_id": asset_id,
            "name": name,
            "rap": rap,
            "value": value,
            "median_7d": median_7d,
            "vol_7d": vol_7d,
            "clean_baseline": clean_baseline,
            "max_buy_price": max_buy_price,
            "applied_discount_pct": applied_discount,
            "demand": demand,
            "projected": projected,
            "is_valued_tier": meets_demand,
        }

    return candidates, stats


async def fetch_classic_allowlist(
    client: RobloxClient,
    config: SniperConfig,
    *,
    liquidity_snapshot: dict[int, tuple[int, int]] | None = None,
    catalog_meta_cache: dict[int, dict[str, Any]] | None = None,
) -> dict[int, TargetItem]:
    """
    Builds the pre-computed in-memory Classic Limited allowlist:
    1. Fetches Rolimon's itemdetails and removes projected / low-demand / junk traps.
    2. Verifies candidates via Roblox catalog metadata (cached across 10m refreshes so
       steady-state rebuilds make 0 extra catalog calls) to strictly allow ONLY official
       Roblox-created Classic Limited non-face wearables (fail closed).
    3. Keeps ALL eligible valued classics (demand >= min_demand) + fills remaining slots
       up to config.max_targets with the highest-favorite classic unvalued wearables.
    """
    resp = await client.public_request("GET", ROLIMONS_ITEM_DETAILS_URL)
    if resp.status != 200 or not isinstance(resp.data, dict) or not resp.data.get("success"):
        raise RuntimeError(f"Rolimons API request failed (HTTP {resp.status})")

    raw_items: dict[str, list[Any]] = resp.data.get("items", {})
    candidates, roli_stats = filter_rolimons_candidates(raw_items, config, liquidity_snapshot)

    if not candidates:
        log.warning("No Rolimons candidates matched current filters.")
        return {}

    meta_cache = catalog_meta_cache if catalog_meta_cache is not None else {}
    missing_ids = [aid for aid in candidates if aid not in meta_cache]

    for i in range(0, len(missing_ids), config.batch_size):
        if client.is_challenge_paused():
            raise RuntimeError(f"Catalog verification halted: {client.challenge_reason}")

        chunk = missing_ids[i : i + config.batch_size]
        payload = {"items": [{"itemType": "Asset", "id": aid} for aid in chunk]}
        cat_resp = await client.roblox_request(
            "POST",
            CATALOG_DETAILS_URL,
            json_body=payload,
            require_csrf=True,
            retry_disconnect=True,
        )
        if cat_resp.status != 200 or not isinstance(cat_resp.data, dict):
            raise RuntimeError(f"Catalog allowlist verification failed (HTTP {cat_resp.status})")

        returned_map = {it["id"]: it for it in cat_resp.data.get("data", []) if "id" in it}
        for aid in chunk:
            it = returned_map.get(aid)
            if not it:
                meta_cache[aid] = {"eligible": False, "reason": "missing_from_catalog"}
                continue
            ok, reason = is_eligible_classic_catalog_item(it)
            meta_cache[aid] = {
                "eligible": ok,
                "reason": reason,
                "assetType": int(it["assetType"]) if ok else None,
                "collectibleItemId": str(it.get("collectibleItemId") or ""),
                "favoriteCount": int(it.get("favoriteCount") or 0),
            }

        if i + config.batch_size < len(missing_ids):
            await asyncio.sleep(0.45)

    valued_targets: list[TargetItem] = []
    unvalued_targets: list[TargetItem] = []
    rejected_catalog: dict[str, int] = {}

    for aid, cand in candidates.items():
        meta = meta_cache.get(aid)
        if not meta or not meta.get("eligible"):
            reason = meta["reason"] if meta else "missing_from_catalog"
            rejected_catalog[reason] = rejected_catalog.get(reason, 0) + 1
            continue

        favs = int(meta.get("favoriteCount") or 0)
        vol_7d = cand["vol_7d"]
        is_valued_tier = cand["is_valued_tier"]

        if not is_valued_tier and favs < config.min_unvalued_favorites:
            rejected_catalog["low_favorites"] = rejected_catalog.get("low_favorites", 0) + 1
            continue

        # Valued classics (demand>=2) are immediately active; unvalued classics activate
        # as soon as background pre-warming verifies 7d sales >= min_sales_7d & 7d median.
        if vol_7d is None:
            liquid_ok = is_valued_tier
        else:
            liquid_ok = vol_7d >= config.min_sales_7d

        item_obj = TargetItem(
            asset_id=aid,
            name=cand["name"],
            asset_type=int(meta["assetType"]),
            collectible_item_id=str(meta["collectibleItemId"]),
            rap=cand["rap"],
            value=cand["value"],
            median_7d=cand["median_7d"],
            vol_7d=vol_7d,
            clean_baseline=cand["clean_baseline"],
            max_buy_price=cand["max_buy_price"],
            applied_discount_pct=cand["applied_discount_pct"],
            demand=cand["demand"],
            projected=False,
            favorite_count=favs,
            liquid_ok=liquid_ok,
        )
        if is_valued_tier:
            valued_targets.append(item_obj)
        else:
            unvalued_targets.append(item_obj)

    # Sort valued by demand desc then favorites desc; unvalued by favorites desc
    valued_targets.sort(key=lambda t: (t.demand, t.favorite_count), reverse=True)
    unvalued_targets.sort(key=lambda t: t.favorite_count, reverse=True)

    remaining_slots = max(0, config.max_targets - len(valued_targets))
    selected = valued_targets + unvalued_targets[:remaining_slots]
    targets = {t.asset_id: t for t in selected}

    log.info(
        "Built Classic Allowlist: %d targets (%d valued + %d top unvalued by favs) "
        "from %d Rolimons candidates (projected=%d, junk=%d, new_meta_fetched=%d) [%0.1f ms]",
        len(targets),
        len(valued_targets),
        min(len(unvalued_targets), remaining_slots),
        len(candidates),
        roli_stats["projected"],
        roli_stats["junk"],
        len(missing_ids),
        resp.elapsed_ms,
    )
    return targets
