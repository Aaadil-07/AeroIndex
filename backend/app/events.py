"""In-process pub/sub used to push 'fares updated' events to browsers over SSE."""
import asyncio
import json


class EventBus:
    def __init__(self):
        self._subs: set = set()

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=100)
        self._subs.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue):
        self._subs.discard(q)

    def publish(self, event: dict):
        payload = json.dumps(event, default=str)
        for q in list(self._subs):
            try:
                q.put_nowait(payload)
            except asyncio.QueueFull:  # slow consumer: drop the event rather than block the pipeline
                pass

    @property
    def subscribers(self) -> int:
        return len(self._subs)
