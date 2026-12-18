# hotel_booking/notifications/internal.py
from __future__ import annotations

import queue
import threading
import time

from hotel_booking.notifications import Confirmation, NotificationCounts, NotificationSender


class EmailNotificationSender:
    """Simulated: counts the emails it would send and needs no network.

    send_seconds makes every send take that long, like a slow mail server. P10 uses it to show
    what a slow mail server costs a booking that waits for it."""

    def __init__(self, send_seconds: float = 0) -> None:
        self.sent = 0
        self.send_seconds = send_seconds
        self._lock = threading.Lock()  # the queue's worker and a test may both look at `sent`

    def send_confirmation(self, confirmation: Confirmation) -> None:
        time.sleep(self.send_seconds)
        with self._lock:
            self.sent += 1


class SmsNotificationSender:
    """Simulated, like the email sender."""

    def __init__(self) -> None:
        self.sent = 0

    def send_confirmation(self, confirmation: Confirmation) -> None:
        self.sent += 1


class QueuedNotificationSender:
    """Takes a confirmation, puts it on a bounded queue and returns at once.

    A background worker sends from the queue. send_confirmation makes one attempt that never
    waits: it either fits (accepted) or the queue is full (rejected, and counted). It never raises,
    so a refused confirmation can never undo or hide a booking that is already saved (R6).
    """

    def __init__(self, sender: NotificationSender, capacity: int = 10, workers: int = 1) -> None:
        self._sender = sender
        self._queue: queue.Queue[Confirmation] = queue.Queue(maxsize=capacity)
        self._lock = threading.Lock()
        self._accepted = 0
        self._rejected = 0
        self._completed = 0
        self.failed = 0  # sends that raised: still counted as completed, so the books balance
        self._stopping = threading.Event()
        self._workers = [threading.Thread(target=self._work, name=f"notification-worker-{n}", daemon=True)
                         for n in range(workers)]
        for worker in self._workers:
            worker.start()

    def send_confirmation(self, confirmation: Confirmation) -> None:
        """Put the confirmation on the queue, or count it as refused. Never waits, never raises."""
        try:
            self._queue.put_nowait(confirmation)
        except queue.Full:
            with self._lock:
                self._rejected += 1
            return
        with self._lock:
            self._accepted += 1

    def counts(self) -> NotificationCounts:
        with self._lock:
            return NotificationCounts(self._accepted, self._rejected, self._completed, self._queue.qsize())

    def _work(self) -> None:
        while not self._stopping.is_set():
            try:
                confirmation = self._queue.get(timeout=0.1)
            except queue.Empty:
                continue
            try:
                self._sender.send_confirmation(confirmation)
            except Exception:
                with self._lock:
                    self.failed += 1
            finally:
                with self._lock:
                    self._completed += 1
                self._queue.task_done()  # after the counter, so a drained queue always balances

    def close(self, drain: bool = True) -> None:
        """Stop the workers. With drain=True the queue is emptied first, so a clean shutdown owes
        nobody an email; without it, whatever is still queued dies with the process."""
        if drain:
            self._queue.join()
        self._stopping.set()
        for worker in self._workers:
            worker.join(timeout=5)
