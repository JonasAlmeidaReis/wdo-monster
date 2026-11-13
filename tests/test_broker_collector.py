from types import SimpleNamespace

import pytest

from wdo_monster.broker import Broker, BrokerDisconnected, rollover_due
from wdo_monster.collector import Collector
from wdo_monster.models import Settings, Tick


class Account:
    def __init__(self, mode=0, login=123):
        self.data = dict(trade_mode=mode, login=login, trade_allowed=True, trade_expert=True)

    def _asdict(self):
        return self.data


def test_order_check_native_binding_does_not_receive_empty_keyword_arguments():
    mt5 = pytest.importorskip("MetaTrader5")
    # An invalid request exercises the native argument parser without connecting or sending orders.
    with pytest.raises(RuntimeError, match="MT5 order_check") as exc:
        Broker("", mt5).call("order_check", None)
    assert "Unnamed arguments not allowed" not in str(exc.value)


def test_broker_call_preserves_required_keyword_arguments():
    module = SimpleNamespace(symbols_get=lambda *, group: group)
    assert Broker("", module).call("symbols_get", group="WDO*") == "WDO*"


@pytest.mark.parametrize("flag,error,message", [
    ("connected", BrokerDisconnected, "desconectado"),
    ("trade_allowed", ValueError, "algorítmica"),
    ("tradeapi_disabled", ValueError, "API Python"),
])
def test_guard_distinguishes_connection_and_permissions(flag, error, message):
    terminal = SimpleNamespace(connected=True, trade_allowed=True, tradeapi_disabled=False)
    setattr(terminal, flag, flag == "tradeapi_disabled")
    broker = Broker("", SimpleNamespace(
        ACCOUNT_TRADE_MODE_DEMO=0, account_info=Account, terminal_info=lambda: terminal,
    ))
    with pytest.raises(error, match=message):
        broker.guard(123)


def test_real_account_and_account_change_block_every_send():
    module = SimpleNamespace(ACCOUNT_TRADE_MODE_DEMO=0, account_info=lambda: Account(mode=2))
    broker = Broker("", module)
    with pytest.raises(ValueError, match="DEMO"):
        broker.send({}, 123)
    module.account_info = lambda: Account(login=456)
    with pytest.raises(ValueError, match="diferente"):
        broker.send({}, 123)



def test_duplicate_ticks_at_boundary_preserved_once():
    t = Tick(time_msc=1000, bid=5000, ask=5001, last=5000, flags=8)
    rows = [[t, t], [t, t, t]]
    broker = SimpleNamespace(ticks=lambda *args: rows.pop(0))
    store = SimpleNamespace(one=lambda *args: {"time_msc": 1000}, ingest=lambda *args: None)
    collector = Collector(broker, store)
    collector.select("WDOZ26")
    assert len(collector.step(1000)) == 2
    assert len(collector.step(1000)) == 1


def test_collection_progress_tracks_empty_intervals_and_completion():
    broker = SimpleNamespace(ticks=lambda *args: [])
    store = SimpleNamespace(one=lambda *args: {"time_msc": 1000}, ingest=lambda *args: None)
    collector = Collector(broker, store)
    assert collector.progress(121000) is None
    collector.select("WDOZ26")
    assert collector.progress(121000)["percent"] == 0
    collector.step(121000)
    assert collector.progress(121000) == dict(cursor_msc=61000, target_msc=121000, percent=50)
    collector.select("WDOZ26")
    assert collector.progress(121000)["percent"] == 50
    collector.step(121000)
    assert not collector.catching_up
    assert collector.progress(121000)["percent"] == 100
    collector.select("WDOF27")
    assert collector.catching_up
    assert collector.progress(1000)["percent"] == 0


def test_expired_contract_is_selected_before_reading_its_metadata():
    selected = []
    info = SimpleNamespace(expiration_time=1793408400, trade_tick_size=0.5,
                           trade_tick_value_loss=5, trade_tick_value=5, volume_min=1,
                           volume_step=1, volume_max=100, trade_stops_level=0, point=0.5)
    module = SimpleNamespace(
        symbol_select=lambda symbol, value: selected.append((symbol, value)) or True,
        symbol_info=lambda symbol: info if selected else None,
    )
    contract = Broker("", module).contract("WDOX26", tradable=False)
    assert contract.symbol == "WDOX26"
    assert selected == [("WDOX26", True)]


def test_rollover_before_expiration_respects_weekend():
    from datetime import datetime
    from wdo_monster.models import SP

    expiration = datetime(2026, 11, 3, tzinfo=SP)
    settings = Settings(holidays=["2026-11-02"])
    assert rollover_due(expiration, datetime(2026, 10, 30).date(), settings)


def test_preflight_rejection_does_not_send_order():
    sent = []

    class Result:
        retcode = 10019

        def _asdict(self):
            return dict(retcode=self.retcode, comment="no margin")

    account = Account()
    account.data["margin_free"] = 1000
    terminal = SimpleNamespace(connected=True, trade_allowed=True, tradeapi_disabled=False)
    module = SimpleNamespace(
        ACCOUNT_TRADE_MODE_DEMO=0,
        TRADE_ACTION_DEAL=1,
        account_info=lambda: account,
        terminal_info=lambda: terminal,
        order_calc_margin=lambda *args: 100,
        order_check=lambda request: Result(),
        order_send=lambda request: sent.append(request),
    )
    broker = Broker("", module)
    result = broker.send(dict(action=1, type=0, symbol="WDOZ26", volume=1, price=5000), 123)
    assert result["rejected_before_send"]
    assert sent == []


def test_tick_query_covers_fractional_second_boundaries():
    requested = []

    def copy(symbol, start, end, flags):
        requested.append((start.timestamp(), end.timestamp()))
        return [
            dict(time_msc=ms, bid=5000, ask=5001, last=5000, volume=1, volume_real=1, flags=8)
            for ms in [1000, 1001, 1999, 2000]
        ]

    broker = Broker("", SimpleNamespace(COPY_TICKS_ALL=1, copy_ticks_range=copy))
    assert [t.time_msc for t in broker.ticks("WDOZ26", 1001, 1999)] == [1001, 1999]
    assert requested == [(1, 2)]


@pytest.mark.parametrize("zone,hour", [("UTC", 12), ("America/Sao_Paulo", 9)])
def test_server_clock_is_converted_in_both_directions_without_losing_milliseconds(zone, hour):
    from datetime import UTC, datetime

    requested = []
    raw = int(datetime(2026, 10, 1, hour, tzinfo=UTC).timestamp() * 1000) + 123
    normalized = int(datetime(2026, 10, 1, 12, tzinfo=UTC).timestamp() * 1000) + 123
    row = dict(time_msc=raw, bid=5000, ask=5001, last=5000, volume=1, volume_real=1, flags=8)

    def copy(symbol, start, end, flags):
        requested.append((start.hour, end.hour))
        return [row, {**row, "time_msc": raw + 1}]

    broker = Broker(
        "",
        SimpleNamespace(
            COPY_TICKS_ALL=1, copy_ticks_range=copy, symbol_info_tick=lambda symbol: SimpleNamespace(**row)
        ),
        timezone=zone,
    )
    assert [t.time_msc for t in broker.ticks("WDOX26", normalized, normalized)] == [normalized]
    assert broker.quote("WDOX26").time_msc == normalized
    assert requested == [(hour, hour)]
    assert broker._times({"time": raw // 1000, "time_msc": raw, "time_done": 0}) == {
        "time": normalized // 1000,
        "time_msc": normalized,
        "time_done": 0,
    }


def test_history_query_uses_server_clock_and_returns_utc():
    from datetime import UTC, datetime

    requested = []
    raw = int(datetime(2026, 10, 1, 9, tzinfo=UTC).timestamp())

    def history(start, end):
        requested.append((start.hour, end.hour))
        return [SimpleNamespace(_asdict=lambda: {"time": raw, "time_msc": raw * 1000 + 999})]

    broker = Broker(
        "",
        SimpleNamespace(history_deals_get=history, history_orders_get=history),
        timezone="America/Sao_Paulo",
    )
    start = datetime(2026, 10, 1, 12, tzinfo=UTC)
    for method in (broker.history, broker.history_orders):
        result = method(start, start.replace(hour=13))[0]
        assert result["time"] == int(start.timestamp())
        assert result["time_msc"] == int(start.timestamp()) * 1000 + 999
    assert requested == [(9, 10), (9, 10)]


def test_server_time_conversion_crosses_midnight_and_preserves_unset_expiration():
    from datetime import UTC, datetime

    broker = Broker("", timezone="America/Sao_Paulo")
    raw = int(datetime(2026, 10, 30, 22, 15, tzinfo=UTC).timestamp())
    utc = datetime(2026, 10, 31, 1, 15, tzinfo=UTC)
    assert broker._times({"expiration_time": raw, "time_expiration": 0}) == {
        "expiration_time": int(utc.timestamp()),
        "time_expiration": 0,
    }
    assert broker._server_time(utc) == datetime(2026, 10, 30, 22, 15, tzinfo=UTC)
