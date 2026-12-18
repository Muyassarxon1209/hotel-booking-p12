"""P11 Step 6: retrying without making the problem worse.

Two rules, and a third that matters more than both.
  backoff   wait longer after each failure - 100 ms, 200, 400 ... up to a 3200 ms ceiling
  jitter    wait a RANDOM time between 0 and that ceiling, so clients that failed together do
            not come back together and re-create the overload that caused the failure
  deadline  stop when the next wait would pass the moment the caller stops waiting

The deadline is the rule people leave out, and it is the one that stops a retry loop running
long after nobody is listening for the answer. It is measured on a clock, so it counts the
attempts as well as the waits: an attempt that takes 5 s to fail uses 5 s of a 10 s deadline.
"""
from __future__ import annotations

import random
import time
from typing import Callable, TypeVar

BASE_MS = 100
CEILING_MS = 3200

T = TypeVar("T")


def with_backoff(operation: Callable[[], T], deadline_ms: int,
                 wait: Callable[[int], int] | None = None,
                 sleep: Callable[[int], None] | None = None,
                 now: Callable[[], float] | None = None) -> T:
    """Runs operation until it returns without raising, or until the deadline.

    The last failure is re-raised: a caller that has run out of budget is told why, not given a
    silent None. wait picks the pause for a ceiling, sleep takes it and now reads the clock in
    milliseconds; a test passes its own to count them.
    """
    wait = wait or (lambda ceiling: random.randint(0, ceiling))  # full jitter: anywhere from 0 to the ceiling
    sleep = sleep or (lambda ms: time.sleep(ms / 1000))
    now = now or (lambda: time.monotonic() * 1000)  # a monotonic clock: it never jumps back

    start = now()
    ceiling = BASE_MS
    while True:
        try:
            return operation()
        except Exception:
            pause = wait(ceiling)
            # Ask BEFORE waiting: a wait that ends past the deadline is time spent on an answer
            # nobody will read. The clock has also run during the attempt itself.
            if now() - start + pause > deadline_ms:
                raise
            sleep(pause)
            # Doubled up to the ceiling rather than computed as a power of two, the same in every
            # course language: in C#, Java and Go that power would overflow an int one day.
            ceiling = min(ceiling * 2, CEILING_MS)
