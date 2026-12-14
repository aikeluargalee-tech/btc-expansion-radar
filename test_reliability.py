"""Offline V2.1 regressions. Run with python -m unittest discover."""
import json
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch
from collections import deque

import radar
from engine import Radar
from validate_21d import evaluate_preset, make_ctx


class Reliability(unittest.TestCase):
    def test_closed_minutes_only(self):
        cb = {8: 100, 9: 101, 10: 500}
        fut = {9: (40, 12), 10: (1, -1)}
        for t in (600, 620, 659):
            ctx = make_ctx(t, fut, cb)
            self.assertAlmostEqual(ctx['coinbase_30s'], .5)
            self.assertEqual(ctx['perp_net_30s'], 6)
            self.assertEqual(ctx['perp_vol_30s'], 20)
        self.assertEqual(make_ctx(660, fut, cb)['perp_net_30s'], -.5)

    def test_directional_day_and_incomplete_horizon(self):
        rows = [(10000+i, 100 if i < 30 else 101, 1, 1, 1) for i in range(31)]
        day = dict(day='day', rows=rows, fut_map={}, cb_close={}, range_pct=5, chg_pct=-1)
        stats = evaluate_preset([day], radar.cfg)['all']
        self.assertEqual(stats['shock'], 1)
        self.assertEqual(stats['major_cap'], '0/1')
        self.assertIsNone(stats['hit_05'])
        day['chg_pct'] = 1
        self.assertEqual(evaluate_preset([day], radar.cfg)['all']['major_cap'], '1/1')

    def test_coverage(self):
        with patch.multiple(radar, perp=deque(), cb=deque(), liq=deque(), aux={}):
            for t in range(31):
                radar.append_tick(radar.perp, (t, 1, 1))
                radar.append_tick(radar.cb, (t, 100+t))
                ctx = radar.context(t)
                if t < 30:
                    self.assertIsNone(ctx['perp_net_30s'])
                    self.assertIsNone(ctx['coinbase_30s'])
            self.assertEqual(ctx['perp_net_30s'], 30)
            self.assertAlmostEqual(ctx['coinbase_30s'], 30)
            radar.append_tick(radar.perp, (40, .001, .001))
            self.assertIsNone(radar.context(40)['perp_net_30s'])

    def test_trigger_windows_and_feed_recovery(self):
        cases = []
        for side in (1, -1):
            for tier, window, move, offset, start in [
                (1, '30', .32, -.60, 10),
                (1, '90', .50, .35, 280),
                (2, '90', .72, 0, 10),
                (2, '300', .1, -1.2, 10),
                (3, '30', .9, 0, 10),
                (3, '90', .5, -1, 220),
            ]:
                detector = Radar(radar.cfg)
                rows = []
                for i in range(313):
                    price = move if i >= 310 else offset if start <= i < start+3 else 0
                    v = 4 if i >= 282 else 1
                    rows.append([10000+i, 100+side*price, v, v if side > 0 else 0, 4])
                for row in rows[:310]:
                    detector.seed_row(row)
                result = [detector.step(row) for row in rows[310:]]
                event, = [d for d in result if d['event']]
                self.assertEqual(event['event'], [tier, side])
                self.assertEqual(event['trigger_window'], window)
                self.assertIn(f'in {window}s', radar.message(event))
                cases.append([rows, tier, side, window])

        html = Path(__file__).with_name('docs').joinpath('index.html').read_text()
        script = html.split('<script>')[-1].split('</script>')[0]
        # Exercise the deployed handlers without starting network connections.
        harness = """
const {script,cases}=JSON.parse(require('fs').readFileSync(0,'utf8'));
const assert=require('node:assert/strict');
const doc={getElementById:()=>({addEventListener(){}}),querySelectorAll:()=>[]};
const body=script.slice(0,script.indexOf('  prewarm().finally'));
new Function('document','assert','cases',body + `
for (const [rows, tier, side, window] of cases) {
  const r=new RadarEngine(CFG);
  rows.slice(0,310).forEach(row=>r.seedRow(row));
  const out=rows.slice(310).map(row=>r.step(row)).filter(d=>d.event);
  assert.equal(out.length,1);
  assert.deepEqual(out[0].event,[tier,side]);
  assert.equal(out[0].trigger_window,window);
  assert.ok(formatMsg(out[0]).includes('in '+window+'s'));
}
const trade={T:1000000,p:100,q:1,m:false,a:1,f:80,l:83};
acceptSpot(trade,1000);
acceptSpot(trade,1000);
assert.equal(spot.n,4);
for(let t=600;t<=1000;t++) detector.seedRow([t,100,1,1,1]);
acceptSpot({...trade,T:941000,a:101,p:101},1001);
assert.equal(spot.last,undefined);
assert.equal(detector.rows.length,0);
acceptSpot(trade,1000);
detector.seedRow([1000,100,1,1,1]);
acceptSpot({...trade,T:1001000,a:3,p:101},1001);
assert.equal(detector.rows.length,0);
assert.equal(spot.n,4);
for(let t=0;t<=30;t++){
  appendTick(perp,[t,1,1]);
  appendTick(cb,[t,100+t]);
  assert.equal(updateContext(t).perp_net_30s,t===30?30:null);
}
appendTick(perp,[40,.001,.001]);
assert.equal(updateContext(40).perp_net_30s,null);
})();`)(doc,assert,cases);
"""
        subprocess.run(['node','-e',harness],input=json.dumps(dict(script=script,cases=cases)),
                       text=True,check=True)


if __name__ == '__main__':
    unittest.main()
