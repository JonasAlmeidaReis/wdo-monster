from datetime import datetime, timedelta

import pytest

from wdo_monster.backtest import replay
from wdo_monster.balanced import single_entry_code
from wdo_monster.models import D, SP, BacktestRequest, Contract, Settings, Tick
from wdo_monster.runner import Runner
from wdo_monster.strategies import seed_code, seed_params


SEED = ("Compressão e expansão M5", "compression", 5, "2", "2", 1, "1", "1.5")


def scenario(mirrored=False):
    start = datetime(2026, 10, 30, 9, tzinfo=SP)
    bars = [
        dict(
            time_msc=int((start + timedelta(minutes=i * 5)).timestamp() * 1000),
            open=100,
            high=100.2,
            low=99.8,
            close=100,
            volume=100,
        )
        for i in range(31)
    ]
    bars[-1].update(open=100, high=100.6, low=99.9, close=100.5, volume=200)
    if mirrored:
        for b in bars:
            b.update(open=300 - b["open"], close=300 - b["close"], high=300 - b["low"], low=300 - b["high"])
    return start, dict(bars=bars, day="2026-10-30")


@pytest.mark.parametrize("mirrored,side", [(False, "buy"), (True, "sell")])
def test_compression_snapshot_and_filled_side_limit(mirrored, side):
    _, context = scenario(mirrored)
    params = seed_params(SEED).model_dump(mode="json")
    with Runner(seed_code(SEED), params) as runner:
        signal = runner.evaluate(context)
        assert signal.side == side
        assert signal.target_distance == signal.stop_distance * D("1.5")
        assert runner.evaluate(context) == signal
        runner.filled(side, datetime(2026, 10, 30).date())
        assert runner.evaluate(context).side == "none"


@pytest.mark.parametrize(
    "problem", ["volume", "body", "compression", "shock", "gap", "warmup", "day", "hour"]
)
def test_compression_rejects_incomplete_or_unconfirmed_setups(problem):
    _, context = scenario()
    bars = context["bars"]
    if problem == "volume":
        bars[-1]["volume"] = 100
    elif problem == "body":
        bars[-1]["open"] = bars[-1]["close"]
    elif problem == "compression":
        bars[-2].update(high=105, low=95)
    elif problem == "shock":
        bars[-1]["high"] = 105
    elif problem == "gap":
        bars[-2]["time_msc"] -= 300_000
    elif problem == "warmup":
        context["bars"] = bars[-30:]
    elif problem == "day":
        context["day"] = "2026-10-31"
    elif problem == "hour":
        bars[-1]["time_msc"] = int(datetime(2026, 10, 30, 15, 25, tzinfo=SP).timestamp() * 1000)
    namespace = {}
    exec(seed_code(SEED), namespace)
    assert namespace["on_bar"](context, {}, seed_params(SEED).model_dump(mode="json"))["side"] == "none"


def test_single_entry_limit_is_consumed_only_after_a_fill():
    _, context = scenario()
    strategy = dict(code=seed_code(SEED), params=seed_params(SEED).model_dump(mode="json"))
    with Runner(single_entry_code(strategy), strategy["params"]) as runner:
        assert runner.evaluate(context).side == "buy"
        assert runner.evaluate(context).side == "buy"
        runner.filled("sell", datetime(2026, 10, 30).date())
        assert runner.evaluate(context).side == "none"


@pytest.mark.parametrize("mirrored", [False, True])
def test_new_strategy_executes_with_the_ordinary_tick_engine(mirrored):
    start, context = scenario(mirrored)
    data = []

    def tick(dt, price, volume):
        price = D(str(price))
        data.append(
            Tick(
                time_msc=int(dt.timestamp() * 1000),
                bid=price,
                ask=price + D(".5"),
                last=price,
                volume=volume,
                flags=8,
            )
        )

    for bar in context["bars"]:
        dt = datetime.fromtimestamp(bar["time_msc"] / 1000, SP)
        for seconds, key in ((0, "open"), (10, "high"), (20, "low"), (30, "close")):
            tick(dt + timedelta(seconds=seconds), bar[key], bar["volume"] // 4)
    boundary = start + timedelta(minutes=155)
    tick(boundary, context["bars"][-1]["close"], 10)
    tick(boundary + timedelta(seconds=1), context["bars"][-1]["close"], 10)
    tick(boundary + timedelta(seconds=2), 197 if mirrored else 103, 10)
    tick(start.replace(hour=17), 197 if mirrored else 103, 10)
    params = seed_params(SEED).model_dump(mode="json")
    result = replay(
        data,
        dict(code=seed_code(SEED), params=params),
        BacktestRequest(
            strategy_id=1,
            symbol="WDOX26",
            start=start,
            end=start.replace(hour=17, minute=5),
            capital=3000,
            slippage_ticks=0,
        ),
        Contract(symbol="WDOX26", tick_size=".5", tick_value=5),
        Settings(calendar_valid_until=start.date()),
    )
    assert len(result["trades"]) == 1 and result["profit"] > 0
    assert result["trades"][0]["entry_time"] == (boundary + timedelta(seconds=1)).isoformat()


@pytest.mark.parametrize("mirrored,side", [(False, "buy"), (True, "sell")])
def test_confirmed_channel_snapshot_keeps_its_dependency_and_side_cap(mirrored, side):
    seed = ("Rompimento seletivo", "confirmed_channel", 5, "2", "2", 1, "1.5", "2")
    start = datetime(2026, 10, 30, 9, tzinfo=SP)
    bars = [
        dict(
            time_msc=int((start + timedelta(minutes=i * 5)).timestamp() * 1000),
            open=100 + i * 0.1 - 0.05,
            high=100 + i * 0.1 + 0.2,
            low=100 + i * 0.1 - 0.2,
            close=100 + i * 0.1,
            volume=100,
        )
        for i in range(61)
    ]
    bars[-1].update(open=105.9, low=105.7, high=108.2, close=108, volume=200)
    if mirrored:
        for b in bars:
            b.update(open=300 - b["open"], close=300 - b["close"], high=300 - b["low"], low=300 - b["high"])
    context = dict(bars=bars, day="2026-10-30")
    params = seed_params(seed).model_dump(mode="json")
    code = seed_code(seed)
    assert "def channel20(" in code and "from wdo_monster" not in code
    with Runner(code, params) as runner:
        assert runner.evaluate(context).side == side
        bars[-1]["volume"] = 50
        assert runner.evaluate(context).side == "none"
        bars[-1]["volume"] = 200
        bars[-1]["open"] = bars[-1]["close"]
        assert runner.evaluate(context).side == "none"
        bars[-1]["open"] = 300 - 105.9 if mirrored else 105.9
        runner.filled(side, start.date())
        assert runner.evaluate(context).side == "none"
