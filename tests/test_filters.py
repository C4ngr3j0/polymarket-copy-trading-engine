"""
Unit tests for src/filters.py — the self-trade isolation exclusion filter.
Run with:  python -m pytest -q
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src import filters
from src.data_api import Position


def pos(title="M", *, slug="", event_slug="", asset="a"):
    return Position(
        asset=asset, condition_id="c_" + asset, size=10.0, avg_price=0.5, cur_price=0.5,
        current_value=5.0, outcome="Yes", title=title, end_date="", redeemable=False,
        raw={}, slug=slug, event_slug=event_slug,
    )


# ---- parse_rules ------------------------------------------------------------
def test_parse_rules_basic():
    assert filters.parse_rules("tweet+musk, tweet+trump") == (("tweet", "musk"),
                                                               ("tweet", "trump"))


def test_parse_rules_lowercases_and_strips():
    assert filters.parse_rules("  TWEET + Elon ") == (("tweet", "elon"),)


def test_parse_rules_blank_is_empty():
    assert filters.parse_rules("") == ()
    assert filters.parse_rules("   ") == ()
    # stray separators don't create empty groups/terms
    assert filters.parse_rules(" , +, ") == ()


# ---- is_excluded ------------------------------------------------------------
DEFAULT = filters.parse_rules("tweet+musk, tweet+elon, tweet+trump, updown")


def test_real_elon_tweet_markets_excluded():
    # actual live titles/slugs pulled from the Data/Gamma API
    for title, slug in [
        ("# of Elon Musk tweets between May 10 and May 17?",
         "of-elon-musk-tweets-between-may-10-and-may-17"),
        ("Elon Musk # tweets September 23 - September 30, 2025?",
         "elon-musk-of-tweets-september-23-september-30"),
        ("Elon Musk tweets 35+ times Tuesday?", "elon-musk-number-of-tweets-35-times-8-12"),
    ]:
        assert filters.is_excluded(pos(title, slug=slug), DEFAULT) is True


def test_trump_tweet_market_excluded():
    assert filters.is_excluded(pos("# of Donald Trump tweets this week?"), DEFAULT) is True


def test_match_can_come_from_slug_only():
    # title doesn't say tweet, but the slug does — still caught
    p = pos("Weekly post count", slug="of-elon-musk-tweets-between-may-3-and-may-10")
    assert filters.is_excluded(p, DEFAULT) is True


def test_crypto_updown_markets_excluded_all_timeframes():
    # real titles/slugs from the Gamma API; "updown" in the slug catches every timeframe
    for title, slug in [
        ("Bitcoin Up or Down - July 1, 5:30PM-5:35PM ET", "btc-updown-5m-1782941400"),
        ("Ethereum Up or Down - July 1, 5:30PM-5:45PM ET", "eth-updown-15m-1782941400"),
        ("Hyperliquid Up or Down - July 1, 5:25PM-5:30PM ET", "hype-updown-5m-1782941100"),
        ("Solana Up or Down - July 1, 5:20PM-5:25PM ET", "sol-updown-5m-1782940800"),
    ]:
        assert filters.is_excluded(pos(title, slug=slug), DEFAULT) is True


def test_crypto_only_5m_rule_distinguishes_timeframe():
    # the "updown-5m" rule must catch 5m but NOT 15m (substring "updown-5m" not in "updown-15m")
    only5m = filters.parse_rules("updown-5m")
    assert filters.is_excluded(pos("BTC", slug="btc-updown-5m-1782941400"), only5m) is True
    assert filters.is_excluded(pos("BTC", slug="btc-updown-15m-1782941400"), only5m) is False


def test_normal_markets_not_excluded():
    # copy targets' ordinary bets must pass through untouched
    assert filters.is_excluded(pos("Will Trump win the 2028 election?"), DEFAULT) is False
    assert filters.is_excluded(pos("Bitcoin above $100k on Friday?"), DEFAULT) is False
    # an Elon market that is NOT about tweet COUNT (no 'tweet' term) is not matched
    assert filters.is_excluded(pos("Will Elon Musk acquire another company in 2026?"),
                               DEFAULT) is False


def test_all_terms_required():
    # "tweet" alone (no musk/elon/trump) does not match any rule
    assert filters.is_excluded(pos("Most-liked tweet of the year?"), DEFAULT) is False


def test_empty_rules_excludes_nothing():
    assert filters.is_excluded(pos("Elon Musk tweets 30+ times?"), ()) is False


# ---- partition --------------------------------------------------------------
def test_partition_splits_kept_and_excluded():
    book = [
        pos("Will Trump win 2028?", asset="keep1"),
        pos("# of Elon Musk tweets between May 3 and May 10?", asset="drop1"),
        pos("Bitcoin above $100k?", asset="keep2"),
        pos("Elon Musk tweets 25+ times Thursday?", asset="drop2"),
    ]
    kept, excluded = filters.partition(book, DEFAULT)
    assert [p.asset for p in kept] == ["keep1", "keep2"]
    assert [p.asset for p in excluded] == ["drop1", "drop2"]


def test_partition_empty_rules_keeps_all():
    book = [pos("Elon Musk tweets 30+?", asset="x")]
    kept, excluded = filters.partition(book, ())
    assert len(kept) == 1 and excluded == []
