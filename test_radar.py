import asyncio
from datetime import datetime, timedelta, timezone
import http.client
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
import wave

from engine import Radar
import notifier
import radar as app

SGT = timezone(timedelta(hours=8))


class Check(unittest.TestCase):
    def run_case(self, side=1, custom_cfg=None):
        r = Radar(custom_cfg or app.cfg)
        out = []
        for i in range(-330, 350):
            p, v, b, n = app.simulate(i)
            d = r.step(
                (1800000000 + i, p if side == 1 else 128000 - p, v, b if side == 1 else v - b, n)
            )
            if d["event"]:
                out.append((i, d["event"]))
                app.message(d)
                if d["event"][0] == 1:
                    r.state = json.loads(json.dumps(r.state))
        return out

    def test_up(self):
        static_cfg = {**app.cfg, "vol_scaling_enabled": False}
        out_static = self.run_case(1, custom_cfg=static_cfg)
        self.assertEqual([e for _, e in out_static], [[1, 1], [2, 1], [3, -1], [0, -1]])
        out_v2 = self.run_case(1)
        self.assertEqual([e for _, e in out_v2], [[1, 1], [2, 1], [1, -1], [3, -1], [0, -1]])

    def test_down(self):
        static_cfg = {**app.cfg, "vol_scaling_enabled": False}
        self.assertEqual(
            [e for _, e in self.run_case(-1, custom_cfg=static_cfg)],
            [[1, -1], [2, -1], [3, 1], [0, 1]],
        )
        self.assertEqual(
            [e for _, e in self.run_case(-1)],
            [[1, -1], [2, -1], [1, 1], [3, 1], [0, 1]],
        )

    def test_quiet(self):
        r = Radar(app.cfg)
        for i in range(1000):
            self.assertIsNone(r.step((i, 50000, 100, 100, 500))["event"])

    def test_gap(self):
        r = Radar(app.cfg)
        for i in range(200):
            r.step((i, 50000, 1, 0, 10))
        self.assertIsNone(r.step((210, 44000, 10, 0, 100))["event"])
        self.assertEqual(len(r.rows), 1)

    def test_restart(self):
        r = Radar(app.cfg, dict(side=1, level=3, last=1000, sent={"1": [3, 1000]}))
        for i in range(1001, 1032):
            self.assertIsNone(
                r.step((i, 51000 if i == 1031 else 50000, 1, 1, 5))["event"]
            )

    def test_dedupe(self):
        app.detector = Radar(app.cfg)
        app.invalidate()
        x = dict(T=1000, p="50000", q="1", a=1, f=51, l=54, m=True)
        app.trade(x, 1)
        app.trade(x, 1)
        self.assertEqual(app.spot["q"], 1)
        self.assertEqual(app.spot["b"], 0)
        self.assertEqual(app.spot["n"], 4)
        with self.assertRaises(ValueError):
            app.trade(x, 10)

    def test_sound(self):
        with patch.object(app.tg, "api") as api:
            app.tg.send(["fake", 123], "sample")
            self.assertEqual(api.call_args.kwargs["disable_notification"], "false")

    def test_notifier_wav_and_quiet_hours(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = notifier.ensure_sounds(Path(tmp))
            self.assertEqual(set(paths.keys()), {-1, 1, 2, 3})
            for p in paths.values():
                self.assertTrue(p.exists())
                self.assertGreater(p.stat().st_size, 1000)
                with wave.open(str(p), "rb") as wf:
                    self.assertEqual(wf.getnchannels(), 1)
                    self.assertEqual(wf.getframerate(), notifier.SAMPLE_RATE)
                    self.assertGreater(wf.getnframes(), 1000)

        qh_cfg = {
            "windows_sound": True,
            "early_sound": True,
            "quiet_hours_enabled": True,
            "quiet_start_sgt": 23,
            "quiet_end_sgt": 7,
        }
        ts_2am = datetime(2026, 12, 14, 2, 0, tzinfo=SGT).timestamp()
        ts_2pm = datetime(2026, 12, 14, 14, 0, tzinfo=SGT).timestamp()
        self.assertFalse(notifier.should_play_sound(1, qh_cfg, ts_2am))
        self.assertTrue(notifier.should_play_sound(2, qh_cfg, ts_2am))
        self.assertTrue(notifier.should_play_sound(3, qh_cfg, ts_2am))
        self.assertFalse(notifier.should_play_sound(0, qh_cfg, ts_2pm))
        self.assertTrue(notifier.should_play_sound(1, qh_cfg, ts_2pm))

        escaped = notifier.xml_escape('<BTC & "USD"> \'test\'')
        self.assertEqual(escaped, "&lt;BTC &amp; &quot;USD&quot;&gt; &apos;test&apos;")

    def test_db_persistence_summary_and_csv(self):
        with tempfile.TemporaryDirectory() as tmp:
            conn = app.init_db(Path(tmp) / "test.db")
            try:
                now_ts = 1800000000
                d1 = {
                    "event": [1, 1],
                    "price": 48100.0,
                    "moves": {"30": 0.31, "90": 0.42, "300": 0.50},
                    "pressure": 72.0,
                    "volume": 2.9,
                    "speed": 3.1,
                }
                aid = app.insert_alert(
                    conn,
                    now_ts - 60,
                    d1,
                    "EARLY WARNING UP",
                    {"coin": "+0.29%", "perp": "+12.0 BTC", "liq": "2"},
                    "Pending",
                    "OFF",
                )
                self.assertIsNotNone(aid)
                app.update_alert_delivery(conn, aid, win_status="Toast:OK Sound:OK")

                d2 = {
                    "event": [2, -1],
                    "price": 47500.0,
                    "moves": {"30": -0.45, "90": -0.74, "300": -0.95},
                    "pressure": 21.0,
                    "volume": 4.2,
                    "speed": 4.0,
                }
                app.insert_alert(
                    conn,
                    now_ts - 10,
                    d2,
                    "EXPANSION DOWN",
                    {"coin": "-0.70%", "perp": "-40.0 BTC", "liq": "8"},
                    "Toast:OK Sound:OK",
                    "OK",
                )
                # Fading event should appear in recent_alerts but not count_24h alarms
                app.insert_alert(
                    conn,
                    now_ts - 5,
                    {"event": [0, -1], "price": 47510.0, "moves": {}},
                    "Activity easing",
                    {},
                    "SILENT",
                    "OFF",
                )

                summary = app.build_alert_summary(
                    conn, now_ts, {"sent": {"1": [1, now_ts - 60]}}, app.cfg
                )
                self.assertEqual(summary["count_24h"], 2)
                self.assertEqual(summary["count_7d"], 2)
                self.assertEqual(summary["by_level_24h"], {"1": 1, "2": 1, "3": 0})
                self.assertEqual(summary["up_7d"], 1)
                self.assertEqual(summary["down_7d"], 1)
                self.assertEqual(summary["last_alert"]["label"], "EXPANSION")
                self.assertEqual(summary["last_alert"]["dir"], "DOWN")
                self.assertGreater(summary["cooldowns"]["up_remaining_s"], 0)
                self.assertEqual(summary["cooldowns"]["down_remaining_s"], 0)

                csv_text = app.alerts_to_csv(app.query_alerts(conn, limit=10))
                self.assertIn("time_sgt,level,label,direction,price_usdt", csv_text)
                self.assertIn("EXPANSION,DOWN,47500.0", csv_text)
            finally:
                conn.close()

    def test_http_keepalive_routes_and_test_alert_isolation(self):
        async def exercise():
            with tempfile.TemporaryDirectory() as tmp:
                conn = app.init_db(Path(tmp) / "http.db")
                old_db = app.db
                old_addr = app.addr
                old_status = app.status
                app.db = conn
                app.stop.clear()
                app.status = {
                    "health": "LIVE",
                    "phase": "Watching",
                    "alert_summary": app.build_alert_summary(
                        conn, 1800000000, {"sent": {}}, app.cfg
                    ),
                }
                server = await asyncio.start_server(app.http, "127.0.0.1", 0)
                port = server.sockets[0].getsockname()[1]
                app.addr = f"127.0.0.1:{port}"
                try:
                    def client_checks():
                        c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                        c.request("GET", "/", headers={"Host": app.addr})
                        r1 = c.getresponse()
                        html = r1.read().decode("utf-8")
                        self.assertEqual(r1.status, 200)
                        self.assertIn("alert-summary-card", html)

                        c.request("GET", "/status", headers={"Host": app.addr})
                        r2 = c.getresponse()
                        st = json.loads(r2.read().decode("utf-8"))
                        self.assertEqual(st["health"], "LIVE")
                        self.assertIn("alert_summary", st)

                        c.request("GET", "/alerts", headers={"Host": app.addr})
                        r3 = c.getresponse()
                        self.assertEqual(json.loads(r3.read().decode("utf-8")), [])

                        c.request("GET", "/alerts.csv", headers={"Host": app.addr})
                        r4 = c.getresponse()
                        self.assertIn("time_sgt,level,label", r4.read().decode("utf-8"))

                        c.request(
                            "POST",
                            "/test-alert",
                            body=b"",
                            headers={"Host": app.addr, "X-Radar-Test": "1"},
                        )
                        r5 = c.getresponse()
                        t_out = json.loads(r5.read().decode("utf-8"))
                        self.assertTrue(t_out["ok"])
                        self.assertEqual(t_out["delivery"]["toast"], "OK")

                        c.request(
                            "POST",
                            "/stop",
                            body=b"",
                            headers={"Host": app.addr, "X-Radar-Stop": "1"},
                        )
                        r6 = c.getresponse()
                        self.assertEqual(r6.read(), b"OK")
                        c.close()

                    with patch.object(
                        notifier,
                        "deliver_windows",
                        return_value={"toast": "OK", "sound": "OK"},
                    ):
                        await asyncio.to_thread(client_checks)

                    self.assertTrue(app.stop.is_set())
                    # Verify test-alert did NOT pollute persistent alerts table
                    self.assertEqual(app.query_alerts(conn), [])
                finally:
                    server.close()
                    await server.wait_closed()
                    app.stop.clear()
                    app.db = old_db
                    app.addr = old_addr
                    app.status = old_status
                    conn.close()

        asyncio.run(exercise())

    def test_v2_asymmetric_volatility_scaling(self):
        # Quiet regime stays at 1.0x floor
        r_quiet = Radar(app.cfg)
        for i in range(400):
            p = 50000.0 + (2.0 if (i // 30) % 2 else -2.0)
            d = r_quiet.step((i, p, 1.0, 0.5, 10))
        self.assertIsNotNone(d["vol_30s"])
        self.assertEqual(d["vol_scale"], 1.0)

        # High-volatility regime scales thresholds up toward vol_scale_max and filters small 0.30% chop
        r_vol = Radar(app.cfg)
        for i in range(360):
            p = 50000.0 + (65.0 if (i // 30) % 2 else -65.0)
            d = r_vol.step((i, p, 1.0, 0.5, 10))
        self.assertGreater(d["vol_scale"], 1.4)
        self.assertLessEqual(d["vol_scale"], app.cfg["vol_scale_max"])
        events_chop = []
        for j in range(360, 365):
            # +0.32% in 30s would trigger at 1.0x (0.28%), but must be filtered when vol_scale > 1.4x
            p = r_vol.rows[-30][1] * 1.0032
            dj = r_vol.step(
                (j, p, 5.0, 4.5, 100),
                ctx={"coinbase_30s": 0.30, "perp_net_30s": 25.0, "perp_vol_30s": 30.0},
            )
            if dj["event"]:
                events_chop.append(dj["event"])
        self.assertEqual(events_chop, [])

    def test_v2_cross_venue_gate_and_fail_open(self):
        # 1. Blocked when Coinbase & Futures stay flat/oppose in 'both' mode
        r_block = Radar(app.cfg)
        for i in range(-330, 60):
            p, v, b, n = app.simulate(i)
            d = r_block.step(
                (1800000000 + i, p, v, b, n),
                ctx={"coinbase_30s": 0.0, "perp_net_30s": -5.0, "perp_vol_30s": 30.0},
            )
            self.assertIsNone(d["event"])

        # 2. Fires when Coinbase & Futures both confirm
        r_ok = Radar(app.cfg)
        ev_ok = []
        for i in range(-330, 60):
            p, v, b, n = app.simulate(i)
            d = r_ok.step(
                (1800000000 + i, p, v, b, n),
                ctx={"coinbase_30s": 0.30, "perp_net_30s": 20.0, "perp_vol_30s": 30.0},
            )
            if d["event"]:
                ev_ok.append((d["event"], d["venue_confirm"]))
        self.assertTrue(any(e == [1, 1] and tag == "CB+FUT" for e, tag in ev_ok))

        # 3. Fails open when both auxiliary feeds are offline (ctx=None or values None)
        r_open = Radar(app.cfg)
        ev_open = []
        for i in range(-330, 60):
            p, v, b, n = app.simulate(i)
            d = r_open.step(
                (1800000000 + i, p, v, b, n),
                ctx={"coinbase_30s": None, "perp_net_30s": None, "perp_vol_30s": None},
            )
            if d["event"]:
                ev_open.append((d["event"], d["venue_confirm"]))
        self.assertTrue(any(e == [1, 1] and tag == "Spot only" for e, tag in ev_open))

    def test_v2_shock_flash_glitch_guard(self):
        # Single-exchange Binance shock (+1.2% in 10s) blocked when Coinbase is live and flat
        r_glitch = Radar(app.cfg)
        for i in range(160):
            r_glitch.step((i, 50000.0, 1.0, 0.5, 10))
        d_blk = r_glitch.step(
            (160, 50600.0, 10.0, 9.0, 200),
            ctx={"coinbase_30s": 0.01, "perp_net_30s": 10.0, "perp_vol_30s": 20.0},
        )
        self.assertIsNone(d_blk["event"])
        self.assertEqual(d_blk["venue_confirm"], "CB divergence")

        # Fires immediately when Coinbase also moves, or when Coinbase is offline (None)
        d_live = r_glitch.step(
            (161, 50650.0, 10.0, 9.0, 200),
            ctx={"coinbase_30s": 0.80, "perp_net_30s": 15.0, "perp_vol_30s": 20.0},
        )
        self.assertEqual(d_live["event"], [3, 1])

        r_off = Radar(app.cfg)
        for i in range(160):
            r_off.step((i, 50000.0, 1.0, 0.5, 10))
        d_off = r_off.step((160, 50600.0, 10.0, 9.0, 200), ctx=None)
        self.assertEqual(d_off["event"], [3, 1])

    def test_v2_sqlite_schema_migration(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "legacy_v1.db"
            legacy = sqlite3.connect(db_path)
            legacy.executescript(
                """
                CREATE TABLE alerts(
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
                    tg_status TEXT DEFAULT 'OFF'
                );
                INSERT INTO alerts(ts, level, label, side, price, message)
                VALUES(1800000000, 1, 'EARLY WARNING', 1, 48000.0, 'Legacy alert');
                """
            )
            legacy.commit()
            legacy.close()

            migrated = app.init_db(db_path)
            try:
                cols = {r[1] for r in migrated.execute("PRAGMA table_info(alerts)").fetchall()}
                self.assertIn("venue_confirm", cols)
                self.assertIn("vol_scale", cols)
                rows = app.query_alerts(migrated, limit=10)
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]["message"], "Legacy alert")
                self.assertEqual(rows[0]["vol_scale"], 1.0)
            finally:
                migrated.close()

    def test_okx_futures_parser_and_oi_failover(self):
        from collections import deque
        import io as _io

        perp_dq = deque()
        liq_dq = deque()
        now = 1800000000.0
        self.assertFalse(app.parse_okx_message("pong", now, perp_dq, liq_dq))
        self.assertFalse(
            app.parse_okx_message(json.dumps({"event": "subscribe"}), now, perp_dq, liq_dq)
        )

        # 200 contracts buy = +2.0 BTC, 50 contracts sell = -0.5 BTC
        msg_trades = json.dumps(
            {
                "arg": {"channel": "trades", "instId": "BTC-USDT-SWAP"},
                "data": [
                    {"sz": "200", "side": "buy", "ts": str(int(now * 1000))},
                    {"sz": "50", "side": "sell", "ts": str(int(now * 1000))},
                ],
            }
        )
        self.assertTrue(app.parse_okx_message(msg_trades, now, perp_dq, liq_dq))
        self.assertAlmostEqual(sum(x[1] for x in perp_dq), 2.5)
        self.assertAlmostEqual(sum(x[2] for x in perp_dq), 1.5)

        msg_liq = json.dumps(
            {
                "arg": {"channel": "liquidation-orders", "instType": "SWAP"},
                "data": [
                    {"instId": "ETH-USDT-SWAP", "details": [{"sz": "10"}]},
                    {"instId": "BTC-USDT-SWAP", "details": [{"sz": "5"}, {"sz": "8"}]},
                ],
            }
        )
        self.assertTrue(app.parse_okx_message(msg_liq, now, perp_dq, liq_dq))
        self.assertEqual(len(liq_dq), 2)

        # Failover in interest(): first call (Binance) raises, second call (OKX) succeeds
        okx_body = json.dumps(
            {"data": [{"oiCcy": "32123.45", "ts": str(int(now * 1000))}]}
        ).encode("utf-8")

        class _Resp(_io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        calls = []

        def fake_urlopen(req, timeout=5):
            url = getattr(req, "full_url", req)
            calls.append(url)
            if "fapi.binance.com" in url:
                raise TimeoutError("timed out")
            return _Resp(okx_body)

        with patch.object(app, "clock", return_value=now):
            with patch.object(app.urllib.request, "urlopen", side_effect=fake_urlopen):
                src, val = app.interest()
        self.assertEqual(src, "OKX")
        self.assertAlmostEqual(val, 32123.45)
        self.assertEqual(len(calls), 2)


if __name__ == "__main__":
    unittest.main()
