"""
wallet_history.py — shared read helpers for the standalone analysis tools
(estimate_equity.py, find_targets.py). NOT used by the bot.

- resolve_wallet:   @username -> 0x wallet (via the public profile page)
- fetch_activity:   page a wallet's /activity history (BUY/SELL/REDEEM/...), recent-first
- replay_deployment: replay that history -> peak deployment + anchors (cost-basis)
- fmt_ts:           unix ts -> YYYY-MM-DD
"""
from __future__ import annotations

import re
from collections import defaultdict
from datetime import datetime, timezone

import requests


def resolve_wallet(arg: str) -> str:
    """Accept a 0x wallet directly, or resolve a @username via the public profile page."""
    arg = arg.strip()
    if arg.startswith("0x"):
        return arg
    handle = arg.lstrip("@")
    try:
        r = requests.get(f"https://polymarket.com/@{handle}",
                         headers={"User-Agent": "Mozilla/5.0"}, timeout=20)
        m = re.search(r'proxyWallet"?\s*[:=]\s*"?(0x[a-fA-F0-9]{40})', r.text)
        if m:
            return m.group(1)
    except Exception:  # noqa: BLE001
        pass
    raise SystemExit(f"Could not resolve '{arg}' to a wallet — pass the 0x address directly.")


def fetch_activity(data_api: str, wallet: str, *, page: int = 500,
                   max_records: int = 20000, timeout: int = 30) -> tuple[list[dict], bool]:
    """Page through /activity (BUY/SELL/REDEEM/...) most-recent-first.

    The API caps how deep you can page (a 400 at high offset), so for a heavy trader we
    can't always get the full lifetime history. We fetch newest-first and stop gracefully
    at the cap — capturing the target's RECENT scale, which is what we want anyway.
    Returns (records, truncated?).
    """
    url = f"{data_api.rstrip('/')}/activity"
    out: list[dict] = []
    offset = 0
    truncated = False
    while True:
        params = {"user": wallet, "limit": page, "offset": offset,
                  "sortBy": "TIMESTAMP", "sortDirection": "DESC"}
        try:
            r = requests.get(url, params=params, timeout=timeout)
            r.raise_for_status()
            batch = r.json()
        except Exception:  # noqa: BLE001 - API refused a deeper page (offset cap)
            truncated = True
            break
        if not isinstance(batch, list) or not batch:
            break
        out.extend(batch)
        if len(batch) < page:
            break
        if len(out) >= max_records:
            truncated = True
            break
        offset += page
    return out, truncated


def replay_deployment(activity: list[dict]) -> dict:
    """Replay BUY/SELL/REDEEM events to track cost-basis deployed in open bets.

    deployed(t) = sum over open positions of what they PAID for what they still hold.
      BUY    -> deployed goes up by the USDC spent.
      SELL   -> deployed goes down by the COST of the shares sold (proceeds = realized).
      REDEEM -> position resolved: remove its remaining cost (payout becomes cash).
    The running maximum of deployed is the PEAK DEPLOYMENT. Cost-basis (not market value)
    is used so price moves never affect it. REDEEM carries an EMPTY asset and names the
    market by conditionId, so its cost is cleared by conditionId. Non-TRADE/REDEEM events
    (split/merge/reward) are skipped and counted.
    """
    holdings: dict[str, dict] = {}            # asset -> {"shares": float, "cost": float}
    cond_assets: dict[str, set] = defaultdict(set)   # conditionId -> {asset, ...}
    deployed = 0.0
    peak = 0.0
    peak_ts = None
    per_asset_peak: dict[str, float] = {}
    biggest_buy = 0.0
    biggest_payout = 0.0
    skipped = 0

    events = sorted(activity, key=lambda e: float(e.get("timestamp") or 0))
    for e in events:
        typ = str(e.get("type", "")).upper()
        side = str(e.get("side", "")).upper()
        usd = float(e.get("usdcSize") or 0.0)
        shares = float(e.get("size") or 0.0)
        asset = str(e.get("asset", ""))
        cond = str(e.get("conditionId", ""))

        if typ == "TRADE" and side == "BUY":
            h = holdings.setdefault(asset, {"shares": 0.0, "cost": 0.0})
            h["shares"] += shares
            h["cost"] += usd
            deployed += usd
            if cond:
                cond_assets[cond].add(asset)
            biggest_buy = max(biggest_buy, usd)
            per_asset_peak[asset] = max(per_asset_peak.get(asset, 0.0), h["cost"])
        elif typ == "TRADE" and side == "SELL":
            h = holdings.get(asset)
            if h and h["shares"] > 0:
                avg_cost = h["cost"] / h["shares"]
                sold = min(shares, h["shares"])      # clamp: never sell more than held
                cost_out = avg_cost * sold
                h["shares"] -= sold
                h["cost"] -= cost_out
                deployed -= cost_out
                if h["cost"] < 0:
                    h["cost"] = 0.0
        elif typ == "REDEEM":
            tokens = cond_assets.get(cond) if cond else ({asset} if asset else set())
            for tok in (tokens or set()):
                h = holdings.get(tok)
                if h:
                    deployed -= h["cost"]
                    h["cost"] = 0.0
                    h["shares"] = 0.0
            biggest_payout = max(biggest_payout, usd)
        else:
            skipped += 1
            continue

        if deployed < 0:
            deployed = 0.0
        if deployed > peak:
            peak = deployed
            peak_ts = e.get("timestamp")

    return {
        "peak": peak,
        "peak_ts": peak_ts,
        "biggest_buy": biggest_buy,
        "biggest_payout": biggest_payout,
        "biggest_single_position": max(per_asset_peak.values(), default=0.0),
        "final_deployed": deployed,
        "skipped": skipped,
        "n_events": len(events),
    }


def fmt_ts(ts) -> str:
    if not ts:
        return "?"
    t = float(ts)
    if t > 1e12:          # milliseconds -> seconds
        t /= 1000.0
    return datetime.fromtimestamp(t, tz=timezone.utc).strftime("%Y-%m-%d")
