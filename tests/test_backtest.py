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
    settings = Settings(calendar_valid_until=start.date())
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
