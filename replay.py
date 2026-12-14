"""Replay a Binance Spot BTCUSDT aggTrades daily CSV or ZIP, or local one-second history."""
import csv, io, sqlite3, sys, zipfile
from pathlib import Path
from contextlib import ExitStack
from datetime import datetime, timezone, timedelta
from radar import cfg, Radar, tg, LABELS

def trades(lines):
    last=idx=None
    for x in csv.reader(lines):
        if not x or not x[0].isdigit(): continue
        i=int(x[0])
        ts=int(x[5])
        t=ts//(1000000 if ts>10**15 else 1000)
        if idx is not None and i!=idx+1: raise ValueError('Trade sequence gap. Use a complete file.')
        if last is None or last!=t:
            if last!=None:
                yield (last,p,v,b,n)
                for j in range(last+1,min(t,last+10)):
                    yield (j,p,0,0,0)
            last=t
            v=b=n=0
        idx=i
        p,q=float(x[1]),float(x[2])
        v+=q
        if x[6].lower()=='false': b+=q
        n+=1
    if last!=None: yield (last,p,v,b,n)

def evaluate(rows):
    r=Radar(cfg)
    signals=[]
    prices={}
    for row in rows:
        d=r.step(row)
        t,p=row[:2]
        prices[t]=p
        if d['event'] and d['event'][0]:
            level,s=d['event']
            signals.append((t,p,LABELS[level],s))
    if not prices: raise ValueError('No trade data')
    with open('Replay-results.csv','w',newline='') as f:
        w=csv.writer(f)
        w.writerow(['SGT','price','alert','direction','directional change at 5m %','directional change at 30m %'])
        for t,p,label,s in signals:
            date=datetime.fromtimestamp(t,timezone(timedelta(hours=8)))
            w.writerow([date.isoformat(),p,label,'UP' if s>0 else 'DOWN',
                *[round(s*100*(prices[t+h]/p-1),4) if t+h in prices else '' for h in (300,1800)]])
    print(len(prices),'seconds,',len(signals),'alerts. See Replay-results.csv')

if __name__=='__main__':
    with ExitStack() as stack:
        if len(sys.argv)==1:
            db=sqlite3.connect((tg.file.parent/'radar.db').resolve().as_uri()+'?mode=ro',uri=True)
            evaluate(db.execute('SELECT t,p,q,b,n FROM samples ORDER BY t'))
        else:
            path=Path(sys.argv[1])
            if zipfile.is_zipfile(path):
                z=stack.enter_context(zipfile.ZipFile(path))
                name,=[n for n in z.namelist() if n.lower().endswith('.csv')]
                f=stack.enter_context(io.TextIOWrapper(z.open(name)))
            else: f=stack.enter_context(path.open())
            evaluate(trades(f))
