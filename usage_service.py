"""Persistent usage metering and plan entitlements (payment-provider neutral)."""
from __future__ import annotations

import os
from datetime import datetime, timezone

from database import db


PLANS = {
    "free": {
        "name": "Free",
        "limits": {
            "chat": 500,
            "images": 10,
            "tool_calls": 100,
            "documents": 100,
        },
        "features": [
            "chat",
            "memory",
            "basic_files",
            "web_search",
        ],
    },

    "plus": {
        "name": "Plus",
        "limits": {
            "chat": 3000,
            "images": 100,
            "tool_calls": 1000,
            "documents": 1000,
        },
        "features": [
            "chat",
            "memory",
            "files",
            "web_search",
            "priority_routing",
        ],
    },

    "pro": {
        "name": "Pro",
        "limits": {
            "chat": 10000,
            "images": 500,
            "tool_calls": 5000,
            "documents": 5000,
        },
        "features": [
            "chat",
            "memory",
            "files",
            "web_search",
            "priority_routing",
            "advanced_tools",
        ],
    },
}


class PlanLimitError(ValueError):
    pass


def initialize_usage_database():
    with db() as connection:
        connection.execute("""
            CREATE TABLE IF NOT EXISTS usage_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                feature TEXT NOT NULL,
                provider TEXT,
                units INTEGER NOT NULL DEFAULT 1,
                metadata TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(user_id)
                    REFERENCES users(id)
                    ON DELETE CASCADE
            )
        """)

        connection.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_usage_user_date
            ON usage_events(user_id, created_at)
            """
        )

        connection.execute("""
            CREATE TABLE IF NOT EXISTS user_subscriptions (
                user_id INTEGER PRIMARY KEY,
                plan_id TEXT NOT NULL DEFAULT 'free',
                status TEXT NOT NULL DEFAULT 'active',
                provider TEXT,
                provider_customer_id TEXT,
                provider_subscription_id TEXT,
                current_period_end TEXT,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(user_id)
                    REFERENCES users(id)
                    ON DELETE CASCADE
            )
        """)


def _month_start():
    now = datetime.now(timezone.utc)

    return now.replace(
        day=1,
        hour=0,
        minute=0,
        second=0,
        microsecond=0,
    ).strftime("%Y-%m-%d %H:%M:%S")


def record_usage(
    user_id,
    feature,
    provider=None,
    units=1,
    metadata=None
):
    if not isinstance(user_id, int) or user_id <= 0:
        return

    if feature not in {
        "chat",
        "images",
        "tool_calls",
        "documents",
    }:
        raise ValueError("Unknown usage feature.")

    units = max(
        1,
        min(int(units), 100000)
    )

    initialize_usage_database()

    import json

    with db() as connection:
        connection.execute(
            """
            INSERT INTO usage_events(
                user_id,
                feature,
                provider,
                units,
                metadata
            )
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                user_id,
                feature,
                (provider or "")[:80] or None,
                units,
                json.dumps(metadata or {})[:2000],
            ),
        )


def get_user_plan(user_id):
    initialize_usage_database()

    with db() as connection:
        row = connection.execute(
            """
            SELECT plan_id, status, current_period_end
            FROM user_subscriptions
            WHERE user_id = ?
            """,
            (user_id,),
        ).fetchone()

    plan_id = (
        row["plan_id"]
        if row and row["status"] in {"active", "trialing"}
        else "free"
    )

    if plan_id not in PLANS:
        plan_id = "free"

    return {
        "id": plan_id,
        **PLANS[plan_id],
        "status": row["status"] if row else "active",
        "current_period_end": (
            row["current_period_end"] if row else None
        ),
    }


def set_user_plan(
    user_id,
    plan_id,
    status="active",
    provider=None,
    customer_id=None,
    subscription_id=None,
    period_end=None
):
    """Called only by a verified payment webhook/admin workflow, never by a client."""

    if (
        plan_id not in PLANS
        or status not in {
            "active",
            "trialing",
            "past_due",
            "cancelled",
        }
    ):
        raise ValueError("Invalid subscription update.")

    initialize_usage_database()

    with db() as connection:
        connection.execute(
            """
            INSERT INTO user_subscriptions(
                user_id,
                plan_id,
                status,
                provider,
                provider_customer_id,
                provider_subscription_id,
                current_period_end,
                updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(user_id) DO UPDATE SET
                plan_id=excluded.plan_id,
                status=excluded.status,
                provider=excluded.provider,
                provider_customer_id=excluded.provider_customer_id,
                provider_subscription_id=excluded.provider_subscription_id,
                current_period_end=excluded.current_period_end,
                updated_at=CURRENT_TIMESTAMP
            """,
            (
                user_id,
                plan_id,
                status,
                provider,
                customer_id,
                subscription_id,
                period_end,
            ),
        )


def get_usage_summary(user_id):
    initialize_usage_database()

    start = _month_start()

    with db() as connection:
        rows = connection.execute(
            """
            SELECT feature, SUM(units) AS total
            FROM usage_events
            WHERE user_id = ? AND created_at >= ?
            GROUP BY feature
            """,
            (user_id, start),
        ).fetchall()

    used = {
        row["feature"]: int(row["total"] or 0)
        for row in rows
    }

    plan = get_user_plan(user_id)

    return {
        "plan": {
            "id": plan["id"],
            "name": plan["name"],
            "status": plan["status"],
        },

        "period": {
            "starts_at": start,
            "timezone": "UTC",
        },

        "usage": {
            feature: {
                "used": used.get(feature, 0),
                "limit": limit,
                "remaining": max(
                    0,
                    limit - used.get(feature, 0)
                ),
            }
            for feature, limit in plan["limits"].items()
        },

        "limits_enforced": (
            os.getenv("AETHERY_ENFORCE_PLAN_LIMITS", "0") == "1"
        ),
    }


def check_plan_limit(
    user_id,
    feature,
    units=1
):
    """Limits are metered by default; enforcement is opt-in during beta."""

    if os.getenv("AETHERY_ENFORCE_PLAN_LIMITS", "0") != "1":
        return

    summary = get_usage_summary(user_id)
    item = summary["usage"].get(feature)

    if (
        item
        and item["used"] + max(1, int(units)) > item["limit"]
    ):
        raise PlanLimitError(
            f"You have reached this month's {feature} limit "
            f"for the {summary['plan']['name']} plan."
        )


def count_recent_usage(
    user_id,
    feature,
    window_seconds
):
    initialize_usage_database()

    with db() as connection:
        row = connection.execute(
            """
            SELECT COALESCE(SUM(units), 0) AS total
            FROM usage_events
            WHERE user_id = ?
              AND feature = ?
              AND created_at >= datetime('now', ?)
            """,
            (
                user_id,
                feature,
                f"-{max(1, int(window_seconds))} seconds",
            ),
        ).fetchone()

    return int(row["total"] or 0)