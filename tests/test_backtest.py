from datetime import datetime, timedelta

import pytest

from wdo_monster.backtest import replay
from wdo_monster.models import D, SP, BacktestRequest, Contract, Settings, StrategyParams, Tick


CODE = """def on_bar(context,state,params):
    if not state.get('entered'):
        state['entered'] = True
        return {'side':'buy','stop_distance':'1','target_distance':'1'}
    return {'side':'none'}
"""


def setup():
    start = datetime(2026, 10, 30, 9, 15, tzinfo=SP)
    request = BacktestRequest(
        strategy_id=1, symbol="WDOZ26", start=start, end=start + timedelta(hours=8), slippage_ticks=0
    )
    contract = Contract(symbol="WDOZ26", tick_size="0.5", tick_value="5")
    settings = Settings(calendar_valid_until=start.date(), limits={"max_contracts": 1})
    strategy = dict(code=CODE, params=StrategyParams(timeframe=1, risk_pct="1").model_dump(mode="json"))
    return start, request, contract, settings, strategy


def ticks(start, quotes):
    return [
        Tick(
            time_msc=int((start + timedelta(seconds=s)).timestamp() * 1000),
            bid=str(b),
            ask=str(D(str(b)) + D("0.5")),
            last=str(b),
            volume=10,
            flags=8,
        )
        for s, b in quotes
    ]


def test_pending_strategy_runs_normally_no_fees_and_no_lookahead():
    start, request, contract, settings, strategy = setup()
    data = ticks(start, [(0, 5000), (60, 5000), (61, 5000), (62, 5002), (120, 5002)])
    result = replay(data, strategy, request, contract, settings)
    assert result["profit"] == D(15)
    assert len(result["trades"]) == 1
    assert result["trades"][0]["entry_time"] == (start + timedelta(seconds=61)).isoformat()
    assert result["costs"] == "Não considerados"
    assert replay(data, strategy, request, contract, settings) == result


def test_tick_volume_is_not_assumed_unlimited():
    start, request, contract, settings, strategy = setup()
    data = ticks(start, [(0, 5000), (60, 5000), (61, 5000), (120, 5002)])
    data[2].volume = 0
    result = replay(data, strategy, request, contract, settings)
    assert result["trades"] == []
    assert result["quality"]["rejected_volume"] == 1


@pytest.mark.parametrize("quantity", [2, 4])
def test_replay_uses_configured_quantity_for_legacy_strategies(quantity):
    start, request, contract, settings, strategy = setup()
    settings.limits.max_contracts = quantity
    strategy["params"]["max_contracts"] = 1
    data = ticks(start, [(0, 5000), (60, 5000), (61, 5000), (62, 5002), (120, 5002)])
    result = replay(data, strategy, request, contract, settings)
    assert len(result["trades"]) == 1
    assert result["trades"][0]["volume"] == quantity
    assert result["profit"] == D(15) * quantity


def test_end_with_open_position_is_incomplete():
    start, request, contract, settings, strategy = setup()
    with pytest.raises(ValueError, match="posição aberta"):
        replay(ticks(start, [(0, 5000), (60, 5000), (61, 5000)]), strategy, request, contract, settings)


def test_session_closes_open_position():
    start, request, contract, settings, strategy = setup()
    result = replay(
        ticks(start, [(0, 5000), (60, 5000), (61, 5000), (27900, 5000)]),
        strategy,
        request,
        contract,
        settings,
    )
    assert result["trades"][0]["reason"] == "session_end"


def test_missing_data_fails_instead_of_approving_empty_replay():
    _, request, contract, settings, strategy = setup()
    with pytest.raises(ValueError, match="suficientes"):
        replay([], strategy, request, contract, settings)


def test_zero_profit_explains_insufficient_budget():
    start, request, contract, settings, strategy = setup()
    request.capital = D(100)
    result = replay(ticks(start, [(0, 5000), (60, 5000), (61, 5000)]), strategy, request, contract, settings)
    assert result["profit"] == 0
    assert result["quality"]["signals"] == 1
    assert result["quality"]["rejected_budget"] == 1


def test_spread_rejection_is_reported():
    start, request, contract, settings, strategy = setup()
    data = ticks(start, [(0, 5000), (60, 5000), (61, 5000)])
    data[-1].ask = D(5002)
    result = replay(data, strategy, request, contract, settings)
    assert result["trades"] == []
    assert result["quality"]["rejected_spread"] == 1


@pytest.mark.parametrize("side,exit_bid,profit", [("buy", 5003, 15), ("sell", 4996, 25)])
def test_both_sides_pay_spread_and_slippage(side, exit_bid, profit):
    start, request, contract, settings, strategy = setup()
    strategy["code"] = CODE.replace("'buy'", repr(side))
    request.slippage_ticks = D(1)
    data = ticks(start, [(0, 5000), (60, 5000), (61, 5000), (62, exit_bid)])
    result = replay(data, strategy, request, contract, settings)
    assert result["profit"] == D(profit)
    trade = result["trades"][0]
    sign = 1 if side == "buy" else -1
    assert trade["profit"] == (trade["exit"] - trade["entry"]) * sign * contract.point_value


def test_trade_spanning_split_does_not_contaminate_either_sample():
    start, request, contract, settings, strategy = setup()
    request.end = start + timedelta(seconds=100)
    request.validation_fraction = 0.3
    result = replay(
        ticks(start, [(0, 5000), (60, 5000), (61, 5000), (80, 5002)]), strategy, request, contract, settings
    )
    assert result["segments"]["development"]["trades"] == 0
    assert result["segments"]["boundary"]["trades"] == 1
    assert D(result["segments"]["boundary"]["profit"]) == 15
    assert result["segments"]["validation"]["trades"] == 0


def test_strategy_state_survives_day_change():
    start, request, contract, settings, strategy = setup()
    start -= timedelta(days=1)
    request.start, request.end = start, start + timedelta(days=2)
    data = ticks(start, [(0, 5000), (60, 5000), (61, 5000), (62, 5002)])
    data += ticks(start + timedelta(days=1), [(0, 5000), (60, 5000), (61, 5000), (62, 5002)])
    result = replay(data, strategy, request, contract, settings)
    assert len(result["trades"]) == 1
    assert len(result["daily_capital"]) == 2
