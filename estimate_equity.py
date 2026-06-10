"""
estimate_equity.py — standalone tool (NOT used by the bot) to estimate a target's
total net worth, for setting TARGET_EQUITY_USD by hand.

Their idle cash is NOT publicly readable (see get_port_val.py header). So instead we
infer their SIZE from what they've DONE: we replay their whole trade history and find
their PEAK DEPLOYMENT — the most money they ever had working in live bets at once. That
peak is a solid floor on their wealth, and it's exactly the number that makes the bot's
K size you right: when the target is fully deployed, so are you.

  python estimate_equity.py 0x<wallet>            # estimate from full history
  python estimate_equity.py @username             # resolves the username to a wallet
  python estimate_equity.py 0x<wallet> 1.25       # custom safety margin (default 1.25)
  python estimate_equity.py                        # falls back to config.TARGET_WALLET

Output: peak deployment + a few supporting anchors + a suggested TARGET_EQUITY_USD =
max(peak, current book) x margin. Bias is HIGH on purpose (overestimating makes the bot
trade smaller = safe). You read the report and set the .env number yourself.
"""
from __future__ import annotations

import math
import re
import sys
from datetime import datetime, timezone

import requests

import config
from src.data_api import fetch_positions
from src import gates


# --------------------------------------------------------------------------- #
# Pure core: replay the trade history to reconstruct deployed capital over time
# --------------------------------------------------------------------------- #
def replay_deployment(activity: list[dict]) -> dict:
    """Replay BUY/SELL/REDEEM events to track cost-basis deployed in open bets.

    deployed(t) = sum over open positions of what they PAID for what they still hold.
      BUY    -> deployed goes up by the USDC spent.
      SELL   -> deployed goes down by the COST of the shares sold (proceeds = realized).
      REDEEM -> position resolved: remove its remaining cost (payout becomes cash).
    The running maximum of deployed is the PEAK DEPLOYMENT. Cost-basis (not market value)
    is used so price moves never affect it. Non-TRADE/REDEEM events (split/merge/reward)
    are skipped and counted — they're rare for directional bettors.
    """
    from collections import defaultdict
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
            # else: no record of this holding (truncated history) -> ignore
        elif typ == "REDEEM":
            # A resolved market. REDEEM carries an empty `asset` and names the market by
            # `conditionId`, so free the cost of EVERY token we hold in that market.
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


def round_up_sig(x: float, sig: int = 2) -> float:
    """Round UP to `sig` significant figures (bias high = safe for the equity estimate)."""
    if x <= 0:
        return 0.0
    power = math.ceil(math.log10(x)) - sig
    factor = 10 ** power
    return math.ceil(x / factor) * factor


# --------------------------------------------------------------------------- #
# IO helpers
# --------------------------------------------------------------------------- #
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
    print(f"Could not resolve '{arg}' to a wallet — pass the 0x address directly.")
    raise SystemExit(1)


def fetch_activity(data_api: str, wallet: str, *, page: int = 500,
                   max_records: int = 20000, timeout: int = 30) -> tuple[list[dict], bool]:
    """Page through /activity (BUY/SELL/REDEEM/...) most-recent-first.

    The API caps how deep you can page (a 400 at high offset), so for a heavy trader we
    can't always get the full lifetime history. We fetch newest-first and stop gracefully
    at the cap — capturing the target's RECENT scale, which is what we want anyway (their
    accounts are typically only ~2 months old). Returns (records, truncated?).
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


def fmt_ts(ts) -> str:
    if not ts:
        return "?"
    t = float(ts)
    if t > 1e12:          # milliseconds -> seconds
        t /= 1000.0
    return datetime.fromtimestamp(t, tz=timezone.utc).strftime("%Y-%m-%d")


# --------------------------------------------------------------------------- #
# Main report
# --------------------------------------------------------------------------- #
def main() -> None:
    args = sys.argv[1:]
    raw = (args[0] if args else getattr(config, "TARGET_WALLET", "")).strip()
    margin = float(args[1]) if len(args) > 1 else 1.25
    if not raw:
        print("Usage: python estimate_equity.py 0x<wallet>|@username [margin]")
        raise SystemExit(1)

    wallet = resolve_wallet(raw)
    print(f"Estimating equity for {wallet} (safety margin x{margin:g})\n")

    # --- current book (authoritative for "now"), from the positions API ---
    positions = fetch_positions(config.DATA_API, wallet)
    live = [p for p in positions
            if gates.is_tradeable(p.cur_price, p.redeemable, p.end_date,
                                  price_high=config.RESOLVED_PRICE_HIGH,
                                  price_low=config.RESOLVED_PRICE_LOW)]
    current_book_cost = sum(p.size * p.avg_price for p in live)
    current_book_value = sum(p.current_value for p in live)

    # --- replay history (most-recent-first, capped by the API) -> peak + anchors ---
    activity, truncated = fetch_activity(config.DATA_API, wallet)
    if activity:
        ts = [float(e.get("timestamp") or 0) for e in activity if e.get("timestamp")]
        span = f"{fmt_ts(min(ts))} to {fmt_ts(max(ts))}" if ts else "?"
    else:
        span = "no activity returned"
    cap_note = "  [capped by API - peak is over this recent window only]" if truncated else ""
    r = replay_deployment(activity)

    base = max(r["peak"], current_book_cost)
    base_rounded = round_up_sig(base, sig=2)
    effective = base_rounded * margin

    print(f"History: {r['n_events']} events, {span}  "
          f"({r['skipped']} non-trade events skipped){cap_note}\n")
    print("Anchors (all cost-basis = money put in, NOT market value):")
    print(f"  Peak deployment (most in live bets at once): ${r['peak']:>14,.0f}"
          f"   (on {fmt_ts(r['peak_ts'])})")
    print(f"  Current live book (cost):                    ${current_book_cost:>14,.0f}"
          f"   (market value ${current_book_value:,.0f})")
    print(f"  Biggest single position (by cost):           ${r['biggest_single_position']:>14,.0f}")
    print(f"  Biggest single buy (one order):              ${r['biggest_buy']:>14,.0f}")
    print(f"  Biggest single payout (one redeem):          ${r['biggest_payout']:>14,.0f}")
    print(f"  Idle cash:                                   not publicly readable\n")

    print(f"BASE = max(peak, current) = ${base:,.0f}   (round up -> {int(base_rounded):,})\n")
    print("MULTI-target .env (paste the BASE; the bot multiplies by EQUITY_MARGIN on the server):")
    print(f"  TARGET_n=<wallet>,{int(base_rounded)},<budget>,<label>      (EQUITY_MARGIN e.g. {margin:g})")
    print(f"  effective equity = {int(base_rounded):,} x {margin:g} = ${effective:,.0f}\n")
    print("SINGLE-target .env (paste the already-multiplied number):")
    print(f"  TARGET_EQUITY_USD={int(round_up_sig(effective, sig=2))}\n")
    print("Bias is HIGH on purpose (bigger equity = the bot trades smaller = safe).")


if __name__ == "__main__":
    main()
