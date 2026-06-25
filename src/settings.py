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
from .filters import parse_rules


class ConfigError(Exception):
    """Raised when configuration / secrets are missing or invalid."""


@dataclass(frozen=True)
class Target:
    """One copied wallet in MULTI-target mode (from a TARGET_n line in .env)."""
    wallet: str
    peak: float        # peak deployment (from estimate_equity.py) — what you paste
    budget: float      # max $ you dedicate to copying this guy when he's fully deployed
    label: str         # human name for logs
    equity: float      # peak * EQUITY_MARGIN (the sizing denominator)
    k: float           # budget / equity = your fraction-per-his-share for this target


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
    # MULTI-target mode: list of Target (from TARGET_1, TARGET_2, ... in .env). When
    # non-empty, the bot copies all of them (single-target TARGET_WALLET is ignored).
    targets: tuple
    multi: bool
    equity_margin: float    # bot multiplies each target's peak by this (one conservatism dial)
    global_cap_usd: float   # soft reference for the log; real cap = what you deposit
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
    # self-trade isolation: markets to never touch + cash reserved for other bots
    ignore_rules: tuple   # parsed IGNORE_MARKET_RULES (tuple of AND-groups), see filters.py
    bankroll_reserve_usd: float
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
    equity_margin = _env_float("EQUITY_MARGIN", float(getattr(config, "EQUITY_MARGIN", 1.25)))
    global_cap_usd = _env_float("GLOBAL_CAP_USD", float(getattr(config, "GLOBAL_CAP_USD", 0.0)))

    errors: list[str] = []
    if not private_key:
        errors.append("PK_PRIVATE_KEY is empty. Set it in your .env file.")
    if not funder.startswith("0x"):
        errors.append("PK_FUNDER must be your 0x... proxy/deposit address (set in .env).")

    # --- MULTI-target: collect TARGET_1, TARGET_2, ... (scan a range so a commented-out
    # middle line doesn't truncate the list). Each = "wallet,peak,budget[,label]". ---
    targets: list[Target] = []
    seen: set[str] = set()
    for n in range(1, 65):
        raw = os.getenv(f"TARGET_{n}")
        if raw is None or not raw.strip():
            continue
        parts = [x.strip() for x in raw.split(",")]
        if len(parts) < 3 or not parts[0].startswith("0x"):
            errors.append(f"TARGET_{n} must be 'wallet,peak,budget[,label]' with a 0x wallet "
                          f"— got {raw!r}")
            continue
        try:
            peak, budget = float(parts[1]), float(parts[2])
        except ValueError:
            errors.append(f"TARGET_{n}: peak and budget must be plain numbers (no $ or commas) "
                          f"— got {raw!r}")
            continue
        if peak <= 0 or budget <= 0:
            errors.append(f"TARGET_{n}: peak and budget must both be > 0.")
            continue
        if parts[0].lower() in seen:
            continue  # de-dupe a repeated wallet
        seen.add(parts[0].lower())
        label = parts[3] if len(parts) > 3 and parts[3] else f"target-{parts[0][-6:]}"
        equity = peak * equity_margin
        targets.append(Target(wallet=parts[0], peak=peak, budget=budget, label=label,
                              equity=equity, k=(budget / equity if equity > 0 else 0.0)))
    multi = len(targets) > 0

    # --- single-target validation ONLY when not in multi mode ---
    if not multi:
        if not target_wallet.startswith("0x"):
            errors.append(
                "TARGET_WALLET must be the target's 0x... proxy wallet address (set it in .env "
                "or config.py; not the @username) — OR set TARGET_1.. lines for multi-target."
            )
        if target_equity_usd <= 0:
            errors.append(
                "TARGET_EQUITY_USD must be > 0 — your estimate of the target's net worth. "
                "Positions size as K = my_capital / TARGET_EQUITY_USD. Run estimate_equity.py."
            )
    if errors:
        raise ConfigError("Configuration problems:\n  - " + "\n  - ".join(errors))

    default_label = "copytrader" if multi else f"copytrader-{target_wallet[-6:] or 'bot'}"
    bot_label = _env_str("BOT_LABEL", default_label)

    return Settings(
        private_key=private_key,
        funder=funder,
        bot_label=bot_label,
        target_wallet=target_wallet,
        target_equity_usd=target_equity_usd,
        targets=tuple(targets),
        multi=multi,
        equity_margin=equity_margin,
        global_cap_usd=global_cap_usd,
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
        ignore_rules=parse_rules(_env_str("IGNORE_MARKET_RULES",
                                          str(getattr(config, "IGNORE_MARKET_RULES", "")))),
        bankroll_reserve_usd=max(0.0, _env_float(
            "BANKROLL_RESERVE_USD", float(getattr(config, "BANKROLL_RESERVE_USD", 0.0)))),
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
