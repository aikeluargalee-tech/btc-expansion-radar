import asyncio
from datetime import datetime, timedelta, timezone
import http.client
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import wave

from engine import Radar
import notifier
import radar as app

MYT = timezone(timedelta(hours=8))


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
        out = self.run_case()
        self.assertEqual([e for _, e in out], [[1, 1], [2, 1], [3, -1], [0, -1]])

    def test_down(self):
        self.assertEqual(
            [e for _, e in self.run_case(-1)], [[1, -1], [2, -1], [3, 1], [0, 1]]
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
        x = dict(T=1000, p="50000", q="1", a=1, m=True)
        app.trade(x, 1)
        app.trade(x, 1)
        self.assertEqual(app.spot["q"], 1)
        self.assertEqual(app.spot["b"], 0)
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
            "quiet_start_myt": 23,
            "quiet_end_myt": 7,
        }
        ts_2am = datetime(2026, 12, 14, 2, 0, tzinfo=MYT).timestamp()
        ts_2pm = datetime(2026, 12, 14, 14, 0, tzinfo=MYT).timestamp()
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
                self.assertIn("time_myt,level,label,direction,price_usdt", csv_text)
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
                        self.assertIn("time_myt,level,label", r4.read().decode("utf-8"))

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


if __name__ == "__main__":
    unittest.main()
