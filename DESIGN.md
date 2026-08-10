# DESIGN.md — Polymarket copy-trading bot: full technical reference

This is the deep reference for the project: what it does, every rule, the meaning of every
term, how it's deployed, the lessons learned, and the future improvements we've designed but
not built. `README.md` is the operator guide; `DEPLOY.md` is the server setup; this file is the
"understand everything" document. If you're a new agent, read this top to bottom first.

---

## 1. What it does (overview)

A Python bot that **mirrors one target Polymarket wallet's positions**, scaled to a small
bankroll by **portfolio weight**, using a **target-vs-holdings** model. It runs once a minute
via cron on a server in a jurisdiction where Polymarket permits trading.

- Trading account is an **email/Google "Magic"** Polymarket account.
- Each running bot copies **one** target into **one** account. Running several = several bots,
  one folder/account each.

---

## 2. Architecture / file map

```
run.py            entrypoint + the poll loop; turns strategy Decisions into (dry/real) orders
config.py         all tunables (committed; DRY_RUN always True here by convention)
.env              SECRETS + per-bot overrides (gitignored): keys, target, caps, label, telegram
run_once.sh       cron wrapper: flock single-instance lock + Telegram crash alert; forwards args
src/
  settings.py     loads config.py + .env into a frozen Settings object; .env overrides config
  data_api.py     fetch_positions(wallet) from the public Data API (target + own positions)
  polymarket.py   py-clob-client-v2 wrapper: auth, balance, order book, place_market_order
  strategy.py     PURE gap logic -> list[Decision]; the heart of the bot (network-free)
  gates.py        PURE helpers: is_tradeable(), midpoint(), estimate_avg_fill()
  logsetup.py     logging: INFO->stdout, ERROR->stderr, + rotating logs/agent.log
tests/test_strategy.py   23 network-free unit tests (run: python -m pytest -q)
README.md  DEPLOY.md  DESIGN.md (this file)
```

Design principle: **all decision logic is pure and unit-tested** (`strategy.py`, `gates.py`).
Network/IO is isolated (`data_api.py`, `polymarket.py`). The bot is **stateless** — every cycle
recomputes everything from scratch; there is no saved position ledger or accumulator.

---

## 3. Strategy logic (what happens each cycle)

**Sizing model (share-based mirror).** We hold the same FRACTION of our money in each
position that the target holds of his. `K = my_capital / TARGET_EQUITY_USD`;
`desired_shares = K × his_shares`. We close the gap measured in **shares**, not dollars —
this is the core fix: a position's share count only moves when someone actually **trades**,
so a price swing alone never opens a gap (no cap-churn, no single-position blind spot).

1. **Fetch** target positions + my positions (Data API) and my USDC cash (CLOB).
2. **my_capital** = `min(realized_capital, MAX_BANKROLL_USD)` where
   `realized_capital = cash + Σ(cost-basis of my LIVE positions) + Σ(value of my RESOLVED
   positions)`. Live bets use **cost basis** (`size × avg_price` = what I paid) so a price
   wiggle on an open position does NOT change my_capital → no churn. Resolved bets use
   current_value (pending redemption), so my_capital grows on a **realized win** and shrinks
   on a **realized loss** ("win $100 → play with $400"). The cap binding no longer churns
   (cost basis is price-stable).
3. **K = my_capital / TARGET_EQUITY_USD.** `TARGET_EQUITY_USD` is YOUR estimate of the
   target's total net worth (cash + positions) — his idle cash is unreadable (see §8), so you
   supply it. The cycle log prints `target live $LIVE | my_capital $X | equity est $E | K`.
4. **For each target position:**
   - **Resolved/decided → SKIP.** `gates.is_tradeable` = NOT (redeemable OR price ≥0.98 OR
     price ≤0.02). NOTE: `endDate` is deliberately NOT used (it's a date-only field that would
     mark a live game "expired" all day).
   - `desired_shares = K × his_shares`; `gap_shares = desired_shares − my_shares`. The gap is
     converted to USD (`gap_shares × price`) only to apply the dollar min/per-trade caps and
     to size the buy — price is a reference, never a trigger.
   - **`|gap_usd| < MIN_ORDER_USD` → NOOP** (do nothing; it self-corrects next cycles).
   - **gap_shares > 0 (buy/add — he opened or scaled IN):**
     - **Retained-upside gate (Improvement #2):** `retained = (1−cur)/(1−target_entry)`. If
       `retained < MIN_RETAINED_UPSIDE` → **RUNUP** skip (don't chase a run-up). `0` disables.
     - else **BUY** → in `run.py _handle_buy`, the **slippage gate**: estimate average fill by
       walking the **live order book**, compare to the **live midpoint × (1+ENTRY_SLIPPAGE_X)**.
       If the est. fill exceeds that, **SKIP** (don't overpay vs the current market).
   - **gap_shares < 0 (trim — he scaled OUT) → SELL** `min(|gap_shares|, my_shares)`, capped
     by MAX_PER_TRADE_USD (no slippage gate on exits).
5. **Positions the target no longer holds** (in my book but not target's):
   - live market → **SELL** (mirror full exit).
   - resolved market → **HOLD** for redemption (never fire-sale a dead/extreme book).
6. **Order sizing:** amounts rounded **DOWN** to 2 decimals (`polymarket.floor_2dp`) so a SELL
   never exceeds shares held / a BUY never overspends. BUY `amount` = USDC; SELL `amount` =
   shares. Both use **FAK** (fill what's available now, partial OK; gap self-corrects). A
   **failed order placement is NON-FATAL** — logged as a warning, bot continues. Transient
   fill/match/liquidity failures are normal in live trading (esp. fast targets) and must not
   crash the bot or fire a crash alert. Only genuine auth failure (`_authenticate`, at startup)
   fails loudly.
7. **DRY_RUN** gates all real orders: when true, intended orders are logged, none sent.

---

## 4. Key concepts & meanings (glossary)

- **Target-vs-holdings:** compare what I *should* hold (target's weight × my bankroll) to what
  I *do* hold; the difference is the gap; close it if it's ≥ the minimum. One comparison
  naturally handles opening, adding, trimming, and closing. No state kept between cycles.
- **K (scale) / my_capital:** `K = my_capital / TARGET_EQUITY_USD` — the fraction of MY money
  I put into a position per unit the target puts of his. We hold `K × his_shares`. `my_capital`
  = cash + cost-basis of my live bets + value of my resolved bets (realized equity; see §3.2).
  *(Historical note: the bot used to size by dollar-weight over the target's live value —
  `weight = value ÷ live_value`, `desired = weight × bankroll` — which caused the two flaws in
  §7.3. Replaced by the share-based mirror.)*
- **Complete set:** 1 "Yes" + 1 "No" share of the *same* market = guaranteed **$1** at
  resolution (one side pays $1, the other $0). So a matched Yes/No pair is **cash-like**. This
  is the basis of the hedge-netting idea (§7).
- **Retained-upside (the "don't-chase" metric):** a share pays $1 if it wins, so your profit if
  it wins = `1 − price`. `retained = (1−your_price)/(1−target_entry_price)` = how much of the
  target's win-prize is still left for you. Lenient at low prices (a 4× move from 0.5¢ barely
  dents the prize — you still keep ~98%), tight at high prices (60¢→66¢ already gives up 15%).
  Below `MIN_RETAINED_UPSIDE` ⇒ skip as RUNUP.
- **Resolved / decided market:** redeemable, or price ≥0.98 / ≤0.02 — effectively over. We
  never trade into these; if we already hold one, we hold it to redeem (don't fire-sale).
- **Early-entry limitation:** you cannot copy alpha that lives in entry *timing*. By the time a
  winner appears in the target's book and you mirror it, the move already happened (you enter
  late). Best copy-targets are **concentrated + conviction-holders** (edge in *what* they
  hold), not diversified early scalpers. Also, a small bankroll cannot take meaningful slices of
  a 1000+ position whale — every slice falls under MIN_ORDER_USD and becomes NOOP.
- **Churn kills you on fast targets (LIVE RESULT 2026-06-05):** Bot1 copying a high-frequency
  live-sports trader (ferrarichampions2026, ~20k trades/day) **lost ~$100 of $200 in one
  night** — **1,067 orders (555 buy / 512 sell)** that night; the ~50/50 split = pure
  round-trip churn (buy→target exits→sell→re-enter), each crossing the bid/ask spread, late entries
  (60s lag on fast in-play odds), and mirroring losing in-play bets. **Lesson: avoid
  high-frequency / live-sports churners; prefer slow conviction holders that hold hours-to-days**
  (then lag + spread don't matter). Target selection is the biggest lever — bigger than any code
  tweak. A re-trade cooldown / larger rebalance threshold could curb churn but won't fix a
  fundamentally too-fast target.
- **Running hotter:** the target's cash isn't visible via the API, and live-only normalization
  fully deploys the bankroll across live positions — so you end up *more* invested than the
  target. (RUNUP-blocked positions are the exception: you hold cash instead of chasing them.)
- **Regional restrictions:** Polymarket blocks **order placement** from certain jurisdictions
  (e.g. US/UK, per CFTC rules). Reads work anywhere; only POST /order returns HTTP 403
  "Trading restricted in your region." The bot must therefore run from a permitted
  jurisdiction (this deployment: AWS São Paulo). Circumventing the restriction (e.g. via
  VPN) is against the platform's terms and is not done here — host where trading is allowed.

---

## 5. Configuration

All in `config.py`; **any can be overridden per-bot via `.env`** (env value wins). That's how
multiple bots run from identical code — each folder has its own `.env`.

| Param | Default | Meaning |
|---|---|---|
| `TARGET_WALLET` | "" | target's 0x proxy wallet (NOT username) |
| `TARGET_EQUITY_USD` | 0.0 | **YOUR estimate of the target's net worth** (cash+positions). Sizing denominator: `K = my_capital / TARGET_EQUITY_USD`. **Required (>0) or the bot refuses to start.** Estimate ≈ his biggest recent bet, rounded up; errors fail safe (too high → trade smaller). .env-overridable |
| `POLL_INTERVAL_SEC` | 60 | seconds between syncs (loop mode) |
| `DRY_RUN` | True | True = log only; committed value is ALWAYS True (safety convention) |
| `ENTRY_SLIPPAGE_X` | 0.10 | skip buy if est. fill > live mid × (1+X) |
| `MIN_ORDER_USD` | 1.0 | ignore gaps smaller than this; **.env-overridable, floored at $1**. RAISE it to cut churn (won't rebalance tiny gaps) |
| `MIN_RETAINED_UPSIDE` | 0.70 | min fraction of target's upside-to-$1 to enter; 0 disables |
| `RESOLVED_PRICE_HIGH/LOW` | 0.98/0.02 | prices at/beyond = decided |
| `MAX_BANKROLL_USD` | (set ~3–5× real) | PERMANENT cap on my_capital — never remove (no longer churns: my_capital is cost-basis, price-stable) |
| `MAX_PER_TRADE_USD` | (set modest) | PERMANENT per-order circuit breaker — never remove |
| `SIGNATURE_TYPE` | 1 | 1 = email/Magic proxy account |
| `CHAIN_ID` | 137 | Polygon |

`.env` keys: `PK_PRIVATE_KEY`, `PK_FUNDER` (your proxy/funder 0x), and optional overrides:
`TARGET_WALLET`, `TARGET_EQUITY_USD`, `DRY_RUN`, `MAX_BANKROLL_USD`, `MAX_PER_TRADE_USD`,
`MIN_ORDER_USD` (floor $1), `MIN_RETAINED_UPSIDE`, `BOT_LABEL`, `VERBOSE`,
`TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`.

---

## 6. Run modes & flags

```
python run.py            forever loop (local)
python run.py --once     one cycle then exit (cron uses this; non-zero exit on failure)
--verbose                log every skip/noop/hold/runup line (else one-line summary)
--dry-run                force dry-run ON regardless of .env (safe; NO --live flag by design)
```
`run_once.sh` forwards extra args, so `./run_once.sh --dry-run --verbose` works. Safe candidate
inspection (no risk, independent of the live cron bot):
```
TARGET_WALLET=0x... DRY_RUN=true VERBOSE=true venv/bin/python run.py --once > /tmp/inspect.log 2>&1
```

---

## 7. Future improvements (designed, NOT built)

1. **Hedge-netting (net out opposite positions).** If the target holds both sides of one market
   (e.g. 1000 Yes + 500 No), the matched 500/500 are complete sets = cash; the real directional
   bet is the net (500 Yes). Today we faithfully mirror BOTH legs. Plan: group target positions
   by `conditionId`, compute net exposure per market, mirror only the net. Benefits: stop
   wasting capital on near-neutral pairs, fewer NOOPs, and you're never forced to dump a hedge
   leg when the target unwinds it in a panic. Key realization: the copier CANNOT capture the
   target's asymmetric-entry arb (you buy at *current* prices), so netting costs nothing real
   and fits "copy conviction, not trading." Binary markets net cleanly (two complementary
   tokens per conditionId). Implement with unit tests; keep behind a flag or make default.
   **NUANCE (user obs 2026-06-05):** traders often hold both legs because their ENTRY prices
   sum to < $1 — a locked risk-free arb (matched pair bought for <$1 redeems for $1; e.g. Royals
   entry 70.4¢ + Twins entry 12.1¢ = 82.5¢). The copier still can't replicate it — by copy time
   the CURRENT prices sum ≈ $1 (Royals 69.5 + Twins 30.5 = $1.00), arb gone — so netting doesn't
   lose it. BUT if netting is built, add an exception: **do NOT net when the two legs' CURRENT
   prices sum to < ~$1** (a still-open live arb worth capturing by holding both); net only the
   equalized/dead pairs. Netting just frees capital parked in break-even pairs → neutral-to-better
   for the copier, NOT harmful.

2. **Copy more than one target per account (multi-target).** Current model = one account
   mirrors ONE target. Preferred scaling = **"2b"**: run N separate accounts/instances, one per
   target (simple, isolated — more `BotN` folders + staggered cron). The HARD alternative = one
   account blending 2–3 targets, which requires: (a) a blend rule (split bankroll evenly? weight
   by track record?), (b) conflict resolution (target A buys Yes, B buys No on the same market —
   net? hold both? pick one?), and (c) **attribution state** — a per-target ledger so you know
   whose position to trim when one target exits. This breaks the stateless design and is a real
   `strategy.py` rewrite. Recommendation: prefer 2b unless capital is too scarce to split. Also
   keep a SEPARATE account for your own manual bets so the bot never insta-sells them.

3. **✅ FIXED (2026-06-06) — price-move churn + single-position blind spot.** Both were symptoms
   of the old **dollar-weight** mirroring (size = `weight × bankroll`), which reacted to PRICE:
   - *Cap-churn:* with `MAX_BANKROLL_USD` binding, `desired = weight × frozen_cap` grew slower than
     a holding's value, so risers looked overweight → **SELL**, fallers underweight → **BUY**, even
     when the target never traded (it trimmed the Phillies/Andreeva winners on the way up).
   - *Single-position blind spot:* a lone position is always 100% weight, so the bot couldn't see
     the target batching in / trimming out, and a tiny $9.82 lone live bet got the whole bankroll.

   **The fix (now in code):** mirror the target's **share counts**, not dollar-weights —
   `desired_shares = K × his_shares`, `K = my_capital / TARGET_EQUITY_USD`. Share counts only move
   when someone actually trades, so price swings no longer open a gap (churn gone), and scale-in/out
   is captured directly (the share count moves). The "how big is he" denominator we couldn't read
   (his cash) is supplied manually as `TARGET_EQUITY_USD`; a tiny lone bet now maps to `K × small`
   → NOOP. `my_capital` uses **cost basis** for live bets (price-stable → no churn) and realized
   value for resolved bets (so profit grows the playing field). `MAX_BANKROLL_USD` stays as a pure
   safety cap and no longer churns. See §3, `strategy.compute_plan` / `realized_capital`, and the
   regression tests `test_price_move_alone_is_noop_does_not_trim_winner`,
   `test_target_scales_out_is_trim_sell`, `test_reckless_tiny_single_position_is_ignored`.
   **Open follow-up:** `TARGET_EQUITY_USD` is manual — a future improvement is to auto-estimate the
   target's size (e.g. from his largest deployments over a trailing window) so it needs no babysitting.
4. **(minor) Sell-side slippage floor** — discussed, decided AGAINST (refusing to sell a truly
   collapsing position rides it to zero; the resolved-filter already prevents the worst
   fire-sales). Could add a wide ~30–40% "broken book" guard behind a flag if ever wanted.

4. **(minor) logrotate** for `cron.log`/`cron_error.log` — config in DEPLOY.md; may need installing.

5. **(minor) Suppress the benign SDK line** `Could not create api key` (call `derive_api_key`
   first instead of `create_or_derive_api_key`) — purely cosmetic.

6. **`estimate_equity.py --claude` flag (future, optional).** The estimator currently produces a
   mechanical `TARGET_EQUITY_USD` from the trade-replay anchors. Add an opt-in `--claude` flag that
   feeds those anchors (peak deployment, current book, biggest position/buy/payout, history span) to
   the Claude API for a judgment-based second opinion + rationale (e.g. weighting recency, spotting a
   trader who just scaled up). Use the **cheapest capable model (Haiku-tier)** — the input is a
   handful of numbers and it's run by hand occasionally, so token cost is trivial. Keep the mechanical
   estimate the default; Claude is a human-facing cross-check, never in the trading loop.

7. **Target-finder / "find the skilled operator" tool (future, bigger).** Polymarket's leaderboards
   rank by **absolute P&L**, which just favors whoever started with the most money — it does NOT
   surface *skill*. Worse, strong players **create fresh accounts to reset their stats**, so a great
   trader can be a new, low-total-P&L account quietly crushing it (the *person* is the edge, not the
   account). Goal: a tool that finds good copy targets by **skill, not absolute $**, and **detects a
   known winner's NEW account fast** when they migrate. Candidate approaches: (a) rank candidates by
   **ROI** (P&L vs deployed capital, via the same activity-replay) + win-rate + consistency, not
   absolute P&L; (b) flag **recently-created accounts** that are growing fast with a high hit-rate;
   (c) **behavioral fingerprinting** — a person's style (which markets, e.g. MLB O/U; bet-sizing
   patterns; timing) is a signature; if a known account goes quiet and a new one appears trading the
   same markets the same way, it's likely the same person; (d) (harder) trace on-chain funding links
   between proxy wallets. Reuses the `/activity` replay machinery from `estimate_equity.py`.
   **STATUS 2026-06-14:** BUILT (`find_targets.py`) incl. `--wallets`/`--file` list mode; (a) ROI/hold-time
   ranking + (b) age flag done; (c)+(d) fingerprinting NOT built — needed because good targets (e.g.
   Dropper) RESET accounts, so this is how you'd re-find a known operator's new account.

8. **Start-flat cold-start mode (HIGH — wanted for slow holders).** Today, pointing the bot at a new
   target BUYS their entire EXISTING book on cycle 1 — you inherit positions at TODAY's prices (Dropper's
   Hormuz at 24¢ vs his 17¢ entry). Add an option to ignore the existing book and only mirror trades made
   FROM when you start, so you enter at THEIR entry going forward. Needs a stored baseline of the target's
   start-shares per asset (minimal state). Removes the inherit-late penalty for value/conviction holders.

9. **Loop mode + systemd for fast polling.** Cron `--once` RE-AUTHENTICATES every run (~4s overhead) →
   ~10s is the cron floor. For ~3s polling, run `python run.py` (forever-loop, auths ONCE) as a persistent
   systemd service; make `POLL_INTERVAL_SEC` `.env`-overridable; re-add crash-alert/restart via systemd.
   Do NOT poll <~3s: ~2–4 read req/s sustained risks rate-limits and the positions data is cached anyway.
   Proper real-time = a websocket/push feed (bigger build).

10. **Fetch only LIVE positions (efficiency, enables fast polling).** The bot pulls the target's WHOLE book
    each cycle (~1,000 positions for a churner; ~10 paginated calls to act on ~10 live). Filtering
    `/positions` to live-only cuts cycle time + API load ~10× — the real enabler of cheap fast polling.

11. **Drawdown circuit breaker (risk control for scaling to $10k).** Halt (and/or flatten) trading if the
    account falls below $X / drops Y% from a high-water mark, with a Telegram alert. Hard floor under a bad
    streak as capital scales up; the only sane way to "ride" a volatile target.

12. **Self-trade isolation — trade your OWN bets in the same account without the bot touching them.**
    ✅ DONE (keyword-rule variant of option (a)). The bot makes the account MATCH the target, so it would
    SELL any position the target doesn't hold — including your own manual bets. Fix: a **keyword
    exclusion filter** (`src/filters.py`) applied to BOTH the target's book and mine the moment they're
    fetched (`run.py` `_single_plan`/`_multi_plan`), so excluded markets are invisible to the whole engine
    — never bought (Step 4), never sold (Step 5), never counted in `realized_capital`. They just sit,
    frozen. A rule is an AND-group of substrings matched against `title + slug + eventSlug`; a position is
    excluded if it matches ANY rule. We chose keywords over an id list because the tweet markets **recur
    weekly with new conditionIds** but always contain "tweet" + the person's name, so keywords auto-cover
    next week's markets with zero upkeep. Config: `IGNORE_MARKET_RULES` (default
    `tweet+musk, tweet+elon, tweet+trump`) and `BANKROLL_RESERVE_USD` (USDC left for the other bot,
    subtracted from `my_capital` before single-target sizing). NOT done: the option-(b) "track what IT
    opened" state model, and a multi-target cash reserve (multi sizing is budget-driven, not capital-driven
    — size budgets down instead). Tests: `tests/test_filters.py`.

---

## 8. Gotchas / lessons learned (do not re-learn the hard way)

- **CLOB V2 migration (2026-04-28):** the old `py-clob-client` v1 signs EIP-712 domain version
  "1"; the V2 server rejects every order with `order_version_mismatch`. We migrated to
  **`py-clob-client-v2`**. It logs a harmless `status=400 Could not create api key` per run (it
  creates-then-derives the key) — not an error.
- **Regional restrictions** apply by server region. Host where trading is permitted (São Paulo).
- **Slippage gate must use the LIVE order-book midpoint**, not the Data API `curPrice` — they
  diverge (seen: API said 0.74 while the book mid was 0.625/0.835). For the same reason,
  `_handle_buy` ALSO re-checks the decided/extreme filter (≤2¢/≥98¢) against the live mid — the
  resolved gate in strategy uses the (sometimes stale) Data API price, so a near-dead market
  can slip through to the buy step; the live re-check catches it.
- **Round order amounts DOWN** (`floor_2dp`) — rounding to nearest once tried to sell 56.82
  shares when only 56.81818 were held → "not enough balance / allowance."
- **Logging is split**: INFO→stdout, ERROR→stderr, so under cron `cron.log`=normal and
  `cron_error.log`=real errors. Python's default StreamHandler is stderr (that once made
  cron.log empty and cron_error.log huge).
- **Faithful mirror** copies both legs of a hedge (accepted for now; see netting in §7).
- **Magic/email account** trading via API does work here (sig_type=1 + funder). `_authenticate`
  **retries 3× with backoff** before failing — the login can hit a transient network blip
  (`PolyApiException status_code=None, Request exception!` = no HTTP response = network, NOT an
  account problem). A persistent failure still fails loudly, but with a neutral message
  (network/API outage OR account), not a confident "Magic account" blame.
- **NEW Polymarket accounts can't trade via the SDK** (`maker address not allowed, please
  use the deposit wallet flow`, HTTP 400 on every order; `grep -c Placed` = 0). Polymarket
  changed wallet-creation to a new "deposit wallet" (Relay/EIP-7702) flow that
  `py-clob-client-v2` doesn't support yet (open issues #51–#74). **Only accounts created
  BEFORE that change work** (accounts created up to ~Jan 2026). No config/signature_type/funder tweak
  fixes it; a manual web trade doesn't either. Implication: the multi-bot plan needs *old*
  accounts — you cannot spin up fresh ones. Watch the SDK issues for new-flow support.
- **A target's idle cash is NOT publicly readable** (verified). On-chain `balanceOf` of the
  user-facing address returns 0 even for a known-funded account (Polymarket custodies cash
  off plain ERC-20); the balance API only works for your OWN authenticated account; the public
  API exposes positions only. Don't re-attempt the on-chain read. This is why we normalize
  over position value, not total. See `get_port_val.py` (standalone diagnostic: positions
  breakdown + concentration + "how many positions a given bankroll would clear" — use it to
  vet candidates).

---

## 9. Developing on this

- Local env: conda env `polymarket` (Python). Tests: `python -m pytest -q` (71 tests, no network).
- **Git convention:** committed `config.py` always has `DRY_RUN=True`; the server's real
  `DRY_RUN` lives in its `.env` (uncommitted). Never commit `DRY_RUN=false`. `.sh` files are
  forced to LF via `.gitattributes` (CRLF breaks bash on Linux).
- Workflow: edit + commit + push on the dev machine → `git pull` on the server. Revert:
  `git restore .`.
- Repo: github.com/C4ngr3j0/polymarket-copy-trading-engine. Deployment: AWS São Paulo,
  t3.micro + 2 GB swap, cron every minute. See DEPLOY.md.
- When changing decision logic, **add/adjust tests in `tests/test_strategy.py`** — that's the
  safety net for this real-money code.
