"""
settings.py — load + validate config.py and .env into one typed object.

Secrets come from .env (PK_PRIVATE_KEY, PK_FUNDER). Tunables come from config.py.
Validation fails loudly with actionable messages so a beginner knows what to fix.
"""
from __future__ import annotations

import os
from dataclasses import dataclass

from dotenv import load_dotenv

import config


class ConfigError(Exception):
    """Raised when configuration / secrets are missing or invalid."""


@dataclass(frozen=True)
class Settings:
    # secrets
    private_key: str
    funder: str
    # who to copy
    target_wallet: str
    # timing
    poll_interval_sec: int
    # safety
    dry_run: bool
    # strategy
    entry_slippage_x: float
    min_order_usd: float
    resolved_price_high: float
    resolved_price_low: float
    # bankroll + circuit breakers
    bankroll_mode: str
    max_bankroll_usd: float
    max_per_trade_usd: float
    # connection
    signature_type: int
    chain_id: int
    clob_host: str
    data_api: str


def _norm_addr(value: str) -> str:
    return (value or "").strip()


def load_settings() -> Settings:
    load_dotenv()

    private_key = _norm_addr(os.getenv("PK_PRIVATE_KEY", ""))
    funder = _norm_addr(os.getenv("PK_FUNDER", ""))
    target_wallet = _norm_addr(getattr(config, "TARGET_WALLET", ""))

    errors: list[str] = []
    if not private_key:
        errors.append("PK_PRIVATE_KEY is empty. Set it in your .env file.")
    if not funder.startswith("0x"):
        errors.append("PK_FUNDER must be your 0x... proxy/deposit address (set in .env).")
    if not target_wallet.startswith("0x"):
        errors.append(
            "config.TARGET_WALLET must be the target's 0x... proxy wallet address "
            "(not the @username). See config.py for how to find it."
        )

    if errors:
        raise ConfigError(
            "Configuration problems:\n  - " + "\n  - ".join(errors)
        )

    return Settings(
        private_key=private_key,
        funder=funder,
        target_wallet=target_wallet,
        poll_interval_sec=int(config.POLL_INTERVAL_SEC),
        dry_run=bool(config.DRY_RUN),
        entry_slippage_x=float(config.ENTRY_SLIPPAGE_X),
        min_order_usd=float(config.MIN_ORDER_USD),
        resolved_price_high=float(config.RESOLVED_PRICE_HIGH),
        resolved_price_low=float(config.RESOLVED_PRICE_LOW),
        bankroll_mode=str(config.BANKROLL_MODE),
        max_bankroll_usd=float(config.MAX_BANKROLL_USD),
        max_per_trade_usd=float(config.MAX_PER_TRADE_USD),
        signature_type=int(config.SIGNATURE_TYPE),
        chain_id=int(config.CHAIN_ID),
        clob_host=str(config.CLOB_HOST),
        data_api=str(config.DATA_API),
    )
