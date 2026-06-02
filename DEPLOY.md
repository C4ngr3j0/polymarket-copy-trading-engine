# Deploy guide — running a copy-trader bot 24/7 on AWS (Ubuntu) with cron

This walks you from "works on my laptop" to "runs every minute on the server, alerts
me on Telegram if it crashes." It assumes the folder layout:

```
~/Polymarket/CopyTraders/Bot1     <- first bot (this repo, cloned)
~/Polymarket/CopyTraders/Bot2     <- a second bot later (same code, different .env)
```

Each bot is the **same code** with its **own `.env`** (own target wallet, caps, label).

---

## 0. Test locally first (Anaconda Prompt, Windows)

```
conda activate polymarket
cd "C:\Users\<you>\OneDrive\GRINDING\VibeCoding\Polymarket_copy_trading"
python run.py --once
```
You should see one cycle then `Single cycle complete.` and it exits. That's the exact
mode cron will use.

---

## Phase A — Put the code on GitHub (private repo)

You only do this once; updates later are just `git push` (laptop) + `git pull` (server).

1. Create a free account at <https://github.com> if you don't have one.
2. Create a **private** repo (e.g. `polymarket-copytrader`). Don't add a README/.gitignore
   (we already have them).
3. On your laptop (Anaconda Prompt, in the project folder), connect and push:
   ```
   git remote add origin https://github.com/<your-username>/polymarket-copytrader.git
   git branch -M main
   git push -u origin main
   ```
4. **Authentication:** GitHub will ask to log in. The simplest path is a **Personal
   Access Token**: GitHub → Settings → Developer settings → Personal access tokens →
   Tokens (classic) → Generate, scope `repo`. Use the token as the password when prompted.
   (Alternative: install "GitHub Desktop" and push with clicks.)

> Your `.env` is gitignored, so your private key is **never** pushed. Good.

---

## Phase B — Set up the server (SSH into the AWS instance)

```
ssh ubuntu@<your-server-ip>

# system packages (once per machine)
sudo apt update
sudo apt install -y python3-venv python3-pip git

# folder layout + clone this bot as "Bot1"
mkdir -p ~/Polymarket/CopyTraders
cd ~/Polymarket/CopyTraders
git clone https://github.com/<your-username>/polymarket-copytrader.git Bot1
cd Bot1

# fresh Linux virtual environment (do NOT reuse the Windows one)
python3 -m venv venv
venv/bin/pip install --upgrade pip
venv/bin/pip install -r requirements.txt

# make the wrapper runnable
chmod +x run_once.sh
```

---

## Phase C — Create this bot's .env (secrets + per-bot settings)

```
nano .env
```
Paste and fill in (this is Bot1's identity — START IN DRY-RUN):
```
PK_PRIVATE_KEY=0x<your exported key>
PK_FUNDER=0x<your deposit/proxy address>

TARGET_WALLET=0x<the wallet to copy>
DRY_RUN=true
MAX_BANKROLL_USD=100
MAX_PER_TRADE_USD=25
BOT_LABEL=copytrader-bot1

TELEGRAM_BOT_TOKEN=<your existing bot token>
TELEGRAM_CHAT_ID=<your chat id>     # how to get it: Phase D
```
Save (Ctrl+O, Enter) and exit (Ctrl+X). Then lock it down so only you can read the key:
```
chmod 600 .env
```

---

## Phase D — Telegram chat id (one time)

1. In Telegram, send any message ("hi") to your bot.
2. In a browser, open (with your token):
   `https://api.telegram.org/bot<YOUR_TOKEN>/getUpdates`
3. Find `"chat":{"id":123456789,...}` — that number is your `TELEGRAM_CHAT_ID`.
   Put it in `.env`.

Test the alert path manually (should make your phone buzz):
```
curl -s "https://api.telegram.org/bot<TOKEN>/sendMessage" \
  --data-urlencode "chat_id=<CHAT_ID>" --data-urlencode "text=copytrader test alert"
```

---

## Phase E — Test on the server before automating (the safe ladder)

**1. Dry-run, by hand:**
```
cd ~/Polymarket/CopyTraders/Bot1
venv/bin/python run.py --once
```
Confirm it authenticates, prints the cycle line, and logs `[DRY-RUN] would BUY/SELL`.

**2. Test the crash alert** (force a failure): temporarily put a bad key in `.env`,
run the wrapper, confirm Telegram pings, then fix the key:
```
./run_once.sh ; echo "exit: $?"
```

**3. Go to cron, still in DRY-RUN:**
```
crontab -e
```
Add this one line (every minute), then save:
```
* * * * * cd /home/ubuntu/Polymarket/CopyTraders/Bot1 && ./run_once.sh >> cron.log 2>> cron_error.log
```
Watch it work:
```
tail -f cron.log
```
You'll see a cycle roughly every minute. `Ctrl+C` to stop watching (cron keeps running).

**4. Move to a test target, then live** — by editing only `.env`:
- Point `TARGET_WALLET` at a small/known wallet, keep `DRY_RUN=true`, watch a few cycles.
- When satisfied, set `DRY_RUN=false`. The next cron run trades for real.
  (No restart needed — each run re-reads `.env`.)

---

## Day-to-day

- **Change a setting:** `nano .env` → save. Takes effect next minute. No restart.
- **Update the code:** on laptop `git push`; on server `cd Bot1 && git pull`.
- **Read logs:** `tail -n 50 logs/agent.log` (decisions) or `cron_error.log` (failures).
- **Pull a log to your laptop:** from Windows,
  `scp ubuntu@<ip>:~/Polymarket/CopyTraders/Bot1/logs/agent.log .`
- **Pause the bot:** `crontab -e` and put a `#` in front of the line (comment it out).
- **Add Bot2:** `cd ~/Polymarket/CopyTraders && git clone <url> Bot2`, make its own
  venv + `.env` (different `TARGET_WALLET`/`BOT_LABEL`), add a second cron line pointing
  at `Bot2`. Same code, separate identity.

---

## Safety reminders

- Your private key lives in `.env` on the server — keep `chmod 600`, lock down SSH.
- `MAX_BANKROLL_USD` / `MAX_PER_TRADE_USD` are permanent circuit breakers — never remove.
- Going live will **sell any holdings the target doesn't have** in that account. Use a
  dedicated account that holds only the copy positions.
