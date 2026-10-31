from datetime import UTC, datetime, timedelta
from threading import RLock

from .models import D, SP, Contract, Tick

MAGIC = 870013


class Broker:
    def __init__(self, path, module=None):
        self.path = path
        self.mt5 = module
        self.lock = RLock()
        self.connected = False

    def call(self, name, *args, **kwargs):
        with self.lock:
            result = getattr(self.mt5, name)(*args, **kwargs)
            if result is None:
                raise RuntimeError(f"MT5 {name}: {self.mt5.last_error()}")
            return result

    def connect(self):
        with self.lock:
            if self.mt5 is None:
                import MetaTrader5

                self.mt5 = MetaTrader5
            if not self.mt5.initialize(path=self.path, timeout=10000):
                raise RuntimeError(f"Conexão MT5: {self.mt5.last_error()}")
            self.connected = True
            return self.account()

    def account(self):
        account = self.call("account_info")
        return account._asdict()

    def guard(self, expected_account):
        account = self.account()
        if account["trade_mode"] != self.mt5.ACCOUNT_TRADE_MODE_DEMO:
            raise ValueError("Execução permitida somente em conta DEMO")
        if account["login"] != expected_account:
            raise ValueError("Conta MT5 diferente da conta confirmada")
        terminal = self.call("terminal_info")
        if not terminal.connected or not terminal.trade_allowed or terminal.tradeapi_disabled:
            raise ValueError("Terminal desconectado ou negociação por Python desabilitada")
        if not account["trade_allowed"] or not account["trade_expert"]:
            raise ValueError("Conta não permite negociação automatizada")
        return account

    def positions(self):
        return [p._asdict() for p in self.call("positions_get")]

    def orders(self):
        return [o._asdict() for o in self.call("orders_get")]

    def history(self, start, end):
        return [d._asdict() for d in self.call("history_deals_get", start, end)]

    def history_orders(self, start, end):
        return [d._asdict() for d in self.call("history_orders_get", start, end)]

    def contract(self, symbol, tradable=True):
        info = self.call("symbol_info", symbol)
        if not symbol.startswith("WDO") or (
            tradable and info.trade_mode == self.mt5.SYMBOL_TRADE_MODE_DISABLED
        ):
            raise ValueError("Selecione um contrato WDO negociável")
        expiration = datetime.fromtimestamp(info.expiration_time, UTC) if info.expiration_time else None
        if not expiration:
            raise ValueError("Contrato precisa de vencimento explícito; símbolo contínuo não é aceito")
        if not self.call("symbol_select", symbol, True):
            raise RuntimeError("Não foi possível selecionar o contrato")
        return Contract(
            symbol=symbol,
            tick_size=str(info.trade_tick_size),
            tick_value=str(info.trade_tick_value_loss or info.trade_tick_value),
            volume_min=str(info.volume_min),
            volume_step=str(info.volume_step),
            volume_max=str(info.volume_max),
            stops_distance=str(info.trade_stops_level * info.point),
            expiration=expiration,
        )

    def symbols(self):
        return [s._asdict() for s in self.call("symbols_get", group="WDO*") if s.expiration_time]

    def quote(self, symbol):
        t = self.call("symbol_info_tick", symbol)
        return Tick(
            time_msc=t.time_msc,
            bid=str(t.bid),
            ask=str(t.ask),
            last=str(t.last),
            volume=t.volume,
            volume_real=str(t.volume_real),
            flags=t.flags,
        )

    def ticks(self, symbol, start_msc, end_msc):
        rows = self.call(
            "copy_ticks_range",
            symbol,
            datetime.fromtimestamp(start_msc // 1000, UTC),
            datetime.fromtimestamp((end_msc + 999) // 1000, UTC),
            self.mt5.COPY_TICKS_ALL,
        )
        return [
            Tick(
                time_msc=int(r["time_msc"]),
                bid=str(r["bid"]),
                ask=str(r["ask"]),
                last=str(r["last"]),
                volume=int(r["volume"]),
                volume_real=str(r["volume_real"]),
                flags=int(r["flags"]),
            )
            for r in rows
            if start_msc <= int(r["time_msc"]) <= end_msc
        ]

    def filling(self, symbol):
        info = self.call("symbol_info", symbol)
        if info.filling_mode & 1:
            return self.mt5.ORDER_FILLING_FOK
        if info.filling_mode & 2:
            return self.mt5.ORDER_FILLING_IOC
        if info.trade_exemode != self.mt5.SYMBOL_TRADE_EXECUTION_MARKET:
            return self.mt5.ORDER_FILLING_RETURN
        raise ValueError("Nenhum modo de preenchimento suportado")

    def entry_request(self, contract, signal, volume, stop, target, comment, entry):
        return dict(
            action=self.mt5.TRADE_ACTION_DEAL,
            symbol=contract.symbol,
            volume=float(volume),
            type=self.mt5.ORDER_TYPE_BUY if signal.side == "buy" else self.mt5.ORDER_TYPE_SELL,
            price=float(entry),
            sl=float(stop),
            tp=float(target),
            deviation=2,
            magic=MAGIC,
            comment=comment,
            type_time=self.mt5.ORDER_TIME_GTC,
            type_filling=self.filling(contract.symbol),
        )

    def close_request(self, position, comment):
        quote = self.quote(position["symbol"])
        buying = position["type"] == self.mt5.POSITION_TYPE_SELL
        return dict(
            action=self.mt5.TRADE_ACTION_DEAL,
            symbol=position["symbol"],
            position=position["ticket"],
            volume=position["volume"],
            type=self.mt5.ORDER_TYPE_BUY if buying else self.mt5.ORDER_TYPE_SELL,
            price=float(quote.ask if buying else quote.bid),
            deviation=2,
            magic=MAGIC,
            comment=comment,
            type_time=self.mt5.ORDER_TIME_GTC,
            type_filling=self.filling(position["symbol"]),
        )

    def send(self, request, account):
        # Repeat this guard immediately before every broker mutation, including closes.
        with self.lock:
            info = self.guard(account)
            if request["action"] == self.mt5.TRADE_ACTION_DEAL and "position" not in request:
                margin = self.call(
                    "order_calc_margin",
                    request["type"],
                    request["symbol"],
                    request["volume"],
                    request["price"],
                )
                if D(str(margin)) > D(str(info["margin_free"])):
                    raise ValueError("Margem insuficiente")
            check = self.call("order_check", request)
            if check.retcode != 0:
                return dict(check._asdict(), rejected_before_send=True)
            result = self.mt5.order_send(request)
            if result is None:
                return dict(retcode=-1, comment="Resultado incerto; reconciliar antes de reenviar")
            data = result._asdict()
            if hasattr(data.get("request"), "_asdict"):
                data["request"] = data["request"]._asdict()
            return data

    def shutdown(self):
        with self.lock:
            if self.connected:
                self.mt5.shutdown()
                self.connected = False


def rollover_due(expiration, today, settings):
    """Roll on the last configured business session before expiration."""
    next_day = today + timedelta(days=1)
    while next_day.weekday() >= 5 or next_day in settings.holidays:
        next_day += timedelta(days=1)
    return expiration.astimezone(SP).date() <= next_day
