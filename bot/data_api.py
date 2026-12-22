"""Polymarket Data API v2 helpers.

The v1 ``/positions`` endpoint was retired (HTTP 410). v2 differs in three ways:

* the path is ``/v2/positions``;
* paging is cursor-only (``cursor`` / ``pagination.next_cursor``), there is no ``offset``;
* records use snake_case keys (``token_id``, ``current_size``...) and the ``redeemable`` /
  ``sizeThreshold`` query filters are not honoured server-side.

The rest of the bot was written against the v1 camelCase shape, so ``normalize_position``
converts a v2 record back to that shape. Callers keep working unchanged.
"""

from __future__ import annotations

import logging
from typing import Any

import aiohttp

logger = logging.getLogger(__name__)

DATA_API_BASE = "https://data-api.polymarket.com"
POSITIONS_ENDPOINT = f"{DATA_API_BASE}/v2/positions"
DEFAULT_PAGE_LIMIT = 100
DEFAULT_TIMEOUT_SEC = 30.0
MAX_PAGES = 200  # hard stop against a cursor that never terminates
DUST_SIZE = 1e-9


def _f(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def normalize_position(record: dict) -> dict:
    """Map a Data API v2 position record onto the legacy v1 key names."""
    size = _f(record.get("current_size"))
    avg_price = _f(record.get("avg_price"))
    initial_value = size * avg_price
    current_value = _f(record.get("current_value"))
    return {
        "slug": record.get("slug") or "",
        "title": record.get("title") or "",
        "outcome": record.get("outcome") or "",
        "asset": str(record.get("token_id") or ""),
        "conditionId": str(record.get("condition_id") or ""),
        "size": size,
        "avgPrice": avg_price,
        "initialValue": initial_value,
        "curPrice": _f(record.get("current_price")),
        "currentValue": current_value,
        "cashPnl": current_value - initial_value,
        "percentPnl": _f(record.get("percent_pnl")),
        "endDate": record.get("end_date") or "",
        "redeemable": bool(record.get("redeemable")),
        "negativeRisk": bool(record.get("negative_risk")),
        "_v2": record,
    }


def extract_page(payload: Any) -> tuple[list[dict], str | None]:
    """Return (records, next_cursor) from a v2 response body."""
    if not isinstance(payload, dict):
        raise ValueError("unexpected positions response payload")
    data = payload.get("data")
    if not isinstance(data, list):
        raise ValueError("positions response missing data list")
    pagination = payload.get("pagination") or {}
    cursor = pagination.get("next_cursor") if pagination.get("has_more") else None
    return [item for item in data if isinstance(item, dict)], (str(cursor) if cursor else None)


def select_positions(records: list[dict], *, redeemable: bool | None) -> list[dict]:
    """Normalise records, drop empty holdings and apply the client-side redeemable filter."""
    out: list[dict] = []
    for record in records:
        position = normalize_position(record)
        if position["size"] <= DUST_SIZE:
            continue
        if redeemable is not None and position["redeemable"] != redeemable:
            continue
        out.append(position)
    return out


async def fetch_positions(
    session: aiohttp.ClientSession,
    wallet_address: str,
    *,
    redeemable: bool | None,
    page_limit: int = DEFAULT_PAGE_LIMIT,
    timeout_sec: float = DEFAULT_TIMEOUT_SEC,
) -> list[dict]:
    """Fetch every position held by ``wallet_address`` in the legacy v1 shape."""
    timeout = aiohttp.ClientTimeout(total=timeout_sec)
    records: list[dict] = []
    cursor: str | None = None
    for _ in range(MAX_PAGES):
        params = {"user": wallet_address, "limit": str(page_limit)}
        if cursor:
            params["cursor"] = cursor
        async with session.get(POSITIONS_ENDPOINT, params=params, timeout=timeout) as resp:
            resp.raise_for_status()
            payload = await resp.json()
        page, cursor = extract_page(payload)
        records.extend(page)
        if cursor is None:
            return select_positions(records, redeemable=redeemable)
    raise RuntimeError(f"positions pagination did not terminate after {MAX_PAGES} pages")
