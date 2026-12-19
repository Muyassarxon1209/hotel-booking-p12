# test_api.py
"""The API tests: HTTP in, HTTP out, with the reservations in a list. P09 adds two concurrency tests,
P10 three queue tests, P11 four safe-retry tests, P12 four read-routing tests.

Run them with the other tests from the hotel-booking folder:  python -m unittest -v
"""
import threading
import time
import unittest
from datetime import date, datetime, timedelta, timezone
from typing import Callable

from fastapi.testclient import TestClient

from hotel_booking.api import CountingReservationStore, Stats, create_app
from hotel_booking.api_cache import AvailabilityCache, InMemoryKeyValueStore
from hotel_booking.api_reads import READ_FROM_HEADER, ReadAnswer, ReadFrom, ReadYourWrites
from hotel_booking.api_retry import with_backoff
from hotel_booking.notifications import Confirmation
from hotel_booking.notifications.internal import EmailNotificationSender, QueuedNotificationSender
from hotel_booking.reservations import BookingService, DateRange, Guest, OverlapRejected, Reservation
from hotel_booking.reservations.internal import InMemoryIdempotencyStore, InMemoryReservationStore
from hotel_booking.rooms import Room

R7 = Room("R7", "Standard")
R8 = Room("R8", "Deluxe")
SEARCH = "/rooms/availability?checkIn=2026-11-12&checkOut=2026-11-14"
MAYA = {"guestName": "Maya", "guestEmail": "maya@example.com", "room": "R7", "checkIn": "2026-11-12", "checkOut": "2026-11-14"}
OMAR = {"guestName": "Omar", "guestEmail": "omar@example.com", "room": "R7", "checkIn": "2026-11-13", "checkOut": "2026-11-15"}


def new_app(slow_step_seconds: float = 0, replica_is_behind: bool = False,
            clock: Callable[[], datetime] | None = None):
    """One app over one list store, so a test can look at the store afterwards.

    P12: replica_is_behind gives the app a replica that never receives a write - a replica whose
    replay is paused, as Step 3 pauses the real one. Otherwise the replica is the primary's own
    store: a replica that is never behind, which is what every test before P12 assumes.
    """
    store = InMemoryReservationStore()
    replica = InMemoryReservationStore() if replica_is_behind else store
    keys = InMemoryIdempotencyStore()  # one store for the whole test, as one table serves a whole run
    stats = Stats()
    rooms = [R7, R8]

    def unit_of_work(work):
        # A list in memory has nothing to save at the end of a request, and nothing to roll back.
        return work(BookingService(rooms, CountingReservationStore(store, stats), EmailNotificationSender(),
                                   slow_step_seconds=slow_step_seconds), keys)

    def reads(wanted, work):
        # A list in memory always answers, so the database asked for is the one that answered.
        source = store if wanted == ReadFrom.PRIMARY else replica
        return ReadAnswer(work(BookingService(rooms, CountingReservationStore(source, stats),
                                              EmailNotificationSender())), wanted)

    own_writes = ReadYourWrites(clock or (lambda: datetime.now(timezone.utc)), timedelta(seconds=5))
    app = create_app(rooms, unit_of_work, reads, own_writes, stats, AvailabilityCache(InMemoryKeyValueStore()))
    return app, store


class TestClock:
    """A clock the test moves by hand, for the read-your-writes window."""

    def __init__(self) -> None:
        self.now = datetime(2026, 11, 12, 9, 0, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.now


def read(client: TestClient, path: str, after=None):
    """A GET that sends back the cookie an earlier answer set, the way a browser would.

    TestClient keeps cookies too, and would send Maya's on every later GET. The jar is emptied
    first, so the only cookie this GET carries is the one taken from `after`.
    """
    client.cookies.clear()
    cookie = after.headers.get("set-cookie") if after is not None else None
    return client.get(path, headers={"Cookie": cookie.split(";")[0]} if cookie else {})


def answered_by(response) -> str:
    return response.headers[READ_FROM_HEADER]


def new_client() -> TestClient:
    """FastAPI's TestClient sends the requests without a network."""
    return TestClient(new_app()[0])


class ApiTests(unittest.TestCase):
    def test_search_answers_200_with_the_free_rooms(self):
        response = new_client().get(SEARCH)
        self.assertEqual(200, response.status_code)
        self.assertEqual('{"checkIn":"2026-11-12","checkOut":"2026-11-14","rooms":[{"number":"R7","type":"Standard"},'
                         '{"number":"R8","type":"Deluxe"}],"next":null}', response.text)

    def test_booking_answers_201_then_409_for_a_shared_night(self):
        client = new_client()
        first = client.post("/reservations", json=MAYA)
        self.assertEqual(201, first.status_code)
        self.assertEqual('{"id":"R101","status":"Confirmed","notificationFailed":false}', first.text)
        second = client.post("/reservations", json=OMAR)
        self.assertEqual(409, second.status_code)
        self.assertEqual("Unavailable", second.json()["title"])

    def test_wrong_dates_answer_400_with_problem_details(self):
        response = new_client().post("/reservations", json={**OMAR, "room": "R8", "checkIn": "2026-11-15", "checkOut": "2026-11-15"})
        self.assertEqual(400, response.status_code)
        self.assertEqual("application/problem+json", response.headers["content-type"])
        self.assertEqual('{"title":"InvalidDates","status":400,"detail":"checkOut must be after checkIn."}', response.text)

    def test_cancel_answers_204_then_404(self):
        client = new_client()
        client.post("/reservations", json=MAYA)
        self.assertEqual(204, client.delete("/reservations/R101").status_code)
        second = client.delete("/reservations/R101")
        self.assertEqual(404, second.status_code)
        self.assertEqual("NotFound", second.json()["title"])

    # ---------------------------------------------------------------- P09
    def test_two_bookings_at_the_same_moment_give_the_room_one_reservation(self):
        """Step 1's race, as a test. Both requests pass the pre-check; only one may be saved."""
        app, store = new_app(slow_step_seconds=0.3)  # wide enough that both pass the check first
        client = TestClient(app)
        answers: dict[str, int] = {}
        same_nights = {**OMAR, "checkIn": MAYA["checkIn"], "checkOut": MAYA["checkOut"]}

        maya = threading.Thread(target=lambda: answers.update(maya=client.post("/reservations", json=MAYA).status_code))
        omar = threading.Thread(target=lambda: answers.update(omar=client.post("/reservations", json=same_nights).status_code))
        maya.start()
        omar.start()
        maya.join()
        omar.join()

        self.assertEqual([201, 409], sorted(answers.values()))
        self.assertEqual(1, store.count_confirmed(R7, DateRange(date(2026, 11, 12), date(2026, 11, 14))))

    def test_the_store_refuses_an_overlapping_save_even_without_the_pre_check(self):
        """The promise the exclusion constraint keeps in PostgreSQL, kept by the list store too.
        Nothing calls has_overlap here: save itself must refuse."""
        store = InMemoryReservationStore()
        stay = DateRange(date(2026, 11, 12), date(2026, 11, 14))
        store.save(Reservation("R101", Guest("Maya", "maya@example.com"), R7, stay))

        overlapping = Reservation("R102", Guest("Omar", "omar@example.com"), R7,
                                  DateRange(date(2026, 11, 13), date(2026, 11, 15)))
        with self.assertRaises(OverlapRejected):
            store.save(overlapping)
        self.assertEqual(1, store.count_confirmed(R7, stay))


class QueuedNotificationTests(unittest.TestCase):
    """P10: the confirmation email leaves the request and waits on a bounded queue."""

    @staticmethod
    def _confirmation(number: int) -> Confirmation:
        return Confirmation(f"R{number}", f"guest{number}@example.com", "R7", date(2026, 11, 12), date(2026, 11, 14))

    def test_a_booking_does_not_wait_for_a_slow_confirmation(self):
        """The whole point of the queue: a one-second email must not cost the guest a second."""
        slow = EmailNotificationSender(send_seconds=1)
        notifications = QueuedNotificationSender(slow, capacity=10, workers=1)
        self.addCleanup(notifications.close, False)

        started = time.monotonic()
        notifications.send_confirmation(self._confirmation(1))
        handed_over = time.monotonic() - started

        self.assertLess(handed_over, 0.1, "handing the email to the queue must be immediate")
        self.assertEqual(0, slow.sent, "and the email has not been sent yet")
        self.assertEqual(1, notifications.counts().accepted)

    def test_a_burst_larger_than_the_bound_is_refused_and_counted(self):
        """Thirty confirmations into a queue of ten.

        The exact split depends on whether the worker got a turn during the burst, which differs
        between runtimes and between runs, so what is asserted here is what the bound actually
        promises rather than a number."""
        notifications = QueuedNotificationSender(EmailNotificationSender(send_seconds=1), capacity=10, workers=1)
        self.addCleanup(notifications.close, False)

        for number in range(30):
            notifications.send_confirmation(self._confirmation(number))

        counts = notifications.counts()
        self.assertEqual(30, counts.accepted + counts.rejected, "every confirmation is accounted for")
        self.assertLessEqual(counts.queued, 10, "the queue never grows past its bound")
        self.assertGreater(counts.rejected, 0, "and the bound really did refuse some")
        # Not an equality: a worker may be part-way through sending one job, so it is neither
        # queued nor completed yet. At most one per worker can be in flight.
        in_flight = counts.accepted - counts.completed - counts.queued
        self.assertGreaterEqual(in_flight, 0)
        self.assertLessEqual(in_flight, 1, "at most one job per worker can be in flight")

    def test_a_drained_shutdown_finishes_everything_it_accepted(self):
        """accepted == completed and nothing left queued, which is what "owes nobody an email" means."""
        slow = EmailNotificationSender(send_seconds=0.02)
        notifications = QueuedNotificationSender(slow, capacity=10, workers=1)
        for number in range(10):
            notifications.send_confirmation(self._confirmation(number))

        notifications.close(drain=True)

        counts = notifications.counts()
        self.assertEqual(10, counts.accepted)
        self.assertEqual(10, counts.completed)
        self.assertEqual(0, counts.queued)
        self.assertEqual(10, slow.sent)


class SafeRetryTests(unittest.TestCase):
    """P11: a booking that is sent twice is made once, and a retry loop knows when to stop."""

    @staticmethod
    def _book(client: TestClient, key: str, body: dict):
        """A POST carrying an Idempotency-Key header, as a retry would send it."""
        return client.post("/reservations", json=body, headers={"Idempotency-Key": key})

    def test_the_same_key_twice_makes_one_booking_and_returns_the_same_id(self) -> None:
        app, store = new_app()
        client = TestClient(app)

        first = self._book(client, "k-7f3a", MAYA)
        retry = self._book(client, "k-7f3a", MAYA)

        self.assertEqual(201, first.status_code)
        self.assertEqual(201, retry.status_code)
        self.assertEqual(first.content, retry.content)
        self.assertEqual(1, store.count(), "the retry did not book again")

    def test_the_same_key_for_a_different_request_is_refused_with_422(self) -> None:
        app, store = new_app()
        client = TestClient(app)
        self._book(client, "k-7f3a", MAYA)

        reused = self._book(client, "k-7f3a", dict(MAYA, room="R8"))

        self.assertEqual(422, reused.status_code)
        self.assertEqual("IdempotencyKeyReused", reused.json()["title"])
        self.assertEqual(1, store.count(), "and nothing was booked for it")

    def test_two_different_keys_make_two_bookings(self) -> None:
        app, store = new_app()
        client = TestClient(app)

        maya = self._book(client, "k-maya", MAYA)
        omar = self._book(client, "k-omar", dict(OMAR, room="R8"))

        self.assertEqual((201, 201), (maya.status_code, omar.status_code))
        self.assertEqual(2, store.count())

    def test_the_retry_helper_stops_at_its_deadline(self) -> None:
        attempts = 0
        slept = 0
        clock = 0
        attempt_ms = 0  # how long one attempt takes to fail

        def operation() -> str:
            nonlocal attempts, clock
            attempts += 1
            clock += attempt_ms
            raise RuntimeError("the server never answered")

        def sleep(ms: int) -> None:
            nonlocal slept, clock
            slept += ms
            clock += ms

        # Always fails, so only the deadline can end this. The waits are fixed at the ceiling and
        # the sleeping is counted rather than done, so the test is fast and its result is exact.
        with self.assertRaises(RuntimeError) as failure:
            with_backoff(operation, deadline_ms=1000, wait=lambda ceiling: ceiling, sleep=sleep, now=lambda: clock)

        self.assertEqual("the server never answered", str(failure.exception))
        self.assertEqual(4, attempts, "waits of 100, 200, 400 fit in 1000 ms; the 800 after the fourth does not")
        self.assertEqual(700, slept, "100 + 200 + 400, and then it stopped")

        # Now each attempt takes 300 ms to fail: the clock counts the attempts as well as the waits.
        attempts, slept, clock, attempt_ms = 0, 0, 0, 300
        with self.assertRaises(RuntimeError):
            with_backoff(operation, deadline_ms=1000, wait=lambda ceiling: ceiling, sleep=sleep, now=lambda: clock)

        self.assertEqual(3, attempts, "ends at 300, 700, 1200; at 1200 the 400 ms wait would pass 1000 ms")
        self.assertEqual(300, slept, "100 + 200, and then it stopped")


class ReadRoutingTests(unittest.TestCase):
    """P12: the booking page, and which database answers it."""

    def test_a_booking_can_be_read_back(self) -> None:
        client = TestClient(new_app()[0])
        client.post("/reservations", json=MAYA)

        page = read(client, "/reservations/R101")
        missing = read(client, "/reservations/R999")

        self.assertEqual(200, page.status_code)
        self.assertEqual({"id": "R101", "room": "R7", "checkIn": "2026-11-12", "checkOut": "2026-11-14",
                          "status": "Confirmed"}, page.json())
        self.assertEqual(404, missing.status_code)

    def test_a_guest_sees_her_own_booking_while_the_replica_is_behind(self) -> None:
        client = TestClient(new_app(replica_is_behind=True)[0])
        booked = client.post("/reservations", json=MAYA)

        page = read(client, "/reservations/R101", after=booked)

        self.assertEqual(200, page.status_code, "without the cookie this is 404: the replica does not have it yet")
        self.assertEqual("primary", answered_by(page))

    def test_someone_who_has_not_written_reads_the_replica(self) -> None:
        client = TestClient(new_app(replica_is_behind=True)[0])
        client.post("/reservations", json=MAYA)

        # No cookie: Omar, or Maya on her laptop. The replica answers, and it is truthfully behind.
        page = read(client, "/reservations/R101")

        self.assertEqual(404, page.status_code)
        self.assertEqual("replica", answered_by(page))

    def test_her_reads_go_back_to_the_replica_when_the_window_ends(self) -> None:
        clock = TestClock()
        client = TestClient(new_app(replica_is_behind=True, clock=clock)[0])
        booked = client.post("/reservations", json=MAYA)

        clock.now += timedelta(seconds=4.9)
        self.assertEqual("primary", answered_by(read(client, "/reservations/R101", after=booked)))

        clock.now += timedelta(seconds=0.2)  # 5.1 s after the booking: the window has ended
        self.assertEqual("replica", answered_by(read(client, "/reservations/R101", after=booked)))


if __name__ == "__main__":
    unittest.main()
