from dataclasses import dataclass
import logging
from typing import Any

import discord

from discord_hub.config import DiscordHubConfig
from discord_hub.deals_tailer import build_jjs_settings_embed
from discord_hub.storage import HubStorage
from discord_hub.ui_views import (
    FreeAlertsOptInView,
    SAFE_ALLOWED_MENTIONS,
    TradeBotWaitlistView,
    UpgradeView,
    build_pricing_embed,
)

log = logging.getLogger("discord_hub.setup")

# Canonical role specs: (name, color, hoist)
ROLE_SPECS: tuple[tuple[str, discord.Color, bool], ...] = (
    ("👑 Owner & Creator", discord.Color.from_rgb(234, 179, 8), True),    # Hoisted Gold — top of member list
    ("Sniper Pro", discord.Color.from_rgb(245, 158, 11), True),            # Hoisted Amber — paid instant alerts
    ("Trade Bot VIP", discord.Color.from_rgb(139, 92, 246), True),         # Hoisted Violet — future Trade Bot
    ("Free Alerts", discord.Color.from_rgb(56, 189, 248), False),          # Sky Blue
    ("Trade Bot Waitlist", discord.Color.from_rgb(16, 185, 129), False),   # Emerald
)

# Canonical channel layout grouped by category
# Tuple fields: (channel_name, mode, topic)
# mode: "readonly" | "open" | "pro_private" | "owner_private"
CATEGORY_LAYOUT: tuple[tuple[str, tuple[tuple[str, str, str], ...]], ...] = (
    (
        "START HERE",
        (
            ("welcome-and-rules", "readonly", "Server rules, disclaimer, and optional Free Alerts role toggle."),
            ("security-audit", "readonly", "100% open-source local sniper + zero-cookie Discord alert verification."),
            ("announcements", "readonly", "Official releases, updates, and Trade Bot launch announcements."),
        ),
    ),
    (
        "LIMITED SNIPER",
        (
            ("free-deal-alerts", "readonly", "Zero-cookie delayed Classic Limited deal alerts (~90s delay)."),
            ("pro-instant-alerts", "pro_private", "Sniper Pro ONLY — instant 0-second Classic Limited deal alerts."),
            ("jjs-snipes", "readonly", "Live showcase of JJ's own sniper catches (dry-run & live) + active settings."),
            ("download-and-setup", "readonly", "Download the open-source GitHub sniper & quick .env setup guide."),
            ("sniper-support", "open", "Community help for local sniper setup, .env tuning, and troubleshooting."),
        ),
    ),
    (
        "TRADE BOT SUITE (COMING SOON)",
        (
            ("trade-bot-roadmap", "readonly", "Upcoming Trade Bot + Rolimon's Auto-Ads suite — click Notify Me!"),
        ),
    ),
    (
        "UPGRADES & PAYMENTS",
        (
            ("pricing-and-upgrades", "readonly", "Compare Free vs. Sniper Pro tiers and request manual Robux activation."),
        ),
    ),
    (
        "OWNER PRIVATE",
        (
            ("owner-logs", "owner_private", "Private audit log for upgrade leads, role grants, expirations, and feed health."),
        ),
    ),
)


@dataclass
class SetupSummary:
    roles_created: list[str]
    roles_existing: list[str]
    categories_created: list[str]
    channels_created: list[str]
    channels_existing: list[str]
    messages_posted: list[str]


def _build_welcome_embed(github_url: str, owner_discord_id: int) -> discord.Embed:
    embed = discord.Embed(
        title="👋 Welcome to the Roblox Classic Limited Hub",
        description=(
            "Welcome! This community is built around our **free, open-source Roblox Classic Limited Sniper**, "
            "**zero-cookie live deal alerts**, and our upcoming **Trade Bot Suite**.\n\n"
            f"👑 **Owner & Creator:** <@{owner_discord_id}>\n"
            f"🔗 **Open-Source GitHub Repo:** {github_url}"
        ),
        color=discord.Color.from_rgb(37, 99, 235),
    )
    embed.add_field(
        name="📜 Server Rules",
        value=(
            "1. **Zero Scams / Cookie Loggers:** Never ask anyone for a `.ROBLOSECURITY` cookie, password, or HAR file — instant ban.\n"
            "2. **Respect Everyone:** No harassment, spam, unsolicited DM ads, or `@everyone` abuse.\n"
            "3. **Stay On-Topic:** Keep setup questions in `#sniper-support` and read `#security-audit` before running any local tool.\n"
            "4. **Manual Upgrades Only:** All paid Robux upgrades are handled strictly via the owner in `#pricing-and-upgrades`."
        ),
        inline=False,
    )
    embed.add_field(
        name="⚠️ Disclaimer",
        value=(
            "All tools and alerts are provided for educational and personal market-tracking purposes. "
            "Always test local scripts in `DRY_RUN=true` first and follow Roblox's Terms of Use."
        ),
        inline=False,
    )
    embed.set_footer(text="Click the button below to opt in/out of Free Alerts pings")
    return embed


def _build_security_audit_embed(github_url: str) -> discord.Embed:
    embed = discord.Embed(
        title="🔒 Security Audit & Zero-Cookie Guarantee",
        description=(
            "In the Roblox trading community, you should **never** blindly trust closed-source tools. "
            "Here is how both parts of this ecosystem protect your account:"
        ),
        color=discord.Color.from_rgb(34, 197, 94),
    )
    embed.add_field(
        name="1️⃣ Discord Deal Alerts = ZERO Cookies Required",
        value=(
            "• Both `#free-deal-alerts` and `#pro-instant-alerts` run on **100% public, unauthenticated market data** "
            "(Rolimon's public API + guest Roblox catalog lookups).\n"
            "• **You NEVER give this Discord bot or server your `.ROBLOSECURITY` cookie.**"
        ),
        inline=False,
    )
    embed.add_field(
        name="2️⃣ Open-Source Local Sniper (60-Second Self-Audit)",
        value=(
            f"• Full source code: {github_url}\n"
            "• Your local `.env` cookie is read **only** in `config.py` and attached **only** to official `*.roblox.com` "
            "requests inside `client.py`.\n"
            "• No obfuscated code, no compiled `.exe` binaries, no third-party telemetry, and `DRY_RUN=true` by default."
        ),
        inline=False,
    )
    embed.set_footer(text="Verify the source code yourself before ever pasting a cookie into your own local .env")
    return embed


def _build_download_embed(github_url: str, owner_discord_id: int) -> discord.Embed:
    embed = discord.Embed(
        title="⬇️ Download & Quick Setup (Free Open-Source Sniper)",
        description=(
            f"Built & maintained by **Owner & Creator** <@{owner_discord_id}>.\n"
            f"Get the latest release straight from GitHub:\n**{github_url}**"
        ),
        color=discord.Color.from_rgb(56, 189, 248),
    )
    embed.add_field(
        name="3-Step Windows Setup (No Coding Needed)",
        value=(
            "1. Install **Python 3.11+** from https://www.python.org/downloads/ *(check **Add python.exe to PATH**)*.\n"
            "2. On GitHub, click **`<> Code` → `Download ZIP`** and extract the folder.\n"
            "3. Double-click **`start_sniper.bat`** — it auto-installs packages and opens `.env` in Notepad.\n"
            "4. Paste your `.ROBLOSECURITY` cookie, adjust your `MIN_ROBUX_RESERVE` / `MAX_PRICE_PER_SNIPE` caps, "
            "test in `DRY_RUN=true`, then switch to `DRY_RUN=false` when ready."
        ),
        inline=False,
    )
    embed.add_field(
        name="Need Help?",
        value="Ask in `#sniper-support`, or check `#pricing-and-upgrades` for **1-on-1 Setup Service** or **Sniper Pro** instant alerts.",
        inline=False,
    )
    return embed


def _build_trade_bot_roadmap_embed() -> discord.Embed:
    embed = discord.Embed(
        title="🤖 Trade Bot Suite + Rolimon's Auto-Ads — Coming Soon",
        description=(
            "The next phase of this hub is our full **Classic Limited Trading Suite**, built to pair seamlessly "
            "with your sniped limiteds:"
        ),
        color=discord.Color.from_rgb(139, 92, 246),
    )
    embed.add_field(
        name="What's Coming",
        value=(
            "• **Automated Classic Trade Engine:** Smart upgrade/downgrade evaluation with strict anti-projected & anti-face guards.\n"
            "• **Rolimon's Auto-Ads:** Scheduled, rate-limit-safe trade ad posting to keep inbound offers flowing.\n"
            "• **Portfolio Analytics:** Clean value-gain tracking and Discord trade notifications.\n"
            "• **Sniper Pro Early Access:** Active `Sniper Pro` members get first access & bundle pricing."
        ),
        inline=False,
    )
    embed.set_footer(text="Click 'Notify Me' below to claim the Trade Bot Waitlist role")
    return embed


async def _channel_has_bot_message(channel: discord.TextChannel, bot_user_id: int) -> bool:
    try:
        async for msg in channel.history(limit=8):
            if msg.author.id == bot_user_id:
                return True
    except discord.Forbidden:
        return True
    return False


async def run_idempotent_server_setup(
    *,
    guild: discord.Guild,
    bot_user: discord.ClientUser,
    config: DiscordHubConfig,
    storage: HubStorage,
    tiers_data: dict[str, Any],
    upgrade_view: UpgradeView,
    waitlist_view: TradeBotWaitlistView,
    free_alerts_view: FreeAlertsOptInView,
) -> SetupSummary:
    """
    Idempotently creates all required roles, categories, channels, permissions,
    and initial embeds/views. Skips anything that already exists.
    """
    summary = SetupSummary([], [], [], [], [], [])

    # 1. Roles
    roles_by_name: dict[str, discord.Role] = {}
    for role_name, color, hoist in ROLE_SPECS:
        existing = discord.utils.get(guild.roles, name=role_name)
        if existing is not None:
            roles_by_name[role_name] = existing
            summary.roles_existing.append(role_name)
        else:
            created = await guild.create_role(
                name=role_name,
                color=color,
                hoist=hoist,
                mentionable=False,
                reason="Roblox Limited Hub /setup_server",
            )
            roles_by_name[role_name] = created
            summary.roles_created.append(role_name)
        storage.set_meta(f"role:{role_name}", str(roles_by_name[role_name].id))

    owner_member = guild.get_member(config.owner_discord_id)
    if owner_member is None:
        try:
            owner_member = await guild.fetch_member(config.owner_discord_id)
        except Exception:
            owner_member = None

    # Ensure the server owner holds the hoisted Owner & Creator badge role
    owner_role = roles_by_name.get("👑 Owner & Creator")
    if owner_member is not None and owner_role is not None and owner_role not in owner_member.roles:
        try:
            await owner_member.add_roles(owner_role, reason="Assign hoisted Owner & Creator role")
        except discord.Forbidden:
            pass

    bot_member = guild.me
    pro_role = roles_by_name["Sniper Pro"]

    def make_overwrites(mode: str) -> dict[discord.Role | discord.Member, discord.PermissionOverwrite]:
        overwrites: dict[discord.Role | discord.Member, discord.PermissionOverwrite] = {}
        if mode == "readonly":
            overwrites[guild.default_role] = discord.PermissionOverwrite(
                view_channel=True,
                send_messages=False,
                send_messages_in_threads=False,
                create_public_threads=False,
                create_private_threads=False,
                add_reactions=False,
            )
        elif mode == "open":
            overwrites[guild.default_role] = discord.PermissionOverwrite(
                view_channel=True,
                send_messages=True,
            )
        elif mode == "pro_private":
            overwrites[guild.default_role] = discord.PermissionOverwrite(view_channel=False)
            overwrites[pro_role] = discord.PermissionOverwrite(
                view_channel=True,
                send_messages=False,
                add_reactions=False,
            )
        elif mode == "owner_private":
            overwrites[guild.default_role] = discord.PermissionOverwrite(view_channel=False)

        if bot_member is not None:
            overwrites[bot_member] = discord.PermissionOverwrite(
                view_channel=True,
                send_messages=True,
                embed_links=True,
                manage_messages=True,
                read_message_history=True,
            )
        if owner_member is not None:
            overwrites[owner_member] = discord.PermissionOverwrite(
                view_channel=True,
                send_messages=True,
                embed_links=True,
                read_message_history=True,
            )
        return overwrites

    # 2. Categories & Channels
    channels_by_name: dict[str, discord.TextChannel] = {}
    for cat_name, ch_specs in CATEGORY_LAYOUT:
        category = discord.utils.find(
            lambda c: c.name.lower() == cat_name.lower(),
            guild.categories,
        )
        if category is None:
            category = await guild.create_category(
                name=cat_name,
                reason="Roblox Limited Hub /setup_server",
            )
            summary.categories_created.append(cat_name)

        for ch_name, mode, topic in ch_specs:
            channel = discord.utils.get(guild.text_channels, name=ch_name)
            if channel is not None:
                channels_by_name[ch_name] = channel
                summary.channels_existing.append(ch_name)
            else:
                channel = await guild.create_text_channel(
                    name=ch_name,
                    category=category,
                    topic=topic,
                    overwrites=make_overwrites(mode),
                    reason="Roblox Limited Hub /setup_server",
                )
                channels_by_name[ch_name] = channel
                summary.channels_created.append(ch_name)

            storage.set_meta(f"channel:{ch_name}", str(channel.id))

    # 3. Initial Embeds & Persistent Interactive Views (idempotent — skip if bot already posted)
    initial_posts: list[tuple[str, discord.Embed, discord.ui.View | None]] = [
        ("welcome-and-rules", _build_welcome_embed(config.github_repo_url, config.owner_discord_id), free_alerts_view),
        ("security-audit", _build_security_audit_embed(config.github_repo_url), None),
        ("jjs-snipes", build_jjs_settings_embed(config.github_repo_url), None),
        ("download-and-setup", _build_download_embed(config.github_repo_url, config.owner_discord_id), None),
        ("trade-bot-roadmap", _build_trade_bot_roadmap_embed(), waitlist_view),
        ("pricing-and-upgrades", build_pricing_embed(tiers_data, config.owner_discord_id), upgrade_view),
    ]

    for ch_name, embed, view in initial_posts:
        ch = channels_by_name.get(ch_name)
        if ch is None:
            continue
        if not await _channel_has_bot_message(ch, bot_user.id):
            if view is not None:
                await ch.send(embed=embed, view=view, allowed_mentions=SAFE_ALLOWED_MENTIONS)
            else:
                await ch.send(embed=embed, allowed_mentions=SAFE_ALLOWED_MENTIONS)
            summary.messages_posted.append(ch_name)

    return summary
