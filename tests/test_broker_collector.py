from types import SimpleNamespace

import pytest

from wdo_monster.broker import Broker, rollover_due
from wdo_monster.collector import Collector
from wdo_monster.models import Settings, Tick


class Account:
    def __init__(self, mode=0, login=123):
        self.data = dict(trade_mode=mode, login=login, trade_allowed=True, trade_expert=True)

    def _asdict(self):
        return self.data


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
