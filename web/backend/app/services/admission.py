"""Admission at the relay's door (see ``AdmissionGate``): past a point the honest answer to a burst is 429,
not a queue nobody is still waiting on."""

import asyncio
import heapq
import itertools
from collections.abc import Callable
from contextlib import asynccontextmanager

# Who goes first when requests wait (GAIFA relay-performance 4.2). Lower first;
# arrival order within a class.
INTERACTIVE = 0  # a chat someone is watching (X-GAIFA-Purpose: chat)
NORMAL = 1       # anything that doesn't say
BACKGROUND = 2   # evals, the learner, scheduled runs (X-GAIFA-Priority: background)


def priority_of(headers) -> int:
    """A request's class, from what GAIFA's callers send. ``X-GAIFA-Priority``
    wins; a chat (the cloud models' ``X-GAIFA-Purpose: chat``) is interactive
    unless it says otherwise."""
    p = (headers.get("x-gaifa-priority") or "").strip().lower()
    if p == "background":
        return BACKGROUND
    if p == "interactive":
        return INTERACTIVE
    purpose = (headers.get("x-gaifa-purpose") or "").strip().lower()
    return INTERACTIVE if purpose == "chat" else NORMAL


class Overloaded(Exception):
    """Relay refused the request at the door rather than queueing it."""

    def __init__(self, reason: str, retry_after: int):
        super().__init__(reason)
        self.reason = reason
        self.retry_after = retry_after


class AdmissionGate:
    """Bounded admission control for the forwarding hot path.

    Three numbers, not one:

    - ``max_concurrency`` — attempts in flight at an upstream at once.
    - ``queue_limit`` — how many *more* may wait for a slot. This is the one
      that was missing. A bare semaphore has an unbounded wait queue, so a
      burst of 300 against 18 slots parked 282 callers behind agent turns
      that may run for minutes; by the time a slot freed, the client had
      long since given up, and relay still spent an upstream turn on it.
    - ``queue_timeout`` — how long a waiter may sit there before relay
      answers 429 itself instead of letting the caller's own timeout decide.

    Shedding at the door is what keeps p99 finite when arrivals outrun the
    upstream: a request that will not start for two minutes is better served
    a Retry-After now. ``queue_timeout <= 0`` restores the old unbounded
    wait, and ``queue_limit <= 0`` means "never queue".

    Waiters are served by priority, then arrival (``priority_of``): a freed
    slot goes straight to the best waiter, so a chat queued behind two hundred
    eval requests is next, not two hundred and first. The same class gates
    the whole relay and, when one is set, each endpoint (relay-performance 4.1).
    """

    def __init__(self, max_concurrency: int, queue_limit: int = 512,
                 queue_timeout: float = 30.0):
        self.max_concurrency = max(1, max_concurrency)
        self.queue_limit = max(0, queue_limit)
        self.queue_timeout = queue_timeout
        self._active = 0
        self._waiting = 0
        # (priority, arrival, future); a waiter that left stays until popped.
        self._queue: list[tuple[int, int, asyncio.Future]] = []
        self._arrival = itertools.count()

    @property
    def active(self) -> int:
        return self._active

    @property
    def waiting(self) -> int:
        return self._waiting

    async def acquire(self, queue: bool = True,
                      priority: int = NORMAL) -> "Callable[[], None]":
        """Take a slot, or raise :class:`Overloaded`. Returns the (idempotent)
        release callable — a slot outlives the coroutine that took it, because
        a streamed response is still occupying the upstream long after the
        handler returned.
        """
        if self._active < self.max_concurrency and not self._waiting:
            self._active += 1
            return self._releaser()
        if not queue or self.queue_limit <= 0:
            raise Overloaded("concurrency limit reached", 1)
        if self._waiting >= self.queue_limit:
            raise Overloaded(
                f"queue full: {self._waiting} requests already waiting"
                f" for one of {self.max_concurrency} slots", 5)
        fut = asyncio.get_running_loop().create_future()
        heapq.heappush(self._queue, (priority, next(self._arrival), fut))
        self._waiting += 1
        try:
            if self.queue_timeout > 0:
                async with asyncio.timeout(self.queue_timeout):
                    await fut
            else:
                await fut
        except BaseException as e:
            if fut.done() and not fut.cancelled():
                self._hand_on()  # granted as it gave up: the slot goes on
            else:
                fut.cancel()
            if isinstance(e, TimeoutError):
                raise Overloaded(
                    f"waited {self.queue_timeout:.0f}s for a free upstream slot",
                    5) from None
            raise
        finally:
            self._waiting -= 1
        # The slot was handed over still counted in ``_active``.
        return self._releaser()

    def _releaser(self) -> "Callable[[], None]":
        released = False

        def release() -> None:
            nonlocal released
            if released:
                return
            released = True
            self._hand_on()

        return release

    def _hand_on(self) -> None:
        """A slot is free: to the best waiter still waiting, or back."""
        while self._queue:
            _, _, fut = heapq.heappop(self._queue)
            if not fut.done():
                fut.set_result(None)
                return
        self._active -= 1

    @asynccontextmanager
    async def slot(self, queue: bool = True):
        release = await self.acquire(queue=queue)
        try:
            yield
        finally:
            release()

    def snapshot(self) -> dict:
        return {"active": self._active, "waiting": self._waiting,
                "max_concurrency": self.max_concurrency,
                "queue_limit": self.queue_limit}
