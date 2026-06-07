"""
polymarket.py — thin wrapper around py-clob-client-v2 (Polymarket CLOB V2).

Migrated from the archived v1 `py-clob-client` (which signed orders with EIP-712
domain version "1"). Polymarket migrated the exchange to CLOB V2 on 2026-04-28 and the
server now rejects v1-signed orders with `order_version_mismatch`. The V2 SDK signs the
correct version and `create_and_post_market_order` additionally auto-retries on a
version bump, so this is the supported path going forward.

Responsibilities:
  - authenticate (fail LOUDLY if API-key derivation is not supported for this account),
  - read my USDC cash balance,
  - read the order book asks for the slippage gate,
  - place market orders (honouring DRY_RUN).

We deliberately do NOT reimplement signing / order building — that all lives in the SDK.

Public interface is unchanged from the v1 wrapper: PolyClient, OrderResult, AuthError,
and the BUY/SELL string constants, so run.py / strategy.py need no changes.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from decimal import Decimal, ROUND_DOWN

from py_clob_client_v2 import (
    ClobClient,
    ApiCreds,
    AssetType,
    BalanceAllowanceParams,
    MarketOrderArgs,
    OrderType,
    Side,
)

from .settings import Settings
from .logsetup import get_logger

log = get_logger()

# Public side constants (strings), kept for call-site compatibility with the v1 wrapper.
BUY = "BUY"
SELL = "SELL"


def _with_retry(fn, what: str, *, attempts: int = 3, sleep=time.sleep):
    """Run a network read, retrying a few times on a transient blip.

    The SDK reports a momentary network drop as `PolyApiException(status_code=None,
    'Request exception!')` — no HTTP response came back, nothing to do with the account.
    A single such blip on one cron cycle used to crash the `--once` run and fire a (false)
    Telegram crash alert, even though the next cycle recovered. Retrying absorbs the blip.
    A genuinely sustained outage still raises after the attempts — and SHOULD alert then.
    Mirrors the retry already used by `_authenticate`. `sleep` is injectable for tests.
    """
    last_err: Exception | None = None
    for attempt in range(attempts):
        try:
            return fn()
        except Exception as e:  # noqa: BLE001 - retry on any transient read error
            last_err = e
            log.warning("%s attempt %d/%d failed (%r) — retrying", what, attempt + 1, attempts, e)
            if attempt < attempts - 1:
                sleep(1.5 * (attempt + 1))
    raise last_err  # type: ignore[misc]


def floor_2dp(amount: float) -> float:
    """Round an order amount DOWN to 2 decimals using exact decimal math.

    Critical for SELLs: rounding to nearest can round UP and exceed the shares you
    actually hold, which Polymarket rejects with "not enough balance / allowance".
    Rounding down is also correct for BUYs (never spend more USDC than intended).
    Polymarket market orders accept 2-decimal amounts; any sub-cent remainder is dust.
    """
    return float(Decimal(str(amount)).quantize(Decimal("0.01"), rounding=ROUND_DOWN))


class AuthError(Exception):
    """Raised when API-key derivation or order placement fails. Surfaced loudly so a
    blocker (e.g. an account that can't trade via API, or a genuine order rejection) is
    never masked or blindly retried."""


@dataclass
class OrderResult:
    placed: bool          # True if a real order was sent
    dry_run: bool
    success: bool
    detail: str


class PolyClient:
    def __init__(self, settings: Settings):
        self.s = settings
        self.client = ClobClient(
            host=settings.clob_host,
            chain_id=settings.chain_id,
            key=settings.private_key,
            signature_type=settings.signature_type,
            funder=settings.funder,
        )
        self._authenticate()

    # -- auth ---------------------------------------------------------------
    def _authenticate(self, attempts: int = 3) -> None:
        """Derive L2 API creds and attach them.

        Retries a few times first: the login can hit a transient network blip (the SDK
        reports `status_code=None, Request exception!`) that has nothing to do with the
        account. Only if it still fails after retries do we fail loudly — and even then the
        message stays neutral (could be a network/API outage OR a genuine account issue),
        because mislabeling a network drop as "Magic account can't trade" is misleading.
        """
        last_err: Exception | None = None
        for attempt in range(attempts):
            try:
                creds = self.client.create_or_derive_api_key()
                self.client.set_api_creds(creds)
                log.info("Authenticated with Polymarket CLOB V2 (signature_type=%s, funder=%s).",
                         self.s.signature_type, self.s.funder)
                return
            except Exception as e:  # noqa: BLE001
                last_err = e
                log.warning("Auth attempt %d/%d failed: %r", attempt + 1, attempts, e)
                if attempt < attempts - 1:
                    time.sleep(2 * (attempt + 1))

        raise AuthError(
            f"Failed to authenticate with Polymarket after {attempts} attempts.\n"
            f"Underlying error: {last_err!r}\n"
            "If this is a network/API blip it should recover on the next cycle. If it "
            "persists, verify PK_PRIVATE_KEY / PK_FUNDER and that the account can trade "
            "via API."
        ) from last_err

    # -- reads --------------------------------------------------------------
    def get_cash_balance(self) -> float:
        """Return USDC collateral balance in dollars."""
        params = BalanceAllowanceParams(asset_type=AssetType.COLLATERAL)
        resp = _with_retry(lambda: self.client.get_balance_allowance(params),
                           "cash-balance read")
        # V2 returns {"balance": "<base units>", "allowances": {...}}; USDC has 6 decimals.
        raw = resp.get("balance", 0) if isinstance(resp, dict) else getattr(resp, "balance", 0)
        try:
            return float(raw) / 1_000_000.0
        except (TypeError, ValueError):
            return 0.0

    def get_book(self, token_id: str) -> tuple[list[tuple[float, float]],
                                                list[tuple[float, float]]]:
        """Return (asks, bids), each as (price, size) float tuples, from one API call.

        Used for the slippage gate: `asks` for the fill estimate, and `bids`+`asks`
        for the live midpoint reference (the price the order ACTUALLY executes against).
        `gates.estimate_avg_fill` sorts internally, so ordering here doesn't matter.
        """
        book = _with_retry(lambda: self.client.get_order_book(token_id), "order-book read")
        return self._levels(book, "asks"), self._levels(book, "bids")

    @staticmethod
    def _levels(book, side: str) -> list[tuple[float, float]]:
        levels = book.get(side) if isinstance(book, dict) else getattr(book, side, None)
        out: list[tuple[float, float]] = []
        for level in levels or []:
            try:
                if isinstance(level, dict):
                    out.append((float(level["price"]), float(level["size"])))
                else:  # tolerate object-style levels just in case
                    out.append((float(level.price), float(level.size)))
            except (AttributeError, KeyError, TypeError, ValueError):
                continue
        return out

    # -- writes -------------------------------------------------------------
    def place_market_order(
        self, *, token_id: str, side: str, amount: float, label: str = ""
    ) -> OrderResult:
        """
        Place a market order via the V2 SDK.

        side == BUY  -> `amount` is USDC to spend.
        side == SELL -> `amount` is shares to sell.
        Both use FAK (fill-and-kill): fill whatever's available now, cancel the rest. The
        slippage gate already bounds the price, so a partial fill is fine — the remaining
        gap self-corrects next cycle. (FOK was too brittle on fast/thin live-sports books.)

        A failed order placement is treated as NON-FATAL: it's logged as a warning and the
        bot continues. Transient fill/match/liquidity failures are normal in live trading;
        they must not crash the bot or fire a crash alert. Genuine auth problems fail loudly
        at startup in _authenticate(), not here.

        Honors DRY_RUN: when on, logs intent and places nothing.
        Tick size and neg_risk are auto-resolved by the SDK (options left None).
        """
        # Round DOWN to 2 dp: never sell more shares than held / spend more USDC than meant.
        amt = floor_2dp(amount)
        is_buy = side == BUY
        verb = "BUY" if is_buy else "SELL"
        unit = "USDC" if is_buy else "shares"

        if amt <= 0:
            log.info("SKIP  %s %s — amount %.4f rounds down to 0 (dust, nothing to do)",
                     verb, label, float(amount))
            return OrderResult(placed=False, dry_run=self.s.dry_run, success=True,
                               detail="amount rounds to 0 (dust)")

        if self.s.dry_run:
            log.info("[DRY-RUN] would %s %.2f %s — %s", verb, amt, unit, label)
            return OrderResult(placed=False, dry_run=True, success=True,
                               detail="dry-run: not sent")

        sdk_side = Side.BUY if is_buy else Side.SELL
        order_type = OrderType.FAK  # fill what's available now; partial is fine

        try:
            order_args = MarketOrderArgs(
                token_id=token_id, amount=amt, side=sdk_side, order_type=order_type,
            )
            resp = self.client.create_and_post_market_order(
                order_args=order_args, options=None, order_type=order_type,
            )
        except Exception as e:  # noqa: BLE001
            # NON-FATAL: transient fill/match/liquidity failures (no match, partial-kill,
            # market just closed, momentary thin book) are normal — log and skip this order,
            # don't crash the bot or trigger a crash alert. The gap self-corrects next cycle.
            log.warning("Order skipped — %s %.2f %s (%s) not placed: %r",
                        verb, amt, unit, label, e)
            return OrderResult(placed=False, dry_run=False, success=False, detail=str(e))

        ok = bool(resp.get("success", True)) if isinstance(resp, dict) else True
        log.info("Placed %s %.2f %s — %s -> %s", verb, amt, unit, label, resp)
        return OrderResult(placed=True, dry_run=False, success=ok, detail=str(resp))


# Re-export for callers/tests.
__all__ = ["PolyClient", "OrderResult", "AuthError", "BUY", "SELL"]
