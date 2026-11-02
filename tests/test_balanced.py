from datetime import datetime, timedelta

import pytest

from wdo_monster.balanced import balanced_code, retest_code
from wdo_monster.models import SP, Signal
from wdo_monster.runner import Runner
from strategy_examples import SEEDS
from wdo_monster.strategies import ema, seed_code, seed_params


def scenario(strict=False, mirrored=False):
    seed = SEEDS[2]
    strategy = dict(code=seed_code(seed), params=seed_params(seed).model_dump(mode="json"))
    namespace = {}
    code = balanced_code(strategy, strict)
    exec(code, namespace)
    start = datetime(2026, 10, 30, 9, tzinfo=SP)
    values = [100 + i * 0.1 for i in range(60)] + [108]
    if mirrored:
        values = [300 - value for value in values]
    bars = [
        dict(
            time_msc=int((start + timedelta(minutes=i)).timestamp() * 1000),
            open=v - (0.1 if not mirrored else -0.1),
            high=v + 0.2,
            low=v - 0.2,
            close=v,
            volume=10,
        )
        for i, v in enumerate(values)
    ]
    return namespace, code, strategy["params"], dict(bars=bars, day="2026-10-30")


@pytest.mark.parametrize("strict", [False, True])
@pytest.mark.parametrize("mirrored,side", [(False, "buy"), (True, "sell")])
def test_balanced_breakout_runs_in_the_ordinary_runner(strict, mirrored, side):
    namespace, code, params, context = scenario(strict, mirrored)
    state = {}
    result = Signal.model_validate(namespace["on_bar"](context, state, params))
    assert result.side == side
    assert state == {}  # A rejected execution must not consume the day's opportunity.
    with Runner(code, params) as runner:
        assert runner.evaluate(context) == result
        runner.filled(side, datetime(2026, 10, 30).date())
        assert runner.evaluate(context).side == "none"


def test_stale_day_late_session_and_weak_trend_are_rejected():
    namespace, _, params, context = scenario()
    callback = namespace["on_bar"]
    assert callback({**context, "day": "2026-10-31"}, {}, params)["side"] == "none"
    context["bars"][-1]["time_msc"] += 6 * 3_600_000
    assert callback(context, {}, params)["side"] == "none"
    namespace, _, params, context = scenario()
    namespace["atr_adx"] = lambda bars: (1, 10)
    assert namespace["on_bar"](context, {}, params)["side"] == "none"


@pytest.mark.parametrize("strict,adx,side", [(False, 18, "buy"), (True, 18, "none"), (True, 10, "buy")])
def test_reversion_only_accepts_a_flat_low_adx_regime(strict, adx, side):
    _, _, _, context = scenario()
    strategy = dict(code=seed_code(SEEDS[1]), params=seed_params(SEEDS[1]).model_dump(mode="json"))
    namespace = {}
    exec(balanced_code(strategy, strict), namespace)
    namespace["raw_signal"] = lambda *args: {"side": "buy", "stop_distance": "1", "target_distance": "1"}
    namespace["atr_adx"] = lambda bars: (1, adx)
    namespace["ema"] = lambda values, period: [100] * len(values)
    assert namespace["on_bar"](context, {}, strategy["params"])["side"] == side
    namespace["ema"] = lambda values, period: list(range(len(values)))
    assert namespace["on_bar"](context, {}, strategy["params"])["side"] == "none"


def test_opening_regime_excludes_previous_day():
    _, _, _, context = scenario()
    today = context["bars"][:31]
    yesterday = [{**b, "time_msc": b["time_msc"] - 86_400_000, "close": 9000} for b in today]
    context["bars"] = yesterday + today
    strategy = dict(code=seed_code(SEEDS[3]), params=seed_params(SEEDS[3]).model_dump(mode="json"))
    namespace = {}
    exec(balanced_code(strategy), namespace)
    namespace["raw_signal"] = lambda *args: {"side": "buy", "stop_distance": "1", "target_distance": "2"}
    observed = []
    namespace["atr_adx"] = lambda bars: (observed.append(len(bars)) or 1, 30)
    assert namespace["on_bar"](context, {}, strategy["params"])["side"] == "buy"
    assert observed == [31]


@pytest.mark.parametrize("seed", SEEDS)
def test_all_research_snapshots_are_independent_and_keep_warmup(seed):
    strategy = dict(code=seed_code(seed), params=seed_params(seed).model_dump(mode="json"))
    code = balanced_code(strategy)
    namespace = {}
    exec(code, namespace)
    assert "from wdo_monster" not in code
    assert namespace["on_bar"]({"bars": [], "day": "2026-10-30"}, {}, strategy["params"]) == {"side": "none"}
    assert code != balanced_code(strategy, True)


@pytest.mark.parametrize("kind", ["trend", "cross", "channel10"])
@pytest.mark.parametrize("mirrored", [False, True])
def test_retest_and_failed_breakout_have_symmetric_confirmed_entries(kind, mirrored):
    _, _, _, context = scenario()
    bars = context["bars"]
    if kind == "channel10":
        for b in bars:
            b.update(open=100, high=100.2, low=99.8, close=100)
        bars[-2].update(open=100, high=102, low=99.9, close=100.1)
        bars[-1].update(open=100.1, high=100.1, low=99.4, close=99.5)
        expected = "sell"
    else:
        level = ema([b["close"] for b in bars[:-2]], 21 if kind == "cross" else 20)[-1]
        bars[-2].update(open=level, low=level - 0.2, high=level + 0.3, close=level + 0.1)
        bars[-1].update(open=level + 0.1, low=level, high=level + 1.2, close=level + 1)
        expected = "buy"
    if mirrored:
        for b in bars:
            b.update(open=300 - b["open"], close=300 - b["close"], high=300 - b["low"], low=300 - b["high"])
        expected = "buy" if expected == "sell" else "sell"
    seed = next(seed for seed in SEEDS if seed[1] == kind)
    strategy = dict(code=seed_code(seed), params=seed_params(seed).model_dump(mode="json"))
    code = retest_code(strategy)
    namespace = {}
    exec(code, namespace)
    with Runner(code, strategy["params"]) as runner:
        assert runner.evaluate(context).side == expected
    # Removing confirmation must reject a setup whose previous candle merely touched the level.
    bars[-1]["close"] = bars[-2]["close"]
    assert namespace["raw_signal"](context, {}, strategy["params"])["side"] == "none"


@pytest.mark.parametrize("mirrored", [False, True])
def test_opening_retest_requires_a_return_to_the_actual_opening_range(mirrored):
    _, _, _, context = scenario()
    bars = context["bars"]
    level = max(b["high"] for b in bars[:15])
    bars[-2].update(open=level + 0.1, low=level - 0.1, high=level + 0.6, close=level + 0.4)
    if mirrored:
        for b in bars:
            b.update(open=300 - b["open"], close=300 - b["close"], high=300 - b["low"], low=300 - b["high"])
    strategy = dict(code=seed_code(SEEDS[3]), params=seed_params(SEEDS[3]).model_dump(mode="json"))
    code = retest_code(strategy)
    namespace = {}
    exec(code, namespace)
    with Runner(code, strategy["params"]) as runner:
        assert runner.evaluate(context).side == ("sell" if mirrored else "buy")
    if mirrored:
        bars[-2]["high"] = 300 - level - 0.1
    else:
        bars[-2]["low"] = level + 0.1
    assert namespace["raw_signal"](context, {}, strategy["params"])["side"] == "none"
