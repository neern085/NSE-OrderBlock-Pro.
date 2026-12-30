"""Upstox REST gateway. Secrets never leave the server. Reads are retried; an order is never replayed.

Request budget: Upstox allows 50 requests a second, 500 a minute and 2,000 per 30 minutes for standard
APIs. The budget below keeps the app under the minute and 30-minute limits and makes background work wait.
"""
import json, os, time, threading, hashlib, gzip
from collections import deque
from urllib.request import Request
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, quote
from datetime import datetime, timedelta, date
from core.timeframes import IST
from .errors import http_error
from .transport import HttpTransport, USER_AGENT

API = 'https://api.upstox.com'
ORDER_HOST = 'https://api-hft.upstox.com'
INSTRUMENTS_URL = 'https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz'


class GatewayError(RuntimeError):
    def __init__(self, message, details=None): super().__init__(message); self.details = details or {}


class Budget:
    """Sliding-window request counter shared by every gateway of the app."""
    def __init__(self, per_minute=400, per_30min=1800, clock=time.monotonic, sleep=time.sleep):
        self.per_minute = per_minute; self.per_30min = per_30min; self.clock = clock; self.sleep = sleep
        self.times = deque(); self.lock = threading.Lock()

    def _trim(self, now):
        while self.times and now - self.times[0] > 1800: self.times.popleft()

    def wait_time(self, reserve=0):
        """Seconds until one more request fits. `reserve` keeps that many requests free for the user."""
        now = self.clock(); self._trim(now)
        limit30 = self.per_30min - reserve
        limit1 = self.per_minute - min(reserve, self.per_minute // 4)
        if limit30 <= 0 or limit1 <= 0: return 60.0
        wait = 0.0
        if len(self.times) >= limit30:
            wait = self.times[len(self.times) - limit30] + 1800 - now
        recent = [t for t in self.times if now - t < 60]
        if len(recent) >= limit1:
            wait = max(wait, recent[len(recent) - limit1] + 60 - now)
        return max(0.0, wait)

    def take(self, reserve=0, block=True):
        while True:
            with self.lock:
                wait = self.wait_time(reserve)
                if wait <= 0:
                    self.times.append(self.clock()); return True
            if not block: return False
            self.sleep(min(wait, 5.0))

    def usage(self):
        with self.lock:
            now = self.clock(); self._trim(now)
            return {'last_minute': sum(1 for t in self.times if now - t < 60), 'per_minute': self.per_minute,
                    'last_30min': len(self.times), 'per_30min': self.per_30min}


def candle(row):
    """Upstox candle row -> (ts, open, high, low, close, volume)."""
    ts = int(datetime.fromisoformat(row[0]).timestamp())
    o, h, l, c = (float(x) for x in row[1:5])
    if not (l > 0 and h >= max(o, c, l) and l <= min(o, c)): raise ValueError('Invalid OHLC from Upstox')
    return (ts, o, h, l, c, float(row[5] or 0))


class Upstox:
    def __init__(self, token=None, transport=None, read_only=False, budget=None):
        self.read_only = read_only
        self.token = token if token is not None else os.getenv('UPSTOX_ACCESS_TOKEN', '')
        self.transport = transport or HttpTransport(); self.budget = budget or Budget()
        self.lock = threading.RLock(); self.last = 0
        self.health = {'state': 'not connected', 'last_success': None, 'error': None}
        self.access_blocked = False

    def request(self, path, params=None, body=None, host=API, method=None, reserve=0, raw_query=None):
        write = body is not None or method not in (None, 'GET')
        order = write
        if write and self.read_only: raise GatewayError('The market-data connection is read-only')
        if self.access_blocked: raise GatewayError(self.health.get('error') or 'API access blocked', self.health.get('details'))
        query = raw_query if raw_query is not None else urlencode(params or {})
        url = host + path + ('?' + query if query else '')
        if not self.token: raise GatewayError('Configure UPSTOX_ANALYTICS_TOKEN or UPSTOX_ACCESS_TOKEN in .env')
        for attempt in range(4 if not write else 1):
            self.budget.take(reserve=0 if order else reserve)
            with self.lock:
                time.sleep(max(0, 0.11 - (time.monotonic() - self.last)))   # at most about 9 requests a second
                self.last = time.monotonic()
            headers = {'Authorization': 'Bearer ' + self.token, 'Accept': 'application/json', 'Content-Type': 'application/json', 'User-Agent': USER_AGENT}
            if path == '/v3/user/get-funds-and-margin': headers['Api-Version'] = '3.0'
            req = Request(url, data=json.dumps(body).encode() if body is not None else None, headers=headers, method=method)
            try:
                with self.transport(req, timeout=25) as response: payload = json.load(response)
                if payload.get('status') != 'success': raise GatewayError('Upstox reported a non-success response')
                self.health = {'state': 'healthy', 'last_success': datetime.now(IST).isoformat(), 'error': None}
                return payload.get('data')
            except HTTPError as exc:
                code = exc.code
                message, details = http_error(exc, (self.token,))
                self.access_blocked = bool(details.get('blocked'))
                retryable = not write and not self.access_blocked and (code == 429 or code >= 500 or details.get('code') == '1015')
                details.update(operation='order' if write else 'read', retryable=retryable, unknown_order=write and code >= 500 and not self.access_blocked, endpoint=path, at=datetime.now(IST).isoformat())
                if details['unknown_order']: message += ' Order outcome UNKNOWN; check the order book at the broker before retrying.'
                self.health.update(state='blocked' if self.access_blocked else 'degraded', error=message, details=details)
                if retryable and attempt < 3:
                    try: delay = min(30, float(exc.headers.get('Retry-After', 2 ** attempt)))
                    except (ValueError, TypeError): delay = 2 ** attempt
                    exc.close(); time.sleep(delay); continue
                exc.close()
                raise GatewayError(message, details) from None
            except (json.JSONDecodeError, GatewayError):
                self.health.update(state='degraded', error='Invalid or unsuccessful Upstox response')
                message = 'Invalid or unsuccessful Upstox response' if not write else 'Invalid order response; outcome UNKNOWN. Check the order book at the broker.'
                raise GatewayError(message, {'operation': 'order' if write else 'read', 'retryable': not write, 'unknown_order': write}) from None
            except (URLError, TimeoutError, OSError):
                self.health.update(state='offline', error='Network request failed')
                if not write and attempt < 3: time.sleep(2 ** attempt); continue
                if not write: raise GatewayError('Market data unavailable after network retries.', {'operation': 'read', 'retryable': True, 'unknown_order': False}) from None
                raise GatewayError('Network failure; the order outcome is UNKNOWN. Check the order book at the broker before retrying.', {'operation': 'order', 'retryable': False, 'unknown_order': True}) from None
        raise GatewayError('Retry budget exhausted')

    # ---- market data ----
    def instruments(self):
        """Today's NSE instruments list (no token needed)."""
        req = Request(INSTRUMENTS_URL, headers={'User-Agent': USER_AGENT, 'Accept': '*/*'})
        try:
            with self.transport(req, timeout=60) as response: raw = response.read()
        except (HTTPError, URLError, TimeoutError, OSError):
            raise GatewayError('Could not download the NSE instruments list from Upstox') from None
        try:
            if raw[:2] == b'\x1f\x8b': raw = gzip.decompress(raw)
            rows = json.loads(raw)
        except (OSError, ValueError): raise GatewayError('The NSE instruments list could not be read') from None
        if not isinstance(rows, list): raise GatewayError('The NSE instruments list has an unexpected format')
        return rows

    SPAN = {'minutes_fine': 27, 'minutes': 85, 'hours': 85, 'days': 3600}

    def history(self, key, unit, interval, start, end, reserve=0):
        """Completed candles of past days, oldest first. unit: minutes / hours / days / weeks / months."""
        start = date.fromisoformat(start) if isinstance(start, str) else start
        end = date.fromisoformat(end) if isinstance(end, str) else end
        if end < start: return []
        span = self.SPAN['minutes_fine' if unit == 'minutes' and interval <= 15 else unit] if unit in ('minutes', 'hours', 'days') else 100000
        out = {}; cursor = start
        while cursor <= end:
            stop = min(cursor + timedelta(days=span), end)
            data = self.request(f'/v3/historical-candle/{quote(key, safe="")}/{unit}/{interval}/{stop}/{cursor}', reserve=reserve)
            for row in (data or {}).get('candles', []):
                b = candle(row); out[b[0]] = b
            cursor = stop + timedelta(days=1)
        return [out[t] for t in sorted(out)]

    def intraday(self, key, interval=1, reserve=0):
        """Today's candles so far, including the one still forming, oldest first."""
        data = self.request(f'/v3/historical-candle/intraday/{quote(key, safe="")}/minutes/{interval}', reserve=reserve)
        return sorted(candle(r) for r in (data or {}).get('candles', []))

    def ohlc(self, keys, interval='I1', reserve=0):
        """Batched OHLC quotes. Returns {instrument_key: {'ltp', 'prev': candle or None, 'live': candle or None}}."""
        data = self.request('/v3/market-quote/ohlc', {'instrument_key': ','.join(keys), 'interval': interval}, reserve=reserve) or {}
        out = {}
        for r in data.values():
            def bar(x):
                try:
                    if not x or not x.get('ts'): return None
                    o, h, l, c = float(x['open']), float(x['high']), float(x['low']), float(x['close'])
                    if not (l > 0 and h >= max(o, c) and l <= min(o, c)): return None
                    return (int(x['ts']) // 1000, o, h, l, c, float(x.get('volume') or 0))
                except (KeyError, TypeError, ValueError): return None
            token = r.get('instrument_token')
            if token: out[token] = {'ltp': r.get('last_price'), 'prev': bar(r.get('prev_ohlc')), 'live': bar(r.get('live_ohlc'))}
        return out

    def feed_url(self):
        """One-time WebSocket address for the Market Data Feed V3 (one request)."""
        data = self.request('/v3/feed/market-data-feed/authorize') or {}
        url = data.get('authorized_redirect_uri') or data.get('authorizedRedirectUri')
        if not url: raise GatewayError('Upstox did not return a market-feed address')
        return url

    def quotes(self, keys):
        """Full quotes: last price, best bid and ask, volume, open interest, previous close."""
        data = self.request('/v2/market-quote/quotes', {'instrument_key': ','.join(keys)}) or {}
        out = {}
        for r in data.values():
            depth = r.get('depth') or {}; buy = depth.get('buy') or []; sell = depth.get('sell') or []
            ltp = r.get('last_price') or 0; change = r.get('net_change'); ohlc = r.get('ohlc') or {}
            try: ltt = int(r.get('last_trade_time')) / 1000 if r.get('last_trade_time') else None
            except (TypeError, ValueError): ltt = None
            out[r.get('instrument_token', '')] = {'ltp': ltp, 'volume': r.get('volume') or 0, 'oi': r.get('oi') or 0,
                                                  'bid': buy[0].get('price') if buy else None, 'ask': sell[0].get('price') if sell else None,
                                                  'previous_close': round(ltp - change, 2) if ltp and change is not None else ohlc.get('close'), 'change': change,
                                                  'day': {k: ohlc.get(k) for k in ('open', 'high', 'low')}, 'ltt': ltt}
        return out

    def chain(self, underlying_key, expiry):
        """Option chain of one stock and expiry: {instrument_key: ltp, bid, ask, volume, oi, delta, iv}."""
        rows = self.request('/v2/option/chain', {'instrument_key': underlying_key, 'expiry_date': expiry}) or []
        out = {}
        for r in rows:
            for name in ('call_options', 'put_options'):
                c = r.get(name) or {}
                if not c.get('instrument_key'): continue
                m = c.get('market_data') or {}; g = c.get('option_greeks') or {}
                out[c['instrument_key']] = {'ltp': m.get('ltp'), 'bid': m.get('bid_price'), 'ask': m.get('ask_price'), 'volume': m.get('volume'),
                                            'oi': m.get('oi'), 'delta': g.get('delta'), 'iv': g.get('iv'), 'strike': r.get('strike_price')}
        return out

    # ---- account ----
    def funds(self):
        data = self.request('/v3/user/get-funds-and-margin')
        try: value = float(data['available_to_trade']['cash_available_to_trade']['total'])
        except (KeyError, TypeError, ValueError): raise GatewayError('Upstox did not return the cash available to trade') from None
        return {'cash': max(0.0, value), 'asof': datetime.now(IST).isoformat()}

    def order_book(self): return self.request('/v2/order/retrieve-all') or []
    def positions(self): return self.request('/v2/portfolio/short-term-positions') or []
    def holdings(self): return self.request('/v2/portfolio/long-term-holdings') or []

    def gtt_orders(self, gtt_order_id=None):
        return self.request('/v3/order/gtt', {'gtt_order_id': gtt_order_id} if gtt_order_id else None) or []

    # ---- orders (Live only) ----
    def _live(self):
        if self.read_only: raise GatewayError('The Analytics token cannot place orders. Connect Upstox or set UPSTOX_ACCESS_TOKEN.')
        if os.getenv('ENABLE_LIVE_ORDERS', 'false').lower() != 'true': raise GatewayError('Live orders are disabled. Set ENABLE_LIVE_ORDERS=true in .env and restart.')

    def place_order(self, key, side, quantity, product, order_type, price=0, tag=''):
        """MARKET or LIMIT day order. product: I (intraday) or D (delivery / carry forward)."""
        self._live()
        if order_type not in ('MARKET', 'LIMIT') or side not in ('BUY', 'SELL') or product not in ('I', 'D'): raise GatewayError('Invalid order request')
        body = {'quantity': int(quantity), 'product': product, 'validity': 'DAY', 'price': float(price) if order_type == 'LIMIT' else 0,
                'tag': 'sk' + hashlib.sha256(tag.encode()).hexdigest()[:18], 'instrument_token': key, 'order_type': order_type,
                'transaction_type': side, 'disclosed_quantity': 0, 'trigger_price': 0, 'is_amo': False, 'slice': False, 'market_protection': -1}
        return self.request('/v3/order/place', body=body, host=ORDER_HOST)

    def cancel_order(self, order_id):
        self._live()
        return self.request('/v3/order/cancel', {'order_id': order_id}, host=ORDER_HOST, method='DELETE')

    def place_gtt(self, key, side, quantity, product, rules):
        """GTT order. rules: list of dict(strategy, trigger_type, trigger_price[, trailing_gap]); ENTRY is required."""
        self._live()
        body = {'type': 'MULTIPLE' if len(rules) > 1 else 'SINGLE', 'quantity': int(quantity), 'product': product, 'rules': rules,
                'instrument_token': key, 'transaction_type': side}
        return self.request('/v3/order/gtt/place', body=body)

    def cancel_gtt(self, gtt_order_id):
        self._live()
        return self.request('/v3/order/gtt/cancel', body={'gtt_order_id': gtt_order_id}, method='DELETE')
