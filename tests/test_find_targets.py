"""
Unit tests for find_targets.py pure logic (metrics + verdict). Network-free.
Run with:  python -m pytest -q
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import find_targets as ft


B = 1_700_000_000   # a realistic epoch base (ts=0 is treated as missing data)


def ev(typ, side="", ts=B, cond="cA"):
    return {"type": typ, "side": side, "timestamp": ts, "conditionId": cond}


# ---- median_hold_seconds ----------------------------------------------------
def test_median_hold_pairs_buy_to_redeem():
    acts = [ev("TRADE", "BUY", ts=B, cond="cA"), ev("REDEEM", ts=B + 7200, cond="cA"),
            ev("TRADE", "BUY", ts=B, cond="cB"), ev("REDEEM", ts=B + 3600, cond="cB")]
    assert ft.median_hold_seconds(acts) == 5400      # median of [3600, 7200]


def test_median_hold_uses_earliest_buy():
    acts = [ev("TRADE", "BUY", ts=B + 100, cond="cA"), ev("TRADE", "BUY", ts=B, cond="cA"),
            ev("REDEEM", ts=B + 7200, cond="cA")]
    assert ft.median_hold_seconds(acts) == 7200      # from the FIRST buy


def test_median_hold_none_without_pairs():
    assert ft.median_hold_seconds([ev("TRADE", "BUY", ts=B, cond="cA")]) is None


# ---- trades_per_day ---------------------------------------------------------
def test_trades_per_day():
    acts = ([ev("TRADE", "BUY", ts=B)]
            + [ev("TRADE", "BUY", ts=B + 86400) for _ in range(8)]
            + [ev("TRADE", "BUY", ts=B + 2 * 86400)])   # 10 trades over a 2-day span
    assert round(ft.trades_per_day(acts), 2) == 5.0


# ---- P&L series helpers -----------------------------------------------------
def test_pnl_all_time_and_age():
    pnl, age = ft.pnl_all_time_and_age([{"t": 1, "p": -100}, {"t": 2, "p": 50}, {"t": 3, "p": 400}])
    assert pnl == 400 and age == 3


def test_pnl_window_change():
    assert ft.pnl_window_change([{"t": 1, "p": 100}, {"t": 2, "p": 450}]) == 350


# ---- verdict (args: hold_sec, trades/day, live_pos, age_days, days_since_last, peak) ----
_BIG = 500_000   # a peak above MIN_PEAK so the size check passes


def test_verdict_rejects_short_hold_churner():
    assert ft.verdict(60, 5, 3, 100, 1, _BIG)[0] == "Reject"            # 1-min holds


def test_verdict_rejects_high_frequency_churner():
    assert ft.verdict(7200, 5000, 3, 100, 1, _BIG)[0] == "Reject"       # 5000 trades/day


def test_verdict_rejects_unsliceable_whale():
    assert ft.verdict(7200, 5, 500, 100, 1, _BIG)[0] == "Reject"        # 500 live positions


def test_verdict_rejects_inactive_account():
    assert ft.verdict(7200, 5, 3, 100, 45, _BIG)[0] == "Reject"         # last trade 45d ago


def test_verdict_rejects_subscale():
    assert ft.verdict(7200, 5, 3, 100, 1, 10_000)[0] == "Reject"        # peak $10k < $50k floor


def test_verdict_watch_young_with_serious_size():
    assert ft.verdict(7200, 5, 3, 10, 1, _BIG)[0] == "Watch"            # serious size, 10d old


def test_verdict_copy_candidate_and_unknown_hold_ok():
    assert ft.verdict(7200, 5, 3, 100, 1, _BIG)[0] == "Copy Candidate"
    assert ft.verdict(None, 5, 3, 100, 1, _BIG)[0] == "Copy Candidate"  # unknown hold != reject
