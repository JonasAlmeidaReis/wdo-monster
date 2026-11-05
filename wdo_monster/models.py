from datetime import date, datetime, time
from decimal import Decimal
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, model_validator

SP = ZoneInfo("America/Sao_Paulo")
D = Decimal


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Limits(Model):
    daily_pct: Decimal = Field(default=D("5"), gt=0, le=5)
    max_contracts: int = Field(default=4, ge=1, le=100)
    max_spread_ticks: Decimal = Field(default=D("2"), gt=0)


class StrategyParams(Model):
    timeframe: Literal[1, 5] = 5
    risk_pct: Decimal = Field(default=D("0.15"), gt=0, le=5)
    daily_pct: Decimal = Field(default=D("0.75"), gt=0, le=5)
    stop_atr: Decimal = Field(default=D("1.5"), gt=0)
    target_r: Decimal = Field(default=D("2"), gt=0)
    algorithm: str = "trend"

    @model_validator(mode="before")
    @classmethod
    def legacy_contract_limit(cls, data):
        # Existing strategy snapshots keep their original hash and parameters.
        if isinstance(data, dict) and "max_contracts" in data:
            return {key: value for key, value in data.items() if key != "max_contracts"}
        return data


class Signal(Model):
    side: Literal["buy", "sell", "none"] = "none"
    stop_distance: Decimal = Field(default=D("0"), ge=0)
    target_distance: Decimal = Field(default=D("0"), ge=0)

    @model_validator(mode="after")
    def distances(self):
        if self.side != "none" and (self.stop_distance <= 0 or self.target_distance <= 0):
            raise ValueError("Sinal precisa de stop e alvo positivos")
        return self


class Tick(Model):
    time_msc: int = Field(ge=0)
    bid: Decimal = Field(ge=0)
    ask: Decimal = Field(ge=0)
    last: Decimal = Field(default=D("0"), ge=0)
    volume: int = Field(default=0, ge=0)
    volume_real: Decimal = Field(default=D("0"), ge=0)
    flags: int = 0

    @property
    def dt(self):
        return datetime.fromtimestamp(self.time_msc / 1000, SP)


class Contract(Model):
    symbol: str
    tick_size: Decimal = Field(gt=0)
    tick_value: Decimal = Field(gt=0)
    volume_min: Decimal = Field(default=D("1"), gt=0)
    volume_step: Decimal = Field(default=D("1"), gt=0)
    volume_max: Decimal = Field(default=D("4"), gt=0)
    stops_distance: Decimal = Field(default=D("0"), ge=0)
    expiration: datetime | None = None

    @property
    def point_value(self):
        return self.tick_value / self.tick_size


class Settings(Model):
    symbol: str = ""
    confirmed_account: int | None = None
    limits: Limits = Field(default_factory=Limits)
    holidays: list[date] = Field(default_factory=list)
    # Session overrides are explicit: closed dates belong in holidays.
    session_starts: dict[str, time] = Field(default_factory=dict)
    session_ends: dict[str, time] = Field(default_factory=dict)
    calendar_valid_until: date | None = None

    @model_validator(mode="after")
    def valid_sessions(self):
        for key in set(self.session_starts) | set(self.session_ends):
            date.fromisoformat(key)
            if self.session_starts.get(key, time(9)) >= self.session_ends.get(key, time(18)):
                raise ValueError("Abertura precisa ser anterior ao fechamento da sessão")
        return self

    def session(self, day: date):
        if not self.calendar_valid_until or day > self.calendar_valid_until:
            return None
        if day.weekday() >= 5 or day in self.holidays:
            return None
        start = max(time(9, 15), self.session_starts.get(day.isoformat(), time(9)))
        end = min(time(17), self.session_ends.get(day.isoformat(), time(18)))
        if start >= end:
            return None
        return start, min(time(16, 45), end), end


class SwitchChoice(Model):
    strategy_id: int = Field(gt=0)
    reason: str = Field(min_length=1, max_length=3000)


class Proposal(Model):
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(min_length=1, max_length=10000)
    code: str = Field(min_length=1, max_length=100000)
    params: StrategyParams
    parent_id: int | None = None


class BacktestRequest(Model):
    strategy_id: int
    symbol: str
    start: datetime
    end: datetime
    capital: Decimal = Field(default=D("10000"), gt=0)
    slippage_ticks: Decimal = Field(default=D("1"), ge=0)
    validation_fraction: float = Field(default=0.3, gt=0, lt=1)

    @model_validator(mode="after")
    def dates(self):
        if self.start.tzinfo is None or self.end.tzinfo is None or self.start >= self.end:
            raise ValueError("Período precisa de timezone e início anterior ao fim")
        return self


class CollectionRequest(Model):
    symbol: str = Field(pattern=r"^WDO[A-Za-z0-9._-]+$")
    start: datetime
    end: datetime

    @model_validator(mode="after")
    def dates(self):
        from datetime import UTC, timedelta

        if (
            self.start.tzinfo is None
            or self.end.tzinfo is None
            or self.start >= self.end
            or self.end > datetime.now(UTC)
            or self.end - self.start > timedelta(days=366)
        ):
            raise ValueError("Informe período passado de até 366 dias com timezone")
        return self
