"""
polymarket.py — thin wrapper around py-clob-client.

Responsibilities:
  - authenticate (fail LOUDLY on Magic/email API-key registration problems),
  - read my USDC cash balance,
  - read the order book asks for the slippage gate,
  - place market orders (honouring DRY_RUN).

We deliberately do NOT reimplement signing / order building — that all lives in
py-clob-client.
"""
from __future__ import annotations

from dataclasses import dataclass

from py_clob_client.client import ClobClient
from py_clob_client.clob_types import (
    ApiCreds,
    BalanceAllowanceParams,
    AssetType,
    MarketOrderArgs,
    OrderType,
)
from py_clob_client.order_builder.constants import BUY, SELL

from .settings import Settings
from .logsetup import get_logger

log = get_logger()


class AuthError(Exception):
    """Raised when API-key registration / auth fails. This is often a hard blocker
    on Magic/email accounts — we surface it loudly rather than retrying."""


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
            settings.clob_host,
            key=settings.private_key,
            chain_id=settings.chain_id,
            signature_type=settings.signature_type,
            funder=settings.funder,
        )
        self._authenticate()

    # -- auth ---------------------------------------------------------------
    def _authenticate(self) -> None:
        """Derive L2 API creds and attach them. Fail loudly on Magic/email issues."""
        try:
            creds = self.client.create_or_derive_api_creds()
        except Exception as e:  # noqa: BLE001
            raise AuthError(
                "Failed to create/derive Polymarket API credentials.\n"
                "This commonly happens on EMAIL / MAGIC (Google) accounts, where "
                "programmatic order placement may not be supported.\n"
                "ACTION: verify you exported the correct private key from Polymarket "
                "settings, that PK_FUNDER is your proxy/deposit address, and that the "
                "account can trade via API at all.\n"
                f"Underlying error: {e!r}"
            ) from e

        self.client.set_api_creds(self._as_api_creds(creds))
        log.info("Authenticated with Polymarket CLOB (signature_type=%s, funder=%s).",
                 self.s.signature_type, self.s.funder)

    @staticmethod
    def _as_api_creds(creds) -> ApiCreds:
        if isinstance(creds, ApiCreds):
            return creds
        # Some client versions return a dict.
        return ApiCreds(
            api_key=creds["apiKey"] if "apiKey" in creds else creds["api_key"],
            api_secret=creds["secret"] if "secret" in creds else creds["api_secret"],
            api_passphrase=creds["passphrase"] if "passphrase" in creds
            else creds["api_passphrase"],
        )

    # -- reads --------------------------------------------------------------
    def get_cash_balance(self) -> float:
        """Return USDC collateral balance in dollars."""
        params = BalanceAllowanceParams(asset_type=AssetType.COLLATERAL)
        resp = self.client.get_balance_allowance(params)
        raw = resp.get("balance", 0) if isinstance(resp, dict) else getattr(resp, "balance", 0)
        # USDC has 6 decimals; the API returns base units.
        try:
            return float(raw) / 1_000_000.0
        except (TypeError, ValueError):
            return 0.0

    def get_asks(self, token_id: str) -> list[tuple[float, float]]:
        """Return the ask side as (price, size) tuples for the slippage gate."""
        book = self.client.get_order_book(token_id)
        asks = getattr(book, "asks", None) or []
        out: list[tuple[float, float]] = []
        for level in asks:
            try:
                out.append((float(level.price), float(level.size)))
            except (AttributeError, TypeError, ValueError):
                continue
        return out

    # -- writes -------------------------------------------------------------
    def place_market_order(
        self, *, token_id: str, side: str, amount: float, label: str = ""
    ) -> OrderResult:
        """
        Place a FOK market order.

        side == BUY  -> `amount` is USDC to spend.
        side == SELL -> `amount` is shares to sell.
        Honors DRY_RUN: when on, logs intent and places nothing.
        """
        amt = round(float(amount), 2)
        verb = "BUY" if side == BUY else "SELL"
        unit = "USDC" if side == BUY else "shares"

        if self.s.dry_run:
            log.info("[DRY-RUN] would %s %.2f %s — %s", verb, amt, unit, label)
            return OrderResult(placed=False, dry_run=True, success=True,
                               detail="dry-run: not sent")

        try:
            order_args = MarketOrderArgs(
                token_id=token_id, amount=amt, side=side, order_type=OrderType.FOK,
            )
            signed = self.client.create_market_order(order_args)
            resp = self.client.post_order(signed, OrderType.FOK)
        except Exception as e:  # noqa: BLE001
            # First real order on a Magic/email account is the other classic failure
            # point — make it loud and stop the caller from blind-retrying.
            raise AuthError(
                f"Order placement failed for {verb} {amt} {unit} ({label}).\n"
                "If this is an email/Magic account, programmatic order placement may "
                "not be supported. Do NOT keep retrying until this is understood.\n"
                f"Underlying error: {e!r}"
            ) from e

        ok = bool(resp.get("success", True)) if isinstance(resp, dict) else True
        log.info("Placed %s %.2f %s — %s -> %s", verb, amt, unit, label, resp)
        return OrderResult(placed=True, dry_run=False, success=ok, detail=str(resp))


# Re-export side constants for callers/tests.
__all__ = ["PolyClient", "OrderResult", "AuthError", "BUY", "SELL"]
