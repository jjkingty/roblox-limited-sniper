import asyncio
import unittest

from client import RobloxClient, TimedResponse, detect_challenge_or_block
from config import SniperConfig
from rolimons import (
    TargetItem,
    compute_clean_baseline,
    compute_max_buy_price,
    filter_rolimons_candidates,
    is_eligible_classic_catalog_item,
)
from sniper import LimitedSniper, can_afford_with_reserve


class DummyNotifier:
    def __init__(self) -> None:
        self.alerts: list[dict] = []

    async def send_alert(self, **kwargs) -> None:
        self.alerts.append(kwargs)


class DummyClient:
    def __init__(self, *, user_id: int = 1001, balance: int | None = 13_500) -> None:
        self.user_id = user_id
        self.robux_balance = balance
        self.calls: list[tuple[str, str]] = []
        self.reseller_resp = TimedResponse(200, {"data": []}, 12.0, {})
        self.buy_resp = TimedResponse(200, {"purchased": True}, 15.0, {})
        self.catalog_items: list[dict] = []
        self._paused = False
        self.challenge_reason: str | None = None

    def is_challenge_paused(self) -> bool:
        return self._paused

    def challenge_remaining_seconds(self) -> float:
        return 300.0 if self._paused else 0.0

    async def get_robux_balance(self) -> int | None:
        return self.robux_balance

    async def roblox_request(self, method: str, url: str, **kwargs) -> TimedResponse:
        self.calls.append((method, url))
        if "catalog/items/details" in url:
            return TimedResponse(200, {"data": self.catalog_items}, 10.0, {})
        if "/resellers" in url:
            return self.reseller_resp
        if "/purchase-resale" in url:
            return self.buy_resp
        return TimedResponse(200, {}, 10.0, {})


class ReserveFloorAndCapsTests(unittest.TestCase):
    def test_reserve_floor_exact_boundary(self) -> None:
        # 13,500 - 6,500 = 7,000 >= 3,700 -> ALLOWED
        ok, _ = can_afford_with_reserve(
            item_price=6_500,
            current_balance=13_500,
            min_robux_reserve=3_700,
            max_price_per_snipe=6_500,
            session_spent=0,
            max_spend_per_session=13_500,
            dry_run=False,
        )
        self.assertTrue(ok)

        # 5,000 - 1,300 = 3,700 >= 3,700 -> ALLOWED (exact floor)
        ok, _ = can_afford_with_reserve(
            item_price=1_300,
            current_balance=5_000,
            min_robux_reserve=3_700,
            max_price_per_snipe=6_500,
            session_spent=0,
            max_spend_per_session=13_500,
            dry_run=False,
        )
        self.assertTrue(ok)

        # 5,000 - 1,301 = 3,699 < 3,700 -> BLOCKED
        ok, reason = can_afford_with_reserve(
            item_price=1_301,
            current_balance=5_000,
            min_robux_reserve=3_700,
            max_price_per_snipe=6_500,
            session_spent=0,
            max_spend_per_session=13_500,
            dry_run=False,
        )
        self.assertFalse(ok)
        self.assertIn("MIN_ROBUX_RESERVE", reason)

    def test_reserve_floor_fails_closed_when_balance_unknown_in_live_mode(self) -> None:
        ok, reason = can_afford_with_reserve(
            item_price=1_000,
            current_balance=None,
            min_robux_reserve=3_700,
            max_price_per_snipe=6_500,
            session_spent=0,
            max_spend_per_session=13_500,
            dry_run=False,
        )
        self.assertFalse(ok)
        self.assertIn("fail closed", reason)

    def test_max_price_per_snipe_cap_enforced_in_live_and_dry_run(self) -> None:
        for dry_run in (False, True):
            ok, reason = can_afford_with_reserve(
                item_price=6_501,
                current_balance=20_000,
                min_robux_reserve=3_700,
                max_price_per_snipe=6_500,
                session_spent=0,
                max_spend_per_session=13_500,
                dry_run=dry_run,
            )
            self.assertFalse(ok)
            self.assertIn("MAX_PRICE_PER_SNIPE", reason)


class AllowlistFilterTests(unittest.TestCase):
    def test_classic_vs_ugc_and_face_and_unknown_asset_type(self) -> None:
        # Valid Classic Hat (Roblox creatorTargetId=1, AssetTypeId=8, Limited)
        ok, _ = is_eligible_classic_catalog_item({
            "id": 1048037,
            "creatorTargetId": 1,
            "creatorType": "User",
            "assetType": 8,
            "itemRestrictions": ["Limited"],
        })
        self.assertTrue(ok)

        # UGC Limited (creatorTargetId != 1) -> REJECTED
        ok, reason = is_eligible_classic_catalog_item({
            "id": 99999999,
            "creatorTargetId": 1234567,
            "creatorType": "User",
            "assetType": 8,
            "itemRestrictions": ["Collectible"],
        })
        self.assertFalse(ok)
        self.assertEqual(reason, "ugc_or_non_roblox_creator")

        # Roblox-created Event Collectible without Limited/LimitedUnique -> REJECTED
        ok, reason = is_eligible_classic_catalog_item({
            "id": 88888888,
            "creatorTargetId": 1,
            "creatorType": "User",
            "assetType": 8,
            "itemRestrictions": ["Collectible"],
        })
        self.assertFalse(ok)
        self.assertEqual(reason, "not_classic_limited")

        # Classic Face (AssetTypeId=18) -> REJECTED
        ok, reason = is_eligible_classic_catalog_item({
            "id": 494291269,
            "creatorTargetId": 1,
            "creatorType": "User",
            "assetType": 18,
            "itemRestrictions": ["Limited"],
        })
        self.assertFalse(ok)
        self.assertIn("banned_face", reason)

        # DynamicHead (AssetTypeId=79) -> REJECTED
        ok, reason = is_eligible_classic_catalog_item({
            "id": 77777777,
            "creatorTargetId": 1,
            "creatorType": "User",
            "assetType": 79,
            "itemRestrictions": ["LimitedUnique"],
        })
        self.assertFalse(ok)
        self.assertIn("banned_face", reason)

        # Unknown / Missing AssetTypeId -> FAIL CLOSED
        for bad_type in (None, 999, 19):
            ok, _ = is_eligible_classic_catalog_item({
                "id": 66666666,
                "creatorTargetId": 1,
                "creatorType": "User",
                "assetType": bad_type,
                "itemRestrictions": ["Limited"],
            })
            self.assertFalse(ok)

    def test_projected_and_low_demand_excluded_from_rolimons_candidates(self) -> None:
        cfg = SniperConfig(
            roblosecurity="dummy",
            min_demand=2,
            min_discount_pct=0.25,
            lower_demand_discount_pct=0.30,
            max_price_per_snipe=6_500,
            include_liquid_unvalued=False,
        )
        raw = {
            # Eligible High-demand classic
            "1048037": ["Bighead", "BH", 4400, 4500, 4500, 3, 2, -1, -1, -1],
            # Eligible Normal-demand classic
            "9254254": ["Rubber Duckie", "Duckie", 9000, 10000, 10000, 2, 2, -1, -1, -1],
            # Explicitly excluded item (Friendly Fedora) -> MUST BE EXCLUDED
            "241542424": ["Friendly Fedora", "", 5500, 6000, 6000, 2, 2, -1, -1, -1],
            # Projected item -> MUST BE EXCLUDED
            "111111": ["Projected Trap", "", 5000, -1, 5000, 3, 2, 1, -1, -1],
            # Low demand (1 < 2) -> MUST BE EXCLUDED
            "222222": ["Low Demand Hat", "", 4000, 4000, 4000, 1, 2, -1, -1, -1],
            # Unassigned demand (-1 < 2) -> MUST BE EXCLUDED when include_liquid_unvalued=False
            "333333": ["Random RAP Hat", "", 3000, -1, 3000, -1, -1, -1, -1, -1],
        }
        cands, stats = filter_rolimons_candidates(raw, cfg)
        self.assertIn(1048037, cands)
        self.assertIn(9254254, cands)
        self.assertNotIn(241542424, cands)
        self.assertNotIn(111111, cands)
        self.assertNotIn(222222, cands)
        self.assertNotIn(333333, cands)
        self.assertEqual(stats["excluded"], 1)
        self.assertEqual(stats["projected"], 1)
        self.assertEqual(stats["demand"], 2)

    def test_include_liquid_unvalued_filters_junk_names_but_keeps_clean_wearables(self) -> None:
        cfg = SniperConfig(
            roblosecurity="dummy",
            min_demand=2,
            min_discount_pct=0.18,
            lower_demand_discount_pct=0.22,
            max_price_per_snipe=6_500,
            include_liquid_unvalued=True,
            min_baseline_value=1_000,
            max_unvalued_baseline=9_500,
        )
        raw = {
            "20573078": ["Shaggy", "", 1580, -1, 1580, -1, -1, -1, -1, -1],
            "904518348": ["Noob Assist: S'mores Snacker", "", 1259, -1, 1259, -1, -1, -1, -1, -1],
            "9990001": ["Faberge Egg of Testing", "", 2500, -1, 2500, -1, -1, -1, -1, -1],
        }
        cands, stats = filter_rolimons_candidates(raw, cfg)
        self.assertIn(20573078, cands)
        self.assertNotIn(904518348, cands)
        self.assertNotIn(9990001, cands)
        self.assertEqual(stats["junk"], 2)


class MaxBuyPriceMathTests(unittest.TestCase):
    def test_anti_rap_spike_and_tiered_discounts(self) -> None:
        # 1. Valued item with fake RAP spike (value=4500, rap=9000, demand=3 -> 25% off min(4500, 9000))
        base, max_buy, disc = compute_max_buy_price(
            rap=9_000,
            value=4_500,
            demand=3,
            min_discount_pct=0.25,
            lower_demand_discount_pct=0.30,
            max_price_per_snipe=6_500,
        )
        self.assertEqual(base, 4_500)
        self.assertEqual(disc, 0.25)
        self.assertEqual(max_buy, int(4_500 * 0.75))

        # 2. Valued item where clean 7d median is lower than BOTH value and RAP -> uses lowest!
        base, max_buy, disc = compute_max_buy_price(
            rap=5_200,
            value=6_000,
            median_7d=4_800,
            demand=2,  # Lower demand (Normal=2) -> 30% off!
            min_discount_pct=0.25,
            lower_demand_discount_pct=0.30,
            max_price_per_snipe=6_500,
        )
        self.assertEqual(base, 4_800)
        self.assertEqual(disc, 0.30)
        self.assertEqual(max_buy, int(4_800 * 0.70))

        # 3. High-value item capped at MAX_PRICE_PER_SNIPE=6,500
        base, max_buy, _ = compute_max_buy_price(
            rap=11_500,
            value=12_000,
            demand=4,
            min_discount_pct=0.25,
            lower_demand_discount_pct=0.30,
            max_price_per_snipe=6_500,
        )
        self.assertEqual(base, 11_500)
        self.assertEqual(max_buy, 6_500)

        # 4. Unvalued item with fake RAP spike guarded by 7d median
        self.assertEqual(compute_clean_baseline(rap=5_000, value=0, median_7d=2_000), 2_000)


class ChallengeAndDryRunTests(unittest.TestCase):
    def test_detect_blocksession_and_challenge_headers(self) -> None:
        # Routine CSRF 403 -> NOT a challenge
        self.assertIsNone(
            detect_challenge_or_block(403, {"x-csrf-token": "abc"}, {"message": "Token Validation Failed"})
        )
        # rblx-challenge-id header -> PAUSE
        self.assertIsNotNone(
            detect_challenge_or_block(403, {"rblx-challenge-id": "xyz", "rblx-challenge-type": "captcha"}, {})
        )
        # blocksession in body -> PAUSE
        self.assertIsNotNone(
            detect_challenge_or_block(403, {"x-csrf-token": "abc"}, {"errors": [{"message": "BlockSession"}]})
        )
        # 401 Unauthorized -> PAUSE
        self.assertIsNotNone(detect_challenge_or_block(401, {}, {"message": "Unauthorized"}))

    def test_dry_run_logs_and_never_calls_purchase_endpoint(self) -> None:
        async def run_case() -> None:
            cfg = SniperConfig(
                roblosecurity="dummy",
                dry_run=True,
                min_robux_reserve=3_700,
                max_price_per_snipe=6_500,
                max_spend_per_session=13_500,
            )
            cli = DummyClient(balance=28)
            notifier = DummyNotifier()
            sniper = LimitedSniper(cli, cfg, notifier)
            sniper._record_deal = lambda line: None  # type: ignore[method-assign]
            sniper.targets = {
                1048037: TargetItem(
                    asset_id=1048037,
                    name="Bighead",
                    asset_type=8,
                    collectible_item_id="cid-bighead",
                    rap=4_400,
                    value=4_500,
                    median_7d=4_400,
                    vol_7d=95,
                    clean_baseline=4_400,
                    max_buy_price=3_300,
                    applied_discount_pct=0.25,
                    demand=3,
                    projected=False,
                    liquid_ok=True,
                )
            }
            cli.catalog_items = [
                {"id": 1048037, "assetType": 8, "lowestPrice": 3_000, "collectibleItemId": "cid-bighead"}
            ]
            cli.reseller_resp = TimedResponse(
                200,
                {
                    "data": [
                        {
                            "price": 3_000,
                            "seller": {"sellerId": 99999, "sellerType": "User"},
                            "collectibleProductId": "prod-1",
                            "collectibleItemInstanceId": "inst-1",
                        }
                    ]
                },
                14.0,
                {},
            )

            await sniper._poll_batch([1048037], 1, 1)
            await asyncio.sleep(0.05)

            # Confirm ZERO purchase-resale and ZERO resale-data calls happened on the hot path!
            self.assertFalse(any("purchase-resale" in u for _, u in cli.calls))
            self.assertFalse(any("resale-data" in u for _, u in cli.calls))
            self.assertTrue(any("/resellers" in u for _, u in cli.calls))
            self.assertEqual(len(notifier.alerts), 1)
            self.assertEqual(notifier.alerts[0]["rolimons_value"], 4_500)
            self.assertEqual(notifier.alerts[0]["rap"], 4_400)

        asyncio.run(run_case())

    def test_live_buy_blocked_by_reserve_floor(self) -> None:
        async def run_case() -> None:
            cfg = SniperConfig(
                roblosecurity="dummy",
                dry_run=False,
                min_robux_reserve=3_700,
                max_price_per_snipe=6_500,
                max_spend_per_session=13_500,
                alert_sound_on_buy=False,
            )
            # Balance is 6,000, item is 2,500 -> 6,000 - 2,500 = 3,500 < 3,700 -> MUST NOT BUY!
            cli = DummyClient(balance=6_000)
            notifier = DummyNotifier()
            sniper = LimitedSniper(cli, cfg, notifier)
            sniper._record_deal = lambda line: None  # type: ignore[method-assign]
            sniper.targets = {
                1048037: TargetItem(
                    asset_id=1048037,
                    name="Bighead",
                    asset_type=8,
                    collectible_item_id="cid-bighead",
                    rap=4_400,
                    value=4_500,
                    median_7d=4_400,
                    vol_7d=95,
                    clean_baseline=4_400,
                    max_buy_price=3_300,
                    applied_discount_pct=0.25,
                    demand=3,
                    projected=False,
                    liquid_ok=True,
                )
            }
            cli.catalog_items = [
                {"id": 1048037, "assetType": 8, "lowestPrice": 2_500, "collectibleItemId": "cid-bighead"}
            ]
            await sniper._poll_batch([1048037], 1, 1)
            await asyncio.sleep(0.05)
            self.assertFalse(any("purchase-resale" in u for _, u in cli.calls))
            self.assertEqual(cli.robux_balance, 6_000)

        asyncio.run(run_case())


if __name__ == "__main__":
    unittest.main()
