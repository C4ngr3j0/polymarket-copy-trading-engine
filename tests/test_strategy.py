"""
Unit tests for the network-free core: gap math, order-book walk, resolved filter.
Run with:  python -m pytest -q
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src import gates, strategy
from src.data_api import Position
from src.polymarket import floor_2dp


def pos(asset, value, *, size=None, cur=0.5, redeemable=False, end="", title="M", out="Yes"):
    return Position(
        asset=asset, condition_id="c_" + asset,
        size=size if size is not None else (value / cur if cur else 0),
        avg_price=cur, cur_price=cur, current_value=value,
        outcome=out, title=title, end_date=end, redeemable=redeemable, raw={},
    )


HI, LO = 0.98, 0.02


# ---- is_tradeable -----------------------------------------------------------
def test_is_tradeable_live():
    assert gates.is_tradeable(0.5, False, "", price_high=HI, price_low=LO) is True


def test_is_tradeable_redeemable_blocked():
    assert gates.is_tradeable(0.5, True, "", price_high=HI, price_low=LO) is False


def test_is_tradeable_extreme_prices_blocked():
    assert gates.is_tradeable(0.99, False, "", price_high=HI, price_low=LO) is False
    assert gates.is_tradeable(0.01, False, "", price_high=HI, price_low=LO) is False
    # exactly at the boundary counts as decided
    assert gates.is_tradeable(0.98, False, "", price_high=HI, price_low=LO) is False
    assert gates.is_tradeable(0.02, False, "", price_high=HI, price_low=LO) is False


def test_is_tradeable_ignores_enddate():
    # endDate is metadata only — a live, non-redeemable, mid-priced market on its
    # nominal end date (game day) must still be tradeable. Regression test for the
    # bug where date-only endDates marked live markets "expired" all day.
    assert gates.is_tradeable(0.5, False, "2026-05-31",
                              price_high=HI, price_low=LO) is True
    assert gates.is_tradeable(0.575, False, "2000-01-01T00:00:00Z",
                              price_high=HI, price_low=LO) is True


# ---- estimate_avg_fill ------------------------------------------------------
def test_midpoint_basic():
    # best ask 0.81, best bid 0.44 -> mid 0.625 (the live-book reference)
    assert gates.midpoint([(0.81, 100), (0.90, 50)], [(0.44, 100), (0.40, 50)]) == 0.625


def test_midpoint_blocks_wide_spread_buy():
    # Regression for the live overpay: a $10 fill averaging 0.81 against a 0.625 mid
    # must be rejected (ceiling at 10% = 0.6875), regardless of the Data API price.
    asks = [(0.81, 1000)]
    bids = [(0.44, 1000)]
    est = gates.estimate_avg_fill(asks, 10.0)
    ref = gates.midpoint(asks, bids)
    ceiling = ref * 1.10
    assert est.avg_price > ceiling          # 0.81 > 0.6875 -> gate would SKIP


def test_midpoint_one_sided_and_empty():
    assert gates.midpoint([(0.50, 10)], []) == 0.50   # only asks -> best ask
    assert gates.midpoint([], [(0.40, 10)]) == 0.40   # only bids -> best bid
    assert gates.midpoint([], []) is None             # empty -> None


def test_avg_fill_single_level():
    # $5 at 0.50 -> 10 shares, avg 0.50
    est = gates.estimate_avg_fill([(0.50, 100)], 5.0)
    assert round(est.avg_price, 4) == 0.50
    assert est.fully_filled


def test_avg_fill_walks_multiple_levels():
    # level1: 0.40 x 10 shares = $4 ; then 0.50 for the remaining $6 -> 12 shares
    # total shares = 10 + 12 = 22 ; spent $10 ; avg = 10/22
    est = gates.estimate_avg_fill([(0.40, 10), (0.50, 1000)], 10.0)
    assert round(est.avg_price, 4) == round(10.0 / 22.0, 4)
    assert est.fully_filled


def test_avg_fill_insufficient_liquidity():
    est = gates.estimate_avg_fill([(0.40, 10)], 100.0)  # only $4 available
    assert not est.fully_filled
    assert round(est.filled_usd, 2) == 4.0


# ---- compute_plan: open / add / trim / close / resolved ---------------------
def base_inputs(target, mine, bankroll=100.0):
    return strategy.PlanInputs(
        target_positions=target, my_positions=mine, my_bankroll=bankroll,
        min_order_usd=1.0, max_per_trade_usd=50.0, price_high=HI, price_low=LO,
    )


def kinds_for(plan, asset):
    return [d for d in plan if d.token_id == asset]


def test_open_new_position_is_buy():
    # target 100% in asset A; I hold nothing; bankroll 100 -> want $100, gap +100
    plan = strategy.compute_plan(base_inputs([pos("A", 1000)], []))
    d = kinds_for(plan, "A")[0]
    assert d.kind == strategy.BUY
    assert round(d.usd, 2) == 50.0  # capped by max_per_trade_usd


def test_add_to_existing_is_buy():
    # target all in A; I already hold $30 of A; want $100 -> gap +70 -> capped 50
    plan = strategy.compute_plan(base_inputs([pos("A", 1000)], [pos("A", 30)]))
    d = kinds_for(plan, "A")[0]
    assert d.kind == strategy.BUY


def test_overweight_is_trim_sell():
    # target all in A; I hold $80 of A; want $100... that's still a buy. Make me overweight:
    # target splits A/B 50/50 so want $50 in A; I hold $90 -> gap -40 -> SELL
    plan = strategy.compute_plan(base_inputs([pos("A", 500), pos("B", 500)],
                                             [pos("A", 90)]))
    d = kinds_for(plan, "A")[0]
    assert d.kind == strategy.SELL
    assert d.shares > 0


def test_small_gap_is_noop():
    # want $50 in A, hold $49.5 -> gap $0.50 < min $1 -> NOOP
    plan = strategy.compute_plan(base_inputs([pos("A", 500), pos("B", 500)],
                                             [pos("A", 49.5)]))
    d = kinds_for(plan, "A")[0]
    assert d.kind == strategy.NOOP


def test_target_resolved_is_skipped_not_traded():
    plan = strategy.compute_plan(base_inputs([pos("A", 1000, redeemable=True)], []))
    d = kinds_for(plan, "A")[0]
    assert d.kind == strategy.SKIP


def test_exit_live_market_is_sell():
    # target holds nothing in B; I hold $40 of B in a LIVE market -> mirror full exit
    plan = strategy.compute_plan(base_inputs([pos("A", 1000)], [pos("B", 40, cur=0.5)]))
    d = kinds_for(plan, "B")[0]
    assert d.kind == strategy.SELL


def test_floor_2dp_never_rounds_up():
    # Regression for the live crash: round(56.81818, 2) -> 56.82 > shares held -> rejected.
    assert floor_2dp(56.81818) == 56.81          # must round DOWN, not to 56.82
    assert floor_2dp(1.199) == 1.19
    assert floor_2dp(25.0) == 25.0               # exact value unchanged
    assert floor_2dp(2500 / 100) == 25.0         # no float-precision drift to 24.99
    assert floor_2dp(0.009) == 0.0               # sub-cent dust -> 0 (caller skips it)
    assert floor_2dp(56.82) == 56.82             # already 2dp stays put


def test_exit_resolved_market_is_held_for_redemption():
    # I hold a resolved position the target no longer shows -> HOLD, never fire-sale
    plan = strategy.compute_plan(
        base_inputs([pos("A", 1000)], [pos("B", 40, cur=0.001, redeemable=True)])
    )
    d = kinds_for(plan, "B")[0]
    assert d.kind == strategy.HOLD_REDEEM
