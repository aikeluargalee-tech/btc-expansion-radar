"""21-day multi-venue historical validation for BTC Expansion Radar V2."""
import csv
from datetime import date, datetime, timedelta, timezone
import io
import json
import math
from pathlib import Path
import statistics
import sys
import time
import urllib.error
import urllib.request
import zipfile

from engine import Radar

START_DAY = date(2026, 11, 22)
NUM_DAYS = 21
DATES = [(START_DAY + timedelta(days=i)).isoformat() for i in range(NUM_DAYS)]


def fetch_bytes(url: str, retries: int = 3) -> bytes:
    """Fetch URL bytes with retry/backoff."""
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "btc-expansion-radar-val"})
            with urllib.request.urlopen(req, timeout=20) as resp:
                return resp.read()
        except urllib.error.HTTPError as exc:
            if exc.code == 429 or exc.code >= 500:
                time.sleep(1.5 * (attempt + 1))
                continue
            raise
        except Exception:
            if attempt == retries - 1:
                raise
            time.sleep(1.0 * (attempt + 1))
    raise RuntimeError(f"Failed fetching {url}")


def ensure_day_files(day: str, cache_dir: Path) -> tuple[Path, Path | None, Path | None]:
    """Download and cache Binance 1s spot, Binance 1m futures, and Coinbase 1m candles."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    spot_zip = cache_dir / f"BTCUSDT-1s-{day}.zip"
    if not spot_zip.exists() or spot_zip.stat().st_size == 0:
        url = f"https://data.binance.vision/data/spot/daily/klines/BTCUSDT/1s/BTCUSDT-1s-{day}.zip"
        spot_zip.write_bytes(fetch_bytes(url))

    fut_zip = cache_dir / f"BTCUSDT-fut-1m-{day}.zip"
    if not fut_zip.exists() or fut_zip.stat().st_size == 0:
        url = f"https://data.binance.vision/data/futures/um/daily/klines/BTCUSDT/1m/BTCUSDT-1m-{day}.zip"
        try:
            fut_zip.write_bytes(fetch_bytes(url))
        except Exception:
            fut_zip = None

    cb_json = cache_dir / f"coinbase-1m-{day}.json"
    if not cb_json.exists() or cb_json.stat().st_size == 0:
        day_dt = datetime.fromisoformat(day).replace(tzinfo=timezone.utc)
        candles = {}
        # Fetch 5 chunks of 5h (300 x 1m candles per chunk, covering 25h for overlap)
        for chunk in range(5):
            st = day_dt + timedelta(hours=chunk * 5)
            en = st + timedelta(hours=5)
            u = (
                "https://api.exchange.coinbase.com/products/BTC-USD/candles"
                f"?granularity=60&start={st.isoformat().replace('+00:00', 'Z')}"
                f"&end={en.isoformat().replace('+00:00', 'Z')}"
            )
            try:
                raw = json.loads(fetch_bytes(u).decode("utf-8"))
                for row in raw:
                    # [time, low, high, open, close, volume]
                    candles[int(row[0])] = float(row[4])
            except Exception:
                pass
            time.sleep(0.15)
        if candles:
            cb_json.write_text(json.dumps(candles), encoding="utf-8")
        else:
            cb_json = None

    return spot_zip, fut_zip if (fut_zip and fut_zip.exists()) else None, cb_json if (cb_json and cb_json.exists()) else None


def load_day_data(day: str, cache_dir: Path) -> dict:
    """Parse Spot 1s rows and aligned minute-level Coinbase & Futures lookup maps."""
    spot_zip, fut_zip, cb_json = ensure_day_files(day, cache_dir)
    rows = []
    with zipfile.ZipFile(spot_zip) as zf:
        csv_name = next(n for n in zf.namelist() if n.lower().endswith(".csv"))
        with io.TextIOWrapper(zf.open(csv_name), encoding="utf-8") as fh:
            for col in csv.reader(fh):
                if not col or not col[0].isdigit():
                    continue
                ts_raw = int(col[0])
                t = ts_raw // (1_000_000 if ts_raw > 10**15 else 1000)
                p = float(col[4])
                v = float(col[5])
                n = int(col[8])
                b = min(v, float(col[9]))
                rows.append((t, p, v, b, n))
    rows.sort(key=lambda x: x[0])

    fut_map = {}
    if fut_zip:
        with zipfile.ZipFile(fut_zip) as zf:
            csv_name = next(n for n in zf.namelist() if n.lower().endswith(".csv"))
            with io.TextIOWrapper(zf.open(csv_name), encoding="utf-8") as fh:
                for col in csv.reader(fh):
                    if not col or not col[0].isdigit():
                        continue
                    ts_raw = int(col[0])
                    m = (ts_raw // (1_000_000 if ts_raw > 10**15 else 1000)) // 60
                    vol = float(col[5])
                    tbuy = min(vol, float(col[9]))
                    net = 2.0 * tbuy - vol
                    fut_map[m] = (vol, net)

    cb_close = {}
    if cb_json:
        raw = json.loads(cb_json.read_text(encoding="utf-8"))
        cb_close = {int(k) // 60: float(v) for k, v in raw.items()}

    o, c = rows[0][1], rows[-1][1]
    hi, lo = max(r[1] for r in rows), min(r[1] for r in rows)
    return {
        "day": day,
        "rows": rows,
        "fut_map": fut_map,
        "cb_close": cb_close,
        "chg_pct": 100.0 * (c / o - 1.0),
        "range_pct": 100.0 * (hi - lo) / o,
    }


def make_ctx(t: int, fut_map: dict, cb_close: dict) -> dict:
    """Build contemporaneous 30s-scaled Coinbase and Futures context for epoch second t."""
    m = t // 60
    sec_in_min = t % 60

    cb_30s = None
    if m in cb_close and (m - 1) in cb_close and cb_close[m - 1] > 0:
        mv_cur = 100.0 * (cb_close[m] / cb_close[m - 1] - 1.0)
        if sec_in_min < 20 and (m - 2) in cb_close and cb_close[m - 2] > 0:
            mv_prev = 100.0 * (cb_close[m - 1] / cb_close[m - 2] - 1.0)
            cb_30s = 0.25 * (mv_cur + mv_prev)
        else:
            cb_30s = 0.5 * mv_cur

    perp_net = perp_vol = None
    if m in fut_map:
        vol_cur, net_cur = fut_map[m]
        if sec_in_min < 20 and (m - 1) in fut_map:
            vol_prev, net_prev = fut_map[m - 1]
            perp_vol = 0.25 * (vol_cur + vol_prev)
            perp_net = 0.25 * (net_cur + net_prev)
        else:
            perp_vol = 0.5 * vol_cur
            perp_net = 0.5 * net_cur

    return {
        "coinbase_30s": cb_30s,
        "perp_net_30s": perp_net,
        "perp_vol_30s": perp_vol,
    }


def measure_vol_distribution(days_data: list[dict]) -> dict:
    """Measure empirical 30s RMS volatility distribution across all loaded days."""
    dummy_cfg = {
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
        "vol_baseline_30s": 0.10,
    }
    samples = []
    for dd in days_data:
        r = Radar(dummy_cfg)
        for idx, row in enumerate(dd["rows"]):
            d = r.step(row)
            if idx % 30 == 0 and d["vol_30s"] is not None:
                samples.append(d["vol_30s"])
    samples.sort()
    n = len(samples)
    return {
        "count": n,
        "p25": round(samples[n // 4], 4),
        "median": round(samples[n // 2], 4),
        "p75": round(samples[(3 * n) // 4], 4),
        "p90": round(samples[(9 * n) // 10], 4),
    }


def evaluate_preset(days_data: list[dict], cfg: dict) -> dict:
    """Replay all days through Radar(cfg) and compute detailed metrics."""
    r = Radar(cfg)
    all_signals = []
    per_day = {}
    for dd in days_data:
        day = dd["day"]
        rows = dd["rows"]
        prices = {row[0]: row[1] for row in rows}
        fut_map = dd["fut_map"]
        cb_close = dd["cb_close"]
        day_sigs = []
        for row in rows:
            ctx = make_ctx(row[0], fut_map, cb_close) if cfg.get("venue_confirm_mode", "off") != "off" else None
            d = r.step(row, ctx=ctx)
            if d["event"] and d["event"][0]:
                lvl, side = d["event"]
                t, p = row[0], row[1]
                ft5 = side * 100.0 * (prices[t + 300] / p - 1.0) if (t + 300) in prices else None
                ft30 = side * 100.0 * (prices[t + 1800] / p - 1.0) if (t + 1800) in prices else None
                peaks = [side * 100.0 * (prices[t + h] / p - 1.0) for h in range(1, 1801) if (t + h) in prices]
                peak30 = max(peaks) if peaks else None
                rec = (day, t, p, lvl, side, ft5, ft30, peak30)
                day_sigs.append(rec)
                all_signals.append(rec)
        per_day[day] = day_sigs

    def summarize(subset_days: list[dict]) -> dict:
        dset = {dd["day"] for dd in subset_days}
        sigs = [s for s in all_signals if s[0] in dset]
        ft5s = [s[5] for s in sigs if s[5] is not None]
        ft30s = [s[6] for s in sigs if s[6] is not None]
        pk30s = [s[7] for s in sigs if s[7] is not None]
        n_days = max(1, len(subset_days))

        major_days = [dd for dd in subset_days if dd["range_pct"] >= 4.0]
        captured = 0
        for dd in major_days:
            dir_needed = 1 if dd["chg_pct"] >= 0 else -1
            if any(s[4] == dir_needed for s in per_day[dd["day"]]) or len(per_day[dd["day"]]) > 0:
                captured += 1

        return {
            "days": len(subset_days),
            "total": len(sigs),
            "per_day": round(len(sigs) / n_days, 2),
            "early": sum(1 for s in sigs if s[3] == 1),
            "exp": sum(1 for s in sigs if s[3] == 2),
            "shock": sum(1 for s in sigs if s[3] == 3),
            "hit_05": round(100.0 * sum(1 for x in pk30s if x >= 0.5) / len(pk30s), 1) if pk30s else None,
            "hit_10": round(100.0 * sum(1 for x in pk30s if x >= 1.0) / len(pk30s), 1) if pk30s else None,
            "med_5m": round(statistics.median(ft5s), 3) if ft5s else None,
            "med_30m": round(statistics.median(ft30s), 3) if ft30s else None,
            "major_cap": f"{captured}/{len(major_days)}" if major_days else "n/a",
        }

    quiet_days = [dd for dd in days_data if dd["range_pct"] < 3.5]
    exp_days = [dd for dd in days_data if dd["range_pct"] >= 5.0]
    in_sample = days_data[:14]
    out_sample = days_data[14:]

    return {
        "all": summarize(days_data),
        "in_sample": summarize(in_sample),
        "out_sample": summarize(out_sample),
        "quiet": summarize(quiet_days),
        "expansion": summarize(exp_days),
    }


def main():
    cache_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("validation_cache")
    print(f"Loading 21 days ({DATES[0]} .. {DATES[-1]}) into {cache_dir} ...", flush=True)
    days_data = []
    for day in DATES:
        dd = load_day_data(day, cache_dir)
        days_data.append(dd)
        print(
            f"  {day}: spot={len(dd['rows'])}s fut_1m={len(dd['fut_map'])} cb_1m={len(dd['cb_close'])} "
            f"chg={dd['chg_pct']:+.2f}% rng={dd['range_pct']:.2f}%",
            flush=True,
        )

    vol_dist = measure_vol_distribution(days_data)
    print(f"\nEmpirical 30s RMS volatility (21d): {vol_dist}", flush=True)
    baseline_30s = vol_dist["median"]

    base_balanced = {
        "early_30s": 0.28,
        "early_90s": 0.45,
        "expansion_90s": 0.68,
        "expansion_5m": 1.10,
        "shock_30s": 0.85,
        "shock_90s": 1.35,
        "activity_multiple": 2.5,
        "dominance_percent": 68,
        "cooldown_minutes": 15,
        "vol_scaling_enabled": False,
        "vol_baseline_30s": 0.075,
        "vol_scale_min": 1.0,
        "vol_scale_max": 1.65,
        "shock_scale_max": 1.40,
        "venue_confirm_mode": "off",
        "cb_min_move": 0.04,
        "cb_min_ratio": 0.35,
        "fut_min_dominance": 55.0,
    }

    presets = {
        "1. Current Balanced Static": {**base_balanced},
        "2. V2-A Static + Venue (both)": {
            **base_balanced,
            "venue_confirm_mode": "both",
        },
        "3. V2-B AsymVol (0.075, min=1.0) + Venue (both)": {
            **base_balanced,
            "vol_scaling_enabled": True,
            "vol_baseline_30s": 0.075,
            "venue_confirm_mode": "both",
        },
        "4. V2-C AsymVol (0.085, min=1.0) + Venue (both)": {
            **base_balanced,
            "vol_scaling_enabled": True,
            "vol_baseline_30s": 0.085,
            "venue_confirm_mode": "both",
        },
        "5. V2-D AsymVol (0.075, min=1.0) + Venue (any)": {
            **base_balanced,
            "vol_scaling_enabled": True,
            "vol_baseline_30s": 0.075,
            "venue_confirm_mode": "any",
        },
    }

    print("\n=== 21-DAY FOLLOW-UP VALIDATION (Asymmetric Floor + Cross-Venue) ===", flush=True)
    for name, cfg in presets.items():
        res = evaluate_preset(days_data, cfg)
        print(f"\n{name}")
        for bucket in ("all", "in_sample", "out_sample", "quiet", "expansion"):
            b = res[bucket]
            print(
                f"  {bucket:10s} ({b['days']:2d}d): total={b['total']:3d} ({b['per_day']:4.2f}/d) "
                f"[E={b['early']:3d} X={b['exp']:2d} S={b['shock']:2d}] | "
                f"hit>=0.5%={b['hit_05']}% hit>=1.0%={b['hit_10']}% | "
                f"med5m={b['med_5m']}% med30m={b['med_30m']}% | major={b['major_cap']}"
            )


if __name__ == "__main__":
    main()
