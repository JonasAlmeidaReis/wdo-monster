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


ALGORITHMS = {f.__name__: f for f in (trend, bands, channel20, opening, cross, channel10)}

ALGORITHM_DESCRIPTIONS = {
    "trend": "M5: retorno do fechamento pela EMA20 a favor da EMA20/50; stop 1,5 ATR14 e alvo 2R.",
    "bands": "M5: retorno às bandas de Bollinger (20, 2) com ADX14 < 20; stop 1,5 ATR14 e alvo 1,5R.",
    "channel20": "M5: fechamento rompe os 20 candles anteriores com ADX14 >= 20; stop 1,5 ATR14 e alvo 2R.",
    "opening": "M1: rompe a faixa completa 09:00–09:14, uma entrada executada por lado/dia; stop ATR14 e alvo 2R.",
    "cross": "M1: cruzamento EMA9/21 com fechamento confirmado pela EMA50; stop ATR14 e alvo 1,5R.",
    "channel10": "M1: fechamento rompe os 10 candles anteriores, sem filtro ADX; stop ATR14 e alvo 1,5R.",
}


def seed_code(seed):
    """Snapshot the algorithm and indicators so the version hash binds all its logic."""
    algorithm = ALGORITHMS[seed[1]]
    imports = (
        "import math\nfrom datetime import datetime\nfrom decimal import Decimal as D\n"
        "from statistics import pstdev\nfrom zoneinfo import ZoneInfo\n\n"
        'SP = ZoneInfo("America/Sao_Paulo")\n\n'
    )
    helpers = "\n\n".join(inspect.getsource(f) for f in (ema, atr_adx, atr_signal))
    callback = inspect.getsource(algorithm).replace(f"def {algorithm.__name__}(", "def on_bar(", 1)
    return imports + helpers + "\n\n" + callback


SEEDS = [
    ("Conservadora — tendência", "trend", 5, "0.15", "0.75", 1, "1.5", "2"),
    ("Moderada — reversão", "bands", 5, "0.25", "1", 1, "1.5", "1.5"),
    ("Moderada — rompimento", "channel20", 5, "0.35", "1.25", 2, "1.5", "2"),
    ("Agressiva — abertura", "opening", 1, "0.50", "1.50", 2, "1", "2"),
    ("Agressiva — cruzamento", "cross", 1, "0.65", "2", 3, "1", "1.5"),
    ("Muito agressiva — rompimento", "channel10", 1, "0.90", "2.50", 4, "1", "1.5"),
]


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
