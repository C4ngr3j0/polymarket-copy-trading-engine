# Polymarket Copy-Trading Agent (v1)

Mirrors one target wallet's Polymarket positions (default: **@lovelystuff**), scaled
to your small bankroll by **portfolio weight**, using a **target-vs-holdings** model.

Every poll (default 60s) it:
1. reads the target's open positions,
2. computes your *desired* holding for each = (target's weight) × (your live bankroll),
3. compares against what you actually hold, and
4. places a market order to close the gap — if the gap is big enough and the market
   is live and not overpriced.

> **Starts in DRY-RUN.** It logs every intended trade and places **no real orders**
> until you set `DRY_RUN = False` in `config.py`. Read the whole setup first.

---

## 1. Create a dedicated Conda environment

**Always work from the Anaconda Prompt** (not regular cmd / PowerShell — Conda won't
be on the PATH there). Open it from the Start menu: search "Anaconda Prompt".

```
conda create -n polymarket python=3.11 -y
```

This creates a fresh, isolated environment called `polymarket` running Python 3.11.
It takes a minute. You only run this once.

## 2. Activate the environment

Every time you open a new Anaconda Prompt and want to work on this project:

```
conda activate polymarket
```

Your prompt changes from `(base)` to `(polymarket)` — that tells you you're in the
right environment. **Always check this before running the agent.**

## 3. Navigate to the project folder and install dependencies

```
cd "C:\Users\<you>\OneDrive\GRINDING\VibeCoding\Polymarket_copy_trading"
pip install -r requirements.txt
```

This installs `py-clob-client` (the Polymarket trading library), `requests`, and
`python-dotenv`. Takes a minute or two. When it finishes with no red errors, you're good.

You can verify Python is the right one:
```
python --version
```
Should print `Python 3.11.x`.

## 4. Get your trading key and funder address

Your money on Polymarket lives in a **proxy wallet** — a smart-contract wallet that
Polymarket created for your email/Google account. You need two things from it:

### A — your private key

> ⚠️ The private key is like the master password to your wallet. Anyone who has it
> can take everything in it. Never paste it anywhere except your local `.env` file.
> Never share it, never commit it to git.

1. Go to <https://polymarket.com> and log into **your own account** (not lovelystuff's).
2. Click your profile picture / avatar in the top-right corner.
3. Click **Settings** (or the gear icon).
4. Look for **"Export private key"** or **"Reveal private key"**.
   It will ask you to confirm with your email/Google login.
5. Copy the key that appears — it's a long hex string, starting with `0x` or without.
   Keep it only in your clipboard long enough to paste into `.env` (next step).

### B — your proxy wallet address (the "funder")

This is the `0x...` address that appears on your Polymarket **Deposit** screen — it's
where you send USDC and where your positions live.

1. Still in your Polymarket account → click **Deposit** (or find it in the profile menu).
2. Copy the `0x...` address shown under "Deposit USDC". That's your funder address.

### Store them in .env

In the Anaconda Prompt, from the project folder:

```
copy .env.example .env
notepad .env
```

Notepad opens. Fill in the two lines and save:

```
PK_PRIVATE_KEY=0x<your private key here>
PK_FUNDER=0x<your deposit/proxy wallet address here>
```

Close Notepad. `.env` is already in `.gitignore` — it will never be committed to git.

## 5. Find @lovelystuff's wallet address and put it in config.py

Polymarket's API requires the actual `0x...` wallet address, not the username.
There's no public username-to-address lookup, so you find it manually (takes ~30 seconds):

**Method — via their profile page:**

1. Open <https://polymarket.com/@lovelystuff> in your browser.
2. Open your browser's **Developer Tools** → **Network** tab
   (press `F12`, then click "Network").
3. Refresh the page.
4. In the Network tab filter box, type `positions`.
5. Click the request that goes to `data-api.polymarket.com/positions?user=0x...`
6. The `user=` part of that URL **is the proxy wallet address**. Copy it.

Alternatively: click any of their active positions → "View on Polygonscan" →
copy the wallet address from the Polygonscan URL.

Once you have it, open `config.py` in any text editor and paste it in:

```python
TARGET_WALLET = "0x<lovelystuff proxy wallet here>"
```

Save the file.

## 6. Run in dry-run and watch

From the Anaconda Prompt (with `(polymarket)` active, in the project folder):

```
python run.py
```

Watch the console and `logs\agent.log`. You should see lines like:
```
2026-05-30 17:00:01 INFO    Authenticated with Polymarket CLOB ...
2026-05-30 17:00:02 INFO    Cycle: target=23 positions | me=0 | cash $0.00 | bankroll $0.00
2026-05-30 17:00:02 INFO    SKIP  Will X happen? [Yes] — target market resolved/decided
2026-05-30 17:00:02 INFO    [DRY-RUN] would BUY 12.50 USDC — Will Y happen? [No]
```

Let it run for 2–3 cycles and check:
- Does it authenticate without error? (If you see `AuthError` — stop and read the
  Known Issue section below.)
- Do the intended trade sizes look proportional to your bankroll (~$200)?
- Are resolved markets being skipped?

If it all looks right, you're ready to fund.

## 7. Fund, then go live

Deposit USDC on the Polygon network into your funder address
(the one you put in `PK_FUNDER`). Only then, open `config.py` and flip:

```python
DRY_RUN = False
```

Restart the agent. It will now place real market orders.

---

## Tuning — everything lives in `config.py`

| Parameter | Default | Meaning |
|---|---|---|
| `TARGET_WALLET` | `""` | Target's 0x proxy wallet to copy |
| `POLL_INTERVAL_SEC` | `60` | Seconds between syncs |
| `DRY_RUN` | `True` | `True` = log only, no real orders |
| `ENTRY_SLIPPAGE_X` | `0.10` | Skip a buy if est. avg fill > curPrice × (1+X) |
| `MIN_ORDER_USD` | `1.0` | Ignore gaps smaller than this |
| `RESOLVED_PRICE_HIGH/LOW` | `0.98 / 0.02` | Treat prices at/beyond these as decided |
| `MAX_BANKROLL_USD` | `250` | **Permanent** bankroll circuit breaker |
| `MAX_PER_TRADE_USD` | `50` | **Permanent** single-order circuit breaker |

### The circuit breakers are permanent safety rails — never remove them
- `MAX_BANKROLL_USD` caps the bankroll figure used for scaling. Set it to **~3–5×
  your real intended bankroll**: high enough that it never binds in normal operation,
  low enough to bound a runaway caused by a balance-read bug, a bad API response, or a
  fat-finger deposit.
- `MAX_PER_TRADE_USD` bounds any single order the same way.
- Keep both set well above normal sizing, and **never delete them**. Don't lower them
  just to test — bound a test with a small actual balance instead.

---

## How it behaves (important nuances)

- **Resolved markets are held to redemption — never fire-sold.** When a market the
  target held resolves, the agent does **not** dump your matching leg into a dead/extreme
  order book (e.g. selling a losing leg at ~0.1¢). It holds it so it can **redeem
  normally** on Polymarket. Exits are mirrored **only in live, tradeable markets** (i.e.
  the target actively sold a still-open position).

- **You run "hotter" than the target.** The target's *cash* balance is not visible via
  the API, so weights are normalized over the target's **position value only**. If the
  target is sitting on a lot of idle cash, you will be **proportionally more invested**
  than they are. You are running more fully deployed than the trader you're copying —
  size your bankroll accordingly.

- **Self-correcting gaps.** If a gap is below `MIN_ORDER_USD` it's skipped this cycle;
  it persists implicitly and self-corrects as the target adds/trims over time. No
  accumulator state is kept.

- **Market orders only (v1).** Buys spend USDC; sells specify shares; both use FOK.

---

## ⚠️ Known issue: email/Magic accounts and API trading

Programmatic order placement is **not guaranteed to work on email/Google (Magic)
Polymarket accounts** — API-key registration or the first order can be rejected. The
agent **fails loudly** at exactly these two points (credential derivation at startup,
and the first real order) with an explicit message, rather than retrying silently. If
you see an `AuthError`, that's this issue — sort it out before relying on the bot.
Running dry-run first surfaces credential derivation problems without risking money.

---

## Run the tests (optional)

The strategy core (gap math, order-book walk, resolved-market filter) is covered by
network-free unit tests:

```
python -m pytest -q
```

---

## Project layout

```
config.py            all tunables (safe to commit, no secrets)
.env                 secrets only: PK_PRIVATE_KEY, PK_FUNDER (gitignored)
run.py               entrypoint: the poll loop
src/
  settings.py        load + validate config.py and .env
  data_api.py        fetch positions from the public Data API
  polymarket.py      py-clob-client wrapper: auth, book, balance, orders
  gates.py           resolved-market filter + order-book slippage estimate
  strategy.py        target-vs-holdings gap logic
  logsetup.py        console + rotating file logging
tests/               unit tests for the strategy core
```

This is **not financial advice**. Prediction-market trading can lose money; copy-trading
a large account at small size carries slippage and timing risk. Use the dry-run mode and
the circuit breakers.
