"""Timeframes from 1 minute to 1 month, and candle aggregation.

A candle is a tuple (ts, open, high, low, close, volume); ts is the opening time in epoch seconds.
Intraday candles are anchored at the 09:15 IST session open, like the exchange charts: a 1h candle
runs 09:15 to 10:15 and the last candle of the day is shorter. Weekly candles are Monday to Friday and
monthly candles are calendar months, both built from daily candles.
Only completed candles are returned: a candle is complete when its closing time has passed.
"""
from datetime import datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))
OPEN_MIN = 9 * 60 + 15          # 09:15
SESSION_MIN = 375               # 09:15 to 15:30
IST_OFFSET = 19800

# label -> minutes for intraday, or 'D' / 'W' / 'M'
TIMEFRAMES = {'1m': 1, '3m': 3, '5m': 5, '10m': 10, '15m': 15, '30m': 30, '1h': 60, '2h': 120, '4h': 240,
              '1D': 'D', '1W': 'W', '1M': 'M'}
ORDER = list(TIMEFRAMES)
# Which stored candle series each timeframe is built from. F&O stocks keep 1m candles; other cash stocks 15m.
BASE_MINUTES = {'m1': 1, 'm15': 15, 'm30': 30}


def base_for(label, tier):
    unit = TIMEFRAMES[label]
    if unit in ('D', 'W', 'M'): return 'd1'
    if unit >= 30: return 'm30'
    if tier == 'fo': return 'm1'
    if unit == 15: return 'm15'
    raise ValueError(f'{label} is scanned for F&O stocks only')


def parse_list(text, allowed=ORDER):
    labels = [x.strip() for x in str(text).split(',') if x.strip()]
    bad = [x for x in labels if x not in allowed]
    if bad or not labels: raise ValueError('Timeframes: choose from ' + ', '.join(allowed))
    return sorted(set(labels), key=ORDER.index)


def session_day(ts):
    """Epoch seconds of 00:00 IST of the candle's day."""
    return (ts + IST_OFFSET) // 86400 * 86400 - IST_OFFSET


def bucket_start(ts, minutes):
    """Opening time of the `minutes` candle that contains a candle opening at ts (None outside the session)."""
    day = session_day(ts)
    offset = (ts - day) // 60 - OPEN_MIN
    if not 0 <= offset < SESSION_MIN: return None
    return day + (OPEN_MIN + offset // minutes * minutes) * 60


def bucket_end(start, minutes):
    day = session_day(start)
    return min(start + minutes * 60, day + (OPEN_MIN + SESSION_MIN) * 60)


def _merge(rows):
    return (rows[0][0], rows[0][1], max(r[2] for r in rows), min(r[3] for r in rows), rows[-1][4], sum(r[5] for r in rows))


def aggregate_minutes(bars, minutes, now):
    """Completed `minutes` candles from finer candles, plus the candles of the still-open candle."""
    out = []; group = []; start = None
    for b in bars:
        s = bucket_start(b[0], minutes)
        if s is None: continue
        if s != start:
            if group: out.append((start,) + _merge(group)[1:])
            group = []; start = s
        group.append(b)
    if group and bucket_end(start, minutes) <= now:
        out.append((start,) + _merge(group)[1:]); group = []
    return out, group


def week_key(ts):
    d = datetime.fromtimestamp(ts, IST).date()
    monday = d - timedelta(days=d.weekday())
    return monday


def week_closed(monday, now):
    close = datetime(monday.year, monday.month, monday.day, 15, 30, tzinfo=IST) + timedelta(days=4)
    return now >= close.timestamp()


def month_key(ts):
    d = datetime.fromtimestamp(ts, IST)
    return (d.year, d.month)


def month_closed(key, now):
    y, m = key
    nxt = datetime(y + (m == 12), m % 12 + 1, 1, tzinfo=IST)
    return now >= (nxt - timedelta(hours=8, minutes=30)).timestamp()   # 15:30 on the last calendar day


def aggregate_days(bars, unit, now):
    """Completed weekly ('W') or monthly ('M') candles from daily candles."""
    key_of, closed = (week_key, week_closed) if unit == 'W' else (month_key, month_closed)
    out = []; group = []; key = None
    for b in bars:
        k = key_of(b[0])
        if k != key:
            if group: out.append(_merge(group))
            group = []; key = k
        group.append(b)
    if group and closed(key, now): out.append(_merge(group)); group = []
    return out, group


def build(base_bars, base, label, now):
    """Completed candles of timeframe `label` from a stored base series, plus the open candle's parts."""
    unit = TIMEFRAMES[label]
    if unit == 'D': return list(base_bars), []
    if unit in ('W', 'M'): return aggregate_days(base_bars, unit, now)
    if BASE_MINUTES[base] == unit:
        done = [b for b in base_bars if bucket_end(b[0], unit) <= now]
        return done, base_bars[len(done):]
    return aggregate_minutes(base_bars, unit, now)


def market_open(now):
    d = datetime.fromtimestamp(now, IST)
    minute = d.hour * 60 + d.minute
    return d.weekday() < 5 and OPEN_MIN <= minute < OPEN_MIN + SESSION_MIN


def iso(ts):
    return datetime.fromtimestamp(ts, IST).isoformat()
