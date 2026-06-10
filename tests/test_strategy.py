"""
Unit tests for the network-free core: gap math, order-book walk, resolved filter.
Run with:  python -m pytest -q
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src import gates, strategy
from src.data_api import Position
from src.polymarket import floor_2dp, _with_retry


def pos(asset, value, *, size=None, cur=0.5, avg=None, redeemable=False, end="",
        title="M", out="Yes"):
    return Position(
        asset=asset, condition_id="c_" + asset,
        size=size if size is not None else (value / cur if cur else 0),
        avg_price=avg if avg is not None else cur, cur_price=cur, current_value=value,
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


# ---- _with_retry (transient network blip -> no false crash alert) -----------
def test_with_retry_succeeds_after_transient_blips():
    # Fails twice (network blip), succeeds on the 3rd try -> returns value, no raise.
    calls = {"n": 0}
    def flaky():
        calls["n"] += 1
        if calls["n"] < 3:
            raise RuntimeError("Request exception!")
        return "ok"
    assert _with_retry(flaky, "test read", attempts=3, sleep=lambda s: None) == "ok"
    assert calls["n"] == 3


def test_with_retry_raises_after_exhausting_attempts():
    # A sustained outage still raises after the attempts (so it correctly alerts).
    def always_down():
        raise RuntimeError("network down")
    with pytest.raises(RuntimeError):
        _with_retry(always_down, "test read", attempts=3, sleep=lambda s: None)


# ---- retained_upside (don't-chase metric) -----------------------------------
def test_retained_upside_math():
    # entry 0.51, price 0.68 -> (1-0.68)/(1-0.51) = 0.653  (the live afghj case: < 0.70)
    assert round(gates.retained_upside(0.68, 0.51), 3) == 0.653
    # near entry keeps most upside; a big move from a tiny price barely dents it
    assert round(gates.retained_upside(0.55, 0.50), 3) == 0.900
    assert gates.retained_upside(0.03, 0.005) > 0.97


def test_retained_upside_stale_vs_live_price_flips_the_gate():
    # The bug: a ~2c-stale feed price reads "ok" while the real fill is over the line.
    entry, floor = 0.51, 0.70
    assert gates.retained_upside(0.65, entry) >= floor   # stale Data API price -> passes
    assert gates.retained_upside(0.68, entry) < floor    # real live fill -> blocked


def test_retained_upside_degenerate_entry_never_blocks():
    # entry >= 1.0 (or <0) -> 1.0 so the gate can't divide-by-zero / block on bad data
    assert gates.retained_upside(0.5, 1.0) == 1.0
    assert gates.retained_upside(0.5, 1.5) == 1.0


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


# ---- compute_plan: share-based mirror (K = my_capital / target_equity) ------
# Most tests below use my_capital=100, target_equity=1000 -> K=0.1, i.e. we hold
# 10% of the target's share count in each position.
def base_inputs(target, mine, my_capital=100.0, target_equity=1000.0,
                min_retained_upside=0.0, max_per_trade_usd=50.0):
    return strategy.PlanInputs(
        target_positions=target, my_positions=mine,
        my_capital=my_capital, target_equity=target_equity,
        min_order_usd=1.0, max_per_trade_usd=max_per_trade_usd,
        price_high=HI, price_low=LO, min_retained_upside=min_retained_upside,
    )


def kinds_for(plan, asset):
    return [d for d in plan if d.token_id == asset]


def test_open_new_position_is_buy():
    # K=0.1; target holds 100 sh of A @ 0.5; I hold 0 -> want 10 sh, gap +$5 -> BUY $5
    plan = strategy.compute_plan(base_inputs([pos("A", 50, size=100, cur=0.5)], []))
    d = kinds_for(plan, "A")[0]
    assert d.kind == strategy.BUY
    assert round(d.usd, 2) == 5.0


def test_buy_is_capped_by_max_per_trade():
    # K=0.3 (cap=300/1000); target 1000 sh @ 0.5 -> want 300 sh = $150, capped to $50
    plan = strategy.compute_plan(
        base_inputs([pos("A", 500, size=1000, cur=0.5)], [], my_capital=300.0))
    d = kinds_for(plan, "A")[0]
    assert d.kind == strategy.BUY
    assert round(d.usd, 2) == 50.0


def test_add_to_existing_is_buy_when_target_scales_in():
    # FLAW B fix (scale-in): target doubles 100 -> 200 sh; I hold 10 -> want 20 -> BUY
    plan = strategy.compute_plan(
        base_inputs([pos("A", 100, size=200, cur=0.5)], [pos("A", 5, size=10, cur=0.5)]))
    d = kinds_for(plan, "A")[0]
    assert d.kind == strategy.BUY


def test_target_scales_out_is_trim_sell():
    # FLAW B fix (scale-out): target trims 100 -> 50 sh; I hold 10 -> want 5 -> SELL ~5
    plan = strategy.compute_plan(
        base_inputs([pos("A", 25, size=50, cur=0.5)], [pos("A", 5, size=10, cur=0.5)]))
    d = kinds_for(plan, "A")[0]
    assert d.kind == strategy.SELL
    assert d.shares > 0


def test_price_move_alone_is_noop_does_not_trim_winner():
    # FLAW A fix (the Andreeva case): target HELD (100 sh, unchanged); I hold the
    # matching 10 sh. Price ran 0.5 -> 0.9. In dollars I'd look "overweight" and trim,
    # but in SHARES the gap is 0 -> NOOP. The winner is NOT sold.
    plan = strategy.compute_plan(
        base_inputs([pos("A", 90, size=100, cur=0.9)], [pos("A", 9, size=10, cur=0.9)]))
    d = kinds_for(plan, "A")[0]
    assert d.kind == strategy.NOOP


def test_reckless_tiny_single_position_is_ignored():
    # FLAW C / Karen Bass fix: target's ONLY live bet is a tiny $10 (20 sh @ 0.5) but
    # his equity is $1M. K = 300/1M -> desired 0.006 sh = ~$0.003 < min -> NOOP.
    # (Old live-only weighting gave it 100% weight and deployed the whole bankroll.)
    plan = strategy.compute_plan(base_inputs(
        [pos("A", 10, size=20, cur=0.5)], [], my_capital=300.0, target_equity=1_000_000.0))
    d = kinds_for(plan, "A")[0]
    assert d.kind == strategy.NOOP


def test_small_gap_is_noop():
    # want 10 sh, hold 9.9 -> gap 0.1 sh = $0.05 < min $1 -> NOOP
    plan = strategy.compute_plan(
        base_inputs([pos("A", 50, size=100, cur=0.5)], [pos("A", 4.95, size=9.9, cur=0.5)]))
    d = kinds_for(plan, "A")[0]
    assert d.kind == strategy.NOOP


def test_target_resolved_is_skipped_not_traded():
    plan = strategy.compute_plan(
        base_inputs([pos("A", 1000, size=2000, redeemable=True)], []))
    d = kinds_for(plan, "A")[0]
    assert d.kind == strategy.SKIP


def test_exit_live_market_is_sell():
    # target holds nothing in B; I hold $40 of B in a LIVE market -> mirror full exit
    plan = strategy.compute_plan(
        base_inputs([pos("A", 50, size=100, cur=0.5)], [pos("B", 40, size=80, cur=0.5)]))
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


# ---- resolved target positions don't affect live sizing ---------------------
def test_resolved_target_position_is_skipped_and_does_not_change_sizing():
    # Target: A live (100 sh @ 0.5), B resolved (600 sh). B is SKIP; A is sized purely
    # off K x his_shares (K=0.1 -> 10 sh = $5), independent of the resolved B. Under the
    # OLD live-only weighting this kind of degenerate book amplified sizing; now it can't.
    target = [pos("A", 50, size=100, cur=0.50),
              pos("B", 300, size=600, cur=0.50, redeemable=True)]
    plan = strategy.compute_plan(base_inputs(target, []))
    a = kinds_for(plan, "A")[0]
    assert a.kind == strategy.BUY
    assert round(a.usd, 2) == 5.0
    assert kinds_for(plan, "B")[0].kind == strategy.SKIP


# ---- realized_capital: cost-basis for live, value for resolved ---------------
def test_realized_capital_uses_cost_basis_for_live_positions():
    # Live: 100 sh @ avg 0.40 (cost $40), now priced 0.90 (value $90). Counts the COST
    # ($40), NOT the unrealized $90 -> a price wiggle can't move my_capital (no churn).
    p = pos("A", 90, size=100, cur=0.90, avg=0.40)
    cap = strategy.realized_capital([p], 10.0, price_high=HI, price_low=LO)
    assert round(cap, 2) == 50.0                   # 10 cash + 40 cost basis


def test_realized_capital_counts_resolved_at_value():
    # Resolved winner: 100 sh, value $95 (pending redemption). Counts the $95 -> realized
    # profit grows my_capital ("win $100 -> play with more"), unlike the $40 it cost.
    p = pos("A", 95, size=100, cur=0.95, avg=0.40, redeemable=True)
    cap = strategy.realized_capital([p], 10.0, price_high=HI, price_low=LO)
    assert round(cap, 2) == 105.0                  # 10 cash + 95 resolved value


# ---- Improvement #2: retained-upside ("don't chase") gate -------------------
def test_retention_blocks_runup():
    # Entered 2c, now 50c -> retained = (1-0.50)/(1-0.02) = 0.51 < 0.70 -> RUNUP
    target = [pos("A", 100, cur=0.50, avg=0.02)]
    plan = strategy.compute_plan(base_inputs(target, [], 40.0, min_retained_upside=0.70))
    assert kinds_for(plan, "A")[0].kind == strategy.RUNUP


def test_retention_allows_near_entry():
    # Entered 50c, now 55c -> retained = 0.45/0.50 = 0.90 >= 0.70 -> BUY
    target = [pos("A", 100, cur=0.55, avg=0.50)]
    plan = strategy.compute_plan(base_inputs(target, [], 40.0, min_retained_upside=0.70))
    assert kinds_for(plan, "A")[0].kind == strategy.BUY


def test_retention_lenient_at_low_prices():
    # Entered 0.5c, now 3c (6x!) -> retained = 0.97/0.995 = 0.975 >= 0.70 -> BUY
    target = [pos("A", 100, cur=0.03, avg=0.005)]
    plan = strategy.compute_plan(base_inputs(target, [], 40.0, min_retained_upside=0.70))
    assert kinds_for(plan, "A")[0].kind == strategy.BUY


def test_retention_disabled_when_zero():
    # Same run-up as the blocked case, but rule disabled (0.0) -> BUY (faithful mirror)
    target = [pos("A", 100, cur=0.50, avg=0.02)]
    plan = strategy.compute_plan(base_inputs(target, [], 40.0, min_retained_upside=0.0))
    assert kinds_for(plan, "A")[0].kind == strategy.BUY


# ---- multi-target: build_combined_book + compute_plan on the combined book ----
def test_combined_book_sums_and_blends_shared_token():
    # t1 K=0.1 holds 100 sh of A @ entry 0.50; t2 K=0.2 holds 50 sh of A @ entry 0.60
    p1 = pos("A", 55, size=100, cur=0.55, avg=0.50)
    p2 = pos("A", 27.5, size=50, cur=0.55, avg=0.60)
    book, _ = strategy.build_combined_book(
        [(0.1, "t1", [p1]), (0.2, "t2", [p2])], price_high=HI, price_low=LO)
    a = [b for b in book if b.asset == "A"][0]
    assert round(a.size, 4) == 20.0            # 0.1*100 + 0.2*50 = 20 desired shares
    assert round(a.avg_price, 4) == 0.55       # blended entry (0.50*10 + 0.60*10)/20


def test_combined_book_disjoint_and_per_target_copying():
    book, per = strategy.build_combined_book(
        [(0.1, "t1", [pos("A", 50, size=100, cur=0.5)]),
         (0.1, "t2", [pos("B", 30, size=60, cur=0.5)])], price_high=HI, price_low=LO)
    assert {b.asset for b in book} == {"A", "B"}
    assert round(per["t1"]["copying"], 2) == 5.0    # 0.1*100*0.5
    assert round(per["t1"]["book"], 2) == 50.0      # his live book value


def test_combined_book_feeds_compute_plan_as_buys():
    book, _ = strategy.build_combined_book(
        [(0.1, "t1", [pos("A", 50, size=100, cur=0.5)])], price_high=HI, price_low=LO)
    plan = strategy.compute_plan(strategy.PlanInputs(
        target_positions=book, my_positions=[], my_capital=1.0, target_equity=1.0,
        min_order_usd=1.0, max_per_trade_usd=50.0, price_high=HI, price_low=LO))
    d = kinds_for(plan, "A")[0]
    assert d.kind == strategy.BUY
    assert round(d.usd, 2) == 5.0                    # 0.1*100 = 10 sh -> $5


def test_combined_book_target_exit_trims_to_others_level():
    # only t1 holds A now (t2 dropped it). Combined desired = 0.1*100 = 10 sh; I hold 20 -> SELL.
    book, _ = strategy.build_combined_book(
        [(0.1, "t1", [pos("A", 50, size=100, cur=0.5)]), (0.1, "t2", [])],
        price_high=HI, price_low=LO)
    plan = strategy.compute_plan(strategy.PlanInputs(
        target_positions=book, my_positions=[pos("A", 10, size=20, cur=0.5)],
        my_capital=1.0, target_equity=1.0,
        min_order_usd=1.0, max_per_trade_usd=50.0, price_high=HI, price_low=LO))
    assert kinds_for(plan, "A")[0].kind == strategy.SELL


def test_settings_parses_multi_targets(monkeypatch):
    from src import settings as settings_mod
    monkeypatch.setattr(settings_mod, "load_dotenv", lambda *a, **k: None)  # hermetic
    monkeypatch.setenv("PK_PRIVATE_KEY", "0xabc")
    monkeypatch.setenv("PK_FUNDER", "0xfunder0000000000000000000000000000000000")
    monkeypatch.setenv("TARGET_1", "0xaaa1111111111111111111111111111111111111,7400000,3000,Inaccuratestake")
    monkeypatch.setenv("TARGET_2", "0xbbb2222222222222222222222222222222222222,500000,1000,afghj")
    monkeypatch.setenv("EQUITY_MARGIN", "1.25")
    s = settings_mod.load_settings()
    assert s.multi is True
    assert [t.label for t in s.targets] == ["Inaccuratestake", "afghj"]
    t0 = s.targets[0]
    assert t0.equity == 7400000 * 1.25
    assert round(t0.k, 10) == round(3000 / (7400000 * 1.25), 10)
