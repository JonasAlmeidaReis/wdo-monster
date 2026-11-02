"""Self-contained research versions; original strategy snapshots stay unchanged."""

import inspect
from datetime import datetime

from .models import SP
from .strategies import atr_adx, atr_signal, ema


def filtered_signal(context, state, params, raw_signal, kind, strict):
    bars = context["bars"]
    if not bars:
        return {"side": "none"}
    current = datetime.fromtimestamp(bars[-1]["time_msc"] / 1000, SP)
    day = current.date().isoformat()
    # shortcut: windows use bar start; pass tick time in context for exact execution cutoffs.
    minute = current.hour * 60 + current.minute
    end = 11 * 60 if kind == "opening" else 15 * 60 + 30
    if day != context["day"] or not 9 * 60 + 30 <= minute < end:
        return {"side": "none"}
    signal = raw_signal(context, state, params)
    side = signal["side"]
    if side == "none" or state.get(day + side):
        return {"side": "none"}
    data = bars
    if kind == "opening":
        data = [b for b in bars if datetime.fromtimestamp(b["time_msc"] / 1000, SP).date() == current.date()]
    if len(data) < 30:
        return {"side": "none"}
    atr, adx = atr_adx(data)
    if atr <= 0:
        return {"side": "none"}
    closes = [b["close"] for b in data]
    fast = ema(closes, 9 if kind == "opening" else 20)
    slow = ema(closes, 21 if kind == "opening" else 50)
    buy = side == "buy"
    candle = data[-1]
    if (buy and candle["close"] <= candle["open"]) or (not buy and candle["close"] >= candle["open"]):
        return {"side": "none"}
    slope = slow[-1] - slow[-4]
    if kind == "bands":
        if adx >= (15 if strict else 20) or abs(slope) > atr * (0.25 if strict else 0.5):
            return {"side": "none"}
    else:
        if adx < (25 if strict else 20):
            return {"side": "none"}
        if (buy and not (fast[-1] > slow[-1] and slope > 0)) or (
            not buy and not (fast[-1] < slow[-1] and slope < 0)
        ):
            return {"side": "none"}
        if strict and (
            (buy and candle["close"] <= data[-2]["high"]) or (not buy and candle["close"] >= data[-2]["low"])
        ):
            return {"side": "none"}
    return signal


def balanced_code(strategy, strict=False):
    original = strategy["code"].replace("def on_bar(", "def raw_signal(", 1)
    helper = inspect.getsource(filtered_signal)
    callback = (
        "def on_bar(context, state, params):\n"
        f"    return filtered_signal(context, state, params, raw_signal, {strategy['params']['algorithm']!r}, {strict!r})\n"
    )
    return original + "\n\n" + helper + "\n\n" + callback


def single_entry_code(strategy):
    original = strategy["code"].replace("def on_bar(", "def limited_signal(", 1)
    callback = """def on_bar(context, state, params):
    day = context["day"]
    if state.get(day + "buy") or state.get(day + "sell"):
        return {"side": "none"}
    return limited_signal(context, state, params)
"""
    return original + "\n\n" + callback


def retest_signal(context, state, params, kind, seed_signal):
    bars = context["bars"]
    if len(bars) < 30:
        return {"side": "none"}
    previous, current = bars[-2:]
    if kind == "opening":
        signal = seed_signal(context, state, params)
        if signal["side"] == "none":
            return signal
        day = datetime.fromtimestamp(current["time_msc"] / 1000, SP).date()
        window = [
            b
            for b in bars
            if (
                (dt := datetime.fromtimestamp(b["time_msc"] / 1000, SP)).date() == day
                and dt.hour == 9
                and dt.minute < 15
            )
        ]
        if signal["side"] == "buy":
            level = max(b["high"] for b in window)
            confirmed = previous["low"] <= level < previous["close"] and current["close"] > previous["high"]
        else:
            level = min(b["low"] for b in window)
            confirmed = previous["high"] >= level > previous["close"] and current["close"] < previous["low"]
        return signal if confirmed else {"side": "none"}
    if len(bars) < 60:
        return {"side": "none"}
    side = "none"
    if kind == "channel10":
        window = bars[-12:-2]
        high, low = max(b["high"] for b in window), min(b["low"] for b in window)
        if previous["high"] > high >= previous["close"] and current["close"] < previous["low"]:
            side = "sell"
        elif previous["low"] < low <= previous["close"] and current["close"] > previous["high"]:
            side = "buy"
    else:
        closes = [b["close"] for b in bars]
        middle, slow = ema(closes, 21 if kind == "cross" else 20), ema(closes, 50)
        if (
            middle[-1] > slow[-1]
            and previous["low"] <= middle[-2] < previous["close"]
            and current["close"] > previous["high"]
        ):
            side = "buy"
        elif (
            middle[-1] < slow[-1]
            and previous["high"] >= middle[-2] > previous["close"]
            and current["close"] < previous["low"]
        ):
            side = "sell"
    return atr_signal(side, atr_adx(bars)[0], params)


def retest_code(strategy):
    kind = strategy["params"]["algorithm"]
    original = strategy["code"].replace("def on_bar(", "def seed_signal(", 1)
    raw = (
        "def raw_signal(context, state, params):\n"
        f"    return retest_signal(context, state, params, {kind!r}, seed_signal)\n"
    )
    regime = "bands" if kind == "channel10" else kind
    callback = (
        "def on_bar(context, state, params):\n"
        f"    return filtered_signal(context, state, params, raw_signal, {regime!r}, False)\n"
    )
    return "\n\n".join(
        (original, inspect.getsource(retest_signal), inspect.getsource(filtered_signal), raw, callback)
    )
