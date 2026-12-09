import asyncio
import logging
import socket
import time
from dataclasses import dataclass
from typing import Any

import aiohttp

from config import SniperConfig

log = logging.getLogger("sniper.client")

CSRF_CHALLENGE_URL = "https://catalog.roblox.com/v1/catalog/items/details"
CHALLENGE_HEADER_KEYS = frozenset({
    "rblx-challenge-id",
    "rblx-challenge-type",
    "rblx-challenge-metadata",
})
CHALLENGE_BODY_MARKERS = (
    "blocksession",
    "session blocked",
    "challenge required",
    "captcha",
    "two-step",
    "twostepverification",
)


@dataclass
class TimedResponse:
    status: int
    data: Any
    elapsed_ms: float
    headers: dict[str, str]


def detect_challenge_or_block(
    status: int,
    headers: dict[str, str],
    data: Any,
) -> str | None:
    """
    Detects Roblox `blocksession`, `rblx-challenge-*` headers, captcha/2FA challenges,
    or unauthorized session invalidation so the sniper pauses immediately instead of blind-retrying.
    Normal CSRF token refreshes (HTTP 403 with x-csrf-token and no challenge/blocksession) return None.
    """
    lower_headers = {k.lower(): v for k, v in headers.items()}

    for key in CHALLENGE_HEADER_KEYS:
        if key in lower_headers:
            ctype = lower_headers.get("rblx-challenge-type", key)
            return f"Roblox challenge header detected ({ctype})"

    body_text = str(data).lower() if data is not None else ""
    if "blocksession" in body_text or "session blocked" in body_text:
        return f"Roblox blocksession detected (HTTP {status})"

    if status == 401:
        return "HTTP 401 Unauthorized (session invalidated or expired)"

    if status in (400, 403):
        # Routine CSRF challenge has x-csrf-token header and no block/captcha markers
        if status == 403 and "x-csrf-token" in lower_headers:
            for marker in CHALLENGE_BODY_MARKERS:
                if marker in body_text:
                    return f"Roblox challenge in HTTP {status} ({marker})"
            return None
        for marker in CHALLENGE_BODY_MARKERS:
            if marker in body_text:
                return f"Roblox challenge in HTTP {status} ({marker})"

    return None


class RobloxClient:
    def __init__(self, config: SniperConfig) -> None:
        self.config = config
        self._roblox_session: aiohttp.ClientSession | None = None
        self._public_session: aiohttp.ClientSession | None = None
        self._csrf_token: str = ""
        self._csrf_lock = asyncio.Lock()
        self.user_id: int | None = None
        self.robux_balance: int | None = None
        self.challenge_pause_until: float = 0.0
        self.challenge_reason: str | None = None

    def is_challenge_paused(self) -> bool:
        if self.challenge_pause_until <= 0.0:
            return False
        if time.monotonic() >= self.challenge_pause_until:
            log.info("Challenge/blocksession pause expired — resuming cautiously.")
            self.challenge_pause_until = 0.0
            self.challenge_reason = None
            return False
        return True

    def challenge_remaining_seconds(self) -> float:
        return max(0.0, self.challenge_pause_until - time.monotonic())

    def trigger_challenge_pause(self, reason: str) -> None:
        now = time.monotonic()
        pause_secs = float(self.config.challenge_pause_seconds)
        already_paused = now < self.challenge_pause_until
        self.challenge_pause_until = max(self.challenge_pause_until, now + pause_secs)
        self.challenge_reason = reason
        if not already_paused:
            log.critical(
                "PAUSING SNIPER FOR %.0fs — %s (zero blind retries to protect account & Trade Bot)",
                pause_secs,
                reason,
            )

    async def start(self) -> None:
        timeout = aiohttp.ClientTimeout(total=self.config.request_timeout_seconds)

        # Persistent connector reuses TCP sockets & TLS handshakes across requests.
        # Force IPv4 (AF_INET) to avoid Windows IPv6 stall/timeout spikes on Roblox endpoints.
        roblox_connector = aiohttp.TCPConnector(
            limit=100,
            family=socket.AF_INET,
            ttl_dns_cache=300,
            keepalive_timeout=60,
            enable_cleanup_closed=True,
        )
        public_connector = aiohttp.TCPConnector(
            limit=30,
            family=socket.AF_INET,
            ttl_dns_cache=300,
            keepalive_timeout=60,
        )

        self._roblox_session = aiohttp.ClientSession(
            connector=roblox_connector,
            timeout=timeout,
            headers={
                "Cookie": f".ROBLOSECURITY={self.config.roblosecurity}",
                "Accept": "application/json",
                "Content-Type": "application/json",
                "User-Agent": "RobloxSniper/2.0",
            },
        )
        self._public_session = aiohttp.ClientSession(
            connector=public_connector,
            timeout=timeout,
            headers={
                "Accept": "application/json",
                "User-Agent": "RobloxSniper/2.0",
            },
        )

        await self.verify_auth()
        await self.refresh_csrf()

    async def close(self) -> None:
        if self._roblox_session:
            await self._roblox_session.close()
        if self._public_session:
            await self._public_session.close()

    async def verify_auth(self) -> dict[str, Any]:
        resp = await self.roblox_request("GET", "https://users.roblox.com/v1/users/authenticated")
        if resp.status != 200 or not isinstance(resp.data, dict):
            raise RuntimeError(f"Authentication failed (HTTP {resp.status}). Check .ROBLOSECURITY.")
        self.user_id = int(resp.data["id"])
        balance = await self.get_robux_balance()
        bal_str = f"{balance:,} R$" if balance is not None else "unknown"
        log.info(
            "Authenticated as %s (ID: %s) | Balance: %s [%0.1f ms]",
            resp.data.get("name"),
            self.user_id,
            bal_str,
            resp.elapsed_ms,
        )
        return resp.data

    async def get_robux_balance(self) -> int | None:
        if self.user_id is None or self.is_challenge_paused():
            return self.robux_balance
        url = f"https://economy.roblox.com/v1/users/{self.user_id}/currency"
        try:
            resp = await self.roblox_request("GET", url, require_csrf=False, retry_429=False)
            if resp.status == 200 and isinstance(resp.data, dict) and "robux" in resp.data:
                self.robux_balance = int(resp.data["robux"])
                return self.robux_balance
        except Exception as exc:
            log.warning("Failed to fetch live Robux balance: %s: %s", type(exc).__name__, exc)
        return self.robux_balance

    async def refresh_csrf(self, failed_token: str | None = None) -> str:
        """
        Fetches a fresh X-CSRF-TOKEN using a lock so concurrent 403s do not
        trigger redundant token challenges. Uses a harmless POST endpoint with
        no token header rather than /v2/logout so the cookie is never invalidated.
        """
        async with self._csrf_lock:
            if failed_token is not None and self._csrf_token and self._csrf_token != failed_token:
                return self._csrf_token

            assert self._roblox_session is not None
            t0 = time.perf_counter()
            async with self._roblox_session.post(CSRF_CHALLENGE_URL, json={"items": []}) as resp:
                elapsed_ms = (time.perf_counter() - t0) * 1000
                resp_headers = dict(resp.headers)
                data = await self._safe_json(resp)
                challenge = detect_challenge_or_block(resp.status, resp_headers, data)
                if challenge:
                    self.trigger_challenge_pause(challenge)
                    raise RuntimeError(challenge)

                token = resp.headers.get("x-csrf-token")
                if not token:
                    raise RuntimeError(
                        f"Failed to retrieve X-CSRF-TOKEN (HTTP {resp.status}). Cookie may be invalid."
                    )
                self._csrf_token = token
                log.info("CSRF token refreshed [%0.1f ms]", elapsed_ms)
                return self._csrf_token

    async def csrf_refresh_loop(self, stop_event: asyncio.Event) -> None:
        while not stop_event.is_set():
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=self.config.csrf_refresh_seconds)
                break
            except asyncio.TimeoutError:
                if self.is_challenge_paused():
                    continue
                try:
                    await self.refresh_csrf()
                except Exception as exc:
                    log.warning("Background CSRF refresh failed: %s: %s", type(exc).__name__, exc)

    async def public_request(
        self,
        method: str,
        url: str,
        *,
        json_body: dict[str, Any] | None = None,
    ) -> TimedResponse:
        assert self._public_session is not None
        t0 = time.perf_counter()
        async with self._public_session.request(method, url, json=json_body) as resp:
            elapsed_ms = (time.perf_counter() - t0) * 1000
            data = await self._safe_json(resp)
            return TimedResponse(resp.status, data, elapsed_ms, dict(resp.headers))

    async def roblox_request(
        self,
        method: str,
        url: str,
        *,
        json_body: dict[str, Any] | None = None,
        require_csrf: bool = False,
        retry_429: bool = True,
        retry_disconnect: bool = False,
    ) -> TimedResponse:
        assert self._roblox_session is not None

        if self.is_challenge_paused():
            return TimedResponse(429, {"paused": True, "reason": self.challenge_reason}, 0.0, {})

        csrf_retried = False
        disconnect_retried = False
        attempt_429 = 0

        while True:
            headers: dict[str, str] = {}
            sent_token = self._csrf_token
            if require_csrf:
                if not sent_token:
                    sent_token = await self.refresh_csrf()
                headers["X-CSRF-TOKEN"] = sent_token

            t0 = time.perf_counter()
            try:
                async with self._roblox_session.request(
                    method, url, json=json_body, headers=headers
                ) as resp:
                    elapsed_ms = (time.perf_counter() - t0) * 1000
                    resp_headers = dict(resp.headers)
                    data = await self._safe_json(resp)
                    status = resp.status
                    new_csrf_header = resp.headers.get("x-csrf-token")
            except aiohttp.ServerDisconnectedError:
                if retry_disconnect and not disconnect_retried:
                    disconnect_retried = True
                    continue
                raise

            # Immediate pause on blocksession or unexpected Roblox challenge (NO blind retries!)
            challenge = detect_challenge_or_block(status, resp_headers, data)
            if challenge:
                self.trigger_challenge_pause(challenge)
                return TimedResponse(status, data, elapsed_ms, resp_headers)

            # Routine CSRF refresh and retry on 403
            if status == 403 and "x-csrf-token" in {k.lower() for k in resp_headers} and not csrf_retried:
                if new_csrf_header:
                    async with self._csrf_lock:
                        self._csrf_token = new_csrf_header
                    log.warning(
                        "403 CSRF mismatch on %s — updated token from response header [%0.1f ms]",
                        url,
                        elapsed_ms,
                    )
                else:
                    await self.refresh_csrf(failed_token=sent_token)
                csrf_retried = True
                continue

            # Clean backoff on HTTP 429 rate limits (protects separate Trade Bot on same IP)
            if status == 429 and retry_429 and attempt_429 < self.config.max_retries_429:
                attempt_429 += 1
                retry_after = resp_headers.get("Retry-After") or resp_headers.get("retry-after")
                delay = (
                    max(float(retry_after), 2.0)
                    if retry_after and retry_after.replace(".", "", 1).isdigit()
                    else self.config.base_backoff_seconds * (2 ** (attempt_429 - 1))
                )
                log.warning(
                    "HTTP 429 on %s — backing off %.2fs (attempt %d/%d) [%0.1f ms]",
                    url,
                    delay,
                    attempt_429,
                    self.config.max_retries_429,
                    elapsed_ms,
                )
                await asyncio.sleep(delay)
                continue

            return TimedResponse(status, data, elapsed_ms, resp_headers)

    @staticmethod
    async def _safe_json(resp: aiohttp.ClientResponse) -> Any:
        try:
            return await resp.json(content_type=None)
        except Exception:
            return await resp.text()
