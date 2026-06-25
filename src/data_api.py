"""
data_api.py — read positions from the public Polymarket Data API.

Endpoint: GET {DATA_API}/positions?user=<wallet>
No authentication required (public on-chain data).
"""
from __future__ import annotations

import time
from dataclasses import dataclass

import requests


@dataclass
class Position:
    asset: str          # ERC-1155 token id (the thing you actually buy/sell)
    condition_id: str   # market/condition id
    size: float         # shares held
    avg_price: float    # average entry price
    cur_price: float    # current market price (0..1)
    current_value: float
    outcome: str        # e.g. "Yes" / "No" / a candidate name
    title: str          # human-readable market title
    end_date: str       # ISO date string (may be empty)
    redeemable: bool    # True once the market has resolved in this position's favor path
    raw: dict           # full original payload, in case more fields are needed
    # Stable market identifiers used by the exclusion filter (src/filters.py). Default to
    # "" so synthetic Positions (e.g. strategy.build_combined_book) don't have to set them.
    slug: str = ""        # market slug, e.g. "of-elon-musk-tweets-between-may-3-and-may-10"
    event_slug: str = ""  # parent event slug

    @classmethod
    def from_api(cls, d: dict) -> "Position":
        def f(key: str, default: float = 0.0) -> float:
            try:
                return float(d.get(key, default) or default)
            except (TypeError, ValueError):
                return default

        return cls(
            asset=str(d.get("asset", "")),
            condition_id=str(d.get("conditionId", "")),
            size=f("size"),
            avg_price=f("avgPrice"),
            cur_price=f("curPrice"),
            current_value=f("currentValue"),
            outcome=str(d.get("outcome", "")),
            title=str(d.get("title", "")),
            end_date=str(d.get("endDate", "") or ""),
            redeemable=bool(d.get("redeemable", False)),
            raw=d,
            slug=str(d.get("slug", "") or ""),
            event_slug=str(d.get("eventSlug", "") or ""),
        )


def fetch_positions(
    data_api: str,
    wallet: str,
    *,
    size_threshold: float = 0.0,
    timeout: int = 20,
    retries: int = 3,
) -> list[Position]:
    """Fetch all open positions for a wallet, paging through results."""
    url = f"{data_api.rstrip('/')}/positions"
    out: list[Position] = []
    offset = 0
    limit = 500

    while True:
        params = {
            "user": wallet,
            "limit": limit,
            "offset": offset,
            "sizeThreshold": size_threshold,
            "sortBy": "CURRENT",
            "sortDirection": "DESC",
        }
        data = _get_with_retries(url, params, timeout, retries)
        if not isinstance(data, list):
            break
        out.extend(Position.from_api(d) for d in data)
        if len(data) < limit:
            break
        offset += limit
        if offset > 10000:  # API hard limit
            break

    return out


def _get_with_retries(url: str, params: dict, timeout: int, retries: int):
    last_err: Exception | None = None
    for attempt in range(retries):
        try:
            resp = requests.get(url, params=params, timeout=timeout)
            resp.raise_for_status()
            return resp.json()
        except Exception as e:  # noqa: BLE001 - we want to retry on any transient error
            last_err = e
            if attempt < retries - 1:
                time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"Data API request failed after {retries} attempts: {last_err}")
