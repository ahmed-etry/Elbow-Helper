"""Rolling cost allowance for member requests."""

import asyncio
from datetime import datetime, timedelta
import math
from weakref import WeakValueDictionary

from elbow_helper.agent.conversation.wording import AGENT_DAILY_LIMIT, AGENT_SHARED_DAILY_LIMIT
from elbow_helper.infrastructure.ai.deepseek_pricing import deepseek_cost

DAILY_ALLOWANCE_USD = 0.10
SHARED_DAILY_ALLOWANCE_USD = 0.50
DAY = timedelta(days=1)
HOUR = timedelta(hours=1)


class MemberUsageLimit(RuntimeError):
    """Refuse a request, with an empty reply after the first notice."""

    def __init__(self, reply: str):
        super().__init__(reply)
        self.reply = reply


def _charges(rows):
    charges = []
    for timestamp, usage in rows:
        at = datetime.fromisoformat(timestamp)
        cost = deepseek_cost(
            at, cache_hits=usage.get("cache_hit_tokens", 0),
            cache_misses=usage.get("cache_miss_tokens", 0), output=usage.get("completion_tokens", 0),
            audio_seconds=usage.get("audio_seconds", 0),
        )
        charges.append((at, cost))
    return charges


class MemberUsageLimiter:
    def __init__(self):
        self._locks = WeakValueDictionary()
        self._notices = {}

    def lock(self, guild_id, member_id):
        return self._locks.setdefault((guild_id, member_id), asyncio.Lock())

    async def check(self, archive, guild_id, member_id, now, *, notify=True):
        """Refuse over either allowance. notify=False raises an empty reply and leaves chat notices alone."""
        rows = await asyncio.to_thread(archive.member_usage, guild_id, member_id, now - DAY, now)
        self._enforce(("member", guild_id, member_id), _charges(rows),
                      DAILY_ALLOWANCE_USD, AGENT_DAILY_LIMIT, now, notify)
        rows = await asyncio.to_thread(archive.guild_usage, guild_id, now - DAY, now)
        self._enforce(("shared", guild_id, member_id), _charges(rows),
                      SHARED_DAILY_ALLOWANCE_USD, AGENT_SHARED_DAILY_LIMIT, now, notify)

    def _enforce(self, key, charges, allowance_usd, wording, now, notify):
        remaining = sum(cost for _, cost in charges)
        allowance = round(allowance_usd * 10**9)
        if not notify:
            if remaining >= allowance:
                raise MemberUsageLimit("")
            return
        self._notices = {notice: expiry for notice, expiry in self._notices.items() if expiry > now}
        if remaining < allowance:
            self._notices.pop(key, None)
            return
        if key in self._notices:
            raise MemberUsageLimit("")
        for at, cost in charges:
            remaining -= cost
            if remaining < allowance:
                expiry = at + DAY
                self._notices[key] = expiry
                hours = max(1, math.ceil((expiry - now) / HOUR))
                raise MemberUsageLimit(wording.format(n=hours))
