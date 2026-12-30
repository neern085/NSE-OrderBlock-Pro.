"""Order block rules. Candle = (ts, open, high, low, close, volume), completed candles only."""
LOOK = 20

def zone_at(c, i):
    """Order block behind a breakout candle at i, or None. Uses only candles up to i."""
    _, o, h, l, cl, _ = c[i]; prior = c[i - LOOK:i]
    avg = sum(x[2] - x[3] for x in prior) / LOOK
    if h - l <= avg or abs(cl - o) < 0.5 * (h - l): return None
    if cl > o and cl > max(x[2] for x in prior): side = 1
    elif cl < o and cl < min(x[3] for x in prior): side = -1
    else: return None
    for j in range(i - 1, max(i - 6, -1), -1):
        if (c[j][4] - c[j][1]) * side < 0:
            return {'side': side, 'low': c[j][3], 'high': c[j][2], 'at': i, 'ob': j, 'atr': avg}
    return None

def broken(x, z):
    return x[4] < z['low'] if z['side'] > 0 else x[4] > z['high']

def find_zone(c):
    """Newest unbroken order block, or None."""
    for i in range(len(c) - 1, LOOK - 1, -1):
        z = zone_at(c, i)
        if z and not any(broken(x, z) for x in c[i + 1:]): return z
    return None

def swept(c, z):
    """Did the block candle or its neighbour take out an earlier 10-candle extreme?"""
    j = z['ob']; prior = c[max(0, j - 11):max(0, j - 1)]
    if not prior: return False
    near = c[max(0, j - 1):j + 1]
    return min(x[3] for x in near) < min(x[3] for x in prior) if z['side'] > 0 else max(x[2] for x in near) > max(x[2] for x in prior)

def imbalance(c, z):
    """Three-candle price gap left by the move away from the block."""
    for k in range(z['ob'] + 2, min(z['at'] + 2, len(c))):
        if (c[k][3] > c[k - 2][2]) if z['side'] > 0 else (c[k][2] < c[k - 2][3]): return True
    return False

def backtest(c, intraday, day, cost=0.001, hold=20):
    """Net result in R of each past retest. Entry at next open; stop first if both are hit."""
    out = []; i = LOOK; n = len(c)
    while i < n - 2:
        z = zone_at(c, i); i += 1
        if not z: continue
        side = z['side']; edge = z['high'] if side > 0 else z['low']
        for j in range(z['at'] + 1, min(z['at'] + 40, n - 1)):
            x = c[j]
            if broken(x, z): break
            if not ((x[3] <= edge if side > 0 else x[2] >= edge) and (x[4] - edge) * side > 0 and (x[4] - x[1]) * side > 0): continue
            entry = c[j + 1][1]
            stop = (z['low'] if side > 0 else z['high']) - side * 0.1 * z['atr']
            risk = (entry - stop) * side
            if risk <= 0 or (intraday and day(c[j + 1]) != day(x)): break
            target = entry + side * 2 * risk; exit_ = None
            for k in range(j + 1, min(j + 1 + (200 if intraday else hold), n)):
                y = c[k]
                if intraday and day(y) != day(x): exit_ = c[k - 1][4]
                elif (y[1] - stop) * side <= 0: exit_ = y[1]
                elif (y[3] <= stop if side > 0 else y[2] >= stop): exit_ = stop
                elif (y[2] >= target if side > 0 else y[3] <= target): exit_ = target
                elif k == j + hold and not intraday: exit_ = y[4]
                if exit_ is not None: break
            if exit_ is not None:
                out.append(((exit_ - entry) * side - cost * entry) / risk); i = k + 1
            break
    return out

def plan(c, z, risk):
    side = z['side']; _, o, h, l, close, _ = c[-1]
    edge = z['high'] if side > 0 else z['low']
    after = len(c) - 1 > z['at']
    touched = after and (l <= edge if side > 0 else h >= edge)
    rejected = touched and (close - edge) * side > 0 and (close - o) * side > 0
    status = 'SIGNAL' if rejected else 'IN ZONE' if touched else 'WAIT'
    entry = close if rejected else edge
    stop = (z['low'] if side > 0 else z['high']) - side * 0.1 * z['atr']
    dist = abs(entry - stop)
    return {'status': status, 'entry': round(entry, 2), 'stop': round(stop, 2),
            'target': round(entry + side * 2 * dist, 2), 'qty': int(risk // dist) if dist > 0 else 0}

def heat(rvol, rs, above, side):
    """0-100 score for the zone's side: volume 40, relative strength 40, average price 20."""
    return round(min(rvol / 3, 1) * 40 + max(0, min(rs * side / 3, 1)) * 40 + (20 if above == (side > 0) else 0))

def liquidity(c, span=2, keep=60):
    """Nearest swing high above and swing low below the last close (where stops tend to rest)."""
    c = c[-keep:]; last = c[-1][4]; highs = []; lows = []
    for i in range(span, len(c) - span):
        near = c[i - span:i + span + 1]
        if c[i][2] == max(x[2] for x in near) and c[i][2] > last: highs.append(c[i][2])
        if c[i][3] == min(x[3] for x in near) and c[i][3] < last: lows.append(c[i][3])
    return {'above': min(highs, default=None), 'below': max(lows, default=None)}

def levels(c, span=2, keep=80, n=3):
    """Swing levels nearest the last close: resistance above, support below."""
    c = c[-keep:]; last = c[-1][4]; hi = set(); lo = set()
    for i in range(span, len(c) - span):
        near = c[i - span:i + span + 1]
        if c[i][2] == max(x[2] for x in near) and c[i][2] > last: hi.add(c[i][2])
        if c[i][3] == min(x[3] for x in near) and c[i][3] < last: lo.add(c[i][3])
    return {'r': sorted(hi)[:n], 's': sorted(lo, reverse=True)[:n]}

def efficiency(c, n=20):
    """Net move / total movement of closes, 0 to 1. Low means choppy."""
    x = [b[4] for b in c[-n - 1:]]
    path = sum(abs(b - a) for a, b in zip(x, x[1:]))
    return abs(x[-1] - x[0]) / path if path else 0
