from dataclasses import dataclass, field
import json
import os
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

HUB_DIR = Path(__file__).resolve().parent
REPO_ROOT = HUB_DIR.parent
load_dotenv(REPO_ROOT / ".env")

GITHUB_REPO_URL = "https://github.com/jjkingty/roblox-limited-sniper"


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return int(raw.strip().replace("_", "").replace(",", ""))


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return float(raw.strip())


def _env_discount(name: str, default: float) -> float:
    val = _env_float(name, default)
    return val / 100.0 if val > 1.0 else val


def load_tiers_config(path: Path | None = None) -> dict[str, Any]:
    tiers_path = path or (HUB_DIR / "tiers.json")
    with tiers_path.open("r", encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, dict) or not isinstance(data.get("tiers"), list):
        raise ValueError(f"Invalid tiers config format in {tiers_path}")
    return data


def get_purchasable_tiers(tiers_data: dict[str, Any]) -> list[dict[str, Any]]:
    return [t for t in tiers_data.get("tiers", []) if t.get("purchasable") is True]


def find_tier_by_id(tiers_data: dict[str, Any], tier_id: str) -> dict[str, Any] | None:
    for tier in tiers_data.get("tiers", []):
        if tier.get("id") == tier_id:
            return tier
    return None


@dataclass(frozen=True)
class DiscordHubConfig:
    # Discord Bot Credentials (NEVER logged or committed)
    bot_token: str = field(default_factory=lambda: os.getenv("DISCORD_BOT_TOKEN", "").strip())
    guild_id: int = field(default_factory=lambda: _env_int("DISCORD_GUILD_ID", 0))
    owner_discord_id: int = field(default_factory=lambda: _env_int("OWNER_DISCORD_ID", 0))
    discord_invite_url: str = field(default_factory=lambda: os.getenv("DISCORD_INVITE_URL", "").strip())

    # Zero-Cookie Deal Alert Feed Settings (100% isolated from personal auto-buyer)
    feed_enabled: bool = field(
        default_factory=lambda: os.getenv("HUB_FEED_ENABLED", "true").strip().lower() in ("1", "true", "yes", "on")
    )
    free_alert_delay_seconds: float = field(
        default_factory=lambda: _env_float("HUB_FREE_ALERT_DELAY_SECONDS", 90.0)
    )
    feed_poll_interval_seconds: float = field(
        default_factory=lambda: _env_float("HUB_POLL_INTERVAL_SECONDS", 12.0)
    )
    feed_batch_stagger_seconds: float = 1.5
    feed_allowlist_refresh_seconds: int = 600
    feed_min_discount_pct: float = field(
        default_factory=lambda: _env_discount("HUB_MIN_DISCOUNT_PCT", 0.18)
    )
    feed_lower_demand_discount_pct: float = field(
        default_factory=lambda: _env_discount("HUB_LOWER_DEMAND_DISCOUNT_PCT", 0.22)
    )
    feed_min_demand: int = field(default_factory=lambda: _env_int("HUB_MIN_DEMAND", 2))
    feed_max_targets: int = field(default_factory=lambda: _env_int("HUB_MAX_TARGETS", 240))
    feed_min_baseline: int = field(default_factory=lambda: _env_int("HUB_MIN_BASELINE", 1_000))
    feed_max_baseline: int = field(default_factory=lambda: _env_int("HUB_MAX_BASELINE", 25_000))
    feed_max_unvalued_baseline: int = field(default_factory=lambda: _env_int("HUB_MAX_UNVALUED_BASELINE", 9_500))
    feed_min_unvalued_favorites: int = field(default_factory=lambda: _env_int("HUB_MIN_UNVALUED_FAVORITES", 4_000))
    feed_request_timeout_seconds: float = 10.0

    # Local Persistence & Logs (all gitignored)
    db_path: Path = field(default_factory=lambda: HUB_DIR / "data" / "hub.db")
    tiers_path: Path = field(default_factory=lambda: HUB_DIR / "tiers.json")
    log_path: Path = field(default_factory=lambda: HUB_DIR / "data" / "discord_hub.log")
    github_repo_url: str = GITHUB_REPO_URL

    def validate(self) -> None:
        if not self.bot_token or "PASTE" in self.bot_token:
            raise ValueError("DISCORD_BOT_TOKEN is missing from .env")
        if self.guild_id <= 0:
            raise ValueError("DISCORD_GUILD_ID is missing or invalid in .env")
        if self.owner_discord_id <= 0:
            raise ValueError("OWNER_DISCORD_ID is missing or invalid in .env")
        if self.free_alert_delay_seconds < 0:
            raise ValueError("HUB_FREE_ALERT_DELAY_SECONDS cannot be negative")
        if not (0.0 < self.feed_min_discount_pct < 1.0):
            raise ValueError("HUB_MIN_DISCOUNT_PCT must be between 0 and 1")
        if not (0.0 < self.feed_lower_demand_discount_pct < 1.0):
            raise ValueError("HUB_LOWER_DEMAND_DISCOUNT_PCT must be between 0 and 1")
