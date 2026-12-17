"""Non-blocking asynchronous event bus with bounded ring buffer and wildcard subscriptions."""

from __future__ import annotations

import asyncio
import inspect
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from fnmatch import fnmatchcase

from airtap.core.models import CoreEvent, short_id

EventCallback = Callable[[CoreEvent], Awaitable[None] | None]


@dataclass
class EventSubscription:
    """Handle returned by AsyncEventBus.subscribe for consuming or cancelling a subscription."""

    subscription_id: str
    pattern: str
    queue: asyncio.Queue[CoreEvent]
    callback: EventCallback | None = None
    _worker_task: asyncio.Task[None] | None = field(default=None, repr=False)


class AsyncEventBus:
    """In-process pub/sub event bus with bounded history and isolated non-blocking fan-out."""

    def __init__(self, *, history_size: int = 256, default_queue_size: int = 64) -> None:
        if history_size < 0:
            raise ValueError("history_size must be >= 0")
        if default_queue_size <= 0:
            raise ValueError("default_queue_size must be > 0")
        self._history: deque[CoreEvent] = deque(maxlen=history_size)
        self._default_queue_size = default_queue_size
        self._subscriptions: dict[str, EventSubscription] = {}
        self._dropped_count = 0
        self._callback_error_count = 0

    @property
    def dropped_count(self) -> int:
        """Number of events dropped because a slow subscriber's bounded queue was full."""
        return self._dropped_count

    @property
    def callback_error_count(self) -> int:
        """Number of exceptions caught and isolated from subscriber callbacks."""
        return self._callback_error_count

    @property
    def subscriber_count(self) -> int:
        """Number of active subscriptions."""
        return len(self._subscriptions)

    def _start_callback_worker(self, sub: EventSubscription) -> None:
        if sub.callback is None or sub._worker_task is not None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return

        async def _consume() -> None:
            assert sub.callback is not None
            while True:
                event = await sub.queue.get()
                try:
                    maybe_awaitable = sub.callback(event)
                    if inspect.isawaitable(maybe_awaitable):
                        await maybe_awaitable
                except asyncio.CancelledError:
                    raise
                except Exception:
                    self._callback_error_count += 1
                finally:
                    sub.queue.task_done()

        sub._worker_task = loop.create_task(_consume(), name=f"airtap-event-sub-{sub.subscription_id}")

    def subscribe(
        self,
        event_type_or_wildcard: str = "*",
        callback: EventCallback | None = None,
        *,
        max_queue_size: int | None = None,
    ) -> EventSubscription:
        """Subscribe to an exact event_type or fnmatch wildcard pattern (e.g. 'task.*', '*').

        If ``callback`` is supplied, an isolated background task drains the subscriber's bounded
        queue so slow or failing callbacks never stall publishers. Otherwise callers read directly
        from ``subscription.queue``.
        """
        qsize = max_queue_size if max_queue_size is not None else self._default_queue_size
        if qsize <= 0:
            raise ValueError("max_queue_size must be > 0")

        sub = EventSubscription(
            subscription_id=short_id("sub"),
            pattern=event_type_or_wildcard,
            queue=asyncio.Queue(maxsize=qsize),
            callback=callback,
        )
        self._subscriptions[sub.subscription_id] = sub
        if callback is not None:
            self._start_callback_worker(sub)
        return sub

    def unsubscribe(self, subscription: EventSubscription | str) -> bool:
        """Cancel and remove a subscription by handle or subscription_id."""
        sub_id = subscription.subscription_id if isinstance(subscription, EventSubscription) else subscription
        sub = self._subscriptions.pop(sub_id, None)
        if sub is None:
            return False
        if sub._worker_task is not None and not sub._worker_task.done():
            sub._worker_task.cancel()
        return True

    def publish_nowait(self, event: CoreEvent) -> int:
        """Record an event in the ring buffer and fan out non-blockingly to matching subscribers.

        Returns the number of subscribers that received the event into their queue.
        """
        if self._history.maxlen != 0:
            self._history.append(event)

        delivered = 0
        for sub in list(self._subscriptions.values()):
            if not fnmatchcase(event.event_type, sub.pattern):
                continue
            if sub.callback is not None and sub._worker_task is None:
                self._start_callback_worker(sub)
            try:
                sub.queue.put_nowait(event)
                delivered += 1
            except asyncio.QueueFull:
                self._dropped_count += 1
        return delivered

    async def publish(self, event: CoreEvent) -> int:
        """Async entry point for non-blocking fan-out publishing."""
        return self.publish_nowait(event)

    def recent_events(
        self,
        *,
        event_type: str | None = None,
        limit: int | None = None,
    ) -> list[CoreEvent]:
        """Return recent events from the bounded ring buffer, optionally filtered by pattern."""
        items = list(self._history)
        if event_type is not None:
            items = [e for e in items if fnmatchcase(e.event_type, event_type)]
        if limit is not None:
            if limit <= 0:
                return []
            items = items[-limit:]
        return items

    async def close(self) -> None:
        """Cancel all background subscriber worker tasks and clear subscriptions."""
        tasks: list[asyncio.Task[None]] = []
        for sub in list(self._subscriptions.values()):
            if sub._worker_task is not None and not sub._worker_task.done():
                sub._worker_task.cancel()
                tasks.append(sub._worker_task)
        self._subscriptions.clear()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
