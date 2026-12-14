"""Run with python -m unittest test_radar_rollover (Node required for browser)."""
import json
from pathlib import Path
import subprocess
import tomllib
import unittest

from engine import Radar

ROOT = Path(__file__).resolve().parent
CFG = tomllib.loads((ROOT / "SETTINGS.toml").read_text())


def observations():
    # One permanent 1% jump. Exactly one prior 30s bar should contain it.
    for i in range(7231):
        yield [10003 + i, 100 if i <= 3570 else 101, 1, 0.5, 1]


class Rollover(unittest.TestCase):
    def check_series(self, series):
        self.assertEqual(len(series), 7231)
        for i, (vol, scale) in enumerate(series):
            expected = None if i < 330 else (0.09167 if 3630 <= i < 7200 else 0)
            self.assertEqual(vol, expected, f"elapsed {i}s")
            self.assertEqual(scale, 1.2223 if expected else 1, f"elapsed {i}s")

    def test_desktop(self):
        radar = Radar(CFG)
        results = [radar.step(row) for row in observations()]
        self.check_series([(d['vol_30s'], d['vol_scale']) for d in results])
        self.assertIsNone(radar.step([20000, 101, 1, 0, 1])['vol_30s'])

    def test_browser(self):
        html = (ROOT / 'docs/index.html').read_text()
        script = html.split('<script>')[-1].split('</script>')[0]
        test = """
const source = JSON.parse(require('fs').readFileSync(0, 'utf8'));
new Function(source.script);
const engine = source.script.slice(source.script.indexOf('class RadarEngine'),
                                  source.script.indexOf('const detector ='));
const Radar = new Function('LABELS', engine + '; return RadarEngine')(['F','E','X','S']);
const radar = new Radar(source.cfg);
const series = source.rows.map((row, i) => {
  if (i < 999) {
    radar.seedRow(row);
    return radar._volatility();
  }
  const d = radar.step(row);
  return [d.vol_30s, d.vol_scale];
});
require('assert').strictEqual(radar.step([20000,101,1,0,1]).vol_30s, null);
console.log(JSON.stringify(series));
"""
        data = dict(script=script, cfg=CFG, rows=list(observations()))
        output = subprocess.check_output(['node', '-e', test], input=json.dumps(data), text=True)
        self.check_series(json.loads(output))

    def test_gap_cannot_consume_shock(self):
        radar = Radar(CFG)
        for i in range(31):
            radar.step([10000+i, 100, 1, 0.5, 1])
        radar.seed_row([10031, 102, 0, 0, 0])
        self.assertEqual(radar.state['sent'], {})
        self.assertEqual(radar.step([10032, 102, 1, 1, 1])['event'], [3, 1])

    def test_history_does_not_mark_spot_live(self):
        script = (ROOT / 'docs/index.html').read_text()
        prewarm = script[script.index('async function prewarm()'):script.index('let lastSec')]
        subprocess.run(['node', '-e', prewarm + """
const assert = require('node:assert/strict');
const spot = {}, minuteRefs = [], rows = [];
const detector = {seedRow: row => rows.push(row)};
const fetch = async () => ({json: async () => [
  [1000,0,0,0,100,1,0,0,1,0.5], [2000,0,0,0,101,1,0,0,1,0.5]
]});
prewarm().then(() => {
  assert.equal(rows.length, 1);
  assert.equal(spot.last, undefined);
});
"""], check=True)
