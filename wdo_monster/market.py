from decimal import ROUND_CEILING, ROUND_FLOOR

from .models import D, Contract, Limits, Signal, StrategyParams, Tick


class Bars:
    """Build only completed trade bars; never synthesize missing trades."""

    def __init__(self, minutes: int):
        self.period = minutes * 60_000
        self.current = None
        self.closed = []

    def push(self, tick: Tick):
        if tick.last <= 0 or not tick.flags & (8 | 16 | 32 | 64):
            return False
        stamp = tick.time_msc // self.period * self.period
        price = float(tick.last)
        if self.current and stamp < self.current["time_msc"]:
            raise ValueError("Ticks fora de ordem")
        changed = bool(self.current and stamp != self.current["time_msc"])
        if changed:
            self.closed.append(self.current)
            self.closed = self.closed[-1000:]
            self.current = None
        if self.current is None:
            self.current = dict(
                time_msc=stamp,
                open=price,
                high=price,
                low=price,
                close=price,
                volume=float(tick.volume_real or tick.volume),
            )
        else:
            self.current["high"] = max(self.current["high"], price)
            self.current["low"] = min(self.current["low"], price)
            self.current["close"] = price
            self.current["volume"] += float(tick.volume_real or tick.volume)
        return changed


def prices(signal: Signal, entry: D, contract: Contract):
    distance = max(signal.stop_distance, contract.tick_size * 2, contract.stops_distance)
    distance = (distance / contract.tick_size).to_integral_value(rounding=ROUND_CEILING) * contract.tick_size
    target = max(signal.target_distance, contract.tick_size * 2, contract.stops_distance)
    target = (target / contract.tick_size).to_integral_value(rounding=ROUND_CEILING) * contract.tick_size
    sign = 1 if signal.side == "buy" else -1
    # Round away from the entry to preserve the promised minimum distance.
    sl_round = ROUND_FLOOR if sign == 1 else ROUND_CEILING
    tp_round = ROUND_CEILING if sign == 1 else ROUND_FLOOR
    stop = ((entry - sign * distance) / contract.tick_size).to_integral_value(rounding=sl_round)
    take = ((entry + sign * target) / contract.tick_size).to_integral_value(rounding=tp_round)
    return stop * contract.tick_size, take * contract.tick_size


def size(
    e0: D,
    equity: D,
    strategy_pnl: D,
    params: StrategyParams,
    limits: Limits,
    contract: Contract,
    entry: D,
    stop: D,
):
    budget = min(
        e0 * params.risk_pct / 100,
        equity - e0 * (1 - limits.daily_pct / 100),
        e0 * params.daily_pct / 100 + strategy_pnl,
    )
    loss = abs(entry - stop) * contract.point_value
    if loss <= 0 or budget <= 0:
        return D(0)
    cap = min(D(params.max_contracts), D(limits.max_contracts), contract.volume_max)
    volume = min(budget / loss, cap)
    volume = (volume / contract.volume_step).to_integral_value(rounding=ROUND_FLOOR) * contract.volume_step
    return volume if volume >= contract.volume_min else D(0)


def risk_hits(e0: D, equity: D, strategy_pnl: D, params: StrategyParams, limits: Limits):
    return (equity <= e0 * (1 - limits.daily_pct / 100), strategy_pnl <= -e0 * params.daily_pct / 100)
