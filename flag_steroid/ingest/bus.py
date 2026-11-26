"""In-process SSE fan-out: one set of queues per environment (0 = all). Slow clients drop events, never block ingest."""
import asyncio
from collections import defaultdict

_subs: dict[int, set[asyncio.Queue]] = defaultdict(set)


def subscribe(env_id: int) -> asyncio.Queue:
    q: asyncio.Queue = asyncio.Queue(maxsize=256)
    _subs[env_id].add(q)
    return q


def unsubscribe(env_id: int, q: asyncio.Queue) -> None:
    _subs[env_id].discard(q)


def publish(env_id: int, event: dict) -> None:
    for q in _subs[env_id] | _subs[0]:
        try:
            q.put_nowait(event)
        except asyncio.QueueFull:
            pass
