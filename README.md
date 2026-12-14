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

## Alert Tiers & V2 Adaptive Rules

Configured in [`SETTINGS.toml`](SETTINGS.toml) (evaluated once per second on Binance Spot `BTCUSDT` `aggTrade`, scaled by rolling 30s volatility and confirmed against Coinbase + Futures):

| Tier | Base Threshold | Extra Filters | Windows Delivery |
| :--- | :--- | :--- | :--- |
| **1 · Early Warning** | `≥ 0.28%` in 30s **or** `≥ 0.45%` in 90s | Same-direction 30s move + `≥ 68%` taker flow + `≥ 2.5×` speed/volume + **CB + FUT confirmation** (3s streak) | Crisp 2-tone chime (`early.wav`) + Toast *(muted during optional quiet hours)* |
| **2 · Expansion** | `≥ 0.68%` in 90s **or** `≥ 1.10%` in 5m | Same-direction 30s move + `≥ 68%` taker flow + **CB + FUT confirmation** (3s streak) | Urgent 3-burst alarm (`expansion.wav`) + Toast *(always audible)* |
| **3 · Shock** | `≥ 0.85%` in 30s **or** `≥ 1.35%` in 90s | Immediate price move + Coinbase flash-glitch guard *(blocks only if CB is live and flat/opposing)* | Rapid klaxon (`shock.wav`) + Alarm Toast *(always audible)* |
| **0 · Fading** | `|30s move| < 0.14% × vol_scale` | 120 consecutive quiet seconds | Silent (recorded in history & dashboard only) |

* **Asymmetric rolling volatility scaling:** Uses non-overlapping 30s RMS moves over the trailing hour (`vol_baseline_30s = 0.075%`, floor `1.0×`, ceiling `1.65×` / `1.40×` for Shock). Quiet weekends never loosen below the `1.0×` calibrated floor; volatile weeks automatically widen thresholds to filter noise.
* **Fail-open cross-venue gate (`venue_confirm_mode = "both"`):** Requires Coinbase 30s agreement (`≥ max(0.04%, 0.35 × |spot_move|)`) and Binance USD-M Futures taker dominance (`≥ 55%`) when feeds are online. If an auxiliary feed goes offline, it fails open (`Spot only`) rather than blinding the alarm.
* **Cooldown:** Same-direction repeats are suppressed for **15 minutes** and while an event continues unless a higher tier is reached.

---

## 21-Day Multi-Venue Validation (`2026-11-22` .. `2026-12-12`)

Validated across 21 consecutive days of real Binance Spot 1s klines, Binance USD-M Futures 1m klines, and Coinbase `BTC-USD` 1m candles (`validate_21d.py`), spanning `-13.96%` crash days (`21.98%` range) to `~2.2%` quiet days:

| Preset | 21d Total (/day) | Quiet Days (4d) | Expansion Days (10d) | 21d Hit ≥0.5% / ≥1.0% | Out-of-Sample (Last 7d) Hit ≥0.5% | Major Days Captured |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| **Balanced Static** | 356 (`16.95/d`) | 13 (`3.25/d`) | 281 (`28.10/d`) | 55.1% / 29.5% | 45.9% | 14/14 (100%) |
| **V2-A Static + Venue (`both`)** | 264 (`12.57/d`) | 6 (`1.50/d`) | 215 (`21.50/d`) | **61.0% / 35.6%** | **50.0%** | 14/14 (100%) |
| **V2-B AsymVol (`0.075`, `1.0–1.65×`) + Venue (`both`) [Active]** | **148 (`7.05/d`)** | **5 (`1.25/d`)** | **108 (`10.80/d`, 69.4% hit ≥0.5%)** | **60.1% / 32.4%** | **50.0%** | **14/14 (100%)** |
| **V2-C AsymVol (`0.085`, `1.0–1.65×`) + Venue (`both`)** | 162 (`7.71/d`) | 5 (`1.25/d`) | 121 (`12.10/d`) | 59.9% / 31.5% | 48.4% | 14/14 (100%) |
| **V2-D AsymVol (`0.075`, `1.0–1.65×`) + Venue (`any`)** | 206 (`9.81/d`) | 11 (`2.75/d`) | 151 (`15.10/d`) | 50.0% / 25.7% | 36.9% | 14/14 (100%) |

**V2-B** cut quiet-day noise by **62%** (`3.25/d → 1.25/d`), cut crash/expansion overload by **62%** (`28.1/d → 10.8/d`), lifted expansion-day 30m follow-through (`≥0.5%`) to **69.4%**, improved out-of-sample hit rate (`45.9% → 50.0%`), and preserved **14/14 (100%)** major-move day capture.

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
