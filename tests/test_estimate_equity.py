"""
Unit tests for the equity estimator's pure core: the trade-replay that reconstructs
peak deployment. Network-free. Run with:  python -m pytest -q
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from estimate_equity import replay_deployment, round_up_sig


def ev(typ, side="", usd=0.0, size=0.0, asset="A", ts=0, cond=""):
    return {"type": typ, "side": side, "usdcSize": usd, "size": size,
            "asset": asset, "timestamp": ts, "conditionId": cond}


def test_single_buy_sets_peak():
    r = replay_deployment([ev("TRADE", "BUY", usd=100, size=200, asset="A", ts=1)])
    assert r["peak"] == 100
    assert r["final_deployed"] == 100
    assert r["biggest_buy"] == 100


def test_buy_then_partial_sell_reduces_deployed():
    # buy 200 sh for $100 (cost 0.50/sh); sell 100 sh -> remove $50 cost; deployed 50
    acts = [ev("TRADE", "BUY", 100, 200, "A", 1), ev("TRADE", "SELL", 60, 100, "A", 2)]
    r = replay_deployment(acts)
    assert r["peak"] == 100                 # peak was at the buy
    assert round(r["final_deployed"], 2) == 50.0


def test_peak_is_max_simultaneous_then_redeem_frees_it():
    # buy A $100 (market cA), buy B $50 (market cB) -> peak 150; redeem cA (empty asset,
    # references conditionId, $130 payout) -> A's cost cleared -> deployed back to 50
    acts = [ev("TRADE", "BUY", 100, 100, "A", 1, cond="cA"),
            ev("TRADE", "BUY", 50, 100, "B", 2, cond="cB"),
            ev("REDEEM", usd=130, asset="", ts=3, cond="cA")]
    r = replay_deployment(acts)
    assert r["peak"] == 150
    assert round(r["final_deployed"], 2) == 50.0
    assert r["biggest_payout"] == 130


def test_sell_more_than_held_is_clamped_no_negative():
    acts = [ev("TRADE", "BUY", 100, 100, "A", 1),
            ev("TRADE", "SELL", 50, 999, "A", 2)]   # tries to sell 999 of 100 held
    r = replay_deployment(acts)
    assert r["final_deployed"] == 0.0               # clamped, never negative
    assert r["peak"] == 100


def test_non_trade_events_are_skipped_and_counted():
    acts = [ev("TRADE", "BUY", 100, 100, "A", 1), ev("MERGE", usd=10, asset="A", ts=2)]
    r = replay_deployment(acts)
    assert r["skipped"] == 1
    assert r["peak"] == 100


def test_events_replayed_in_time_order_regardless_of_input_order():
    # pass out of order; replay must sort by timestamp so peak is correct
    acts = [ev("REDEEM", usd=130, asset="", ts=3, cond="cA"),
            ev("TRADE", "BUY", 100, 100, "A", 1, cond="cA"),
            ev("TRADE", "BUY", 50, 100, "B", 2, cond="cB")]
    r = replay_deployment(acts)
    assert r["peak"] == 150


def test_round_up_sig_biases_high():
    assert round_up_sig(412000, 2) == 420000
    assert round_up_sig(643750, 2) == 650000
    assert round_up_sig(0) == 0
