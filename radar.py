import asyncio as A
from collections import deque
import csv
from datetime import datetime, timedelta, timezone
import io
import json
import logging
import math
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import sqlite3
import sys
import time
import tomllib
import urllib.request
import webbrowser

from websockets.asyncio.client import connect

from engine import LABELS, Radar
import notifier
import telegram_bot as tg

ROOT = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("LOCALAPPDATA", ".")) / "BTCExpansionRadarV1"
PID_FILE = DATA_DIR / "radar.pid"

DEFAULT_CFG = {
    "early_30s": 0.28,
    "early_90s": 0.45,
    "expansion_90s": 0.68,
    "expansion_5m": 1.10,
    "shock_30s": 0.85,
    "shock_90s": 1.35,
    "activity_multiple": 2.5,
    "dominance_percent": 68,
    "cooldown_minutes": 15,
    "vol_scaling_enabled": True,
    "vol_baseline_30s": 0.075,
    "vol_scale_min": 1.0,
    "vol_scale_max": 1.65,
    "shock_scale_max": 1.40,
    "venue_confirm_mode": "both",
    "cb_min_move": 0.04,
    "cb_min_ratio": 0.35,
    "fut_min_dominance": 55.0,
    "windows_toast": True,
    "windows_sound": True,
    "early_sound": True,
    "quiet_hours_enabled": False,
    "quiet_start_sgt": 23,
    "quiet_end_sgt": 7,
    "open_dashboard": False,
}

cfg = {**DEFAULT_CFG, **tomllib.loads((ROOT / "SETTINGS.toml").read_text(encoding="utf-8"))}
demo = "demo" in sys.argv
port = 18743 if demo else 18742
addr = f"127.0.0.1:{port}"
url = f"http://{addr}/"
page = (ROOT / "dashboard.html").read_bytes()

status = {}
events = deque(maxlen=6)
spot = {}
cb = deque(maxlen=5000)
perp = deque(maxlen=30000)
liq = deque(maxlen=2000)
aux = {}
tg_queue = A.Queue(maxsize=24)
win_queue = A.Queue(maxsize=24)
stop = A.Event()
clock = time.time
SGT = timezone(timedelta(hours=8))

detector = Radar(cfg)
db = None
bot = None


def stamp(t):
    return datetime.fromtimestamp(t, SGT).strftime("%H:%M:%S")


def stamp_full(t):
    return datetime.fromtimestamp(t, SGT).strftime("%Y-%m-%d %H:%M:%S")


def init_db(db_path: Path) -> sqlite3.Connection:
    """Open SQLite database with WAL, busy_timeout, samples, state, and V2 alerts migration."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        PRAGMA busy_timeout=5000;
        PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS samples(
            t INTEGER PRIMARY KEY, p REAL, q REAL, b REAL, n INTEGER, msg TEXT
        );
        CREATE TABLE IF NOT EXISTS state(
            id INTEGER PRIMARY KEY, data TEXT
        );
        CREATE TABLE IF NOT EXISTS alerts(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts INTEGER NOT NULL,
            level INTEGER NOT NULL,
            label TEXT NOT NULL,
            side INTEGER NOT NULL,
            price REAL NOT NULL,
            move_window TEXT,
            move_pct REAL,
            pressure REAL,
            volume_mult REAL,
            speed_mult REAL,
            coinbase_30s TEXT,
            perp_30s TEXT,
            liq_30s TEXT,
            message TEXT NOT NULL,
            win_status TEXT DEFAULT 'Pending',
            tg_status TEXT DEFAULT 'OFF',
            venue_confirm TEXT DEFAULT '',
            vol_scale REAL DEFAULT 1.0
        );
        CREATE INDEX IF NOT EXISTS idx_alerts_ts ON alerts(ts DESC);
        """
    )
    cols = {r[1] for r in conn.execute("PRAGMA table_info(alerts)").fetchall()}
    if "venue_confirm" not in cols:
        conn.execute("ALTER TABLE alerts ADD COLUMN venue_confirm TEXT DEFAULT ''")
    if "vol_scale" not in cols:
        conn.execute("ALTER TABLE alerts ADD COLUMN vol_scale REAL DEFAULT 1.0")
    conn.commit()
    return conn


def insert_alert(
    conn: sqlite3.Connection,
    ts: int,
    d: dict,
    msg: str,
    aux_snap: dict,
    win_status: str,
    tg_status: str,
) -> int | None:
    """Persist an alert/fading row in the permanent alerts table."""
    level, side = d["event"]
    move_win = None
    move_pct = None
    if level > 0:
        m = d.get("moves") or {}
        valid = [w for w in ("30", "90", "300") if m.get(w) is not None]
        if valid:
            move_win = d.get("trigger_window") or max(valid, key=lambda w: side * m[w])
            move_pct = m[move_win]
    try:
        cur = conn.execute(
            """
            INSERT INTO alerts(
                ts, level, label, side, price, move_window, move_pct,
                pressure, volume_mult, speed_mult, coinbase_30s, perp_30s,
                liq_30s, message, win_status, tg_status, venue_confirm, vol_scale
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                int(ts),
                int(level),
                LABELS[level],
                int(side),
                float(d["price"]),
                move_win,
                move_pct,
                d.get("pressure"),
                d.get("volume"),
                d.get("speed"),
                aux_snap.get("coin"),
                aux_snap.get("perp"),
                aux_snap.get("liq"),
                msg,
                win_status,
                tg_status,
                d.get("venue_confirm") or "",
                float(d.get("vol_scale") or 1.0),
            ),
        )
        conn.commit()
        return cur.lastrowid
    except sqlite3.Error as exc:
        logging.warning("SQLite alert insert failed: %s", exc)
        return None


def update_alert_delivery(
    conn: sqlite3.Connection | None,
    alert_id: int | None,
    win_status: str | None = None,
    tg_status: str | None = None,
):
    """Update delivery status columns on a persisted alert row."""
    if not conn or not alert_id:
        return
    try:
        if win_status is not None:
            conn.execute(
                "UPDATE alerts SET win_status=? WHERE id=?", (win_status, alert_id)
            )
        if tg_status is not None:
            conn.execute(
                "UPDATE alerts SET tg_status=? WHERE id=?", (tg_status, alert_id)
            )
        conn.commit()
    except sqlite3.Error as exc:
        logging.warning("SQLite delivery update failed: %s", exc)


def query_alerts(conn: sqlite3.Connection | None, limit: int = 100) -> list[dict]:
    """Return recent persisted alerts newest-first."""
    if not conn:
        return []
    try:
        rows = conn.execute(
            """
            SELECT id, ts, level, label, side, price, move_window, move_pct,
                   pressure, volume_mult, speed_mult, coinbase_30s, perp_30s,
                   liq_30s, message, win_status, tg_status, venue_confirm, vol_scale
            FROM alerts
            ORDER BY ts DESC, id DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
    except sqlite3.Error as exc:
        logging.warning("SQLite alert query failed: %s", exc)
        return []

    out = []
    for r in rows:
        out.append(
            {
                "id": r[0],
                "ts": r[1],
                "time_sgt": stamp_full(r[1]),
                "level": r[2],
                "label": r[3],
                "side": r[4],
                "dir": "UP" if r[4] > 0 else "DOWN",
                "price": r[5],
                "move_window": r[6],
                "move_pct": r[7],
                "pressure": r[8],
                "volume_mult": r[9],
                "speed_mult": r[10],
                "coinbase_30s": r[11],
                "perp_30s": r[12],
                "liq_30s": r[13],
                "message": r[14],
                "win_status": r[15],
                "tg_status": r[16],
                "venue_confirm": r[17] or "",
                "vol_scale": r[18] if r[18] is not None else 1.0,
            }
        )
    return out


def build_alert_summary(
    conn: sqlite3.Connection | None,
    now_ts: float,
    detector_state: dict,
    config: dict,
) -> dict:
    """Compute 24h/7d KPIs, cooldown timers, and recent alert history for the dashboard."""
    now_i = int(now_ts)
    since_24h = now_i - 86400
    since_7d = now_i - 7 * 86400
    cooldown_s = int(config.get("cooldown_minutes", 15)) * 60
    sent = (detector_state or {}).get("sent") or {}

    def rem(side_key: str) -> int:
        entry = sent.get(side_key)
        if not entry:
            return 0
        when = int(entry[1])
        return max(0, cooldown_s - max(0, now_i - when))

    summary = {
        "count_24h": 0,
        "count_7d": 0,
        "by_level_24h": {"1": 0, "2": 0, "3": 0},
        "up_7d": 0,
        "down_7d": 0,
        "last_alert": None,
        "cooldowns": {
            "up_remaining_s": rem("1"),
            "down_remaining_s": rem("-1"),
        },
        "recent_alerts": [],
        "config_summary": {
            "early_30s": config["early_30s"],
            "early_90s": config["early_90s"],
            "expansion_90s": config["expansion_90s"],
            "expansion_5m": config["expansion_5m"],
            "shock_30s": config["shock_30s"],
            "shock_90s": config["shock_90s"],
            "activity_multiple": config["activity_multiple"],
            "dominance_percent": config["dominance_percent"],
            "cooldown_minutes": config["cooldown_minutes"],
            "vol_scaling_enabled": bool(config.get("vol_scaling_enabled", False)),
            "vol_baseline_30s": config.get("vol_baseline_30s", 0.075),
            "vol_scale_min": config.get("vol_scale_min", 1.0),
            "vol_scale_max": config.get("vol_scale_max", 1.65),
            "venue_confirm_mode": config.get("venue_confirm_mode", "off"),
            "quiet_hours": bool(config.get("quiet_hours_enabled", False)),
        },
    }
    if not conn:
        return summary

    try:
        rows_24h = conn.execute(
            "SELECT level, COUNT(*) FROM alerts WHERE level > 0 AND ts >= ? GROUP BY level",
            (since_24h,),
        ).fetchall()
        for lvl, cnt in rows_24h:
            summary["count_24h"] += cnt
            if str(lvl) in summary["by_level_24h"]:
                summary["by_level_24h"][str(lvl)] = cnt

        rows_7d = conn.execute(
            "SELECT side, COUNT(*) FROM alerts WHERE level > 0 AND ts >= ? GROUP BY side",
            (since_7d,),
        ).fetchall()
        for side, cnt in rows_7d:
            summary["count_7d"] += cnt
            if side > 0:
                summary["up_7d"] += cnt
            else:
                summary["down_7d"] += cnt

        recent = query_alerts(conn, limit=25)
        summary["recent_alerts"] = recent
        summary["last_alert"] = next((r for r in recent if r["level"] > 0), None)
    except sqlite3.Error as exc:
        logging.warning("SQLite alert summary failed: %s", exc)
    return summary


def alerts_to_csv(rows: list[dict]) -> str:
    """Format persisted alert rows as a CSV string."""
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        [
            "id",
            "time_sgt",
            "level",
            "label",
            "direction",
            "price_usdt",
            "move_window_s",
            "move_pct",
            "pressure_pct",
            "volume_mult",
            "speed_mult",
            "vol_scale",
            "venue_confirm",
            "coinbase_30s",
            "perp_30s",
            "liq_30s",
            "windows_delivery",
            "telegram_delivery",
            "message",
        ]
    )
    for r in rows:
        writer.writerow(
            [
                r["id"],
                r["time_sgt"],
                r["level"],
                r["label"],
                r["dir"],
                r["price"],
                r["move_window"] or "",
                r["move_pct"] if r["move_pct"] is not None else "",
                round(r["pressure"], 1) if r["pressure"] is not None else "",
                round(r["volume_mult"], 2) if r["volume_mult"] is not None else "",
                round(r["speed_mult"], 2) if r["speed_mult"] is not None else "",
                round(r.get("vol_scale", 1.0), 2),
                r.get("venue_confirm", ""),
                r["coinbase_30s"] or "",
                r["perp_30s"] or "",
                r["liq_30s"] or "",
                r["win_status"] or "",
                r["tg_status"] or "",
                (r["message"] or "").replace("\n", " | "),
            ]
        )
    return buf.getvalue()


def _initial_windows_status(config: dict) -> str:
    toast_on = bool(config.get("windows_toast", True))
    sound_on = bool(config.get("windows_sound", True))
    if toast_on and sound_on:
        return "Sound + Toast ON"
    if toast_on:
        return "Toast ON · Sound OFF"
    if sound_on:
        return "Sound ON · Toast OFF"
    return "OFF"


async def run_test_alert(config: dict) -> dict:
    """Fire a simulated [TEST] alert through the real Windows sound + toast pipeline."""
    title = "[TEST] BTC Expansion Radar"
    body = (
        f"Simulated EARLY WARNING UP | {stamp(clock())} SGT\n"
        "No live market event. Not saved to alert history."
    )
    res = await A.to_thread(
        notifier.deliver_windows, 1, title, body, config, True
    )
    if res["toast"] == "OK" and res["sound"] == "OK":
        aux["windows"] = "Test OK (Sound + Toast)"
    elif res["toast"] == "OK" or res["sound"] == "OK":
        aux["windows"] = f"Test: Toast {res['toast']} · Sound {res['sound']}"
    else:
        aux["windows"] = f"Test issue: {res['toast']} / {res['sound']}"
    return res


def _parse_headers(head_bytes: bytes) -> tuple[str, str, dict[str, str]]:
    text = head_bytes.decode("latin1")
    lines = text.split("\r\n")
    parts = lines[0].split()
    method = parts[0].upper() if parts else ""
    route = parts[1] if len(parts) > 1 else ""
    headers = {}
    for line in lines[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            headers[k.strip().lower()] = v.strip()
    return method, route, headers


async def http(reader, writer):
    """Loopback HTTP/1.1 keep-alive handler for dashboard, status, alerts, test, and stop."""
    try:
        while True:
            try:
                head = await A.wait_for(reader.readuntil(b"\r\n\r\n"), 15)
            except (A.TimeoutError, A.IncompleteReadError, ConnectionResetError):
                break
            method, route, headers = _parse_headers(head)
            if headers.get("host", "").lower() != addr:
                break

            content_len = int(headers.get("content-length", "0") or "0")
            if content_len > 0:
                await A.wait_for(reader.readexactly(min(content_len, 65536)), 3)

            want_close = headers.get("connection", "").lower() == "close"
            extra_headers = ""

            if method == "GET" and route == "/":
                body, mime = page, "text/html"
            elif method == "GET" and route == "/status":
                body = json.dumps(status).encode("utf-8")
                mime = "application/json"
            elif method == "GET" and route == "/alerts":
                body = json.dumps(query_alerts(db, limit=100)).encode("utf-8")
                mime = "application/json"
            elif method == "GET" and route == "/alerts.csv":
                body = alerts_to_csv(query_alerts(db, limit=1000)).encode("utf-8")
                mime = "text/csv"
                extra_headers = (
                    'Content-Disposition: attachment; filename="btc-radar-alerts.csv"\r\n'
                )
            elif (
                method == "POST"
                and route == "/test-alert"
                and headers.get("x-radar-test") == "1"
            ):
                res = await run_test_alert(cfg)
                body = json.dumps({"ok": True, "delivery": res}).encode("utf-8")
                mime = "application/json"
            elif (
                method == "POST"
                and route == "/stop"
                and headers.get("x-radar-stop") == "1"
            ):
                stop.set()
                body, mime = b"OK", "text/plain"
                want_close = True
            else:
                writer.write(
                    b"HTTP/1.1 404 Not Found\r\nContent-Length: 9\r\nConnection: close\r\n\r\nNot Found"
                )
                await writer.drain()
                break

            conn_hdr = "close" if want_close else "keep-alive"
            resp_head = (
                f"HTTP/1.1 200 OK\r\n"
                f"Content-Type: {mime}; charset=utf-8\r\n"
                f"Content-Length: {len(body)}\r\n"
                f"Cache-Control: no-store\r\n"
                f"{extra_headers}"
                f"Connection: {conn_hdr}\r\n\r\n"
            ).encode("ascii")
            writer.write(resp_head + body)
            await writer.drain()
            if want_close:
                break
    except Exception:
        pass
    finally:
        try:
            writer.close()
        except Exception:
            pass


def note(t, msg, silent=True, level=None, title=None, alert_id=None):
    events.appendleft([stamp(t), msg])
    if demo:
        return
    logging.info(msg.replace("\n", " | "))
    if level is not None and (level > 0 or level == -1):
        if win_queue.full():
            try:
                win_queue.get_nowait()
            except A.QueueEmpty:
                pass
        win_queue.put_nowait(
            (level, title or "BTC Expansion Radar", f"{msg}\n{stamp(t)} SGT", alert_id)
        )
    if bot:
        if tg_queue.full():
            try:
                tg_queue.get_nowait()
            except A.QueueEmpty:
                pass
        tg_queue.put_nowait((clock(), f"{msg}\n{stamp(t)} SGT", silent, alert_id))


async def win_worker():
    """Deliver Windows toast + WAV sound off the main sampling loop."""
    while True:
        level, title, body, alert_id = await win_queue.get()
        try:
            res = await A.to_thread(
                notifier.deliver_windows, level, title, body, cfg, False
            )
            toast_s, sound_s = res["toast"], res["sound"]
            summary_s = f"Toast:{toast_s} Sound:{sound_s}"
            if toast_s.startswith("ERR") or sound_s.startswith("ERR"):
                aux["windows"] = f"Issue ({summary_s})"
                logging.warning("Windows alert issue: %s", summary_s)
            elif toast_s == "OK" and sound_s == "OK":
                aux["windows"] = "Last alert OK"
            elif toast_s == "OK" and sound_s == "SILENT":
                aux["windows"] = "Toast OK (Silent)"
            else:
                aux["windows"] = summary_s
            update_alert_delivery(db, alert_id, win_status=summary_s)
        except Exception as exc:
            logging.warning("Windows delivery error: %s", exc)
            update_alert_delivery(db, alert_id, win_status=f"ERR:{type(exc).__name__}")


async def tg_worker():
    """Deliver Telegram alerts with bounded retries."""
    while True:
        start, msg, silent, alert_id = await tg_queue.get()
        delivered = False
        for delay in (0, 2, 6):
            await A.sleep(delay)
            if clock() - start > 30:
                break
            try:
                await A.to_thread(tg.send, bot, msg, silent)
                aux["telegram"] = "Last send OK"
                update_alert_delivery(db, alert_id, tg_status="OK")
                delivered = True
                break
            except Exception:
                aux["telegram"] = "Delivery failed"
                logging.warning("Telegram failure")
        if not delivered:
            update_alert_delivery(db, alert_id, tg_status="FAILED")


def invalidate():
    spot.clear()
    detector.reset()


def append_tick(buffer, tick):
    if buffer and tick[0] - buffer[-1][0] >= 10:
        buffer.clear()
    buffer.append(tick)


def trade(x, now):
    ts = x["T"] / 1000
    if not math.isfinite(ts) or abs(now - ts) > 5:
        invalidate()
        raise ValueError("Stale data or incorrect clock")
    p, q, i = float(x["p"]), float(x["q"]), int(x["a"])
    if not (math.isfinite(p) and p > 0 and math.isfinite(q) and q > 0 and isinstance(x["m"], bool)):
        invalidate()
        raise ValueError("Invalid spot trade")
    count = int(x["l"]) - int(x["f"]) + 1
    if count < 1:
        invalidate()
        raise ValueError("Invalid spot trade range")
    if i <= spot.get("id", -1):
        return
    if "id" in spot and i != spot["id"] + 1:
        logging.warning("Trade gap")
        invalidate()
    spot.update(
        id=i,
        last=now,
        p=p,
        q=spot.get("q", 0) + q,
        b=spot.get("b", 0) + (0 if x["m"] else q),
        n=spot.get("n", 0) + count,
    )


async def stream(kind, stream_url):
    retry = 1
    while True:
        try:
            async with connect(
                stream_url,
                open_timeout=10,
                ping_interval=20,
                ping_timeout=15,
                close_timeout=2,
            ) as ws:
                if kind == "cb":
                    await ws.send(
                        json.dumps(
                            dict(
                                type="subscribe",
                                product_ids=["BTC-USD"],
                                channels=["ticker"],
                            )
                        )
                    )
                while True:
                    x = json.loads(await A.wait_for(ws.recv(), 20))
                    now = clock()
                    if kind == "spot":
                        trade(x, now)
                    elif kind == "cb":
                        if x.get("type") != "ticker":
                            continue
                        ts = datetime.fromisoformat(x["time"]).timestamp()
                        if abs(now - ts) > 10:
                            raise ValueError("Stale Coinbase tick")
                        append_tick(cb, (now, float(x["price"])))
                    else:
                        y = x["data"]
                        if abs(now - y.get("T", y["E"]) / 1000) > 10:
                            raise ValueError("Stale Futures tick")
                        if y["e"] == "aggTrade":
                            qty = float(y["q"])
                            append_tick(perp, (now, qty, qty * (-1 if y["m"] else 1)))
                        elif y["e"] == "forceOrder":
                            liq.append(now)
                    retry = 1
        except Exception as exc:
            logging.warning("%s %s: %.160s", kind, type(exc).__name__, str(exc))
            if kind == "spot":
                invalidate()
            elif kind == "cb":
                cb.clear()
            else:
                perp.clear()
                liq.clear()
            await A.sleep(retry)
            retry = min(30, retry * 2)


def parse_okx_message(raw: str, now: float, perp_dq, liq_dq) -> bool:
    """Parse OKX BTC-USDT-SWAP trades and liquidation messages into 30s buffers."""
    if not raw or raw == "pong":
        return False
    x = json.loads(raw)
    if "event" in x or not isinstance(x.get("data"), list):
        return False
    ch = (x.get("arg") or {}).get("channel")
    if ch == "trades":
        for item in x["data"]:
            ts = int(item["ts"]) / 1000.0
            if abs(now - ts) > 10:
                raise ValueError("Stale OKX Futures tick")
            qty_btc = float(item["sz"]) * 0.01
            signed = qty_btc if item.get("side") == "buy" else -qty_btc
            append_tick(perp_dq, (now, qty_btc, signed))
        return True
    if ch == "liquidation-orders":
        for item in x["data"]:
            if item.get("instId") != "BTC-USDT-SWAP":
                continue
            for _ in item.get("details") or [item]:
                liq_dq.append(now)
        return True
    return False


async def futures_stream():
    """Stream Binance USD-M Futures with automatic failover to OKX BTC-USDT-SWAP."""
    sources = (
        (
            "Binance",
            "wss://fstream.binance.com/market/stream?streams=btcusdt@aggTrade/btcusdt@forceOrder",
            5,
        ),
        ("OKX", "wss://ws.okx.com/ws/v5/public", 8),
    )
    idx = 0
    retry = 1
    while True:
        src, stream_url, open_to = sources[idx]
        try:
            async with connect(
                stream_url,
                open_timeout=open_to,
                ping_interval=20 if src == "Binance" else None,
                ping_timeout=15 if src == "Binance" else None,
                close_timeout=2,
            ) as ws:
                aux["futures_src"] = src
                if src == "OKX":
                    await ws.send(
                        json.dumps(
                            {
                                "op": "subscribe",
                                "args": [
                                    {"channel": "trades", "instId": "BTC-USDT-SWAP"},
                                    {"channel": "liquidation-orders", "instType": "SWAP"},
                                ],
                            }
                        )
                    )
                last_ping = clock()
                while True:
                    try:
                        raw = await A.wait_for(ws.recv(), 18)
                    except A.TimeoutError:
                        if src == "OKX" and clock() - last_ping >= 15:
                            await ws.send("ping")
                            last_ping = clock()
                            raw = await A.wait_for(ws.recv(), 8)
                        else:
                            raise
                    now = clock()
                    if src == "Binance":
                        x = json.loads(raw)
                        y = x["data"]
                        if abs(now - y.get("T", y["E"]) / 1000) > 10:
                            raise ValueError("Stale Futures tick")
                        if y["e"] == "aggTrade":
                            qty = float(y["q"])
                            append_tick(perp, (now, qty, qty * (-1 if y["m"] else 1)))
                        elif y["e"] == "forceOrder":
                            liq.append(now)
                    else:
                        parse_okx_message(raw, now, perp, liq)
                    retry = 1
        except Exception as exc:
            logging.warning("futures(%s) %s: %.160s", src, type(exc).__name__, str(exc))
            perp.clear()
            liq.clear()
            idx = (idx + 1) % len(sources)
            if idx == 0:
                await A.sleep(retry)
                retry = min(30, retry * 2)
            else:
                await A.sleep(0.5)


def interest():
    """Fetch open interest from Binance Futures, falling back to OKX SWAP."""
    try:
        with urllib.request.urlopen(
            "https://fapi.binance.com/fapi/v1/openInterest?symbol=BTCUSDT", timeout=4
        ) as f:
            x = json.load(f)
        if abs(clock() - x["time"] / 1000) > 90:
            raise ValueError("Stale Binance OI")
        return "Binance", float(x["openInterest"])
    except Exception:
        req = urllib.request.Request(
            "https://www.okx.com/api/v5/public/open-interest?instType=SWAP&instId=BTC-USDT-SWAP",
            headers={"User-Agent": "btc-radar"},
        )
        with urllib.request.urlopen(req, timeout=6) as f:
            x = json.load(f)
        row = (x.get("data") or [])[0]
        if abs(clock() - int(row["ts"]) / 1000.0) > 90:
            raise ValueError("Stale OKX OI")
        return "OKX", float(row["oiCcy"])


async def poll():
    prev_src = None
    prev = None
    while True:
        try:
            src, v = await A.to_thread(interest)
            if src != prev_src:
                prev = None
                prev_src = src
            aux["oi"] = f"{(v / prev - 1) * 100:+.2f}%" if prev else "Sampling"
            prev = v
        except Exception:
            prev_src = None
            prev = None
            aux["oi"] = "Unavailable"
        await A.sleep(60)


def context(t) -> dict:
    """Prune 30s auxiliary buffers, format UI strings, and return numeric V2 context."""
    while liq and liq[0] < t - 30:
        liq.popleft()
    # Retain one boundary tick as proof of coverage, excluded from sums.
    while len(perp) > 1 and perp[1][0] <= t - 30:
        perp.popleft()
    while len(cb) > 1 and cb[1][0] <= t - 30:
        cb.popleft()

    cb_pct = None
    if cb and 0 <= t - cb[-1][0] < 10 and 30 <= t - cb[0][0] < 40 and cb[0][1] > 0:
        cb_pct = 100.0 * (cb[-1][1] / cb[0][1] - 1.0)
        aux["coin"] = f"{cb_pct:+.2f}%"
    else:
        aux["coin"] = "Unavailable"

    perp_net = perp_vol = None
    if len(perp) > 1 and 30 <= t - perp[0][0] < 40 and 0 <= t - perp[-1][0] < 10:
        perp_vol = sum(x[1] for x in perp if x[0] > t - 30)
        perp_net = sum(x[2] for x in perp if x[0] > t - 30)
        aux["perp"] = f"{perp_net:+.1f} BTC"
        aux["liq"] = str(len(liq))
    else:
        aux["perp"] = "Unavailable"
        aux["liq"] = "Unavailable"

    return {
        "coinbase_30s": cb_pct,
        "perp_net_30s": perp_net,
        "perp_vol_30s": perp_vol,
    }


def message(d):
    level, side = d["event"]
    if not level:
        return (
            "Activity easing | Previous "
            + ("up" if side > 0 else "down")
            + " signal has cooled."
        )
    m = d["moves"]
    w = d.get("trigger_window") or max((w for w in ("30", "90", "300") if m[w] is not None), key=lambda w: side * m[w])
    info = (
        f"{LABELS[level]} {'UP' if side > 0 else 'DOWN'} | BTC/USDT\n"
        f"{d['price']:,.2f} USDT  {m[w]:+.2f}% in {w}s"
    )
    if d["pressure"] is not None:
        b = d["pressure"]
        info += f"\n{max(b, 100 - b):.0f}% aggressive {'buying' if b >= 50 else 'selling'} (30s)"
    if d["volume"] is not None:
        info += f" | Volume {d['volume']:.1f}x"
    venue = d.get("venue_confirm") or "Spot"
    vscale = d.get("vol_scale") or 1.0
    return f"{info}\nCoinbase 30s {aux.get('coin', 'Unavailable')} | Venue {venue} | Vol {vscale:.2f}x"


def publish(t, d, health, summary=None):
    global status
    if summary is None:
        summary = build_alert_summary(db, t, detector.state, cfg)
    status = dict(
        d,
        time=stamp(t),
        health=health,
        demo=demo,
        events=list(events),
        aux=dict(aux),
        alert_summary=summary,
        chart=[x[1] for x in list(detector.rows)[-300:]],
    )


def simulate(i):
    p = 64000 + ((i % 7) - 3) * 0.4
    if 20 <= i < 65:
        return (64000 + (i - 20) * 12, 6, 5.5, 200)
    if 65 <= i < 100:
        return (64528, 1, 0.5, 34)
    if 100 <= i < 120:
        return (64528 - (i - 100) * 53, 9, 0.3, 300)
    if i >= 120:
        return (63521, 1, 0.5, 34)
    return (p, 1, 0.5, 34)


async def preview():
    aux.update(
        windows="Demo only",
        telegram="Demo only",
        oi="Sampling",
        coin="Simulated",
        perp="Simulated",
        liq="Simulated",
    )
    demo_alerts = deque(maxlen=25)
    while True:
        detector.reset()
        detector.state.update(sent={}, last=0, side=0, level=0)
        events.clear()
        demo_alerts.clear()
        for i in range(-330, 350):
            t = 1800000000 + i
            p, v, b, n = simulate(i)
            cb_sim = 0.35 if 20 <= i < 65 else (-0.85 if 100 <= i < 120 else 0.0)
            fut_net = 40.0 if 20 <= i < 65 else (-60.0 if 100 <= i < 120 else 0.0)
            d = detector.step(
                (t, p, v, b, n),
                {"coinbase_30s": cb_sim, "perp_net_30s": fut_net, "perp_vol_30s": 60.0},
            )
            if d["event"]:
                lvl, side = d["event"]
                msg = message(d)
                note(t, msg)
                m = d.get("moves") or {}
                mw = d.get("trigger_window") if lvl > 0 else None
                demo_alerts.appendleft(
                    {
                        "id": len(demo_alerts) + 1,
                        "ts": t,
                        "time_sgt": stamp_full(t),
                        "level": lvl,
                        "label": LABELS[lvl],
                        "side": side,
                        "dir": "UP" if side > 0 else "DOWN",
                        "price": d["price"],
                        "move_window": mw,
                        "move_pct": m.get(mw) if mw else None,
                        "pressure": d.get("pressure"),
                        "volume_mult": d.get("volume"),
                        "speed_mult": d.get("speed"),
                        "coinbase_30s": "Simulated",
                        "perp_30s": "Simulated",
                        "liq_30s": "Simulated",
                        "message": msg,
                        "win_status": "DEMO",
                        "tg_status": "DEMO",
                        "venue_confirm": d.get("venue_confirm") or "",
                        "vol_scale": d.get("vol_scale") or 1.0,
                    }
                )
            if i >= 0:
                alarms = [a for a in demo_alerts if a["level"] > 0]
                demo_summary = {
                    "count_24h": len(alarms),
                    "count_7d": len(alarms),
                    "by_level_24h": {
                        "1": sum(1 for a in alarms if a["level"] == 1),
                        "2": sum(1 for a in alarms if a["level"] == 2),
                        "3": sum(1 for a in alarms if a["level"] == 3),
                    },
                    "up_7d": sum(1 for a in alarms if a["side"] > 0),
                    "down_7d": sum(1 for a in alarms if a["side"] < 0),
                    "last_alert": alarms[0] if alarms else None,
                    "cooldowns": {"up_remaining_s": 0, "down_remaining_s": 0},
                    "recent_alerts": list(demo_alerts),
                    "config_summary": build_alert_summary(None, t, detector.state, cfg)["config_summary"],
                }
                publish(t, d, "SIMULATION", summary=demo_summary)
                await A.sleep(0.17)


async def live():
    last = 0
    down = clock()
    warned = False
    ready = False
    while True:
        await A.sleep(max(0.02, 1.025 - clock() % 1))
        now = clock()
        t = int(now)
        if t == last:
            continue

        spot_fresh = 0 <= now - spot.get("last", 0) < 10
        if last and t != last + 1:
            gap = t - last
            if 1 < gap <= 3 and spot_fresh and detector.rows:
                for k in range(1, gap):
                    detector.seed_row((last + k, detector.rows[-1][1], 0.0, 0.0, 0))
            else:
                logging.warning("Sampling clock jumped by %s seconds", gap)
                invalidate()
        last = t
        ctx = context(now)

        if not spot_fresh:
            invalidate()
            if not down:
                down = now
            if now - down >= 60 and not warned:
                outage_msg = (
                    "Radar offline | No fresh BTC spot data for 60s. "
                    "Check internet connection and Windows clock."
                )
                note(
                    t,
                    outage_msg,
                    silent=False,
                    level=-1,
                    title="BTC Radar Offline",
                )
                warned = True
            publish(t, dict(phase="Waiting for fresh spot data"), "OFFLINE")
            continue

        if warned:
            note(t, "Spot feed restored. Rebuilding history.")
        down = 0
        warned = False

        row = (t, spot["p"], spot.get("q", 0), spot.get("b", 0), spot.get("n", 0))
        spot.update(q=0, b=0, n=0)
        d = detector.step(row, ctx=ctx)
        if not ready and d["seconds"] >= 150:
            ready = True
            note(t, "BTC Radar ready | Spot monitoring active")

        msg = message(d) if d["event"] else None
        try:
            db.execute("INSERT OR REPLACE INTO samples VALUES(?,?,?,?,?,?)", (*row, msg))
            db.execute(
                "INSERT OR REPLACE INTO state VALUES(1,?)",
                (json.dumps(detector.state),),
            )
            if t % 600 == 0:
                db.execute("DELETE FROM samples WHERE t<?", (t - 7 * 86400,))
                db.commit()
                db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            else:
                db.commit()
        except sqlite3.Error as exc:
            logging.warning("SQLite tick write error: %s", exc)

        if msg:
            lvl, side = d["event"]
            if lvl > 0:
                win_st = (
                    "Pending"
                    if (cfg.get("windows_toast", True) or cfg.get("windows_sound", True))
                    else "OFF"
                )
                tg_st = "Pending" if bot else "OFF"
                alert_id = insert_alert(db, t, d, msg, aux, win_st, tg_st)
                title = f"BTC {LABELS[lvl]} {'UP' if side > 0 else 'DOWN'}"
                silent_tg = lvl == 1 and not cfg.get("early_sound", True)
                note(
                    t,
                    msg,
                    silent=silent_tg,
                    level=lvl,
                    title=title,
                    alert_id=alert_id,
                )
            else:
                insert_alert(
                    db,
                    t,
                    d,
                    msg,
                    aux,
                    "SILENT",
                    "Pending" if bot else "OFF",
                )
                note(t, msg, silent=True, level=0)

        publish(t, d, "LIVE" if d["seconds"] >= 150 else "WARMING UP")


def _cleanup_pid():
    try:
        if PID_FILE.exists() and PID_FILE.read_text().strip() == str(os.getpid()):
            PID_FILE.unlink()
    except OSError:
        pass


async def main():
    global detector, db, bot
    try:
        server = await A.start_server(http, "127.0.0.1", port)
    except OSError:
        print("Dashboard port in use. Check existing Radar window.")
        return

    detector = Radar(cfg)
    jobs = [preview()] if demo else []
    if not demo:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        PID_FILE.write_text(str(os.getpid()), encoding="utf-8")
        logging.basicConfig(
            level=logging.INFO,
            handlers=[
                RotatingFileHandler(
                    DATA_DIR / "radar.log",
                    maxBytes=1000000,
                    backupCount=2,
                    encoding="utf-8",
                )
            ],
            format="%(asctime)s %(message)s",
        )
        db = init_db(DATA_DIR / "radar.db")
        s = db.execute("SELECT data FROM state").fetchone()
        if s:
            detector.state = json.loads(s[0])
        for row in reversed(query_alerts(db, limit=6)):
            events.appendleft([stamp(row["ts"]), row["message"]])
        try:
            bot = tg.load()
        except Exception:
            bot = None
        aux["windows"] = _initial_windows_status(cfg)
        aux["telegram"] = "Configured" if bot else "OFF · pair bot"
        try:
            notifier.ensure_sounds()
        except Exception as exc:
            logging.warning("Sound pre-gen error: %s", exc)
        jobs = [
            live(),
            win_worker(),
            tg_worker(),
            poll(),
            stream("spot", "wss://data-stream.binance.vision/ws/btcusdt@aggTrade"),
            stream("cb", "wss://ws-feed.exchange.coinbase.com"),
            futures_stream(),
        ]

    print("BTC Radar running at", url)
    if demo or cfg.get("open_dashboard", False):
        webbrowser.open(url)

    bg_tasks = [A.create_task(j) for j in jobs]
    stop_task = A.create_task(stop.wait())
    try:
        done, pending = await A.wait(
            bg_tasks + [stop_task], return_when=A.FIRST_COMPLETED
        )
        for task in done:
            if not task.cancelled():
                exc = task.exception()
                if exc:
                    logging.error("Background task failed: %s", exc)
    finally:
        for task in bg_tasks + [stop_task]:
            if not task.done():
                task.cancel()
        await A.gather(*(bg_tasks + [stop_task]), return_exceptions=True)
        server.close()
        try:
            await server.wait_closed()
        except Exception:
            pass
        if db is not None:
            try:
                db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                db.close()
            except Exception:
                pass
        _cleanup_pid()


def stop_running():
    """Request graceful shutdown via loopback HTTP, with PID file fallback."""
    for p in (18742, 18743):
        try:
            req = urllib.request.Request(
                f"http://127.0.0.1:{p}/stop",
                data=b"",
                headers={"X-Radar-Stop": "1"},
            )
            urllib.request.urlopen(req, timeout=2).close()
        except OSError:
            pass
    if PID_FILE.exists():
        try:
            pid = int(PID_FILE.read_text().strip())
            time.sleep(1.0)
            os.kill(pid, 15)
        except Exception:
            pass


if __name__ == "__main__":
    if "stop" in sys.argv:
        stop_running()
    elif "test-alert" in sys.argv:
        res = notifier.deliver_windows(
            1,
            "[TEST] BTC Expansion Radar",
            f"Simulated EARLY WARNING UP | {stamp(clock())} SGT\nNo live market event. Not saved to history.",
            cfg,
            force_sound=True,
        )
        print(json.dumps(res))
        if res.get("toast") != "OK" or res.get("sound") != "OK":
            sys.exit(1)
    else:
        try:
            A.run(main())
        except KeyboardInterrupt:
            pass
