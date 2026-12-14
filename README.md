# BTC Expansion Radar

An independent, lightweight **BTC/USDT smoke alarm** for Windows. It monitors real-time public Binance Spot trades (with Coinbase, Binance USD-M Futures flow, liquidations, and open interest as context), sounds native Windows alarms + desktop toast notifications when a rapid price expansion starts in either direction, and keeps a persistent alert summary dashboard.

- **Read-only public feeds only** — no exchange API keys, no order placement, no automated trading.
- **Standalone & isolated** — runs independently without an open browser or external orchestrator.

---

## Live Browser Viewer (GitHub Pages)

- **URL:** https://aikeluargalee-tech.github.io/btc-expansion-radar/
- **How it works:** Runs 100% in your browser via [`docs/index.html`](docs/index.html) using public Binance Spot/Futures WebSockets, Coinbase ticker, and Binance 1s klines pre-warming (instant `LIVE` status on load, Web Audio chimes via **Arm Sound**, and `localStorage` alert history).
- **Important difference from the Windows daemon:** Browsers suspend background tabs and locked screens. Use the GitHub Pages URL for convenient live viewing on any device; keep the Windows desktop daemon (`START_RADAR.bat` / `BTCExpansionRadarV1` task) for 24/7 background monitoring and Windows notifications.

---

## Alert Tiers & Calibrated Thresholds

Configured in [`SETTINGS.toml`](SETTINGS.toml) (evaluated once per second on Binance Spot `BTCUSDT` `aggTrade`):

| Tier | Trigger Condition | Extra Filters | Windows Delivery |
| :--- | :--- | :--- | :--- |
| **1 · Early Warning** | `≥ 0.28%` in 30s **or** `≥ 0.45%` in 90s | Same-direction 30s move + `≥ 68%` aggressive taker flow + `≥ 2.5×` trade speed or volume (3s streak) | Crisp 2-tone chime (`early.wav`) + Toast *(muted during optional quiet hours)* |
| **2 · Expansion** | `≥ 0.68%` in 90s **or** `≥ 1.10%` in 5m | Same-direction 30s move + `≥ 68%` aggressive taker flow (3s streak) | Urgent 3-burst alarm (`expansion.wav`) + Toast *(always audible)* |
| **3 · Shock** | `≥ 0.85%` in 30s **or** `≥ 1.35%` in 90s | Price move alone (immediate, 31s warmup) | Rapid klaxon (`shock.wav`) + Alarm Toast *(always audible)* |
| **0 · Fading** | `|30s move| < 0.14%` after an active signal | 120 consecutive quiet seconds | Silent (recorded in history & dashboard only) |

Same-direction repeats are suppressed for **15 minutes** and while an event continues unless a higher tier is reached.

---

## Historical Replay Calibration (Binance `aggTrades`)

Replayed across three contrasting days using [`calibrate.py`](calibrate.py):
- **2026-12-09** (Major UP expansion: `+6.56%`, `8.94%` range)
- **2026-12-10** (Major DOWN expansion: `-6.95%`, `7.41%` range)
- **2026-12-13** (Quiet/choppy day: `-0.06%`, `2.68%` range)

| Preset | 2026-12-09 (UP) | 2026-12-10 (DOWN) | 2026-12-13 (Quiet) | Selection Notes |
| :--- | :--- | :--- | :--- | :--- |
| **V1 Baseline** (`0.18%` / `2.0×` / `65%`) | 42 alerts (38.1% hit ≥0.5%) | 43 alerts (39.5% hit ≥0.5%) | **11 alerts** (0.0% hit ≥0.5%) | Too noisy on quiet days |
| **Balanced Smoke Alarm (Active)** (`0.28%` / `2.5×` / `68%`) | **15 alerts (60.0% hit ≥0.5%)** | **15 alerts** (caught `09:45 MYT` selloff) | **3 alerts** (meets ≤3 quiet-day target) | Best noise reduction while preserving early catch |
| **Strict** (`0.35%` / `3.0×` / `70%`) | 7 alerts (57.1% hit ≥0.5%) | 6 alerts (missed morning selloff) | 2 alerts | Too late on Dec 10 breakdown |

---

## Dashboard & Persistent Alert Summary

Open **`http://127.0.0.1:18742/`** whenever you want to inspect live activity (the daemon runs in the background even with all browsers closed).

- **Bottom `Alert Summary` card:** Shows 24h & 7d alert counts, UP/DOWN breakdown, last alert badge & age, cooldown status, filterable history table (`All`, `Alarms Only`, `24h`, `7d`), **Export CSV** (`/alerts.csv`), and an in-UI **Test Alarm** button (`POST /test-alert`).
- **Runtime storage (`%LOCALAPPDATA%\BTCExpansionRadarV1`):**
  - `radar.db`: 7-day rolling 1-second samples + permanent `alerts` history table + cooldown state.
  - `radar.log`: rotating application log.
  - `sounds/`: auto-synthesized WAV alarm files (`early.wav`, `expansion.wav`, `shock.wav`, `offline.wav`).
  - `bot.dat` *(optional)*: Windows DPAPI-encrypted Telegram bot token & chat ID.

---

## Quick Commands

| Script / Command | Purpose |
| :--- | :--- |
| `INSTALL.bat` | Create `.venv`, install `websockets==16.0`, run unit tests |
| `START_RADAR.bat` | Start Radar silently in the background (`--console` for foreground) |
| `STOP_RADAR.bat` | Gracefully stop the running Radar instance |
| `TEST_ALERT.bat` | Trigger a `[TEST]` Windows sound + toast without writing to alert history |
| `ENABLE_AUTOSTART.bat` | Register `BTCExpansionRadarV1` Windows logon task with auto-restart |
| `DISABLE_AUTOSTART.bat` | Remove logon autostart task / shortcut |
| `DEMO.bat` | Run simulated playback on `http://127.0.0.1:18743/` (no live alerts) |
| `REPLAY.bat [file]` | Replay local `radar.db` or a Binance `aggTrades` CSV/ZIP |
| `SETUP_TELEGRAM.bat` / `TEST_TELEGRAM.bat` | Optional phone push via a dedicated Telegram bot |
