"""Structured logging for every subsystem.

Two sinks:
- console: human-readable, for dev
- rotating file (``logs/relay.log``): JSON lines, one object per event,
  machine-greppable. Every subsystem (proxy, router, health, tunnels,
  telemetry, stats, admin, frontend) logs through here with a
  ``subsystem``-tagged logger, so the file is the single audit stream.

Use ``get_logger("proxy")`` and pass structured context via
``log.info("forwarded", extra={"data": {...}})``.

**Both sinks sit behind a queue.** ``logging`` handlers are synchronous, and
the hot path emits several records per request — so on a busy relay the event
loop was doing a formatted ``write()`` per line, and every 10 MB it did the
rename dance of a log rotation mid-request. A ``QueueHandler`` makes the
emitting side an append to a deque; a listener thread owns the file and the
console. Nothing about the call sites changes.
"""

import atexit
import collections
import json
import logging
import queue
import sys
import time
from logging.handlers import QueueHandler, QueueListener, RotatingFileHandler
from pathlib import Path

_CONFIGURED = False
_LISTENER: QueueListener | None = None

# Bounded so a logging storm can't become a memory incident. Overflow drops
# the record rather than blocking the producer: under the load this exists to
# survive, a dropped log line is cheaper than a stalled request.
_QUEUE_DEPTH = 20_000


# How often the writer thread looks for records when there are none.
_POLL_S = 0.01


class _DroppingQueue:
    """A deque the writer thread polls, refusing records past ``maxsize``.

    Not ``queue.SimpleQueue``: its ``put`` wakes the waiting writer thread on
    every record, and the woken thread takes the GIL from the event loop to
    format one line. Measured under a 4,000-request burst, that hand-off was
    ~21 % of the event loop's time (GAIFA relay-performance 6). A deque append
    signals nothing; the writer wakes every ``_POLL_S`` (10 ms) and drains a batch.

    ``QueueHandler.emit`` calls ``put_nowait`` and reports any exception
    through ``handleError``, so the drop is quietly absorbed here instead.
    """

    def __init__(self, maxsize: int):
        self.maxsize = maxsize
        self.dropped = 0
        self._items: collections.deque = collections.deque()

    def put_nowait(self, item) -> None:
        # Only records are dropped: the listener's stop sentinel always goes in.
        if len(self._items) >= self.maxsize and isinstance(item, logging.LogRecord):
            self.dropped += 1
            return
        self._items.append(item)

    put = put_nowait

    def get(self, block: bool = True, timeout: float | None = None):
        while True:
            try:
                return self._items.popleft()
            except IndexError:
                if not block:
                    raise queue.Empty from None
                time.sleep(_POLL_S)

    def get_nowait(self):
        return self.get(block=False)

    def empty(self) -> bool:
        return not self._items

    def qsize(self) -> int:
        return len(self._items)


class _PassingQueueHandler(QueueHandler):
    """Hands the record to the writer thread as it is.

    The stdlib's ``prepare`` formats the message and copies the record on the
    caller's side, so the record survives pickling to another process. The
    writer here is a thread in this process: formatting there keeps that work
    off the event loop.
    """

    def prepare(self, record: logging.LogRecord) -> logging.LogRecord:
        return record


class _StderrHandler(logging.StreamHandler):
    """Writes to whatever ``sys.stderr`` is when the record is written, not
    the one at setup: records reach the writer thread a moment late, and by
    then a test runner may have swapped (and closed) the stream it had."""

    @property
    def stream(self):
        return sys.stderr

    @stream.setter
    def stream(self, _value) -> None:
        pass


class JsonLineFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        out = {
            "ts": round(record.created, 3),
            "time": time.strftime(
                "%Y-%m-%dT%H:%M:%S", time.localtime(record.created)
            ),
            "level": record.levelname,
            "subsystem": record.name.removeprefix("relay."),
            "msg": record.getMessage(),
        }
        data = getattr(record, "data", None)
        if data is not None:
            out["data"] = data
        if record.exc_info and record.exc_info[0] is not None:
            out["exc"] = self.formatException(record.exc_info)
        return json.dumps(out, default=str)


class ConsoleFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        base = (
            f"{time.strftime('%H:%M:%S', time.localtime(record.created))} "
            f"{record.levelname:<7} [{record.name.removeprefix('relay.')}] "
            f"{record.getMessage()}"
        )
        data = getattr(record, "data", None)
        if data:
            base += f" {json.dumps(data, default=str)}"
        if record.exc_info and record.exc_info[0] is not None:
            base += "\n" + self.formatException(record.exc_info)
        return base


def setup_logging(log_dir: Path, level: str = "INFO") -> None:
    """Idempotent root setup for the ``relay`` logger tree + uvicorn."""
    global _CONFIGURED, _LISTENER
    if _CONFIGURED:
        return
    _CONFIGURED = True

    log_dir.mkdir(parents=True, exist_ok=True)

    root = logging.getLogger("relay")
    root.setLevel(level.upper())

    console = _StderrHandler()
    console.setFormatter(ConsoleFormatter())

    file_handler = RotatingFileHandler(
        log_dir / "relay.log", maxBytes=10 * 1024 * 1024, backupCount=5
    )
    file_handler.setFormatter(JsonLineFormatter())

    # The only handler any logger gets is the queue; the listener thread owns
    # the real sinks, so no caller ever touches the disk.
    log_queue = _DroppingQueue(_QUEUE_DEPTH)
    _LISTENER = QueueListener(
        log_queue, console, file_handler, respect_handler_level=True)
    _LISTENER.start()
    atexit.register(_LISTENER.stop)

    queue_handler = _PassingQueueHandler(log_queue)
    root.addHandler(queue_handler)

    # Route uvicorn's own logs into the same JSON file sink.
    for name in ("uvicorn", "uvicorn.access", "uvicorn.error"):
        lg = logging.getLogger(name)
        lg.addHandler(queue_handler)


def get_logger(subsystem: str) -> logging.Logger:
    return logging.getLogger(f"relay.{subsystem}")


def flush_logs(timeout: float = 2.0) -> None:
    """Block until the listener has drained, so a caller (a test, a shutdown
    path) can read the log file back and see what it just wrote."""
    if _LISTENER is None:
        return
    deadline = time.monotonic() + timeout
    while not _LISTENER.queue.empty() and time.monotonic() < deadline:
        time.sleep(0.01)
