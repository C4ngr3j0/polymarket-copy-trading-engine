"""
find_targets.py — standalone tool (NOT used by the bot) to find good copy-trade targets.

It does NOT make you supply wallets. It pulls Polymarket's leaderboard itself, then scores
each candidate against our hard-won checklist (slow conviction holders win; in-game churners
and un-sliceable whales lose) and prints a ranked shortlist. You read it and decide.

Pipeline (gentle on the API — rests between wallets):
  1. SEED   : top-N of the 7d AND 30d profit leaderboards, unioned.
  2. CHEAP  : one /user-pnl call each -> all-time + 1-month P&L and account age.
              Drop anyone whose ALL-TIME P&L isn't positive (lucky in the window, net loser).
  3. DEEP   : for survivors only, replay their /activity + read /positions ->
              median hold time, trades/day, peak deployment, concentration, ROI.
  4. REPORT : reject churners/whales, rank the rest by ROI, print the top K as a table.

  python find_targets.py                         # top 100 of 7d+30d, report 15
  python find_targets.py --seed 100 --top 15 --rest 0.7
  python find_targets.py --seed 5 --top 5 --rest 0.1     # quick test run

Verdicts use the thresholds below — starting points; tune them after a real run.
"""
from __future__ import annotations

import argparse
import statistics
import sys
import time

import requests

import config
from src.data_api import fetch_positions
from src import gates
from src.wallet_history import fetch_activity, replay_deployment, resolve_wallet

# --- verdict thresholds (tune after real output) ----------------------------
MIN_ALLTIME_PNL = 0.0        # cheap-pass cut: drop net losers over their whole life
HOLD_MIN_SEC = 30 * 60       # < 30 min median hold = in-game churner -> Reject
TRADES_MAX_PER_DAY = 1000.0  # backup churn cap (lenient; hold-time is the main filter)
LIVE_POS_MAX = 150           # > this many live positions = un-sliceable whale -> Reject
MIN_PEAK = 50_000            # peak deployment below this = sub-scale (not a serious pro) -> Reject
UNTESTED_DAYS = 21           # younger than this = "Watch" (thin track record), ANY size
INACTIVE_DAYS = 30           # last trade older than this = "Reject" (abandoned / new account)


# --------------------------------------------------------------------------- #
# Pure metric helpers (unit-tested)
# --------------------------------------------------------------------------- #
def median_hold_seconds(activity: list[dict]):
    """Median time from a market's FIRST buy to its REDEEM (resolved bets), in seconds.

    Pairs by conditionId (REDEEM has an empty asset). Returns None if no buy->redeem pairs
    (e.g. a new account with nothing resolved yet) — caller treats that as 'unknown'.
    """
    first_buy: dict[str, float] = {}
    redeem_ts: dict[str, float] = {}
    for e in activity:
        cond = str(e.get("conditionId", ""))
        ts = float(e.get("timestamp") or 0)
        if not cond or not ts:
            continue
        typ = str(e.get("type", "")).upper()
        if typ == "TRADE" and str(e.get("side", "")).upper() == "BUY":
            if cond not in first_buy or ts < first_buy[cond]:
                first_buy[cond] = ts
        elif typ == "REDEEM":
            redeem_ts[cond] = ts
    holds = [redeem_ts[c] - first_buy[c] for c in redeem_ts
             if c in first_buy and redeem_ts[c] > first_buy[c]]
    return statistics.median(holds) if holds else None


def trades_per_day(activity: list[dict]) -> float:
    ts = [float(e.get("timestamp") or 0) for e in activity
          if str(e.get("type", "")).upper() == "TRADE" and e.get("timestamp")]
    if len(ts) < 2:
        return float(len(ts))
    span_days = max((max(ts) - min(ts)) / 86400.0, 0.01)
    return len(ts) / span_days


def pnl_all_time_and_age(series: list[dict]) -> tuple[float, int]:
    """All-time cumulative P&L = last point; age in days ~= number of daily points."""
    if not series:
        return (0.0, 0)
    return (float(series[-1].get("p", 0.0)), len(series))


def pnl_window_change(series: list[dict]) -> float:
    """P&L earned across the window = last cumulative point - first."""
    if len(series) < 2:
        return float(series[-1].get("p", 0.0)) if series else 0.0
    return float(series[-1].get("p", 0.0)) - float(series[0].get("p", 0.0))


def verdict(hold_sec, trades_pd: float, live_pos: int, age_days: int, days_since_last, peak: float):
    """Return (Copy Candidate | Watch | Reject, reason)."""
    if days_since_last is not None and days_since_last > INACTIVE_DAYS:
        return ("Reject", f"inactive {days_since_last:.0f}d ago (abandoned / likely switched accounts)")
    if hold_sec is not None and hold_sec < HOLD_MIN_SEC:
        return ("Reject", f"in-game churner (holds {hold_sec / 60:.0f} min)")
    if trades_pd > TRADES_MAX_PER_DAY:
        return ("Reject", f"churner ({trades_pd:.0f} trades/day)")
    if live_pos > LIVE_POS_MAX:
        return ("Reject", f"un-sliceable whale ({live_pos} live positions)")
    if peak < MIN_PEAK:
        return ("Reject", f"sub-scale (peak ${peak / 1000:,.0f}k < ${MIN_PEAK / 1000:.0f}k)")
    if age_days < UNTESTED_DAYS:
        return ("Watch", f"young/untested ({age_days}d old - thin track record)")
    return ("Copy Candidate", "")


# --------------------------------------------------------------------------- #
# API fetchers
# --------------------------------------------------------------------------- #
_H = {"User-Agent": "Mozilla/5.0"}


def fetch_leaderboard(window: str, limit: int, timeout: int = 20) -> list[dict]:
    """Top `limit` of the profit board. The API caps each call at 50, so we page by offset."""
    out: list[dict] = []
    offset = 0
    page = 50
    while len(out) < limit:
        try:
            r = requests.get("https://lb-api.polymarket.com/profit",
                             params={"window": window, "limit": page, "offset": offset},
                             headers=_H, timeout=timeout)
            if r.status_code != 200 or not isinstance(r.json(), list) or not r.json():
                break
            batch = r.json()
        except Exception:  # noqa: BLE001
            break
        out.extend(batch)
        if len(batch) < page:
            break
        offset += page
    return out[:limit]


def fetch_user_pnl(wallet: str, interval: str = "max", fidelity: str = "1d",
                   timeout: int = 20) -> list[dict]:
    try:
        r = requests.get("https://user-pnl-api.polymarket.com/user-pnl",
                         params={"user_address": wallet, "interval": interval,
                                 "fidelity": fidelity}, headers=_H, timeout=timeout)
        if r.status_code == 200 and isinstance(r.json(), list):
            return r.json()
    except Exception:  # noqa: BLE001
        pass
    return []


# --------------------------------------------------------------------------- #
# Formatting
# --------------------------------------------------------------------------- #
def hm(x: float) -> str:
    """Humanize a dollar amount: $3.99M / $640k / -$12k."""
    sign = "-" if x < 0 else ""
    a = abs(x)
    if a >= 1e6:
        return f"{sign}${a / 1e6:.2f}M"
    if a >= 1e3:
        return f"{sign}${a / 1e3:.0f}k"
    return f"{sign}${a:.0f}"


def hh(sec) -> str:
    if sec is None:
        return "?"
    if sec < 3600:
        return f"{sec / 60:.0f}m"
    if sec < 86400:
        return f"{sec / 3600:.1f}h"
    return f"{sec / 86400:.1f}d"


def print_table(rows: list[dict]) -> None:
    hdr = (f"{'#':>2}  {'name':20s} {'all-time':>9s} {'1-mo':>9s} {'ROI':>6s} "
           f"{'hold':>6s} {'trd/d':>6s} {'pos':>4s} {'age':>5s} {'peak':>8s}  verdict")
    print(hdr)
    print("-" * len(hdr))
    for i, r in enumerate(rows, 1):
        print(f"{i:>2}  {r['name'][:20]:20s} {hm(r['alltime']):>9s} {hm(r['month']):>9s} "
              f"{r['roi'] * 100:>5.0f}% {hh(r['hold']):>6s} {r['tpd']:>6.0f} {r['live']:>4d} "
              f"{r['age']:>4d}d {hm(r['peak']):>8s}  {r['verdict']}"
              + (f" - {r['reason']}" if r['reason'] else ""))


# --------------------------------------------------------------------------- #
# Pipeline
# --------------------------------------------------------------------------- #
def main() -> None:
    ap = argparse.ArgumentParser(description="Find / score Polymarket copy-trade targets.")
    ap.add_argument("--seed", type=int, default=100, help="top-N per leaderboard window")
    ap.add_argument("--top", type=int, default=15, help="how many to report (leaderboard mode)")
    ap.add_argument("--rest", type=float, default=0.7, help="seconds to rest between wallets")
    ap.add_argument("--wallets", nargs="*", default=None,
                    help="score THIS list (0x wallets or @usernames) instead of the leaderboard")
    ap.add_argument("--file", default=None, help="file with one wallet/@username per line")
    a = ap.parse_args()

    # 1. SEED: a user-provided list, or the profit leaderboard ----------------
    given = list(a.wallets or [])
    if a.file:
        with open(a.file) as fh:
            given += [ln.strip() for ln in fh if ln.strip() and not ln.startswith("#")]
    list_mode = bool(given)

    seed: dict[str, dict] = {}
    if list_mode:
        for raw in given:
            try:
                w = resolve_wallet(raw)
            except SystemExit:
                print(f"  skip (can't resolve): {raw}", file=sys.stderr)
                continue
            nm = raw.lstrip("@") if not raw.startswith("0x") else w[-6:]
            seed.setdefault(w.lower(), {"name": nm})
        print(f"Scoring your list of {len(seed)} wallets.\n", file=sys.stderr)
    else:
        for window in ("7d", "30d"):
            board = fetch_leaderboard(window, a.seed)
            for row in board:
                w = row.get("proxyWallet")
                if w:
                    seed.setdefault(w.lower(),
                                    {"name": row.get("name") or row.get("pseudonym") or w[-6:]})
            print(f"  seeded {len(board)} from {window} board", file=sys.stderr)
        print(f"Seeded {len(seed)} unique wallets (top {a.seed} of 7d + 30d).\n", file=sys.stderr)

    # 2. CHEAP PASS: long-term-P&L filter ------------------------------------
    survivors: list[tuple[str, dict]] = []
    prerejects: list[tuple[str, dict]] = []
    for i, (w, info) in enumerate(seed.items(), 1):
        alltime, age = pnl_all_time_and_age(fetch_user_pnl(w, "max"))
        info["alltime"], info["age"] = alltime, age
        info["month"] = pnl_window_change(fetch_user_pnl(w, "1m"))
        (survivors if alltime > MIN_ALLTIME_PNL else prerejects).append((w, info))
        if i % 10 == 0 or i == len(seed):
            print(f"  cheap pass {i}/{len(seed)} ... {len(survivors)} profitable", file=sys.stderr)
        time.sleep(a.rest)
    print(f"\n{len(survivors)} of {len(seed)} net-profitable all-time -> deep dive.\n",
          file=sys.stderr)

    # 3. DEEP PASS: copyability metrics (only on the profitable) -------------
    now = time.time()
    results: list[dict] = []
    for i, (w, info) in enumerate(survivors, 1):
        activity, _ = fetch_activity(config.DATA_API, w)
        positions = fetch_positions(config.DATA_API, w)
        name = info["name"]
        if activity:                       # prefer the real display name when we can get it
            nm = activity[0].get("name") or activity[0].get("pseudonym")
            if nm:
                name = nm
        peak = replay_deployment(activity)["peak"]
        hold = median_hold_seconds(activity)
        tpd = trades_per_day(activity)
        live = sum(1 for p in positions
                   if gates.is_tradeable(p.cur_price, p.redeemable, p.end_date,
                                         price_high=config.RESOLVED_PRICE_HIGH,
                                         price_low=config.RESOLVED_PRICE_LOW))
        ts_all = [float(e.get("timestamp") or 0) for e in activity if e.get("timestamp")]
        last_ts = max(ts_all) if ts_all else None
        if last_ts and last_ts > 1e12:        # normalize ms -> s
            last_ts /= 1000.0
        days_since = (now - last_ts) / 86400.0 if last_ts else None
        roi = info["alltime"] / peak if peak > 0 else 0.0
        v, reason = verdict(hold, tpd, live, info["age"], days_since, peak)
        results.append({"wallet": w, "name": name, "alltime": info["alltime"],
                        "month": info["month"], "age": info["age"], "peak": peak, "hold": hold,
                        "tpd": tpd, "live": live, "roi": roi, "verdict": v, "reason": reason})
        print(f"  deep pass {i}/{len(survivors)}: {name[:20]} -> {v}", file=sys.stderr)
        time.sleep(a.rest)

    # In list mode, also show the net-unprofitable ones as explicit Rejects.
    if list_mode:
        for w, info in prerejects:
            results.append({"wallet": w, "name": info["name"], "alltime": info["alltime"],
                            "month": info["month"], "age": info["age"], "peak": 0.0, "hold": None,
                            "tpd": 0.0, "live": 0, "roi": 0.0, "verdict": "Reject",
                            "reason": "net-unprofitable all-time"})

    # 4. REPORT --------------------------------------------------------------
    order = {"Copy Candidate": 0, "Watch": 1, "Reject": 2}
    results.sort(key=lambda r: (order.get(r["verdict"], 3), -r["roi"]))
    shown = results if list_mode else [r for r in results if r["verdict"] != "Reject"][:a.top]

    head = "YOUR LIST, SCORED" if list_mode else f"TOP {a.top} COPY TARGETS"
    print(f"\n=== {head} (Copy Candidates first, then Watch, then Reject; by ROI) ===\n")
    print_table(shown)
    print(f"\n(ROI = all-time P&L / peak deployment. HOLD = median bet hold time = the key "
          f"copyability signal, longer is better. Watch = untested; Reject = churner/whale/"
          f"sub-scale/inactive/unprofitable.)")


if __name__ == "__main__":
    main()
