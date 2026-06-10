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
import sys

import config
from src.data_api import fetch_positions
from src import gates
from src.wallet_history import resolve_wallet, fetch_activity, replay_deployment, fmt_ts


def round_up_sig(x: float, sig: int = 2) -> float:
    """Round UP to `sig` significant figures (bias high = safe for the equity estimate)."""
    if x <= 0:
        return 0.0
    power = math.ceil(math.log10(x)) - sig
    factor = 10 ** power
    return math.ceil(x / factor) * factor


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
