"""API spend of the running calendar month, taken from ARIA's own usage log (never from a provider balance).

Shared by the header chip (``/stats/month-cost.json``) and the «Kosten & Limit» settings page, so both show the same number.
"""
from __future__ import annotations

import time
from datetime import datetime, timezone, tzinfo
from typing import Any
from zoneinfo import ZoneInfo

# month key -> (monotonic stamp, summary); keeps the 60 s chip poll off the usage log
CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
CACHE_SECONDS = 30.0


def month_zone(name: str) -> tzinfo:
    try:
        return ZoneInfo(str(name or "UTC"))
    except Exception:
        return timezone.utc


async def month_cost_summary(token_tracker: Any, zone: tzinfo) -> dict[str, Any]:
    now = datetime.now(zone)
    month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    key = month_start.isoformat()
    cached = CACHE.get(key)
    if cached and time.monotonic() - cached[0] < CACHE_SECONDS:
        return dict(cached[1])
    stats = await token_tracker.get_stats(days=(now - month_start).total_seconds() / 86400)
    by_model: list[dict[str, Any]] = []
    for kind, rows in (("chat", stats.get("chat_cost_usd_by_model")), ("embedding", stats.get("embedding_cost_usd_by_model"))):
        for model, cost in dict(rows or {}).items():
            if isinstance(cost, (int, float)) and float(cost) > 0:
                by_model.append({"model": str(model), "kind": kind, "cost_usd": round(float(cost), 4)})
    by_model.sort(key=lambda row: row["cost_usd"], reverse=True)
    summary = {
        "month": month_start.strftime("%Y-%m"),
        "cost_usd": round(float(stats.get("total_cost_usd", 0.0) or 0.0), 4),
        "priced_requests": int(stats.get("priced_requests_count", 0) or 0),
        "by_model": by_model,
    }
    CACHE.clear()
    CACHE[key] = (time.monotonic(), summary)
    return dict(summary)
