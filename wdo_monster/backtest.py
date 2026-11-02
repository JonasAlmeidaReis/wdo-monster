from datetime import datetime

from .market import Bars, prices, risk_hits, size
from .models import D, BacktestRequest, Contract, Settings, StrategyParams
from .runner import Runner


def replay(
    ticks, strategy, request: BacktestRequest, contract: Contract, settings: Settings, runner_factory=Runner
):
    params = StrategyParams.model_validate(strategy["params"])
    bars = Bars(params.timeframe)
    balance, peak, drawdown = request.capital, request.capital, D(0)
    day, e0, day_pnl = None, balance, D(0)
    global_block, strategy_block = False, False
    position = None
    trades, days = [], {}
    previous_tick = None
    count, invalid, gaps, eligible, rejected_volume = 0, 0, 0, 0, 0
    signals, rejected_budget, rejected_spread = 0, 0, 0
    pending = None
    split = request.start + (request.end - request.start) * (1 - request.validation_fraction)

    def close(tick, reason):
        nonlocal balance, position, day_pnl
        sign = 1 if position["side"] == "buy" else -1
        quote = tick.bid if sign == 1 else tick.ask
        exit_price = quote - sign * request.slippage_ticks * contract.tick_size
        profit = (exit_price - position["entry"]) * sign * position["volume"] * contract.point_value
        balance += profit
        day_pnl += profit
        # Trades spanning the split belong to neither independent sample.
        segment = "validation" if datetime.fromisoformat(position["entry_time"]) >= split else "development"
        if segment == "development" and tick.dt >= split:
            segment = "boundary"
        trades.append(
            dict(
                **position,
                exit=exit_price,
                profit=profit,
                reason=reason,
                exit_time=tick.dt.isoformat(),
                segment=segment,
            )
        )
        position = None

    with runner_factory(strategy["code"], strategy["params"]) as runner:
        for tick in ticks:
            count += 1
            if previous_tick and tick.time_msc < previous_tick.time_msc:
                raise ValueError("Ticks fora de ordem")
            dt = tick.dt
            if day != dt.date():
                if position:
                    raise ValueError("Sessão anterior sem tick de saída: backtest incompleto")
                day, e0, day_pnl = dt.date(), balance, D(0)
                global_block, strategy_block, pending = False, False, None
                days[day.isoformat()] = str(e0)
            session = settings.session(day)
            closed_bar = bars.push(tick)
            valid = tick.bid > 0 and tick.ask >= tick.bid
            if not valid:
                invalid += 1
                pending = None
                previous_tick = tick
                continue
            if previous_tick and session and session[0] <= dt.time() < session[2]:
                if tick.time_msc - previous_tick.time_msc > 60_000:
                    gaps += 1
            if position:
                sign = 1 if position["side"] == "buy" else -1
                mark = tick.bid if sign == 1 else tick.ask
                unrealized = (mark - position["entry"]) * sign * position["volume"] * contract.point_value
                g, s = risk_hits(e0, balance + unrealized, day_pnl + unrealized, params, settings.limits)
                global_block |= g
                strategy_block |= s
                if g or s:
                    close(tick, "global_limit" if g else "strategy_limit")
                elif not session or dt.time() >= session[2]:
                    close(tick, "session_end")
                elif mark <= position["stop"] if sign == 1 else mark >= position["stop"]:
                    close(tick, "stop")
                elif mark >= position["target"] if sign == 1 else mark <= position["target"]:
                    close(tick, "target")
            g, s = risk_hits(e0, balance, day_pnl, params, settings.limits)
            global_block |= g
            strategy_block |= s
            in_window = bool(session and session[0] <= dt.time() < session[1])
            if pending and not position and in_window and not global_block and not strategy_block:
                if tick.time_msc > pending[1]:
                    signal = pending[0]
                    sign = 1 if signal.side == "buy" else -1
                    spread_ok = tick.ask - tick.bid <= contract.tick_size * settings.limits.max_spread_ticks
                    if spread_ok:
                        entry = (
                            tick.ask if sign == 1 else tick.bid
                        ) + sign * request.slippage_ticks * contract.tick_size
                        stop, target = prices(signal, entry, contract)
                        volume = size(e0, balance, day_pnl, params, settings.limits, contract, entry, stop)
                        available = tick.volume_real or D(tick.volume)
                        if volume and available >= volume:
                            position = dict(
                                side=signal.side,
                                entry=entry,
                                stop=stop,
                                target=target,
                                volume=volume,
                                entry_time=dt.isoformat(),
                            )
                            runner.filled(signal.side, day)
                        elif volume:
                            rejected_volume += 1
                        else:
                            rejected_budget += 1
                    else:
                        rejected_spread += 1
                    pending = None
            if closed_bar and not position and in_window and not global_block and not strategy_block:
                eligible += 1
                signal = runner.evaluate(dict(bars=bars.closed, equity=str(balance), day=day.isoformat()))
                if signal.side != "none":
                    signals += 1
                    pending = (signal, tick.time_msc)
            equity = balance
            if position:
                sign = 1 if position["side"] == "buy" else -1
                equity += (
                    ((tick.bid if sign == 1 else tick.ask) - position["entry"])
                    * sign
                    * position["volume"]
                    * contract.point_value
                )
            peak = max(peak, equity)
            drawdown = max(drawdown, peak - equity)
            previous_tick = tick
    if position:
        raise ValueError("Período termina com posição aberta; inclua ticks de encerramento da sessão")
    if not count or not eligible:
        raise ValueError("Sem dados suficientes: confira calendário, período e aquecimento dos indicadores")
    profits = [t["profit"] for t in trades]
    segments = {}
    for label in ("development", "validation", "boundary"):
        part = [t["profit"] for t in trades if t["segment"] == label]
        segments[label] = dict(trades=len(part), profit=str(sum(part, D(0))))
    return dict(
        trades=trades,
        tick_count=count,
        signal_evaluations=eligible,
        initial_capital=request.capital,
        final_capital=balance,
        profit=balance - request.capital,
        max_drawdown=drawdown,
        win_rate=sum(p > 0 for p in profits) / len(profits) if profits else 0,
        expectancy=sum(profits, D(0)) / len(profits) if profits else D(0),
        exposure_seconds=sum(
            (datetime.fromisoformat(t["exit_time"]) - datetime.fromisoformat(t["entry_time"])).total_seconds()
            for t in trades
        ),
        quality=dict(
            invalid_quotes=invalid,
            gaps_over_60s=gaps,
            rejected_volume=rejected_volume,
            signals=signals,
            rejected_budget=rejected_budget,
            rejected_spread=rejected_spread,
            coverage="Feed MT5; não representa fila ou todos os eventos da bolsa",
        ),
        segments=segments,
        split_at=split.isoformat(),
        daily_capital=days,
        costs="Não considerados",
        slippage_ticks=request.slippage_ticks,
    )
