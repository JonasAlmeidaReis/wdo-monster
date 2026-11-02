from datetime import datetime, timedelta

import pytest

from wdo_monster.backtest import replay
from wdo_monster.models import D, SP, BacktestRequest, Contract, Settings, Signal, Tick
from wdo_monster.runner import Runner
from strategy_examples import SEEDS
from wdo_monster.strategies import atr_adx, ema, seed_code, seed_params


def bars(values):
    start = datetime(2026, 10, 30, 9, 0, tzinfo=SP)
    return [
        dict(
            time_msc=int((start + timedelta(minutes=i)).timestamp() * 1000),
            open=v,
            high=v + 0.2,
            low=v - 0.2,
            close=v,
            volume=10,
        )
        for i, v in enumerate(values)
    ]


SCENARIOS = [
    ("trend", [100 + i * 0.1 for i in range(60)] + [102, 107]),
    ("bands", [100 + (-1) ** i * 0.1 for i in range(60)] + [98, 100]),
    ("channel20", [100 + i * 0.1 for i in range(60)] + [108]),
    ("opening", [100 + i * 0.1 for i in range(15)] + [105]),
    ("cross", [100 + i * 0.1 for i in range(60)] + [100] * 8 + [120]),
    ("channel10", [100 + i * 0.1 for i in range(60)] + [108]),
]


@pytest.mark.parametrize("kind,values", SCENARIOS)
def test_each_seed_produces_buy_and_mirrored_sell(kind, values):
    seed = next(s for s in SEEDS if s[1] == kind)
    params = seed_params(seed).model_dump(mode="json")
    with Runner(seed_code(seed), params) as runner:
        result = runner.evaluate(dict(bars=bars(values)))
        assert result.side == "buy"
        assert result.stop_distance > 0
        assert result.target_distance == result.stop_distance * D(params["target_r"])
        assert result == Signal.model_validate(evaluate(seed, bars(values)))
        mirrored = runner.evaluate(dict(bars=bars([300 - v for v in values])))
        assert mirrored.side == "sell"


def test_opening_direction_already_filled_is_not_reused():
    result = evaluate(SEEDS[3], bars([100 + i * 0.1 for i in range(15)] + [105]), {"2026-10-30buy": True})
    assert result["side"] == "none"


def evaluate(seed, data, state=None):
    namespace = {}
    exec(seed_code(seed), namespace)
    return namespace["on_bar"](
        {"bars": data}, state if state is not None else {}, seed_params(seed).model_dump(mode="json")
    )


def test_stored_sources_are_distinct_and_independent_of_algorithm_parameter():
    sources = [seed_code(seed) for seed in SEEDS]
    assert len(set(sources)) == 6
    for source in sources:
        assert "from wdo_monster" not in source
        assert "builtin" not in source
        assert 'params["algorithm"]' not in source
        assert "def on_bar(context, state, params):" in source


@pytest.mark.parametrize("seed", SEEDS, ids=[s[1] for s in SEEDS])
def test_warmup_and_flat_market_do_not_trade(seed):
    for count in (0, 14, 59, 60):
        assert evaluate(seed, bars([100] * count))["side"] == "none"
    assert evaluate(seed, bars([100 + i * 0.1 for i in range(14)]))["side"] == "none"


def test_wilder_indicators_on_constant_and_directional_data():
    assert ema([], 20) == []
    assert ema([100] * 60, 20) == [100] * 60
    assert ema([100, 103], 2) == [100, 102]
    assert atr_adx(bars([100] * 60)) == pytest.approx((0.4, 0))
    assert atr_adx(bars(list(range(100, 128)))) == pytest.approx((1.2, 100))
    assert atr_adx(bars([100] * 14)) == (0, 0)


def test_reversion_requires_low_adx_and_reentry_inside_both_bands():
    trending = bars([100 + i * 0.1 for i in range(60)] + [102, 107])
    assert atr_adx(trending)[1] >= 20
    assert evaluate(SEEDS[1], trending)["side"] == "none"
    overshoot = bars([100 + (-1) ** i * 0.1 for i in range(60)] + [98, 103])
    assert atr_adx(overshoot)[1] < 20
    assert evaluate(SEEDS[1], overshoot)["side"] == "none"


def test_channels_exclude_signal_bar_and_require_strict_breakout():
    for seed in (SEEDS[2], SEEDS[5]):
        data = bars([100 + i * 0.1 for i in range(60)])
        data.append({**data[-1], "close": data[-1]["high"], "high": 999})
        assert evaluate(seed, data)["side"] == "none"
        data[-1]["close"] += 0.1
        assert evaluate(seed, data)["side"] == "buy"


def test_channel20_filters_range_but_channel10_does_not():
    data = bars([100 + (-1) ** i * 0.1 for i in range(60)] + [101])
    assert atr_adx(data)[1] < 20
    assert evaluate(SEEDS[2], data)["side"] == "none"
    assert evaluate(SEEDS[5], data)["side"] == "buy"


def test_opening_requires_complete_same_day_minute_range():
    data = bars([100 + i * 0.1 for i in range(15)] + [105])
    assert evaluate(SEEDS[3], data)["side"] == "buy"
    assert evaluate(SEEDS[3], data[:-1])["side"] == "none"
    assert evaluate(SEEDS[3], data[:7] + data[8:])["side"] == "none"
    duplicate = data[:7] + [data[6]] + data[8:]
    assert evaluate(SEEDS[3], duplicate)["side"] == "none"
    tomorrow = [{**b, "time_msc": b["time_msc"] + 86400000} for b in data]
    assert evaluate(SEEDS[3], data + tomorrow[-1:])["side"] == "none"
    assert evaluate(SEEDS[3], tomorrow, {"2026-10-30buy": True})["side"] == "buy"


def test_opening_does_not_consume_side_until_execution_and_ignores_overnight_gap():
    data = bars([100 + i * 0.1 for i in range(15)] + [105])
    state = {}
    result = evaluate(SEEDS[3], data, state)
    assert state == {}
    yesterday = [{**b, "time_msc": b["time_msc"] - 86400000, "close": 5000} for b in data]
    assert evaluate(SEEDS[3], yesterday + data) == result
    assert evaluate(SEEDS[3], data, {"2026-10-30buy": True})["side"] == "none"
    assert (
        evaluate(SEEDS[3], bars([300 - b["close"] for b in data]), {"2026-10-30buy": True})["side"] == "sell"
    )


@pytest.mark.parametrize("kind,values", SCENARIOS)
def test_each_stored_strategy_trades_through_tick_replay(kind, values):
    seed = next(s for s in SEEDS if s[1] == kind)
    start = datetime(2026, 10, 30, 9, tzinfo=SP)
    data = []

    def add_tick(dt, value):
        price = D(str(value))
        data.append(
            Tick(
                time_msc=int(dt.timestamp() * 1000),
                bid=price,
                ask=price + D("0.5"),
                last=price,
                volume=10,
                flags=8,
            )
        )

    for i, value in enumerate(values):
        for seconds, price in ((0, value), (10, value + 0.2), (20, value - 0.2), (30, value)):
            add_tick(start + timedelta(minutes=i * seed[2], seconds=seconds), price)
    boundary = start + timedelta(minutes=len(values) * seed[2])
    add_tick(boundary, values[-1])
    add_tick(boundary + timedelta(seconds=1), values[-1])
    add_tick(start.replace(hour=17), values[-1])
    strategy = dict(code=seed_code(seed), params=seed_params(seed).model_dump(mode="json"))
    request = BacktestRequest(
        strategy_id=1,
        symbol="WDOZ26",
        start=start,
        end=start.replace(hour=17, minute=1),
        capital="100000",
        slippage_ticks=0,
    )
    result = replay(
        data,
        strategy,
        request,
        Contract(symbol="WDOZ26", tick_size="0.5", tick_value="5"),
        Settings(calendar_valid_until=start.date()),
    )
    assert result["trades"]
    assert any(t["side"] == "buy" for t in result["trades"])
    assert all(datetime.fromisoformat(t["entry_time"]).second in (1, 10) for t in result["trades"])
