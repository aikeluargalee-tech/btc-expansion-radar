"""One row per second: UTC epoch second, last price, BTC, taker-buy BTC, individual trade count."""
from collections import deque
from itertools import islice
import math

LABELS = ["FADING", "EARLY WARNING", "EXPANSION", "SHOCK"]


class Radar:
    def __init__(self, cfg, state=None):
        self.c = cfg
        self.state = state or dict(side=0, level=0, last=0, sent={})
        self.reset()

    def reset(self):
        self.rows = deque(maxlen=3601)
        self._start_time = None
        self._vol_bars = deque(maxlen=119)
        self.streak = 0
        self.quiet = 0

    def _volatility(self):
        """Compute non-overlapping 30s RMS volatility (%) from completed prior bars."""
        if len(self._vol_bars) < 10:
            return None, 1.0
        vol_30s = math.sqrt(sum(x * x for x in self._vol_bars) / len(self._vol_bars))
        if not self.c.get("vol_scaling_enabled", False):
            return round(vol_30s, 5), 1.0
        baseline = float(self.c.get("vol_baseline_30s", 0.075))
        vmin = float(self.c.get("vol_scale_min", 1.0))
        vmax = float(self.c.get("vol_scale_max", 1.65))
        raw = (vol_30s / baseline) if baseline > 0 else 1.0
        scale = max(vmin, min(vmax, raw))
        return round(vol_30s, 5), round(scale, 4)

    def _venue_check(self, level, side, move_30s, ctx):
        """Confirm directional spot movement against Coinbase and Futures when available."""
        mode = str(self.c.get("venue_confirm_mode", "off")).lower()
        if mode == "off" or ctx is None:
            return True, "Off" if mode == "off" else "Spot only"

        cb_30s = ctx.get("coinbase_30s")
        perp_net = ctx.get("perp_net_30s")
        perp_vol = ctx.get("perp_vol_30s")

        cb_agrees = cb_opposes = False
        if cb_30s is not None:
            cb_min_move = float(self.c.get("cb_min_move", 0.04))
            cb_min_ratio = float(self.c.get("cb_min_ratio", 0.35))
            cb_agrees = (side * cb_30s) >= max(cb_min_move, cb_min_ratio * abs(move_30s))
            cb_opposes = (side * cb_30s) <= -0.05

        fut_agrees = fut_opposes = False
        if perp_net is not None:
            fut_min_dom = float(self.c.get("fut_min_dominance", 55.0))
            if perp_vol is not None and perp_vol > 0:
                perp_dom = 50.0 + 50.0 * (side * perp_net / perp_vol)
                fut_agrees = (side * perp_net > 0) and (perp_dom >= fut_min_dom)
                fut_opposes = perp_dom <= 42.0
            else:
                fut_agrees = (side * perp_net) > 0
                fut_opposes = (side * perp_net) < 0

        if level == 3:
            if cb_30s is not None and (abs(cb_30s) < 0.08 or cb_opposes):
                return False, "CB divergence"
            if cb_30s is not None and perp_net is not None:
                return True, "CB+FUT" if (cb_agrees and fut_agrees) else "CB"
            if cb_30s is not None:
                return True, "CB"
            if perp_net is not None:
                return True, "FUT" if fut_agrees else "Spot only"
            return True, "Spot only"

        if cb_30s is None and perp_net is None:
            return True, "Spot only"
        if cb_30s is not None and perp_net is None:
            return (True, "CB") if cb_agrees else (False, "CB unconfirmed")
        if perp_net is not None and cb_30s is None:
            return (True, "FUT") if fut_agrees else (False, "FUT unconfirmed")

        if cb_agrees and fut_agrees:
            tag = "CB+FUT"
        elif cb_agrees:
            tag = "CB"
        elif fut_agrees:
            tag = "FUT"
        else:
            tag = "Unconfirmed"

        if mode == "both":
            return (True, "CB+FUT") if (cb_agrees and fut_agrees) else (False, tag)
        ok = (cb_agrees or fut_agrees) and not (cb_opposes or fut_opposes)
        return (True, tag) if ok else (False, "Divergence" if (cb_opposes or fut_opposes) else tag)

    def _append_row(self, row):
        """Append history without emitting or consuming alerts."""
        t, p, v, b, n = row
        if not (math.isfinite(p) and p > 0 and math.isfinite(v) and v >= b >= 0 and n >= 0):
            raise ValueError("Invalid observation")
        r = self.rows
        if r and t != r[-1][0] + 1:
            self.reset()
            r = self.rows
        if not r:
            self._start_time = t
        r.append(row)
        # Buffer length stops increasing at 3601. Keep the original 30s cadence.
        if len(r) >= 61 and (t - self._start_time) % 30 == 0:
            self._vol_bars.append(100.0 * (r[-31][1] / r[-61][1] - 1.0))

    def seed_row(self, row):
        """Missing seconds cannot confirm a live streak or consume cooldown."""
        self._append_row(row)
        self.streak = 0
        self.quiet = 0

    def step(self, row, ctx=None):
        self._append_row(row)
        t, p, *_ = row
        r = self.rows
        c = self.c
        moves = {
            str(w): round(100 * (p / r[-1 - w][1] - 1), 5) if len(r) > w else None
            for w in (30, 60, 90, 300, 900, 3600)
        }
        vol_30s, vol_scale = self._volatility()
        mode = str(c.get("venue_confirm_mode", "off")).lower()
        d = dict(
            price=p,
            moves=moves,
            seconds=len(r),
            event=None,
            phase="Warming up",
            pressure=None,
            speed=None,
            volume=None,
            vol_30s=vol_30s,
            vol_scale=vol_scale,
            venue_confirm="Off" if mode == "off" else "Watching",
        )
        if len(r) < 31:
            return d

        shock_scale = (
            min(vol_scale, float(c.get("shock_scale_max", 1.40)))
            if c.get("vol_scaling_enabled", False)
            else 1.0
        )
        e30 = c["early_30s"] * vol_scale
        e90 = c["early_90s"] * vol_scale
        x90 = c["expansion_90s"] * vol_scale
        x5m = c["expansion_5m"] * vol_scale
        s30 = c["shock_30s"] * shock_scale
        s90 = c["shock_90s"] * shock_scale

        a, m, h = [moves[str(w)] or 0 for w in (30, 90, 300)]
        shock = abs(a) >= s30 or abs(m) >= s90
        side = (
            1
            if (
                a
                if abs(a) >= s30 or (not shock and abs(a) >= e30)
                else (m or h)
            )
            > 0
            else -1
        )
        level = 3 if shock else 0

        if len(r) >= 150:
            tail = list(islice(r, max(0, len(r) - 330), None))
            base, now = tail[:-30], tail[-30:]

            def ratio(i):
                den = sum(x[i] for x in base)
                return sum(x[i] for x in now) * len(base) / (30 * den) if den else None

            vol = sum(x[2] for x in now)
            buy = 100 * sum(x[3] for x in now) / vol if vol else None
            speed, volume = ratio(4), ratio(2)
            d.update(pressure=buy, speed=speed, volume=volume, phase="Watching")
            active = max(speed or 0, volume or 0) >= c["activity_multiple"]
            if not shock:
                for s in (1, -1):
                    flow = (
                        buy is not None
                        and (buy if s == 1 else 100 - buy) >= c["dominance_percent"]
                    )
                    if s * a <= 0 or not flow:
                        continue
                    if s * m >= x90 or s * h >= x5m:
                        side, level = s, 2
                    elif active and (s * a >= e30 or s * m >= e90):
                        side, level = s, 1

        st = self.state
        if t - st["last"] > 900 or t < st["last"]:
            st.update(side=0, level=0)

        # Prefer the shortest qualifying window for the actual tier.
        if level:
            if level == 3:
                d["trigger_window"] = "30" if abs(a) >= s30 else "90"
            elif level == 2:
                d["trigger_window"] = "90" if side * m >= x90 else "300"
            else:
                d["trigger_window"] = "30" if side * a >= e30 else "90"
            self.quiet = 0
            venue_ok, venue_tag = self._venue_check(level, side, a, ctx)
            d["venue_confirm"] = venue_tag
            if not venue_ok:
                self.streak = 0
                d["phase"] = f"Filtered ({venue_tag})"
                return d
            self.streak = self.streak + side if self.streak * side > 0 else side
            d["phase"] = "Checking movement"
            if level == 3 or abs(self.streak) >= 3:
                d["phase"] = LABELS[level] + (" UP" if side > 0 else " DOWN")
                key = str(side)
                old, when = st["sent"].get(key, [0, 0])
                if (side != st["side"] or level > st["level"]) and (
                    level > old or t - when >= c["cooldown_minutes"] * 60
                ):
                    d["event"] = [level, side]
                    st["sent"][key] = [level, t]
                st.update(
                    side=side,
                    last=t,
                    level=max(level, st["level"] if side == st["side"] else 0),
                )
        else:
            self.streak = 0
            self.quiet += 1
            if st["side"] and len(r) >= 150:
                d["phase"] = "Monitoring previous move"
                if self.quiet >= 120 and abs(a) < e30 / 2:
                    d["event"] = [0, st["side"]]
                    st.update(side=0, level=0)
                    d["phase"] = "Activity easing"
        return d
