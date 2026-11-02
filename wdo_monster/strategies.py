"""Initial strategies and the complete source stored for each version."""

import inspect
import math
from datetime import datetime
from statistics import pstdev

from .models import D, SP, StrategyParams


def ema(values, period):
    if not values:
        return []
    result = [values[0]]
    alpha = 2 / (period + 1)
    for value in values[1:]:
        result.append(alpha * value + (1 - alpha) * result[-1])
    return result


def atr_adx(bars, period=14):
    """Wilder ATR and ADX, including the first smoothed directional index."""
    tr, plus, minus = [], [], []
    for prev, bar in zip(bars, bars[1:]):
        tr.append(
            max(bar["high"] - bar["low"], abs(bar["high"] - prev["close"]), abs(bar["low"] - prev["close"]))
        )
        up, down = bar["high"] - prev["high"], prev["low"] - bar["low"]
        plus.append(up if up > down and up > 0 else 0)
        minus.append(down if down > up and down > 0 else 0)
    if len(tr) < period:
        return 0, 0
    a, p, m = sum(tr[:period]) / period, sum(plus[:period]) / period, sum(minus[:period]) / period
    dxs = [100 * abs(p - m) / (p + m) if p + m else 0]
    for i in range(period, len(tr)):
        a = (a * (period - 1) + tr[i]) / period
        p = (p * (period - 1) + plus[i]) / period
        m = (m * (period - 1) + minus[i]) / period
        dxs.append(100 * abs(p - m) / (p + m) if p + m else 0)
    if len(dxs) < period:
        return a, 0
    adx = sum(dxs[:period]) / period
    for dx in dxs[period:]:
        adx = (adx * (period - 1) + dx) / period
    return a, adx


def atr_signal(side, atr, params):
    if side == "none" or atr <= 0 or not math.isfinite(atr):
        return {"side": "none"}
    distance = D(str(atr)) * D(str(params["stop_atr"]))
    return dict(
        side=side, stop_distance=str(distance), target_distance=str(distance * D(str(params["target_r"])))
    )


def trend(context, state, params):
    """M5: pullback across EMA20 in the direction of EMA20/EMA50."""
    bars = context["bars"]
    if len(bars) < 60:
        return {"side": "none"}
    closes = [b["close"] for b in bars]
    e20, e50 = ema(closes, 20), ema(closes, 50)
    side = "none"
    if e20[-1] > e50[-1] and closes[-2] <= e20[-2] and closes[-1] > e20[-1]:
        side = "buy"
    elif e20[-1] < e50[-1] and closes[-2] >= e20[-2] and closes[-1] < e20[-1]:
        side = "sell"
    return atr_signal(side, atr_adx(bars)[0], params)


def bands(context, state, params):
    """M5: reentry into Bollinger bands (20, 2) only with ADX14 < 20."""
    bars = context["bars"]
    if len(bars) < 60:
        return {"side": "none"}
    atr, adx = atr_adx(bars)
    if adx >= 20:
        return {"side": "none"}
    closes = [b["close"] for b in bars]
    now, prev = closes[-20:], closes[-21:-1]
    lo, hi = sum(now) / 20 - 2 * pstdev(now), sum(now) / 20 + 2 * pstdev(now)
    plo, phi = sum(prev) / 20 - 2 * pstdev(prev), sum(prev) / 20 + 2 * pstdev(prev)
    side = "none"
    if closes[-2] < plo and lo <= closes[-1] <= hi:
        side = "buy"
    elif closes[-2] > phi and lo <= closes[-1] <= hi:
        side = "sell"
    return atr_signal(side, atr, params)


def channel20(context, state, params):
    """M5: close beyond the preceding 20 bars with ADX14 >= 20."""
    bars = context["bars"]
    if len(bars) < 60:
        return {"side": "none"}
    atr, adx = atr_adx(bars)
    if adx < 20:
        return {"side": "none"}
    window = bars[-21:-1]
    side = "none"
    if bars[-1]["close"] > max(b["high"] for b in window):
        side = "buy"
    elif bars[-1]["close"] < min(b["low"] for b in window):
        side = "sell"
    return atr_signal(side, atr, params)


def opening(context, state, params):
    """M1: break the complete 09:00-09:14 range, once per filled side/day."""
    bars = context["bars"]
    if not bars:
        return {"side": "none"}
    current = datetime.fromtimestamp(bars[-1]["time_msc"] / 1000, SP)
    today = [b for b in bars if datetime.fromtimestamp(b["time_msc"] / 1000, SP).date() == current.date()]
    window = [
        b
        for b in today
        if (dt := datetime.fromtimestamp(b["time_msc"] / 1000, SP)).hour == 9 and dt.minute < 15
    ]
    expected = [
        int(current.replace(hour=9, minute=i, second=0, microsecond=0).timestamp() * 1000) for i in range(15)
    ]
    if [b["time_msc"] for b in window] != expected or current.hour * 60 + current.minute < 555:
        return {"side": "none"}
    day, side = current.date().isoformat(), "none"
    if bars[-1]["close"] > max(b["high"] for b in window) and not state.get(day + "buy"):
        side = "buy"
    elif bars[-1]["close"] < min(b["low"] for b in window) and not state.get(day + "sell"):
        side = "sell"
    return atr_signal(side, atr_adx(today)[0], params)


def cross(context, state, params):
    """M1: EMA9/EMA21 cross confirmed by the close relative to EMA50."""
    bars = context["bars"]
    if len(bars) < 60:
        return {"side": "none"}
    closes = [b["close"] for b in bars]
    e9, e21, e50 = ema(closes, 9), ema(closes, 21), ema(closes, 50)
    side = "none"
    if e9[-2] <= e21[-2] and e9[-1] > e21[-1] and closes[-1] > e50[-1]:
        side = "buy"
    elif e9[-2] >= e21[-2] and e9[-1] < e21[-1] and closes[-1] < e50[-1]:
        side = "sell"
    return atr_signal(side, atr_adx(bars)[0], params)


def channel10(context, state, params):
    """M1: close beyond the preceding 10 bars without a trend filter."""
    bars = context["bars"]
    if len(bars) < 60:
        return {"side": "none"}
    window = bars[-11:-1]
    side = "none"
    if bars[-1]["close"] > max(b["high"] for b in window):
        side = "buy"
    elif bars[-1]["close"] < min(b["low"] for b in window):
        side = "sell"
    return atr_signal(side, atr_adx(bars)[0], params)


def compression(context, state, params):
    """M5: a directional, high-volume close breaks a compressed six-bar range."""
    bars = context["bars"]
    if not bars:
        return {"side": "none"}
    current = datetime.fromtimestamp(bars[-1]["time_msc"] / 1000, SP)
    day = current.date().isoformat()
    minute = current.hour * 60 + current.minute + params["timeframe"]
    if day != context["day"] or not 10 * 60 <= minute < 15 * 60 + 30:
        return {"side": "none"}
    today = [b for b in bars if datetime.fromtimestamp(b["time_msc"] / 1000, SP).date() == current.date()]
    if len(today) < 31:
        return {"side": "none"}
    previous, bar = today[:-1], today[-1]
    window = previous[-6:]
    stamps = [b["time_msc"] for b in window] + [bar["time_msc"]]
    if any(b - a != params["timeframe"] * 60_000 for a, b in zip(stamps, stamps[1:])):
        return {"side": "none"}
    atr = atr_adx(previous)[0]
    high, low = max(b["high"] for b in window), min(b["low"] for b in window)
    width = bar["high"] - bar["low"]
    average_volume = sum(b["volume"] for b in previous[-20:]) / 20
    if (
        atr <= 0
        or high - low > 2 * atr
        or width <= 0
        or width > 2.5 * atr
        or abs(bar["close"] - bar["open"]) < width * 0.5
        or average_volume <= 0
        or bar["volume"] < average_volume * 1.25
    ):
        return {"side": "none"}
    slow = ema([b["close"] for b in today], 50)
    side = "none"
    if bar["close"] > high and bar["close"] > bar["open"] and slow[-1] > slow[-4]:
        side = "buy"
    elif bar["close"] < low and bar["close"] < bar["open"] and slow[-1] < slow[-4]:
        side = "sell"
    if state.get(day + side):
        return {"side": "none"}
    return atr_signal(side, atr, params)


def confirmed_channel(context, state, params):
    """M5: ADX-filtered 20-bar breakout with volume/body confirmation and a daily side cap."""
    bars = context["bars"]
    if len(bars) < 60:
        return {"side": "none"}
    current = datetime.fromtimestamp(bars[-1]["time_msc"] / 1000, SP)
    day = current.date().isoformat()
    minute = current.hour * 60 + current.minute + params["timeframe"]
    if day != context["day"] or not 10 * 60 <= minute < 16 * 60:
        return {"side": "none"}
    signal = channel20(context, state, params)
    if signal["side"] == "none" or state.get(day + signal["side"]):
        return {"side": "none"}
    bar = bars[-1]
    width = bar["high"] - bar["low"]
    average_volume = sum(b["volume"] for b in bars[-21:-1]) / 20
    if (
        width <= 0
        or abs(bar["close"] - bar["open"]) < width * 0.5
        or average_volume <= 0
        or bar["volume"] < average_volume
    ):
        return {"side": "none"}
    if (signal["side"] == "buy" and bar["close"] <= bar["open"]) or (
        signal["side"] == "sell" and bar["close"] >= bar["open"]
    ):
        return {"side": "none"}
    return signal


ALGORITHMS = {
    f.__name__: f
    for f in (trend, bands, channel20, opening, cross, channel10, compression, confirmed_channel)
}

def seed_code(seed):
    """Snapshot the algorithm and indicators so the version hash binds all its logic."""
    algorithm = ALGORITHMS[seed[1]]
    imports = (
        "import math\nfrom datetime import datetime\nfrom decimal import Decimal as D\n"
        "from statistics import pstdev\nfrom zoneinfo import ZoneInfo\n\n"
        'SP = ZoneInfo("America/Sao_Paulo")\n\n'
    )
    functions = (ema, atr_adx, atr_signal) + ((channel20,) if seed[1] == "confirmed_channel" else ())
    helpers = "\n\n".join(inspect.getsource(f) for f in functions)
    callback = inspect.getsource(algorithm).replace(f"def {algorithm.__name__}(", "def on_bar(", 1)
    return imports + helpers + "\n\n" + callback


def seed_params(seed):
    _, algorithm, timeframe, risk, daily, contracts, stop, target = seed
    return StrategyParams(
        algorithm=algorithm,
        timeframe=timeframe,
        risk_pct=risk,
        daily_pct=daily,
        max_contracts=contracts,
        stop_atr=stop,
        target_r=target,
    )
