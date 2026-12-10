from datetime import datetime, timezone
import logging
from typing import Any, Awaitable, Callable

import discord

from discord_hub.config import DiscordHubConfig, find_tier_by_id, get_purchasable_tiers
from discord_hub.storage import HubStorage

log = logging.getLogger("discord_hub.ui")

# Strictly disables @everyone, @here, role, and user pings on echoed inputs
SAFE_ALLOWED_MENTIONS = discord.AllowedMentions.none()


def sanitize_text(text: str) -> str:
    """Prevents @everyone / @here injection even in plain-text logs or embeds."""
    return text.replace("@everyone", "@\u200beveryone").replace("@here", "@\u200bhere")


def build_pricing_embed(tiers_data: dict[str, Any], owner_discord_id: int) -> discord.Embed:
    currency = tiers_data.get("currency_label", "R$")
    payment_note = tiers_data.get(
        "payment_note",
        "Select a tier below and DM the server owner to pay in Robux for manual activation.",
    )
    embed = discord.Embed(
        title="💎 Upgrades & Robux Pricing",
        description=(
            f"{payment_note}\n\n"
            f"👑 **Owner & Creator (Official Payments Only):** <@{owner_discord_id}>"
        ),
        color=discord.Color.from_rgb(245, 158, 11),
    )

    for tier in tiers_data.get("tiers", []):
        badge = tier.get("badge", "•")
        name = tier.get("name", "Tier")
        billing = tier.get("billing", "")
        price = tier.get("price_robux")
        if price is None:
            price_str = "Coming Soon"
        elif int(price) == 0:
            price_str = "Free"
        else:
            price_str = f"{int(price):,} {currency}"

        perks_lines = "\n".join(f"• {p}" for p in tier.get("perks", []))
        summary = tier.get("summary", "")
        field_val = f"**{price_str}** ({billing})\n*{summary}*\n{perks_lines}"
        embed.add_field(name=f"{badge} {name}", value=field_val, inline=False)

    embed.set_footer(text="All Discord alerts are 100% zero-cookie • Never share your .ROBLOSECURITY cookie")
    return embed


def build_lead_embed(
    *,
    buyer_id: int,
    buyer_tag: str,
    tier_name: str,
    price_robux: int | None,
    currency: str = "R$",
    timestamp: datetime | None = None,
) -> discord.Embed:
    ts = timestamp or datetime.now(timezone.utc)
    price_str = f"{price_robux:,} {currency}" if isinstance(price_robux, int) and price_robux > 0 else "TBD"
    embed = discord.Embed(
        title="💰 New Upgrade Request (Manual Robux Payment)",
        color=discord.Color.from_rgb(34, 197, 94),
        timestamp=ts,
    )
    embed.add_field(name="Buyer", value=f"<@{buyer_id}> (`{sanitize_text(buyer_tag)}`)", inline=True)
    embed.add_field(name="Discord ID", value=f"`{buyer_id}`", inline=True)
    embed.add_field(name="Selected Tier", value=f"**{sanitize_text(tier_name)}** ({price_str})", inline=False)
    embed.set_footer(text="Use /grant_access once Robux payment is confirmed in DMs")
    return embed


class TierSelect(discord.ui.Select):
    def __init__(self, tiers_data: dict[str, Any]) -> None:
        currency = tiers_data.get("currency_label", "R$")
        options: list[discord.SelectOption] = []
        for tier in get_purchasable_tiers(tiers_data):
            price = tier.get("price_robux")
            price_str = f"{int(price):,} {currency}" if isinstance(price, int) else "Custom"
            options.append(
                discord.SelectOption(
                    label=str(tier["name"])[:100],
                    value=str(tier["id"]),
                    description=f"{price_str} — {tier.get('billing', '')}"[:100],
                    emoji=tier.get("badge"),
                )
            )
        if not options:
            options.append(discord.SelectOption(label="Sniper Pro", value="sniper_pro_monthly"))

        super().__init__(
            placeholder="Choose an upgrade tier to pay in Robux...",
            min_values=1,
            max_values=1,
            options=options,
            custom_id="hub:upgrade_tier_select",
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        view = self.view
        if isinstance(view, UpgradeView):
            await view.handle_tier_selection(interaction, self.values[0])


class UpgradeView(discord.ui.View):
    """
    Persistent interactive upgrade view (survives bot restarts).
    Combines a tier dropdown with a 'Pay in Robux (DM Owner)' button.
    """

    def __init__(
        self,
        *,
        config: DiscordHubConfig,
        storage: HubStorage,
        tiers_data: dict[str, Any],
        log_to_owner: Callable[[discord.Embed], Awaitable[None]],
    ) -> None:
        super().__init__(timeout=None)
        self.config = config
        self.storage = storage
        self.tiers_data = tiers_data
        self._log_to_owner = log_to_owner
        self._selected_by_user: dict[int, str] = {}
        self.add_item(TierSelect(tiers_data))

    async def handle_tier_selection(self, interaction: discord.Interaction, tier_id: str) -> None:
        self._selected_by_user[interaction.user.id] = tier_id
        await self._send_dm_instructions_and_log_lead(interaction, tier_id)

    @discord.ui.button(
        label="Pay in Robux (DM Owner)",
        style=discord.ButtonStyle.success,
        emoji="💎",
        custom_id="hub:upgrade_dm_btn",
    )
    async def pay_in_robux_button(
        self, interaction: discord.Interaction, button: discord.ui.Button[Any]
    ) -> None:
        tier_id = self._selected_by_user.get(interaction.user.id)
        if not tier_id:
            purchasable = get_purchasable_tiers(self.tiers_data)
            currency = self.tiers_data.get("currency_label", "R$")
            tier_lines = "\n".join(
                f"• **{t['name']}** — `{int(t['price_robux']):,} {currency}` ({t.get('billing', '')})"
                for t in purchasable
                if isinstance(t.get("price_robux"), int)
            )
            await interaction.response.send_message(
                content=(
                    f"Select your tier from the **dropdown menu above** to log your request automatically, "
                    f"or DM <@{self.config.owner_discord_id}> directly with your chosen tier and Roblox username:\n\n"
                    f"{tier_lines}"
                ),
                ephemeral=True,
                allowed_mentions=SAFE_ALLOWED_MENTIONS,
            )
            return

        await self._send_dm_instructions_and_log_lead(interaction, tier_id)

    async def _send_dm_instructions_and_log_lead(
        self, interaction: discord.Interaction, tier_id: str
    ) -> None:
        tier = find_tier_by_id(self.tiers_data, tier_id)
        if not tier:
            await interaction.response.send_message(
                "That tier is no longer available. Please pick another option.",
                ephemeral=True,
                allowed_mentions=SAFE_ALLOWED_MENTIONS,
            )
            return

        currency = self.tiers_data.get("currency_label", "R$")
        tier_name = str(tier["name"])
        price = tier.get("price_robux")
        price_str = f"{int(price):,} {currency}" if isinstance(price, int) else "TBD"
        now = datetime.now(timezone.utc)

        # 1. Reply ephemerally with manual DM payment instructions
        await interaction.response.send_message(
            content=(
                f"### 💎 How to Activate **{sanitize_text(tier_name)}** ({price_str})\n"
                f"1. Send a DM to <@{self.config.owner_discord_id}> with:\n"
                f"   • **Chosen Tier:** `{sanitize_text(tier_name)}`\n"
                f"   • **Your Roblox Username**\n"
                f"2. Complete the manual Robux payment arranged in DMs.\n"
                f"3. Once confirmed, your role & access will be activated immediately.\n\n"
                f"*Never share your `.ROBLOSECURITY` cookie with anyone — upgrades only need your public Roblox username.*"
            ),
            ephemeral=True,
            allowed_mentions=SAFE_ALLOWED_MENTIONS,
        )

        # 2. Persist lead & post clean lead card in #owner-logs
        buyer_tag = str(interaction.user)
        try:
            self.storage.record_upgrade_lead(
                user_id=interaction.user.id,
                user_tag=buyer_tag,
                tier_id=tier_id,
                tier_name=tier_name,
                price_robux=int(price) if isinstance(price, int) else None,
                now=now,
            )
        except Exception as exc:
            log.warning("Failed to persist upgrade lead: %s", exc)

        lead_embed = build_lead_embed(
            buyer_id=interaction.user.id,
            buyer_tag=buyer_tag,
            tier_name=tier_name,
            price_robux=int(price) if isinstance(price, int) else None,
            currency=currency,
            timestamp=now,
        )
        await self._log_to_owner(lead_embed)


class TradeBotWaitlistView(discord.ui.View):
    """Persistent 'Notify Me' button in #trade-bot-roadmap assigning Trade Bot Waitlist."""

    def __init__(self, role_name: str = "Trade Bot Waitlist") -> None:
        super().__init__(timeout=None)
        self.role_name = role_name

    @discord.ui.button(
        label="Notify Me",
        style=discord.ButtonStyle.primary,
        emoji="🔔",
        custom_id="hub:trade_bot_waitlist_btn",
    )
    async def notify_me_button(
        self, interaction: discord.Interaction, button: discord.ui.Button[Any]
    ) -> None:
        guild = interaction.guild
        member = interaction.user
        if guild is None or not isinstance(member, discord.Member):
            await interaction.response.send_message(
                "This button can only be used inside the server.",
                ephemeral=True,
                allowed_mentions=SAFE_ALLOWED_MENTIONS,
            )
            return

        role = discord.utils.get(guild.roles, name=self.role_name)
        if role is None:
            await interaction.response.send_message(
                f"Role `{self.role_name}` hasn't been created yet — ask the owner to run `/setup_server`.",
                ephemeral=True,
                allowed_mentions=SAFE_ALLOWED_MENTIONS,
            )
            return

        try:
            if role in member.roles:
                await member.remove_roles(role, reason="User toggled off Trade Bot Waitlist")
                msg = f"Removed you from **{self.role_name}**. Click again anytime to rejoin."
            else:
                await member.add_roles(role, reason="User clicked Notify Me for Trade Bot Waitlist")
                msg = f"You're on the **{self.role_name}**! You'll be notified first when the Trade Bot + Rolimon's Auto-Ads suite launches."
        except discord.Forbidden:
            msg = "I don't have permission to assign that role (ensure my bot role is above it)."

        await interaction.response.send_message(msg, ephemeral=True, allowed_mentions=SAFE_ALLOWED_MENTIONS)


class FreeAlertsOptInView(discord.ui.View):
    """Optional persistent button letting members toggle the Free Alerts ping role."""

    def __init__(self, role_name: str = "Free Alerts") -> None:
        super().__init__(timeout=None)
        self.role_name = role_name

    @discord.ui.button(
        label="Toggle Free Alerts Ping Role",
        style=discord.ButtonStyle.secondary,
        emoji="📣",
        custom_id="hub:free_alerts_role_btn",
    )
    async def toggle_free_alerts(
        self, interaction: discord.Interaction, button: discord.ui.Button[Any]
    ) -> None:
        guild = interaction.guild
        member = interaction.user
        if guild is None or not isinstance(member, discord.Member):
            await interaction.response.send_message(
                "This button can only be used inside the server.",
                ephemeral=True,
                allowed_mentions=SAFE_ALLOWED_MENTIONS,
            )
            return

        role = discord.utils.get(guild.roles, name=self.role_name)
        if role is None:
            await interaction.response.send_message(
                f"Role `{self.role_name}` not found yet.",
                ephemeral=True,
                allowed_mentions=SAFE_ALLOWED_MENTIONS,
            )
            return

        try:
            if role in member.roles:
                await member.remove_roles(role, reason="User opted out of Free Alerts role")
                msg = f"Removed **{self.role_name}** role."
            else:
                await member.add_roles(role, reason="User opted into Free Alerts role")
                msg = f"Added **{self.role_name}** role! You'll get pinged on delayed alerts in `#free-deal-alerts`."
        except discord.Forbidden:
            msg = "I couldn't update that role (check bot role hierarchy)."

        await interaction.response.send_message(msg, ephemeral=True, allowed_mentions=SAFE_ALLOWED_MENTIONS)
