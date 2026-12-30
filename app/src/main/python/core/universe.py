"""NSE stock universe from the Upstox instruments file.

Cash tier : every NSE_EQ instrument of the chosen series (default EQ).
F&O tier  : cash stocks that are the underlying of NSE_FO stock contracts. Their option and futures
            contracts are kept for the strike picker.
"""
from datetime import datetime, date
from .timeframes import IST


class Universe:
    def __init__(self):
        self.stocks = {}      # instrument_key -> dict(key, symbol, name, tick, fo, lot)
        self.by_symbol = {}
        self.contracts = {}   # underlying key -> list of dict(key, symbol, type, strike, expiry, lot, tick)
        self.loaded_on = None

    @classmethod
    def from_rows(cls, rows, series=('EQ',), today=None):
        u = cls(); today = today or datetime.now(IST).date()
        series = set(series)
        for r in rows:
            if r.get('segment') == 'NSE_EQ' and r.get('instrument_type') in series and r.get('instrument_key') and r.get('trading_symbol'):
                tick = float(r.get('tick_size') or 5) / 100
                u.stocks[r['instrument_key']] = {'key': r['instrument_key'], 'symbol': r['trading_symbol'], 'name': r.get('name') or r['trading_symbol'],
                                                 'tick': tick if tick > 0 else 0.05, 'fo': False, 'lot': 1}
        for r in rows:
            if r.get('segment') != 'NSE_FO' or r.get('underlying_type') != 'EQUITY' or r.get('instrument_type') not in ('CE', 'PE', 'FUT'): continue
            under = r.get('underlying_key'); stock = u.stocks.get(under)
            if stock is None: continue
            try:
                expiry = datetime.fromtimestamp(float(r['expiry']) / 1000, IST).date()
                lot = int(r['lot_size']); strike = float(r.get('strike_price') or 0)
            except (KeyError, TypeError, ValueError): continue
            if expiry < today or lot <= 0: continue
            stock['fo'] = True; stock['lot'] = lot
            u.contracts.setdefault(under, []).append({'key': r['instrument_key'], 'symbol': r.get('trading_symbol', ''), 'type': r['instrument_type'],
                                                      'strike': strike, 'expiry': expiry.isoformat(), 'lot': lot, 'tick': float(r.get('tick_size') or 5) / 100})
        u.by_symbol = {s['symbol']: s for s in u.stocks.values()}
        u.loaded_on = today.isoformat()
        return u

    def to_json(self):
        return {'loaded_on': self.loaded_on, 'stocks': list(self.stocks.values()), 'contracts': self.contracts}

    @classmethod
    def from_json(cls, data):
        u = cls(); u.loaded_on = data.get('loaded_on')
        u.stocks = {s['key']: s for s in data.get('stocks', [])}
        u.contracts = data.get('contracts', {})
        u.by_symbol = {s['symbol']: s for s in u.stocks.values()}
        return u

    def tier(self, key):
        return 'fo' if self.stocks[key]['fo'] else 'cash'

    def fo_keys(self):
        return sorted((k for k, s in self.stocks.items() if s['fo']), key=lambda k: self.stocks[k]['symbol'])

    def cash_keys(self):
        return sorted((k for k, s in self.stocks.items() if not s['fo']), key=lambda k: self.stocks[k]['symbol'])

    def find(self, text):
        """A stock by trading symbol or instrument key."""
        text = str(text or '').strip()
        return self.stocks.get(text) or self.by_symbol.get(text.upper())

    def option_pick(self, key, spot, bullish, itm=1, min_days=2, today=None, width=2):
        """Stock option choice for a signal: CE for bullish, PE for bearish, nearest expiry at least
        `min_days` away, `itm` strikes in the money. Returns (picked, neighbours) or (None, [])."""
        today = today or datetime.now(IST).date()
        leg = 'CE' if bullish else 'PE'
        rows = [c for c in self.contracts.get(key, []) if c['type'] == leg and (date.fromisoformat(c['expiry']) - today).days >= min_days]
        if not rows or not spot or spot <= 0: return None, []
        expiry = min(c['expiry'] for c in rows)
        rows = sorted((c for c in rows if c['expiry'] == expiry), key=lambda c: c['strike'])
        atm = min(range(len(rows)), key=lambda i: abs(rows[i]['strike'] - spot))
        i = atm - itm if bullish else atm + itm
        i = max(0, min(len(rows) - 1, i))
        near = rows[max(0, i - width):i + width + 1]
        return rows[i], near

    def future(self, key, min_days=0, today=None):
        today = today or datetime.now(IST).date()
        rows = [c for c in self.contracts.get(key, []) if c['type'] == 'FUT' and (date.fromisoformat(c['expiry']) - today).days >= min_days]
        return min(rows, key=lambda c: c['expiry']) if rows else None
