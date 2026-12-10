import asyncio
from datetime import datetime, timezone
import logging
from logging.handlers import RotatingFileHandler
import sys
from typing import Any

import discord
from discord import app_commands
from discord.ext import commands, tasks

from discord_hub.alert_bridge import (
    DealAlert,
    DealAlertRouter,
    ZeroCookieAlertBridge,
    build_deal_embed,
)
from discord_hub.config import DiscordHubConfig, load_tiers_config
from discord_hub.deals_tailer import DealsLogTailer, ParsedSnipeEvent, build_jjs_snipe_embed
from discord_hub.server_setup import run_idempotent_server_setup
from discord_hub.storage import HubStorage, SubscriptionRecord, TIER_ROLE_MAP
from discord_hub.ui_views import (
    FreeAlertsOptInView,
    SAFE_ALLOWED_MENTIONS,
    TradeBotWaitlistView,
    UpgradeView,
    build_pricing_embed,
    sanitize_text,
)

log = logging.getLogger("discord_hub.bot")


def is_owner(user_id: int, owner_discord_id: int) -> bool:
    """Strict Owner-only authorization check."""
    return int(user_id) == int(owner_discord_id)


async def process_expired_subscriptions(
    *,
    guild: discord.Guild,
    storage: HubStorage,
    owner_logs_channel: discord.TextChannel | None,
    now: datetime | None = None,
) -> list[SubscriptionRecord]:
    """
    Finds active subscriptions whose expiry has passed, removes their Discord role,
    marks them expired in SQLite, and logs each expiration in #owner-logs.
    """
    expired = storage.get_expired_active_subscriptions(now=now)
    processed: list[SubscriptionRecord] = []

    for sub in expired:
        role = discord.utils.get(guild.roles, name=sub.role_name)
        member = guild.get_member(sub.user_id)
        if member is None:
            try:
                member = await guild.fetch_member(sub.user_id)
            except Exception:
                member = None

        role_note = "Role removed"
        if member is not None and role is not None and role in member.roles:
            try:
                await member.remove_roles(role, reason=f"{sub.tier} subscription expired")
            except discord.Forbidden:
                role_note = "Role removal failed (missing permissions)"
        elif member is None:
            role_note = "Member no longer in server"
        else:
            role_note = "Role already absent"

        storage.mark_expired(user_id=sub.user_id, tier=sub.tier)
        processed.append(sub)

        if owner_logs_channel is not None:
            embed = discord.Embed(
                title="⏳ Subscription Expired",
                color=discord.Color.from_rgb(239, 68, 68),
                timestamp=now or datetime.now(timezone.utc),
            )
            embed.add_field(name="Member", value=f"<@{sub.user_id}> (`{sub.user_id}`)", inline=True)
            embed.add_field(name="Tier", value=f"**{sub.role_name}** (`{sub.tier}`)", inline=True)
            embed.add_field(name="Status", value=role_note, inline=False)
            try:
                await owner_logs_channel.send(embed=embed, allowed_mentions=SAFE_ALLOWED_MENTIONS)
            except Exception as exc:
                log.warning("Failed to log expiration to #owner-logs: %s", exc)

    return processed


class LimitedHubBot(commands.Bot):
    def __init__(self, config: DiscordHubConfig) -> None:
        # ZERO privileged intents (no message_content, no members intent required)
        intents = discord.Intents.default()
        intents.message_content = False

        super().__init__(
            command_prefix="!",
            intents=intents,
            allowed_mentions=SAFE_ALLOWED_MENTIONS,
        )
        self.config = config
        self.storage = HubStorage(config.db_path)
        self.tiers_data = load_tiers_config(config.tiers_path)

        self.upgrade_view = UpgradeView(
            config=self.config,
            storage=self.storage,
            tiers_data=self.tiers_data,
            log_to_owner=self.log_to_owner_channel,
        )
        self.waitlist_view = TradeBotWaitlistView()
        self.free_alerts_view = FreeAlertsOptInView()

        self.alert_router = DealAlertRouter(
            send_pro=self._send_pro_alert,
            send_free=self._send_free_alert,
            free_delay_seconds=self.config.free_alert_delay_seconds,
        )
        self.alert_bridge = ZeroCookieAlertBridge(self.config, self.alert_router)
        self.deals_tailer = DealsLogTailer(on_event=self._send_jjs_snipe)
        self._register_commands()

    def _get_guild(self) -> discord.Guild | None:
        return self.get_guild(self.config.guild_id)

    def _get_channel_by_name(self, name: str) -> discord.TextChannel | None:
        guild = self._get_guild()
        if guild is None:
            return None
        saved_id = self.storage.get_int_meta(f"channel:{name}")
        if saved_id is not None:
            ch = guild.get_channel(saved_id)
            if isinstance(ch, discord.TextChannel):
                return ch
        ch = discord.utils.get(guild.text_channels, name=name)
        if isinstance(ch, discord.TextChannel):
            self.storage.set_meta(f"channel:{name}", str(ch.id))
            return ch
        return None

    async def log_to_owner_channel(self, embed: discord.Embed) -> None:
        ch = self._get_channel_by_name("owner-logs")
        if ch is None:
            return
        try:
            await ch.send(embed=embed, allowed_mentions=SAFE_ALLOWED_MENTIONS)
        except Exception as exc:
            log.warning("Failed sending embed to #owner-logs: %s", exc)

    async def _send_pro_alert(self, alert: DealAlert) -> None:
        ch = self._get_channel_by_name("pro-instant-alerts")
        if ch is None:
            return
        embed = build_deal_embed(alert, is_pro=True, free_delay_seconds=self.config.free_alert_delay_seconds)
        try:
            await ch.send(embed=embed, allowed_mentions=SAFE_ALLOWED_MENTIONS)
        except Exception as exc:
            log.warning("Failed sending Pro alert for %s: %s", alert.name, exc)

    async def _send_free_alert(self, alert: DealAlert) -> None:
        ch = self._get_channel_by_name("free-deal-alerts")
        if ch is None:
            return
        embed = build_deal_embed(alert, is_pro=False, free_delay_seconds=self.config.free_alert_delay_seconds)
        guild = self._get_guild()
        free_role = discord.utils.get(guild.roles, name="Free Alerts") if guild else None
        try:
            if free_role is not None:
                await ch.send(
                    content=free_role.mention,
                    embed=embed,
                    allowed_mentions=discord.AllowedMentions(roles=[free_role], everyone=False, users=False),
                )
            else:
                await ch.send(embed=embed, allowed_mentions=SAFE_ALLOWED_MENTIONS)
        except Exception as exc:
            log.warning("Failed sending Free alert for %s: %s", alert.name, exc)

    async def _send_jjs_snipe(self, event: ParsedSnipeEvent) -> None:
        ch = self._get_channel_by_name("jjs-snipes")
        if ch is None:
            return
        embed = build_jjs_snipe_embed(event)
        try:
            await ch.send(embed=embed, allowed_mentions=SAFE_ALLOWED_MENTIONS)
        except Exception as exc:
            log.warning("Failed sending #jjs-snipes event for %s: %s", event.item_name, exc)

    async def setup_hook(self) -> None:
        # Register persistent interactive views so buttons survive bot restarts
        self.add_view(self.upgrade_view)
        self.add_view(self.waitlist_view)
        self.add_view(self.free_alerts_view)

        # Sync slash commands directly to DISCORD_GUILD_ID for instant availability
        guild_obj = discord.Object(id=self.config.guild_id)
        self.tree.copy_global_to(guild=guild_obj)
        synced = await self.tree.sync(guild=guild_obj)
        log.info("Synced %d slash commands to guild %d", len(synced), self.config.guild_id)

        if not self.expiry_cleanup_loop.is_running():
            self.expiry_cleanup_loop.start()
        if not self.bump_reminder_loop.is_running():
            self.bump_reminder_loop.start()

    async def on_ready(self) -> None:
        log.info("Discord Hub logged in as %s (ID: %s)", self.user, self.user.id if self.user else "?")
        await self.change_presence(
            activity=discord.Activity(
                type=discord.ActivityType.watching,
                name="Classic Roblox Limiteds",
            )
        )
        if self.config.feed_enabled:
            await self.alert_bridge.start()
            await self.deals_tailer.start()
            embed = discord.Embed(
                title="🟢 Discord Hub & Zero-Cookie Alert Bridge Online",
                description=(
                    f"Feed active (`0s` Pro / `{int(self.config.free_alert_delay_seconds)}s` Free delay) + "
                    "`#jjs-snipes` live tailer active. Run `/setup_server` if channels haven't been provisioned yet."
                ),
                color=discord.Color.from_rgb(34, 197, 94),
                timestamp=datetime.now(timezone.utc),
            )
            await self.log_to_owner_channel(embed)

    async def close(self) -> None:
        if self.expiry_cleanup_loop.is_running():
            self.expiry_cleanup_loop.cancel()
        if self.bump_reminder_loop.is_running():
            self.bump_reminder_loop.cancel()
        await self.deals_tailer.stop()
        await self.alert_bridge.stop()
        await super().close()

    @tasks.loop(minutes=120)
    async def bump_reminder_loop(self) -> None:
        """
        100% ToS-compliant 2-hour Disboard / Top.gg / DiscordServers.io bump reminder
        posted privately in #owner-logs (Discord & Disboard forbid automated self-bot bumping).
        """
        ch = self._get_channel_by_name("owner-logs")
        if ch is None:
            return
        embed = discord.Embed(
            title="📣 Time to Bump Your Server!",
            description=(
                "Your 2-hour bump window is ready (manual bumps keep your Disboard & Discord accounts 100% safe):\n"
                "• **Disboard:** Run `/bump` in your server\n"
                "• **Top.gg / DiscordServers.io:** Refresh vote/bump when available"
            ),
            color=discord.Color.from_rgb(56, 189, 248),
            timestamp=datetime.now(timezone.utc),
        )
        try:
            await ch.send(
                content=f"<@{self.config.owner_discord_id}>",
                embed=embed,
                allowed_mentions=discord.AllowedMentions(
                    users=[discord.Object(id=self.config.owner_discord_id)],
                    roles=False,
                    everyone=False,
                ),
            )
        except Exception as exc:
            log.warning("Failed sending bump reminder: %s", exc)

    @bump_reminder_loop.before_loop
    async def _before_bump_reminder(self) -> None:
        await self.wait_until_ready()
        # Wait 2 hours after boot before first reminder so restarts don't spam
        await asyncio.sleep(7200)

    @tasks.loop(hours=1)
    async def expiry_cleanup_loop(self) -> None:
        guild = self._get_guild()
        if guild is None:
            return
        owner_logs = self._get_channel_by_name("owner-logs")
        expired = await process_expired_subscriptions(
            guild=guild,
            storage=self.storage,
            owner_logs_channel=owner_logs,
        )
        if expired:
            log.info("Hourly expiry cleanup removed %d expired subscription(s)", len(expired))

    @expiry_cleanup_loop.before_loop
    async def _before_expiry_loop(self) -> None:
        await self.wait_until_ready()

    def _register_commands(self) -> None:
        async def _deny_non_owner(interaction: discord.Interaction) -> bool:
            if not is_owner(interaction.user.id, self.config.owner_discord_id):
                await interaction.response.send_message(
                    "⛔ This command is restricted to the server owner.",
                    ephemeral=True,
                    allowed_mentions=SAFE_ALLOWED_MENTIONS,
                )
                return True
            return False

        @self.tree.command(
            name="setup_server",
            description="[Owner Only] Idempotently create all hub roles, channels, permissions, and panels.",
        )
        async def setup_server_cmd(interaction: discord.Interaction) -> None:
            if await _deny_non_owner(interaction):
                return
            guild = interaction.guild
            if guild is None or self.user is None:
                await interaction.response.send_message(
                    "Run this command inside your Discord server.",
                    ephemeral=True,
                    allowed_mentions=SAFE_ALLOWED_MENTIONS,
                )
                return

            await interaction.response.defer(ephemeral=True, thinking=True)
            # Reload tiers.json in case owner edited pricing before running /setup_server
            self.tiers_data = load_tiers_config(self.config.tiers_path)
            self.upgrade_view.tiers_data = self.tiers_data

            summary = await run_idempotent_server_setup(
                guild=guild,
                bot_user=self.user,
                config=self.config,
                storage=self.storage,
                tiers_data=self.tiers_data,
                upgrade_view=self.upgrade_view,
                waitlist_view=self.waitlist_view,
                free_alerts_view=self.free_alerts_view,
            )

            report = discord.Embed(
                title="✅ Server Setup Complete (Idempotent)",
                color=discord.Color.from_rgb(34, 197, 94),
                timestamp=datetime.now(timezone.utc),
            )
            report.add_field(
                name="Roles",
                value=f"Created: `{len(summary.roles_created)}` | Existing: `{len(summary.roles_existing)}`",
                inline=False,
            )
            report.add_field(
                name="Channels",
                value=f"Created: `{len(summary.channels_created)}` | Existing: `{len(summary.channels_existing)}`",
                inline=False,
            )
            report.add_field(
                name="Panels Posted",
                value=", ".join(f"`#{c}`" for c in summary.messages_posted) or "All panels already present",
                inline=False,
            )
            await interaction.followup.send(embed=report, ephemeral=True, allowed_mentions=SAFE_ALLOWED_MENTIONS)
            await self.log_to_owner_channel(report)

        @self.tree.command(
            name="upgrade",
            description="View Sniper Pro & Setup Service Robux pricing and request manual activation.",
        )
        async def upgrade_cmd(interaction: discord.Interaction) -> None:
            self.tiers_data = load_tiers_config(self.config.tiers_path)
            embed = build_pricing_embed(self.tiers_data, self.config.owner_discord_id)
            view = UpgradeView(
                config=self.config,
                storage=self.storage,
                tiers_data=self.tiers_data,
                log_to_owner=self.log_to_owner_channel,
            )
            await interaction.response.send_message(
                embed=embed,
                view=view,
                ephemeral=True,
                allowed_mentions=SAFE_ALLOWED_MENTIONS,
            )

        @self.tree.command(
            name="grant_access",
            description="[Owner Only] Grant a paid role (0 days = Lifetime) and log/DM confirmation.",
        )
        @app_commands.describe(
            user="Member receiving paid access",
            tier="Subscription tier role to assign",
            days="Duration in days (use 0 for Lifetime)",
        )
        @app_commands.choices(
            tier=[
                app_commands.Choice(name="Sniper Pro", value="sniper_pro"),
                app_commands.Choice(name="Trade Bot VIP", value="trade_bot_vip"),
            ]
        )
        async def grant_access_cmd(
            interaction: discord.Interaction,
            user: discord.Member,
            tier: app_commands.Choice[str],
            days: app_commands.Range[int, 0, 3650],
        ) -> None:
            if await _deny_non_owner(interaction):
                return
            guild = interaction.guild
            if guild is None:
                await interaction.response.send_message("Must be run inside the server.", ephemeral=True)
                return

            role_name = TIER_ROLE_MAP[tier.value]
            role = discord.utils.get(guild.roles, name=role_name)
            if role is None:
                await interaction.response.send_message(
                    f"Role `{role_name}` not found. Run `/setup_server` first.",
                    ephemeral=True,
                    allowed_mentions=SAFE_ALLOWED_MENTIONS,
                )
                return

            try:
                await user.add_roles(role, reason=f"Manual grant by owner ({days}d)")
            except discord.Forbidden:
                await interaction.response.send_message(
                    f"Missing permission to assign `{role_name}`. Move the bot's role above `{role_name}`.",
                    ephemeral=True,
                    allowed_mentions=SAFE_ALLOWED_MENTIONS,
                )
                return

            record = self.storage.grant_access(
                user_id=user.id,
                tier=tier.value,
                days=days,
                granted_by=interaction.user.id,
            )
            duration_label = "Lifetime" if record.is_lifetime else f"{days} days (expires <t:{int(record.expires_at.timestamp())}:D>)"

            # DM confirmation to buyer
            dm_status = "DM sent"
            try:
                await user.send(
                    content=(
                        f"🎉 Your **{role_name}** access in **{sanitize_text(guild.name)}** is now active!\n"
                        f"• **Duration:** {duration_label}\n"
                        "• Check `#pro-instant-alerts` for instant 0-second zero-cookie deal alerts.\n"
                        "Thank you for supporting the project!"
                    ),
                    allowed_mentions=SAFE_ALLOWED_MENTIONS,
                )
            except discord.Forbidden:
                dm_status = "Buyer DMs closed (role still granted)"

            log_embed = discord.Embed(
                title="✅ Access Granted",
                color=discord.Color.from_rgb(34, 197, 94),
                timestamp=datetime.now(timezone.utc),
            )
            log_embed.add_field(name="Member", value=f"<@{user.id}> (`{user.id}`)", inline=True)
            log_embed.add_field(name="Tier", value=f"**{role_name}** (`{tier.value}`)", inline=True)
            log_embed.add_field(name="Duration", value=duration_label, inline=False)
            log_embed.add_field(name="Buyer Notification", value=dm_status, inline=False)

            await interaction.response.send_message(
                embed=log_embed,
                ephemeral=True,
                allowed_mentions=SAFE_ALLOWED_MENTIONS,
            )
            await self.log_to_owner_channel(log_embed)

        @self.tree.command(
            name="revoke_access",
            description="[Owner Only] Remove a paid role and deactivate the subscription record.",
        )
        @app_commands.describe(
            user="Member whose access should be revoked",
            tier="Subscription tier to revoke",
        )
        @app_commands.choices(
            tier=[
                app_commands.Choice(name="Sniper Pro", value="sniper_pro"),
                app_commands.Choice(name="Trade Bot VIP", value="trade_bot_vip"),
            ]
        )
        async def revoke_access_cmd(
            interaction: discord.Interaction,
            user: discord.Member,
            tier: app_commands.Choice[str],
        ) -> None:
            if await _deny_non_owner(interaction):
                return
            guild = interaction.guild
            if guild is None:
                await interaction.response.send_message("Must be run inside the server.", ephemeral=True)
                return

            role_name = TIER_ROLE_MAP[tier.value]
            role = discord.utils.get(guild.roles, name=role_name)
            role_note = "Role removed"
            if role is not None and role in user.roles:
                try:
                    await user.remove_roles(role, reason="Manual revoke by owner")
                except discord.Forbidden:
                    role_note = "Could not remove role (check bot role hierarchy)"
            else:
                role_note = "Role was not assigned"

            had_record = self.storage.revoke_access(user_id=user.id, tier=tier.value)

            log_embed = discord.Embed(
                title="🚫 Access Revoked",
                color=discord.Color.from_rgb(239, 68, 68),
                timestamp=datetime.now(timezone.utc),
            )
            log_embed.add_field(name="Member", value=f"<@{user.id}> (`{user.id}`)", inline=True)
            log_embed.add_field(name="Tier", value=f"**{role_name}** (`{tier.value}`)", inline=True)
            log_embed.add_field(
                name="Details",
                value=f"{role_note} | DB record deactivated: `{had_record}`",
                inline=False,
            )
            await interaction.response.send_message(
                embed=log_embed,
                ephemeral=True,
                allowed_mentions=SAFE_ALLOWED_MENTIONS,
            )
            await self.log_to_owner_channel(log_embed)

        @self.tree.command(
            name="subscribers",
            description="[Owner Only] View all active paid members and days remaining.",
        )
        async def subscribers_cmd(interaction: discord.Interaction) -> None:
            if await _deny_non_owner(interaction):
                return

            subs = self.storage.list_active_subscriptions()
            now = datetime.now(timezone.utc)
            embed = discord.Embed(
                title=f"📋 Active Subscribers ({len(subs)})",
                color=discord.Color.from_rgb(56, 189, 248),
                timestamp=now,
            )
            if not subs:
                embed.description = "No active paid subscribers yet."
            else:
                lines: list[str] = []
                for sub in subs[:30]:
                    rem = sub.days_remaining(now)
                    rem_str = "**Lifetime**" if rem is None else f"`{rem:.1f}d` remaining"
                    lines.append(f"• <@{sub.user_id}> (`{sub.user_id}`) — **{sub.role_name}** · {rem_str}")
                embed.description = "\n".join(lines)
                if len(subs) > 30:
                    embed.set_footer(text=f"Showing first 30 of {len(subs)} active subscribers")

            await interaction.response.send_message(
                embed=embed,
                ephemeral=True,
                allowed_mentions=SAFE_ALLOWED_MENTIONS,
            )

        @self.tree.command(
            name="bump_done",
            description="[Owner Only] Reset the 2-hour Disboard/Top.gg bump reminder timer right after you bump.",
        )
        async def bump_done_cmd(interaction: discord.Interaction) -> None:
            if await _deny_non_owner(interaction):
                return
            self.bump_reminder_loop.restart()
            next_ts = int(datetime.now(timezone.utc).timestamp()) + 7200
            await interaction.response.send_message(
                content=f"✅ Bump logged! I'll ping you in `#owner-logs` again <t:{next_ts}:R> (<t:{next_ts}:t>).",
                ephemeral=True,
                allowed_mentions=SAFE_ALLOWED_MENTIONS,
            )


def setup_hub_logging(config: DiscordHubConfig) -> None:
    config.log_path.parent.mkdir(parents=True, exist_ok=True)
    formatter = logging.Formatter(
        fmt="%(asctime)s.%(msecs)03d | %(levelname)-7s | %(name)-20s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    file_handler = RotatingFileHandler(
        config.log_path,
        maxBytes=2_000_000,
        backupCount=2,
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)

    handlers: list[logging.Handler] = [file_handler]
    if sys.stderr is not None:
        stream_handler = logging.StreamHandler(sys.stderr)
        stream_handler.setFormatter(formatter)
        handlers.append(stream_handler)

    logging.basicConfig(level=logging.INFO, handlers=handlers, force=True)


def main() -> None:
    config = DiscordHubConfig()
    setup_hub_logging(config)
    config.validate()

    bot = LimitedHubBot(config)
    bot.run(config.bot_token, log_handler=None)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    except (ValueError, RuntimeError) as exc:
        print(f"\n[DISCORD HUB CONFIG ERROR] {exc}\n", file=sys.stderr)
        sys.exit(1)
