"""
get_port_val.py — standalone diagnostic (NOT used by the bot).

Prints a wallet's positions breakdown + concentration, to vet whether it's worth copying
with your bankroll. Run it against any candidate before pointing the bot at them.

  python get_port_val.py 0x<wallet>
  python get_port_val.py 0x<wallet> 600     # also show copyability for a $600 bankroll
  python get_port_val.py                     # falls back to config.TARGET_WALLET

NOTE on idle cash: a target's idle USDC is NOT publicly readable. Polymarket custodies
trading cash off-chain (the CLOB tracks it); the user-facing address shows $0 via on-chain
`balanceOf`, and the balance API only works for your OWN authenticated account. So this
script reports positions only — which is also why the bot normalizes over position value.
"""
from __future__ import annotations

import sys

import config
from src.data_api import fetch_positions
from src import gates


def main() -> None:
    args = sys.argv[1:]
    wallet = (args[0] if args else config.TARGET_WALLET).strip()
    bankroll = float(args[1]) if len(args) > 1 else None
    if not wallet.startswith("0x"):
        print("Usage: python get_port_val.py 0x<wallet> [bankroll]")
        raise SystemExit(1)

    positions = fetch_positions(config.DATA_API, wallet)
    live = [p for p in positions
            if gates.is_tradeable(p.cur_price, p.redeemable, p.end_date,
                                  price_high=config.RESOLVED_PRICE_HIGH,
                                  price_low=config.RESOLVED_PRICE_LOW)]
    total_pos = sum(p.current_value for p in positions)
    live_pos = sum(p.current_value for p in live)
    closed_pos = total_pos - live_pos

    print(f"Wallet: {wallet}")
    print(f"  Positions value (total):   ${total_pos:,.2f}   ({len(positions)} positions)")
    print(f"  Positions value (live):    ${live_pos:,.2f}   ({len(live)} live)")
    print(f"  Positions value (closed):  ${closed_pos:,.2f}")
    print(f"  Idle cash:                 not publicly readable (see script header)")

    if live and live_pos > 0:
        top = max(live, key=lambda p: p.current_value)
        top_w = top.current_value / live_pos
        print(f"\n  Concentration (over LIVE book):")
        print(f"    biggest live position:   {top_w:.1%}  (${top.current_value:,.2f})  "
              f"{top.title[:50]} [{top.outcome}]")
        # Bankroll needed for the biggest live slice to clear the $1 min order:
        need = config.MIN_ORDER_USD / top_w if top_w > 0 else float("inf")
        print(f"    bankroll for biggest slice to clear ${config.MIN_ORDER_USD:.0f} min: "
              f"~${need:,.0f}")

        if bankroll:
            tradeable = sum(1 for p in live
                            if (p.current_value / live_pos) * bankroll >= config.MIN_ORDER_USD)
            print(f"\n  With a ${bankroll:,.0f} bankroll: {tradeable} of {len(live)} live "
                  f"positions would clear the ${config.MIN_ORDER_USD:.0f} min (rest = NOOP).")
            if tradeable == 0:
                print("    -> too diversified for this bankroll; you'd copy nothing.")


if __name__ == "__main__":
    main()
