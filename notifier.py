import logging

from client import RobloxClient
from config import SniperConfig

log = logging.getLogger("sniper.notifier")


class DiscordNotifier:
    def __init__(self, client: RobloxClient, config: SniperConfig) -> None:
        self.client = client
        self.webhook_url = config.discord_webhook_url

    async def send_alert(
        self,
        *,
        title: str,
        asset_id: int,
        item_name: str,
        price: int,
        baseline: int,
        discount_pct: float,
        latency_ms: float,
        status_note: str,
        rolimons_value: int = 0,
        rap: int = 0,
        color: int = 0x2ECC71,
    ) -> None:
        if not self.webhook_url:
            return

        val_display = f"{rolimons_value:,} R$" if rolimons_value > 0 else "Unvalued"
        rap_display = f"{rap:,} R$" if rap > 0 else "N/A"
        payload = {
            "embeds": [
                {
                    "title": title,
                    "url": f"https://www.roblox.com/catalog/{asset_id}",
                    "color": color,
                    "fields": [
                        {"name": "Item", "value": f"{item_name} (`{asset_id}`)", "inline": False},
                        {"name": "Listed Price", "value": f"{price:,} R$", "inline": True},
                        {"name": "Rolimon's Value", "value": val_display, "inline": True},
                        {"name": "RAP", "value": rap_display, "inline": True},
                        {"name": "Clean Baseline", "value": f"{baseline:,} R$", "inline": True},
                        {"name": "Discount", "value": f"-{discount_pct:.1f}%", "inline": True},
                        {"name": "Detection Latency", "value": f"{latency_ms:.1f} ms", "inline": True},
                        {"name": "Status", "value": status_note, "inline": False},
                    ],
                }
            ]
        }

        try:
            resp = await self.client.public_request("POST", self.webhook_url, json_body=payload)
            if resp.status not in (200, 204):
                log.warning("Discord webhook returned HTTP %d", resp.status)
        except Exception as exc:
            log.warning("Discord webhook error: %s: %s", type(exc).__name__, exc)
