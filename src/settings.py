"""
settings.py — load + validate config.py and .env into one typed object.

Secrets come from .env (PK_PRIVATE_KEY, PK_FUNDER). Tunables come from config.py.

PER-BOT OVERRIDES: when running several bots from the same code (one folder each),
a few settings can be overridden per-bot via that folder's .env, so the code stays
identical across bots and only .env differs. Environment value wins; if absent, the
config.py value is used. Overridable: TARGET_WALLET, TARGET_EQUITY_USD, DRY_RUN,
MAX_BANKROLL_USD, MAX_PER_TRADE_USD, plus BOT_LABEL (for crash alerts).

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
    # identity / who to copy
    bot_label: str
    target_wallet: str
    # YOUR estimate of the target's total net worth (cash + positions), USD.
    # Sizing denominator: K = my_capital / target_equity_usd.
    target_equity_usd: float
    # timing
    poll_interval_sec: int
    # safety
    dry_run: bool
    # logging: when True, log every SKIP/NOOP/HOLD line instead of a one-line summary
    verbose: bool
    # strategy
    entry_slippage_x: float
    min_order_usd: float
    resolved_price_high: float
    resolved_price_low: float
    min_retained_upside: float
    # bankroll + circuit breakers
    bankroll_mode: str
    max_bankroll_usd: float
    max_per_trade_usd: float
    # connection
    signature_type: int
    chain_id: int
    clob_host: str
    data_api: str
    # alerts (optional; read by the cron wrapper, kept here for reference/logging)
    telegram_token: str
    telegram_chat_id: str


def _norm(value: str) -> str:
    return (value or "").strip()


def _env_str(name: str, default: str) -> str:
    v = os.getenv(name)
    return v.strip() if (v is not None and v.strip() != "") else default


def _env_bool(name: str, default: bool) -> bool:
    v = os.getenv(name)
    if v is None or v.strip() == "":
        return default
    return v.strip().lower() in ("1", "true", "yes", "on")


def _env_float(name: str, default: float) -> float:
    v = os.getenv(name)
    if v is None or v.strip() == "":
        return default
    try:
        return float(v)
    except ValueError as e:
        raise ConfigError(f"{name} in .env must be a number, got {v!r}") from e


def load_settings() -> Settings:
    load_dotenv()

    # --- secrets (env only) ---
    private_key = _norm(os.getenv("PK_PRIVATE_KEY", ""))
    funder = _norm(os.getenv("PK_FUNDER", ""))

    # --- per-bot overridable settings (env wins, else config.py) ---
    target_wallet = _norm(_env_str("TARGET_WALLET", getattr(config, "TARGET_WALLET", "")))
    dry_run = _env_bool("DRY_RUN", bool(config.DRY_RUN))
    max_bankroll_usd = _env_float("MAX_BANKROLL_USD", float(config.MAX_BANKROLL_USD))
    max_per_trade_usd = _env_float("MAX_PER_TRADE_USD", float(config.MAX_PER_TRADE_USD))
    target_equity_usd = _env_float("TARGET_EQUITY_USD",
                                   float(getattr(config, "TARGET_EQUITY_USD", 0.0)))

    errors: list[str] = []
    if not private_key:
        errors.append("PK_PRIVATE_KEY is empty. Set it in your .env file.")
    if not funder.startswith("0x"):
        errors.append("PK_FUNDER must be your 0x... proxy/deposit address (set in .env).")
    if not target_wallet.startswith("0x"):
        errors.append(
            "TARGET_WALLET must be the target's 0x... proxy wallet address "
            "(set it in .env or config.py; not the @username)."
        )
    if target_equity_usd <= 0:
        errors.append(
            "TARGET_EQUITY_USD must be > 0 — your estimate of the target's total net "
            "worth (cash + positions), in USD. Positions size as K = my_capital / "
            "TARGET_EQUITY_USD, so the bot cannot size without it. Estimate it as roughly "
            "the target's biggest recent bet rounded up; set it in .env or config.py."
        )
    if errors:
        raise ConfigError("Configuration problems:\n  - " + "\n  - ".join(errors))

    bot_label = _env_str("BOT_LABEL", f"copytrader-{target_wallet[-6:]}")

    return Settings(
        private_key=private_key,
        funder=funder,
        bot_label=bot_label,
        target_wallet=target_wallet,
        target_equity_usd=target_equity_usd,
        poll_interval_sec=int(config.POLL_INTERVAL_SEC),
        dry_run=dry_run,
        verbose=_env_bool("VERBOSE", False),
        entry_slippage_x=float(config.ENTRY_SLIPPAGE_X),
        # .env-overridable; floored at $1 (Polymarket rejects sub-$1 orders). Raise it to
        # cut churn — the bot won't rebalance for gaps smaller than this.
        min_order_usd=max(1.0, _env_float("MIN_ORDER_USD", float(config.MIN_ORDER_USD))),
        resolved_price_high=float(config.RESOLVED_PRICE_HIGH),
        resolved_price_low=float(config.RESOLVED_PRICE_LOW),
        min_retained_upside=_env_float("MIN_RETAINED_UPSIDE",
                                       float(getattr(config, "MIN_RETAINED_UPSIDE", 0.0))),
        bankroll_mode=str(config.BANKROLL_MODE),
        max_bankroll_usd=max_bankroll_usd,
        max_per_trade_usd=max_per_trade_usd,
        signature_type=int(config.SIGNATURE_TYPE),
        chain_id=int(config.CHAIN_ID),
        clob_host=str(config.CLOB_HOST),
        data_api=str(config.DATA_API),
        telegram_token=_env_str("TELEGRAM_BOT_TOKEN", ""),
        telegram_chat_id=_env_str("TELEGRAM_CHAT_ID", ""),
    )
