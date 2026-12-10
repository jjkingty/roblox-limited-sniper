import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import unittest

import discord

from discord_hub.alert_bridge import (
    DealAlert,
    DealAlertRouter,
    PublicTarget,
    build_deal_embed,
    evaluate_catalog_item_for_alert,
)
from discord_hub.bot import LimitedHubBot, is_owner, process_expired_subscriptions
from discord_hub.config import (
    DiscordHubConfig,
    find_tier_by_id,
    get_purchasable_tiers,
    load_tiers_config,
)
from discord_hub.deals_tailer import (
    DealsLogTailer,
    build_jjs_settings_embed,
    build_jjs_snipe_embed,
    parse_deals_log_line,
)
from discord_hub.storage import HubStorage
from discord_hub.ui_views import (
    SAFE_ALLOWED_MENTIONS,
    build_lead_embed,
    build_pricing_embed,
    sanitize_text,
)


class DummyRole:
    def __init__(self, role_id: int, name: str) -> None:
        self.id = role_id
        self.name = name
        self.mention = f"<@&{role_id}>"


class DummyMember:
    def __init__(self, user_id: int, name: str, roles: list[DummyRole] | None = None) -> None:
        self.id = user_id
        self.name = name
        self.roles: list[DummyRole] = list(roles or [])
        self.removed_roles: list[DummyRole] = []

    async def remove_roles(self, *roles: DummyRole, reason: str | None = None) -> None:
        for role in roles:
            if role in self.roles:
                self.roles.remove(role)
            self.removed_roles.append(role)


class DummyChannel:
    def __init__(self, name: str) -> None:
        self.name = name
        self.sent: list[dict] = []

    async def send(self, content: str | None = None, *, embed: discord.Embed | None = None, allowed_mentions=None) -> None:
        self.sent.append({"content": content, "embed": embed, "allowed_mentions": allowed_mentions})


class DummyGuild:
    def __init__(self, roles: list[DummyRole], members: list[DummyMember]) -> None:
        self.roles = roles
        self._members = {m.id: m for m in members}

    def get_member(self, user_id: int) -> DummyMember | None:
        return self._members.get(user_id)

    async def fetch_member(self, user_id: int) -> DummyMember | None:
        return self._members.get(user_id)


class DummyInteractionResponse:
    def __init__(self) -> None:
        self.messages: list[dict] = []

    async def send_message(self, content=None, *, embed=None, view=None, ephemeral=False, allowed_mentions=None) -> None:
        self.messages.append(
            {
                "content": content,
                "embed": embed,
                "ephemeral": ephemeral,
                "allowed_mentions": allowed_mentions,
            }
        )


class DummyInteraction:
    def __init__(self, user_id: int, guild=None) -> None:
        self.user = DummyMember(user_id, f"user_{user_id}")
        self.guild = guild
        self.response = DummyInteractionResponse()


class TiersAndStorageTests(unittest.TestCase):
    def test_tiers_json_loads_and_exposes_purchasable_tiers(self) -> None:
        data = load_tiers_config()
        self.assertIn("tiers", data)
        purchasable = get_purchasable_tiers(data)
        ids = {t["id"] for t in purchasable}
        self.assertIn("sniper_pro_monthly", ids)
        self.assertIn("sniper_pro_lifetime", ids)
        self.assertIn("setup_service", ids)
        self.assertNotIn("free", ids)
        self.assertNotIn("trade_bot_bundle", ids)
        self.assertIsNotNone(find_tier_by_id(data, "trade_bot_bundle"))

    def test_grant_revoke_lifetime_and_expiry_cleanup(self) -> None:
        async def run_case() -> None:
            with tempfile.TemporaryDirectory() as tmp:
                storage = HubStorage(Path(tmp) / "hub.db")
                base_time = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)

                # Grant 30-day Sniper Pro + Lifetime Trade Bot VIP + Revoked user
                sub_timed = storage.grant_access(
                    user_id=101, tier="sniper_pro", days=30, granted_by=111111111111111111, now=base_time
                )
                sub_life = storage.grant_access(
                    user_id=202, tier="trade_bot_vip", days=0, granted_by=111111111111111111, now=base_time
                )
                storage.grant_access(
                    user_id=303, tier="sniper_pro", days=15, granted_by=111111111111111111, now=base_time
                )

                self.assertFalse(sub_timed.is_lifetime)
                self.assertTrue(sub_life.is_lifetime)
                self.assertEqual(len(storage.list_active_subscriptions()), 3)

                # Revoke user 303
                self.assertTrue(storage.revoke_access(user_id=303, tier="sniper_pro"))
                self.assertFalse(storage.revoke_access(user_id=303, tier="sniper_pro"))
                self.assertEqual(len(storage.list_active_subscriptions()), 2)

                # 29 days later -> nothing expired yet
                self.assertEqual(
                    len(storage.get_expired_active_subscriptions(now=base_time + timedelta(days=29))),
                    0,
                )

                # 31 days later -> user 101 expires, lifetime user 202 remains active!
                pro_role = DummyRole(1, "Sniper Pro")
                vip_role = DummyRole(2, "Trade Bot VIP")
                m101 = DummyMember(101, "buyer1", roles=[pro_role])
                m202 = DummyMember(202, "buyer2", roles=[vip_role])
                guild = DummyGuild([pro_role, vip_role], [m101, m202])
                owner_logs = DummyChannel("owner-logs")

                processed = await process_expired_subscriptions(
                    guild=guild,  # type: ignore[arg-type]
                    storage=storage,
                    owner_logs_channel=owner_logs,  # type: ignore[arg-type]
                    now=base_time + timedelta(days=31),
                )
                self.assertEqual(len(processed), 1)
                self.assertEqual(processed[0].user_id, 101)
                self.assertNotIn(pro_role, m101.roles)
                self.assertIn(vip_role, m202.roles)
                self.assertEqual(len(storage.list_active_subscriptions()), 1)
                self.assertEqual(storage.list_active_subscriptions()[0].user_id, 202)
                self.assertEqual(len(owner_logs.sent), 1)
                self.assertEqual(owner_logs.sent[0]["allowed_mentions"].to_dict(), {"parse": []})

        asyncio.run(run_case())


class AlertBridgeAndSecurityTests(unittest.TestCase):
    def test_instant_pro_vs_delayed_free_routing(self) -> None:
        async def run_case() -> None:
            events: list[tuple[str, int]] = []

            async def send_pro(alert: DealAlert) -> None:
                events.append(("pro", alert.asset_id))

            async def send_free(alert: DealAlert) -> None:
                events.append(("free", alert.asset_id))

            router = DealAlertRouter(send_pro=send_pro, send_free=send_free, free_delay_seconds=0.06)
            alert = DealAlert(
                asset_id=1048037,
                name="Bighead",
                listed_price=3_200,
                rolimons_value=4_500,
                rap=4_100,
                clean_baseline=4_100,
                discount_pct=21.95,
                demand=3,
                catalog_url="https://www.roblox.com/catalog/1048037",
                detected_at=datetime.now(timezone.utc),
            )

            await router.route(alert)
            # Immediately after route(), ONLY Pro should have received the alert
            self.assertEqual(events, [("pro", 1048037)])

            # After the delay, Free receives it too
            await asyncio.sleep(0.10)
            self.assertEqual(events, [("pro", 1048037), ("free", 1048037)])
            await router.shutdown()

        asyncio.run(run_case())

    def test_strict_face_ugc_unknown_asset_type_filtering(self) -> None:
        target = PublicTarget(
            asset_id=1048037,
            name="Bighead",
            asset_type=8,
            rap=4_100,
            value=4_500,
            clean_baseline=4_100,
            max_alert_price=3_362,
            applied_discount_pct=0.18,
            demand=3,
        )

        # Valid Classic Limited below max_alert_price -> ALERT EMITTED
        alert = evaluate_catalog_item_for_alert(
            catalog_item={
                "id": 1048037,
                "creatorTargetId": 1,
                "creatorType": "User",
                "assetType": 8,
                "itemRestrictions": ["Limited"],
                "lowestPrice": 3_200,
            },
            target=target,
        )
        self.assertIsNotNone(alert)
        assert alert is not None
        self.assertEqual(alert.listed_price, 3_200)

        # UGC (creatorTargetId != 1) -> BLOCKED
        self.assertIsNone(
            evaluate_catalog_item_for_alert(
                catalog_item={
                    "id": 1048037,
                    "creatorTargetId": 999999,
                    "creatorType": "User",
                    "assetType": 8,
                    "itemRestrictions": ["Collectible"],
                    "lowestPrice": 1_000,
                },
                target=target,
            )
        )

        # Face (18), DynamicHead (79), Gear (19), Unknown (None) -> ALL BLOCKED
        for bad_type in (18, 79, 19, None, 999):
            self.assertIsNone(
                evaluate_catalog_item_for_alert(
                    catalog_item={
                        "id": 1048037,
                        "creatorTargetId": 1,
                        "creatorType": "User",
                        "assetType": bad_type,
                        "itemRestrictions": ["Limited"],
                        "lowestPrice": 1_000,
                    },
                    target=target,
                )
            )

    def test_embeds_contain_zero_secrets_or_personal_roblox_info(self) -> None:
        alert = DealAlert(
            asset_id=1048037,
            name="Bighead",
            listed_price=3_200,
            rolimons_value=4_500,
            rap=4_100,
            clean_baseline=4_100,
            discount_pct=21.95,
            demand=3,
            catalog_url="https://www.roblox.com/catalog/1048037",
            detected_at=datetime.now(timezone.utc),
        )
        pro_embed = build_deal_embed(alert, is_pro=True)
        free_embed = build_deal_embed(alert, is_pro=False, free_delay_seconds=90)
        pricing_embed = build_pricing_embed(load_tiers_config(), owner_discord_id=111111111111111111)
        lead_embed = build_lead_embed(
            buyer_id=55555,
            buyer_tag="@everyone hacker",
            tier_name="Sniper Pro — Monthly",
            price_robux=450,
        )

        for emb in (pro_embed, free_embed, pricing_embed, lead_embed):
            serialized = str(emb.to_dict()).lower()
            self.assertNotIn("warning:-do-not-share", serialized)
            self.assertNotIn("game-pass", serialized)
            self.assertNotIn("gamepass", serialized)
            self.assertNotIn("dummy-token", serialized)

        for deal_emb in (pro_embed, free_embed):
            serialized = str(deal_emb.to_dict()).lower()
            self.assertNotIn("roblosecurity", serialized)
            self.assertIn("https://www.roblox.com/catalog/1048037", serialized)

        # Verify @everyone in buyer_tag was neutralized
        lead_serialized = str(lead_embed.to_dict())
        self.assertNotIn("@everyone", lead_serialized)


class PermissionsAndSanitizationTests(unittest.TestCase):
    def test_allowed_mentions_strictly_disables_pings(self) -> None:
        self.assertEqual(SAFE_ALLOWED_MENTIONS.to_dict(), {"parse": []})
        self.assertEqual(sanitize_text("hi @everyone and @here"), "hi @\u200beveryone and @\u200bhere")

    def test_owner_only_gate_blocks_non_owners_on_all_admin_commands(self) -> None:
        owner_id = 111111111111111111
        attacker_id = 999888777666555444

        self.assertTrue(is_owner(owner_id, owner_id))
        self.assertFalse(is_owner(attacker_id, owner_id))

        async def run_case() -> None:
            with tempfile.TemporaryDirectory() as tmp:
                cfg = DiscordHubConfig(
                    bot_token="dummy-token",
                    guild_id=222222222222222222,
                    owner_discord_id=owner_id,
                    db_path=Path(tmp) / "hub.db",
                )
                bot = LimitedHubBot(cfg)
                # Verify bot uses ZERO privileged intents
                self.assertFalse(bot.intents.message_content)
                self.assertFalse(bot.intents.members)
                self.assertEqual(bot.allowed_mentions.to_dict(), {"parse": []})

                commands_by_name = {cmd.name: cmd for cmd in bot.tree.get_commands()}
                for admin_cmd in ("setup_server", "grant_access", "revoke_access", "subscribers"):
                    self.assertIn(admin_cmd, commands_by_name)

                # Test non-owner calling /setup_server and /subscribers -> immediately denied ephemerally
                inter_setup = DummyInteraction(attacker_id)
                await commands_by_name["setup_server"].callback(inter_setup)
                self.assertEqual(len(inter_setup.response.messages), 1)
                self.assertTrue(inter_setup.response.messages[0]["ephemeral"])
                self.assertIn("restricted to the server owner", inter_setup.response.messages[0]["content"])

                inter_subs = DummyInteraction(attacker_id)
                await commands_by_name["subscribers"].callback(inter_subs)
                self.assertEqual(len(inter_subs.response.messages), 1)
                self.assertTrue(inter_subs.response.messages[0]["ephemeral"])
                self.assertIn("restricted to the server owner", inter_subs.response.messages[0]["content"])

                # Test non-owner calling /grant_access and /revoke_access -> immediately denied & zero DB writes
                tier_choice = discord.app_commands.Choice(name="Sniper Pro", value="sniper_pro")
                victim = DummyMember(12345, "victim")

                inter_grant = DummyInteraction(attacker_id)
                await commands_by_name["grant_access"].callback(inter_grant, victim, tier_choice, 30)
                self.assertIn("restricted to the server owner", inter_grant.response.messages[0]["content"])
                self.assertEqual(len(bot.storage.list_active_subscriptions()), 0)

                inter_revoke = DummyInteraction(attacker_id)
                await commands_by_name["revoke_access"].callback(inter_revoke, victim, tier_choice)
                self.assertIn("restricted to the server owner", inter_revoke.response.messages[0]["content"])

        asyncio.run(run_case())


class DealsTailerTests(unittest.TestCase):
    def test_parse_deals_log_strips_seller_and_spent_balance(self) -> None:
        v2_line = (
            "[2026-12-10 14:15:00] [PURCHASED] Bighead (1048037) | "
            "listed=3,200 R$ | value=4,500 R$ | rap=4,100 R$ | clean_base=4,100 R$ (-22.0%) | "
            "7d_sales=95 | total=185.2 ms | spent=3,200/13,500 R$ | https://www.roblox.com/catalog/1048037"
        )
        ev = parse_deals_log_line(v2_line)
        self.assertIsNotNone(ev)
        assert ev is not None
        self.assertEqual(ev.mode, "PURCHASED")
        self.assertEqual(ev.item_name, "Bighead")
        self.assertEqual(ev.listed_price, 3_200)
        self.assertEqual(ev.rolimons_value, 4_500)
        self.assertEqual(ev.rap, 4_100)
        self.assertAlmostEqual(ev.discount_pct, 22.0)

        emb = build_jjs_snipe_embed(ev)
        settings_emb = build_jjs_settings_embed("https://github.com/jjkingty/roblox-limited-sniper")
        emb_str = str(emb.to_dict()).lower()
        settings_str = str(settings_emb.to_dict()).lower()
        self.assertNotIn("seller", emb_str)
        self.assertNotIn("spent", emb_str)
        for serialized in (emb_str, settings_str):
            self.assertNotIn("13,500", serialized)
            self.assertNotIn("warning:-do-not-share", serialized)

        # Session banners and [MISSED] lines are ignored
        self.assertIsNone(parse_deals_log_line("[2026-12-10 14:00:00] --- Session started | balance=9,999 R$ ---"))
        self.assertIsNone(parse_deals_log_line("[2026-12-10 14:05:00] [MISSED] Bighead (1048037) at 3,200 R$"))

    def test_tailer_only_emits_new_lines_appended_after_start(self) -> None:
        async def run_case() -> None:
            with tempfile.TemporaryDirectory() as tmp:
                log_file = Path(tmp) / "deals.log"
                log_file.write_text(
                    "[2026-12-09 14:26:14] [DRY RUN] WOULD SNIPE Old Hat (111) | price=1,000 R$ vs baseline=2,000 R$ (-50.0%) | latency=200.0 ms\n",
                    encoding="utf-8",
                )
                seen = []

                async def on_ev(ev) -> None:
                    seen.append(ev)

                tailer = DealsLogTailer(on_event=on_ev, deals_log_path=log_file, poll_seconds=10.0)
                await tailer.start()
                self.assertEqual(await tailer.poll_new_lines(), [])

                with log_file.open("a", encoding="utf-8") as fh:
                    fh.write(
                        "[2026-12-10 14:30:00] [DRY RUN] WOULD SNIPE Bighead (1048037) | "
                        "listed=3,200 R$ | value=4,500 R$ | rap=4,100 R$ | clean_base=4,100 R$ (-22.0%) | "
                        "detect_latency=190.0 ms | seller=999 | https://www.roblox.com/catalog/1048037\n"
                    )

                emitted = await tailer.poll_new_lines()
                self.assertEqual(len(emitted), 1)
                self.assertEqual(len(seen), 1)
                self.assertEqual(seen[0].asset_id, 1048037)
                await tailer.stop()

        asyncio.run(run_case())


if __name__ == "__main__":
    unittest.main()
