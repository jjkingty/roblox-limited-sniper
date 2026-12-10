import os
from dataclasses import dataclass, field
from pathlib import Path
from dotenv import load_dotenv

from liquid_targets import LIQUID_SUB_6K_IDS

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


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
    """
    Accepts decimal fractions (e.g. 0.25) or whole percentages (e.g. 25)
    and normalizes to a decimal fraction in (0.0, 1.0).
    """
    val = _env_float(name, default)
    return val / 100.0 if val > 1.0 else val


@dataclass(frozen=True)
class SniperConfig:
    # Credentials
    roblosecurity: str = field(default_factory=lambda: os.getenv("ROBLOSECURITY", "").strip())
    discord_webhook_url: str = field(default_factory=lambda: os.getenv("DISCORD_WEBHOOK_URL", "").strip())

    # Mode & NON-NEGOTIABLE Financial Guardrails
    dry_run: bool = field(default_factory=lambda: _env_bool("DRY_RUN", True))
    min_robux_reserve: int = field(default_factory=lambda: _env_int("MIN_ROBUX_RESERVE", 0))
    max_price_per_snipe: int = field(default_factory=lambda: _env_int("MAX_PRICE_PER_SNIPE", 5_000))
    max_spend_per_session: int = field(default_factory=lambda: _env_int("MAX_SPEND_PER_SESSION", 10_000))

    # Profitability & Trap Filters (Pre-computed in background allowlist)
    min_discount_pct: float = field(default_factory=lambda: _env_discount("MIN_DISCOUNT_PCT", 0.18))
    lower_demand_discount_pct: float = field(default_factory=lambda: _env_discount("LOWER_DEMAND_DISCOUNT_PCT", 0.22))
    min_demand: int = field(default_factory=lambda: _env_int("MIN_DEMAND", 2))  # 2=Normal, 3=High, 4=Amazing
    skip_projected: bool = True             # Always exclude Rolimon's-flagged projected items
    min_sales_7d: int = field(default_factory=lambda: _env_int("MIN_SALES_7D", 7))
    include_liquid_unvalued: bool = field(default_factory=lambda: _env_bool("INCLUDE_LIQUID_UNVALUED", True))
    max_targets: int = field(default_factory=lambda: _env_int("MAX_TARGETS", 240))
    min_unvalued_favorites: int = field(default_factory=lambda: _env_int("MIN_UNVALUED_FAVORITES", 4_000))
    min_baseline_value: int | None = field(default_factory=lambda: _env_int("MIN_BASELINE_VALUE", 1_000))
    max_baseline_value: int | None = field(default_factory=lambda: _env_int("MAX_BASELINE_VALUE", 25_000))
    max_unvalued_baseline: int = field(default_factory=lambda: _env_int("MAX_UNVALUED_BASELINE", 9_500))

    # Optional explicit exclusions & curated liquid unvalued fallback list
    excluded_asset_ids: tuple[int, ...] = (
        130213380,       # ROBLOX Madness Face
        494291269,       # Super Super Happy Face
        2409285794,      # Playful Vampire
        76233968067050,  # Snowflake Eyes
        241542424,       # Friendly Fedora (historically drops in December)
    )
    liquid_unvalued_ids: tuple[int, ...] = LIQUID_SUB_6K_IDS

    # Background Pre-Warming, Rate-Limit & Challenge Safety (coexists safely with separate Trade Bot)
    batch_size: int = 120                   # Roblox catalog details max is 120 items per POST
    poll_interval_seconds: float = field(default_factory=lambda: _env_float("POLL_INTERVAL_SECONDS", 1.6))
    batch_stagger_seconds: float = 0.5      # Gentle stagger if >1 batch so IP isn't starved
    rolimons_refresh_seconds: int = 600     # Rebuild pre-computed classic allowlist every 10 minutes
    csrf_refresh_seconds: int = 240         # Proactively refresh CSRF token every 4 minutes
    liquidity_cache_seconds: int = 3600     # Cache 7-day resale median & volume for 1 hour
    prewarm_initial_delay_seconds: float = 2.2  # Gentle background pacing during initial warm-up
    prewarm_keepalive_seconds: float = 25.0     # Refresh 1 item every 25s to keep apis.roblox.com TLS hot
    request_timeout_seconds: float = field(default_factory=lambda: _env_float("REQUEST_TIMEOUT_SECONDS", 8.0))
    max_retries_429: int = 3
    base_backoff_seconds: float = 2.0
    challenge_pause_seconds: int = field(default_factory=lambda: _env_int("CHALLENGE_PAUSE_SECONDS", 600))
    status_print_interval_seconds: float = 5.0

    # Alerts & Files
    alert_sound_on_buy: bool = True
    deals_log_path: str = "deals.log"
    runtime_log_path: str = "sniper.log"
    pid_file_path: str = "sniper.pid"

    def validate(self) -> None:
        if (
            not self.roblosecurity
            or "PASTE-YOUR-COOKIE-HERE" in self.roblosecurity
            or self.roblosecurity.endswith("...")
        ):
            raise ValueError(
                "ROBLOSECURITY is missing or still set to the placeholder in .env. "
                "Open .env, paste your real .ROBLOSECURITY cookie, save, and restart."
            )
        if self.min_robux_reserve < 0:
            raise ValueError("MIN_ROBUX_RESERVE cannot be negative")
        if self.max_price_per_snipe <= 0:
            raise ValueError("MAX_PRICE_PER_SNIPE must be > 0")
        if self.max_spend_per_session <= 0:
            raise ValueError("MAX_SPEND_PER_SESSION must be > 0")
        if not (0.0 < self.min_discount_pct < 1.0):
            raise ValueError("MIN_DISCOUNT_PCT must be between 0 and 1 (or 0 and 100)")
        if not (0.0 < self.lower_demand_discount_pct < 1.0):
            raise ValueError("LOWER_DEMAND_DISCOUNT_PCT must be between 0 and 1 (or 0 and 100)")
        if self.batch_size < 1 or self.batch_size > 120:
            raise ValueError("batch_size must be between 1 and 120")
