from collections import Counter
from datetime import UTC, datetime


class Collector:
    def __init__(self, broker, store):
        self.broker, self.store = broker, store
        self.symbol = None
        self.cursor = None
        self.last_live = -1
        self.live_counts = Counter()
        self.catching_up = True

    def select(self, symbol):
        if symbol == self.symbol:
            return
        self.symbol = symbol
        row = self.store.one("SELECT time_msc FROM checkpoints WHERE symbol=%s", (symbol,))
        today = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
        self.cursor = row["time_msc"] if row else int(today.timestamp() * 1000)
        self.last_live = -1
        self.live_counts = Counter()

    def step(self, now_msc):
        end = min(self.cursor + 60_000, now_msc)
        if end < self.cursor:
            raise RuntimeError("Relógio anterior ao checkpoint de coleta")
        ticks = self.broker.ticks(self.symbol, self.cursor, end)
        self.store.ingest(self.symbol, ticks, end)
        self.cursor = end
        self.catching_up = now_msc - end > 2000
        # Re-reading the full boundary millisecond preserves genuine duplicate rows.
        counts = Counter()
        fresh = []
        for tick in ticks:
            ordinal = counts[tick.time_msc]
            counts[tick.time_msc] += 1
            if tick.time_msc > self.last_live or (
                tick.time_msc == self.last_live and ordinal >= self.live_counts[tick.time_msc]
            ):
                fresh.append(tick)
        if ticks:
            self.last_live = ticks[-1].time_msc
            self.live_counts = Counter({self.last_live: counts[self.last_live]})
        return fresh
