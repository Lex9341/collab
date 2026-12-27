import time
from collections import defaultdict, deque


class RateLimit:
    """Не больше N запросов в минуту от одного человека."""

    def __init__(self, per_minute: int):
        self.per_minute = per_minute
        self.hits: dict[int, deque] = defaultdict(deque)

    def allow(self, telegram_id: int) -> bool:
        now, hits = time.monotonic(), self.hits[telegram_id]
        while hits and now - hits[0] > 60:
            hits.popleft()
        if len(hits) >= self.per_minute:
            return False
        hits.append(now)
        return True
