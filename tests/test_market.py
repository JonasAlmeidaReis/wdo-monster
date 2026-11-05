from datetime import datetime

import pytest
from pydantic import ValidationError

from wdo_monster.market import Bars, prices, risk_hits, size
from wdo_monster.models import D, SP, Contract, Limits, Settings, Signal, StrategyParams, Tick


@pytest.fixture
def contract():
    return Contract(symbol="WDOZ26", tick_size="0.5", tick_value="5")


def tick(stamp, price="5000", **kwargs):
    return Tick(
        time_msc=stamp, bid=price, ask=str(D(price) + D("0.5")), last=price, flags=8, volume=10, **kwargs
    )


def test_exact_daily_threshold_includes_open_loss():
    params, limits = StrategyParams(), Limits()
    assert risk_hits(D(10000), D(9500), D(0), params, limits) == (True, False)
    assert risk_hits(D(10000), D("9500.01"), D(0), params, limits) == (False, False)
    assert risk_hits(D(10000), D(10000), D(-75), params, limits) == (False, True)


def test_size_obeys_remaining_budgets_without_reducing_quantity(contract):
    p = StrategyParams(risk_pct="1", daily_pct="2")
    assert size(D(10000), D(10000), D(0), p, Limits(), contract, D(5000), D(4997)) == 0
    assert size(D(10000), D(10000), D(0), p, Limits(max_contracts=3), contract, D(5000), D(4997)) == 3
    assert size(D(10000), D(9529), D(0), p, Limits(), contract, D(5000), D(4997)) == 0
    assert size(D(10000), D(10000), D(-180), p, Limits(), contract, D(5000), D(4997)) == 0


@pytest.mark.parametrize("quantity", [1, 2, 4, 7])
def test_size_uses_global_quantity_and_ignores_legacy_strategy_cap(contract, quantity):
    contract.volume_max = D(10)
    params = StrategyParams(max_contracts=1, risk_pct="1", daily_pct="2")
    assert size(D(10000), D(10000), D(0), params, Limits(max_contracts=quantity),
                contract, D(5000), D(4999)) == quantity
    assert "max_contracts" not in params.model_dump()


@pytest.mark.parametrize("changes", [dict(volume_max=D(3)), dict(volume_min=D(5)),
                                      dict(volume_step=D(3))])
def test_size_rejects_incompatible_broker_volume_instead_of_rounding(contract, changes):
    contract = contract.model_copy(update=changes)
    assert size(D(10000), D(10000), D(0), StrategyParams(risk_pct="1"), Limits(),
                contract, D(5000), D(4999)) == 0


def test_legacy_strategy_params_keep_validation_strict():
    legacy = dict(max_contracts=1, risk_pct="2")
    assert StrategyParams.model_validate(legacy).risk_pct == D(2)
    assert legacy == dict(max_contracts=1, risk_pct="2")
    with pytest.raises(ValidationError):
        StrategyParams.model_validate(dict(max_contracts=1, unknown=1))


def test_rounded_stops_are_outward_and_respect_minimum(contract):
    buy = Signal(side="buy", stop_distance="0.1", target_distance="0.1")
    assert prices(buy, D("5000.2"), contract) == (D(4999), D("5001.5"))
    sell = Signal(side="sell", stop_distance="0.1", target_distance="0.1")
    assert prices(sell, D("5000.2"), contract) == (D("5001.5"), D(4999))


def test_closed_bars_never_include_future_tick():
    bars = Bars(1)
    assert not bars.push(tick(0))
    assert not bars.push(tick(1000, "5001"))
    assert bars.push(tick(60000, "9999"))
    assert bars.closed[-1]["close"] == 5001
    assert bars.closed[-1]["high"] == 5001
    assert bars.current["close"] == 9999
    with pytest.raises(ValueError):
        bars.push(tick(0))


def test_quote_only_tick_does_not_create_trade_bar():
    bars = Bars(1)
    bars.push(Tick(time_msc=100, bid="5000", ask="5000.5", last="5000", flags=2))
    assert bars.current is None


def test_calendar_holidays_special_session_and_expiry():
    day = datetime(2026, 10, 30, tzinfo=SP).date()
    s = Settings(calendar_valid_until=day)
    assert str(s.session(day)[1]) == "16:45:00"
    s.holidays = [day]
    assert s.session(day) is None
    s.holidays = []
    s.session_starts = {day.isoformat(): datetime.strptime("13:00", "%H:%M").time()}
    assert str(s.session(day)[0]) == "13:00:00"
    assert Settings().session(day) is None


@pytest.mark.parametrize("value", ["NaN", "Infinity", "-1", "0"])
def test_signal_rejects_invalid_distances(value):
    with pytest.raises(ValidationError):
        Signal(side="buy", stop_distance=value, target_distance=1)
