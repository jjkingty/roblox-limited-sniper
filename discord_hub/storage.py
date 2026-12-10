from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
from typing import Any, Iterator

# Supported paid subscription tiers mapped to Discord role names
TIER_ROLE_MAP: dict[str, str] = {
    "sniper_pro": "Sniper Pro",
    "trade_bot_vip": "Trade Bot VIP",
}


@dataclass(frozen=True)
class SubscriptionRecord:
    user_id: int
    tier: str
    role_name: str
    granted_by: int
    granted_at: datetime
    expires_at: datetime | None  # None == Lifetime
    active: bool

    @property
    def is_lifetime(self) -> bool:
        return self.expires_at is None

    def days_remaining(self, now: datetime | None = None) -> float | None:
        if self.expires_at is None:
            return None
        ref = now or datetime.now(timezone.utc)
        delta = self.expires_at - ref
        return max(0.0, delta.total_seconds() / 86400.0)


class HubStorage:
    """
    Lightweight SQLite persistence for paid subscriptions, upgrade leads,
    and provisioned server channel/role IDs.
    """

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS subscriptions (
                    user_id     INTEGER NOT NULL,
                    tier        TEXT    NOT NULL,
                    role_name   TEXT    NOT NULL,
                    granted_by  INTEGER NOT NULL,
                    granted_at  TEXT    NOT NULL,
                    expires_at  TEXT,
                    active      INTEGER NOT NULL DEFAULT 1,
                    PRIMARY KEY (user_id, tier)
                );

                CREATE TABLE IF NOT EXISTS upgrade_leads (
                    id           INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id      INTEGER NOT NULL,
                    user_tag     TEXT    NOT NULL,
                    tier_id      TEXT    NOT NULL,
                    tier_name    TEXT    NOT NULL,
                    price_robux  INTEGER,
                    created_at   TEXT    NOT NULL
                );

                CREATE TABLE IF NOT EXISTS hub_meta (
                    key   TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                """
            )

    def set_meta(self, key: str, value: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO hub_meta (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, str(value)),
            )

    def get_meta(self, key: str) -> str | None:
        with self._connect() as conn:
            row = conn.execute("SELECT value FROM hub_meta WHERE key = ?", (key,)).fetchone()
            return str(row["value"]) if row else None

    def get_int_meta(self, key: str) -> int | None:
        val = self.get_meta(key)
        if val is None:
            return None
        try:
            return int(val)
        except ValueError:
            return None

    def grant_access(
        self,
        *,
        user_id: int,
        tier: str,
        days: int,
        granted_by: int,
        now: datetime | None = None,
    ) -> SubscriptionRecord:
        if tier not in TIER_ROLE_MAP:
            raise ValueError(f"Unsupported tier '{tier}'. Expected one of: {list(TIER_ROLE_MAP)}")
        if days < 0:
            raise ValueError("days must be >= 0 (use 0 for lifetime)")

        ts = now or datetime.now(timezone.utc)
        expires_at = None if days == 0 else ts + timedelta(days=days)
        role_name = TIER_ROLE_MAP[tier]

        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO subscriptions (user_id, tier, role_name, granted_by, granted_at, expires_at, active)
                VALUES (?, ?, ?, ?, ?, ?, 1)
                ON CONFLICT(user_id, tier) DO UPDATE SET
                    role_name  = excluded.role_name,
                    granted_by = excluded.granted_by,
                    granted_at = excluded.granted_at,
                    expires_at = excluded.expires_at,
                    active     = 1
                """,
                (
                    int(user_id),
                    tier,
                    role_name,
                    int(granted_by),
                    ts.isoformat(),
                    expires_at.isoformat() if expires_at is not None else None,
                ),
            )

        return SubscriptionRecord(
            user_id=int(user_id),
            tier=tier,
            role_name=role_name,
            granted_by=int(granted_by),
            granted_at=ts,
            expires_at=expires_at,
            active=True,
        )

    def revoke_access(self, *, user_id: int, tier: str) -> bool:
        if tier not in TIER_ROLE_MAP:
            raise ValueError(f"Unsupported tier '{tier}'. Expected one of: {list(TIER_ROLE_MAP)}")
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE subscriptions SET active = 0 WHERE user_id = ? AND tier = ? AND active = 1",
                (int(user_id), tier),
            )
            return cur.rowcount > 0

    def list_active_subscriptions(self) -> list[SubscriptionRecord]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM subscriptions WHERE active = 1 ORDER BY tier ASC, granted_at DESC"
            ).fetchall()
        return [self._row_to_sub(r) for r in rows]

    def get_expired_active_subscriptions(self, now: datetime | None = None) -> list[SubscriptionRecord]:
        ref = now or datetime.now(timezone.utc)
        active = self.list_active_subscriptions()
        return [s for s in active if s.expires_at is not None and s.expires_at <= ref]

    def mark_expired(self, *, user_id: int, tier: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE subscriptions SET active = 0 WHERE user_id = ? AND tier = ?",
                (int(user_id), tier),
            )

    def record_upgrade_lead(
        self,
        *,
        user_id: int,
        user_tag: str,
        tier_id: str,
        tier_name: str,
        price_robux: int | None,
        now: datetime | None = None,
    ) -> int:
        ts = now or datetime.now(timezone.utc)
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO upgrade_leads (user_id, user_tag, tier_id, tier_name, price_robux, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (int(user_id), user_tag, tier_id, tier_name, price_robux, ts.isoformat()),
            )
            return int(cur.lastrowid)

    def list_recent_leads(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM upgrade_leads ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    @staticmethod
    def _row_to_sub(row: sqlite3.Row) -> SubscriptionRecord:
        return SubscriptionRecord(
            user_id=int(row["user_id"]),
            tier=str(row["tier"]),
            role_name=str(row["role_name"]),
            granted_by=int(row["granted_by"]),
            granted_at=datetime.fromisoformat(str(row["granted_at"])),
            expires_at=datetime.fromisoformat(str(row["expires_at"])) if row["expires_at"] else None,
            active=bool(row["active"]),
        )
