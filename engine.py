"""One row per second: UTC epoch second, last price, BTC, taker-buy BTC, aggregate count."""
from collections import deque
import math

LABELS = ['FADING','EARLY WARNING','EXPANSION','SHOCK']

class Radar:
    def __init__(self, cfg, state=None):
        self.c=cfg
        self.state=state or dict(side=0,level=0,last=0,sent={})
        self.reset()

    def reset(self):
        self.rows=deque(maxlen=3601)
        self.streak=0
        self.quiet=0

    def step(self,row):
        t,p,v,b,n=row
        if not (math.isfinite(p) and p>0 and math.isfinite(v) and v>=b>=0 and n>=0):
            raise ValueError('Invalid observation')
        r=self.rows
        if r and t!=r[-1][0]+1:
            self.reset()
            r=self.rows
        r.append(row)
        c=self.c
        moves={str(w):round(100*(p/r[-1-w][1]-1),5) if len(r)>w else None
               for w in (30,60,90,300,900,3600)}
        d=dict(price=p,moves=moves,seconds=len(r),event=None,phase='Warming up',
               pressure=None,speed=None,volume=None)
        if len(r)<31:
            return d
        a,m,h=[moves[str(w)] or 0 for w in (30,90,300)]
        shock=abs(a)>=c['shock_30s'] or abs(m)>=c['shock_90s']
        side=1 if (a if abs(a)>=c['shock_30s'] or not shock and abs(a)>=c['early_30s'] else m or h)>0 else -1
        level=3 if shock else 0
        if len(r)>=150:
            tail=list(r)[-330:]
            base,now=tail[:-30],tail[-30:]
            def ratio(i):
                den=sum(x[i] for x in base)
                return sum(x[i] for x in now)*len(base)/(30*den) if den else None
            vol=sum(x[2] for x in now)
            buy=100*sum(x[3] for x in now)/vol if vol else None
            speed,volume=ratio(4),ratio(2)
            d.update(pressure=buy,speed=speed,volume=volume,phase='Watching')
            active=max(speed or 0,volume or 0)>=c['activity_multiple']
            if not shock:
                for s in (1,-1):
                    flow=buy is not None and (buy if s==1 else 100-buy)>=c['dominance_percent']
                    if s*a<=0 or not flow:
                        continue
                    if s*m>=c['expansion_90s'] or s*h>=c['expansion_5m']:
                        side,level=s,2
                    elif active and (s*a>=c['early_30s'] or s*m>=c['early_90s']):
                        side,level=s,1
        st=self.state
        if t-st['last']>900 or t<st['last']:
            st.update(side=0,level=0)
        if level:
            self.quiet=0
            self.streak=self.streak+side if self.streak*side>0 else side
            d['phase']='Checking movement'
            if level==3 or abs(self.streak)>=3:
                d['phase']=LABELS[level]+(' UP' if side>0 else ' DOWN')
                key=str(side)
                old,when=st['sent'].get(key,[0,0])
                if (side!=st['side'] or level>st['level']) and (level>old or t-when>=c['cooldown_minutes']*60):
                    d['event']=[level,side]
                    st['sent'][key]=[level,t]
                st.update(side=side,last=t,level=max(level,st['level'] if side==st['side'] else 0))
        else:
            self.streak=0
            self.quiet+=1
            if st['side'] and len(r)>=150:
                d['phase']='Monitoring previous move'
                if self.quiet>=120 and abs(a)<c['early_30s']/2:
                    d['event']=[0,st['side']]
                    st.update(side=0,level=0)
                    d['phase']='Activity easing'
        return d
