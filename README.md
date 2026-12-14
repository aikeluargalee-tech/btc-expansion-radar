# BTC Expansion Radar

An independent, lightweight **BTC/USDT smoke alarm** for Windows. It monitors real-time public Binance Spot trades (with Coinbase, Binance USD-M Futures flow, liquidations, and open interest as context), sounds native Windows alarms + desktop toast notifications when a rapid price expansion starts in either direction, and keeps a persistent alert summary dashboard.

- **Read-only public feeds only** — no exchange API keys, no order placement, no automated trading.
- **Standalone & isolated** — runs independently without an open browser or external orchestrator.

---

## Live Browser Viewer (GitHub Pages)

- **URL:** https://aikeluargalee-tech.github.io/btc-expansion-radar/
- **How it works:** Runs 100% in your browser via [`docs/index.html`](docs/index.html) using public Binance Spot/Futures WebSockets, Coinbase ticker, and Binance 1s klines pre-warming (live status after a fresh spot trade and sufficient history, Web Audio chimes via **Arm Sound**, and `localStorage` alert history).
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

## V2.1 reliability and validation

Spot trades older than five seconds or more than five seconds ahead of the local clock invalidate the current sample history. A gap in Binance aggregate IDs starts a new history. Speed counts individual trades from the first and last trade IDs, consistent with the historical candle count.

Coinbase and futures need 30 seconds of coverage. An interruption of ten seconds restarts that window. The dashboard warns when confirmation is limited. With one healthy auxiliary feed, Early and Expansion require that feed. With neither, the existing spot-only fallback remains active. Shock retains its Coinbase guard. New alerts report the shortest qualifying window for their tier. Older saved alerts retain their original labels.

The previous 21-day accuracy and capture figures are withdrawn. The old replay used unfinished minutes and counted any alert as a successful day. Run `python validate_21d.py` for a historical approximation using the last closed minute. Half of the prior minute's return and flow approximate the 30-second inputs. This cannot reproduce live trade timing. A directional day requires a matching alert on a day with at least 4% range and a nonzero open-to-close change. It does not measure advance warning. Peak follow-through requires a full 1,800 seconds of future observations.

Run `python -m unittest discover` with Python 3.11+, websockets 16 and Node.js for the complete offline suite.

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
