"""Calibrate BTC Expansion Radar smoke-alarm thresholds against Binance daily aggTrades ZIPs."""
import io
import statistics
import sys
import urllib.request
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from engine import LABELS, Radar
from replay import trades

SGT = timezone(timedelta(hours=8))
DEFAULT_DATES = ["2026-12-09", "2026-12-10", "2026-12-13"]

PRESETS = {
    "V1 Baseline": {
        "early_30s": 0.18,
        "early_90s": 0.32,
        "expansion_90s": 0.55,
        "expansion_5m": 0.90,
        "shock_30s": 0.65,
        "shock_90s": 1.15,
        "activity_multiple": 2.0,
        "dominance_percent": 65,
        "cooldown_minutes": 15,
    },
    "Candidate A (Balanced)": {
        "early_30s": 0.28,
        "early_90s": 0.45,
        "expansion_90s": 0.68,
        "expansion_5m": 1.10,
        "shock_30s": 0.85,
        "shock_90s": 1.35,
        "activity_multiple": 2.5,
        "dominance_percent": 68,
        "cooldown_minutes": 15,
    },
    "Candidate B (Strict)": {
        "early_30s": 0.35,
        "early_90s": 0.55,
        "expansion_90s": 0.75,
        "expansion_5m": 1.25,
        "shock_30s": 0.95,
        "shock_90s": 1.50,
        "activity_multiple": 3.0,
        "dominance_percent": 70,
        "cooldown_minutes": 20,
    },
}


def download_day(day: str, cache_dir: Path) -> Path:
    """Download a single Binance Spot BTCUSDT daily aggTrades ZIP if not cached."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    target = cache_dir / f"BTCUSDT-aggTrades-{day}.zip"
    if target.exists() and target.stat().st_size > 0:
        return target
    url = f"https://data.binance.vision/data/spot/daily/aggTrades/BTCUSDT/{target.name}"
    print(f"Downloading {url} ...", flush=True)
    urllib.request.urlretrieve(url, target)
    return target


def load_rows(zip_path: Path) -> list[tuple]:
    """Load 1-second aggregated rows once from a Binance aggTrades ZIP."""
    with zipfile.ZipFile(zip_path) as zf:
        csv_name = next(n for n in zf.namelist() if n.lower().endswith(".csv"))
        with io.TextIOWrapper(zf.open(csv_name), encoding="utf-8") as fh:
            return list(trades(fh))


def replay_preset(rows: list[tuple], cfg: dict) -> dict:
    """Replay one-second rows through engine.Radar and compute alert/follow-through metrics."""
    radar = Radar(cfg)
    prices = {row[0]: row[1] for row in rows}
    signals = []
    for row in rows:
        d = radar.step(row)
        if d["event"] and d["event"][0]:
            level, side = d["event"]
            signals.append((row[0], row[1], level, side))

    counts = {1: 0, 2: 0, 3: 0}
    ft_5m, ft_30m, peak_30m = [], [], []
    for t, p, level, side in signals:
        counts[level] += 1
        if t + 300 in prices:
            ft_5m.append(side * 100.0 * (prices[t + 300] / p - 1.0))
        if t + 1800 in prices:
            ft_30m.append(side * 100.0 * (prices[t + 1800] / p - 1.0))
        window_vals = [
            side * 100.0 * (prices[t + h] / p - 1.0)
            for h in range(1, 1801)
            if (t + h) in prices
        ]
        if window_vals:
            peak_30m.append(max(window_vals))

    first = None
    if signals:
        t0, p0, l0, s0 = signals[0]
        first = {
            "sgt": datetime.fromtimestamp(t0, SGT).strftime("%H:%M:%S"),
            "price": p0,
            "label": LABELS[l0],
            "dir": "UP" if s0 > 0 else "DOWN",
        }

    hit_05 = (
        round(100.0 * sum(1 for x in peak_30m if x >= 0.5) / len(peak_30m), 1)
        if peak_30m
        else None
    )
    return {
        "total": len(signals),
        "counts": counts,
        "med_5m": round(statistics.median(ft_5m), 3) if ft_5m else None,
        "med_30m": round(statistics.median(ft_30m), 3) if ft_30m else None,
        "hit_05_30m_pct": hit_05,
        "first": first,
        "signals": signals,
    }


def main():
    cache_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("calibration_cache")
    dates = sys.argv[2:] if len(sys.argv) > 2 else DEFAULT_DATES
    day_rows = {}
    for day in dates:
        zp = download_day(day, cache_dir)
        rows = load_rows(zp)
        day_rows[day] = rows
        o, c = rows[0][1], rows[-1][1]
        hi, lo = max(r[1] for r in rows), min(r[1] for r in rows)
        print(
            f"Loaded {day}: {len(rows)}s | open={o:,.2f} close={c:,.2f} "
            f"chg={(c/o-1)*100:+.2f}% range={(hi-lo)/o*100:.2f}%",
            flush=True,
        )

    print("\n=== CALIBRATION COMPARISON ===")
    for name, cfg in PRESETS.items():
        print(f"\nPreset: {name}")
        for day, rows in day_rows.items():
            res = replay_preset(rows, cfg)
            c = res["counts"]
            f = res["first"]
            first_str = (
                f"{f['sgt']} SGT {f['label']} {f['dir']} @ {f['price']:,.2f}"
                if f
                else "none"
            )
            print(
                f"  {day}: total={res['total']:2d} (E={c[1]}, X={c[2]}, S={c[3]}) | "
                f"med+5m={res['med_5m']}%, med+30m={res['med_30m']}%, "
                f"hit>=0.5%={res['hit_05_30m_pct']}% | first={first_str}"
            )


if __name__ == "__main__":
    main()
