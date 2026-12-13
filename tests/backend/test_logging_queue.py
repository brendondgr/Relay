"""The log queue (app/core/logging.py): the event loop only appends; the
writer thread drains in batches; overflow drops records, never the stop."""

import logging

from app.core.logging import _DroppingQueue, _PassingQueueHandler


def _record(msg="x") -> logging.LogRecord:
    return logging.LogRecord("relay.t", logging.INFO, __file__, 1, msg, None, None)


def test_overflow_drops_records_but_never_the_stop_sentinel():
    q = _DroppingQueue(2)
    for _ in range(5):
        q.put_nowait(_record())
    assert q.qsize() == 2 and q.dropped == 3
    sentinel = None  # QueueListener's _sentinel
    q.put_nowait(sentinel)
    assert q.qsize() == 3
    assert [q.get() for _ in range(3)][-1] is None
    assert q.empty()


def test_records_pass_through_unformatted():
    q = _DroppingQueue(10)
    h = _PassingQueueHandler(q)
    rec = _record("hello %s")
    rec.args = ("world",)
    h.emit(rec)
    got = q.get()
    assert got is rec and got.getMessage() == "hello world"
