import time, threading
from datetime import datetime, timedelta
from brokers.upstox import Upstox
from core.universe import Universe
from core.timeframes import IST
from core import orderblock as ob
from core.sectors import SECTOR

NIFTY = 'NSE_INDEX|Nifty 50'

def to15(bars):
    """1-minute bars to completed 15-minute candles."""
    out = {}
    for t, o, h, l, c, v in bars:
        k = t - t % 900
        if k not in out: out[k] = [k, o, h, l, c, v]
        else:
            x = out[k]; x[2] = max(x[2], h); x[3] = min(x[3], l); x[4] = c; x[5] += v
    now = time.time()
    return [tuple(out[k]) for k in sorted(out) if k + 900 <= now]

class Scanner:
    def __init__(self):
        self.state = {'rows': [], 'msg': 'Paste your token, then tap Scan.', 'busy': False}
        self.lock = threading.Lock(); self.cache = {}

    def start(self, token, mode, risk):
        with self.lock:
            if self.state['busy']: return
            self.state = {'rows': [], 'msg': 'Loading stock list…', 'busy': True}
        threading.Thread(target=self.run, args=(token, mode, risk), daemon=True).start()

    def candles(self, api, key, mode):
        today = datetime.now(IST).date()
        k = (key, mode, today)
        if k not in self.cache:
            unit, n, days = ('minutes', 15, 40) if mode == 'intraday' else ('days', 1, 500)
            self.cache[k] = api.history(key, unit, n, today - timedelta(days=days), today - timedelta(days=1))
        return self.cache[k] + (to15(api.intraday(key)) if mode == 'intraday' else [])

    def measure(self, c, mode):
        """(relative volume, % change, above average price)"""
        day = lambda x: datetime.fromtimestamp(x[0], IST).date()
        if mode == 'intraday':
            today = day(c[-1]); now = [x for x in c if day(x) == today]
            old = {}
            for x in c:
                if day(x) != today: old.setdefault(day(x), []).append(x)
            base = [sum(x[5] for x in d[:len(now)]) for d in old.values()]
            prev = [x for x in c if day(x) != today][-1][4]
        else:
            now = c[-1:]; base = [x[5] for x in c[-21:-1]]; prev = c[-2][4]
        avg = sum(base) / len(base) if base else 0
        ref = now if mode == 'intraday' else c[-20:]
        vol = sum(x[5] for x in ref)
        vwap = sum((x[2] + x[3] + x[4]) / 3 * x[5] for x in ref) / vol if vol else c[-1][4]
        return (sum(x[5] for x in now) / avg if avg else 0, (c[-1][4] / prev - 1) * 100, c[-1][4] > vwap)

    def average(self, c, mode):
        """VWAP restarting each day (intraday) or 20-candle volume-weighted price (swing)."""
        out = []; pv = vol = 0; last = None
        for i, x in enumerate(c):
            if mode == 'intraday':
                d = datetime.fromtimestamp(x[0], IST).date()
                if d != last: pv = vol = 0; last = d
                pv += (x[2] + x[3] + x[4]) / 3 * x[5]; vol += x[5]
            else:
                w = c[max(0, i - 19):i + 1]
                pv = sum((y[2] + y[3] + y[4]) / 3 * y[5] for y in w); vol = sum(y[5] for y in w)
            out.append(round(pv / vol, 2) if vol else x[4])
        return out

    def average_price(self, c, n=20):
        x = c[-n:]; return sum(b[4] for b in x) / len(x)

    def summary(self, t):
        if not t: return None
        eq = peak = dd = 0
        for r in t: eq += r; peak = max(peak, eq); dd = max(dd, peak - eq)
        win = sum(r for r in t if r > 0); loss = -sum(r for r in t if r <= 0)
        return {'n': len(t), 'win': round(100 * sum(r > 0 for r in t) / len(t)), 'avg': round(sum(t) / len(t), 2),
                'pf': round(win / loss, 2) if loss else None}

    def run(self, token, mode, risk):
        try:
            api = Upstox(token, read_only=True)
            u = Universe.from_rows(api.instruments())
            index = self.measure(self.candles(api, NIFTY, mode), mode)[1]
            keys = u.fo_keys(); rows = []; failed = 0; sectors = {}; every = []; trades = []
            nifty_c = self.candles(api, NIFTY, mode); nifty_up = nifty_c[-1][4] > self.average_price(nifty_c)
            for n, key in enumerate(keys, 1):
                try:
                    c = self.candles(api, key, mode)
                    if len(c) <= 40: continue
                    s = u.stocks[key]; rvol, chg, above = self.measure(c, mode)
                    sectors.setdefault(SECTOR.get(s['symbol'], 'Other'), []).append(chg)
                    day = lambda x: datetime.fromtimestamp(x[0], IST).date()
                    today = [x for x in c if day(x) == day(c[-1])] if mode == 'intraday' else c[-30:]
                    base = c[-len(today) - 1][4] if len(c) > len(today) else today[0][1]
                    er = ob.efficiency(c)
                    every.append([s['symbol'], round(chg, 2), er < 0.25, [round((x[4] / base - 1) * 100, 2) for x in today]])
                    trades += ob.backtest(c, mode == 'intraday', day)
                    z = ob.find_zone(c)
                    if z:
                        p = ob.plan(c, z, risk); side = z['side']
                        d = c
                        if mode == 'intraday':
                            d = self.candles(api, key, 'swing')
                        checks = {'Market trend': nifty_up == (side > 0),
                            'Higher timeframe': (d[-1][4] > self.average_price(d, 20 if mode == 'intraday' else 50)) == (side > 0),
                            'Liquidity sweep': ob.swept(c, z), 'Price gap': ob.imbalance(c, z),
                            'Volume 1.5x': rvol >= 1.5, 'Right side of VWAP': above == (side > 0)}
                        passed = sum(checks.values())
                        p['checks'] = checks; p['grade'] = 'A' if passed >= 5 else 'B' if passed >= 3 else 'C'
                        rows.append(dict(p, symbol=s['symbol'], sector=SECTOR.get(s['symbol'], 'Other'),
                            side='BUY' if side > 0 else 'SELL', score=ob.heat(rvol, chg - index, above, side),
                            rvol=round(rvol, 1), change=round(chg, 2), price=c[-1][4], low=z['low'], high=z['high'],
                            lot=s['lot'], lotrisk=round(s['lot'] * abs(p['entry'] - p['stop'])),
                            liq=ob.liquidity(c), levels=ob.levels(c), choppy=er < 0.25, points=round(c[-1][4] - c[-1][4] / (1 + chg / 100), 2),
                            avg=self.average(c, mode)[-48:], times=[datetime.fromtimestamp(x[0], IST).strftime('%H:%M' if mode == 'intraday' else '%d %b') for x in c[-48:]],
                            bars=[x[1:5] for x in c[-48:]]))
                except Exception:
                    failed += 1
                    if api.access_blocked or api.health['state'] == 'offline': raise
                rows.sort(key=lambda r: (r['choppy'], r['grade'], -r['score']))
                for side in ('BUY', 'SELL'):
                    group = [r for r in rows if r['side'] == side]
                    for i, r in enumerate(group): r['rank'], r['of'] = i + 1, len(group)
                self.state.update(rows=rows, every=every, at=datetime.now(IST).strftime('%H:%M'), done=n / len(keys), test=self.summary(trades), sectors=sorted(([n_, round(sum(v) / len(v), 2), sum(x > 0 for x in v), len(v)] for n_, v in sectors.items()), key=lambda x: -x[1]), msg=f'Scanned {n}/{len(keys)}, skipped {failed}')
            self.state['msg'] = f"Done {datetime.now(IST):%H:%M}: {len(rows)} zones, skipped {failed}"
        except Exception as e:
            self.state['msg'] = str(e)
        finally:
            self.state['busy'] = False
