# test_api.py
"""The API tests: HTTP in, HTTP out, with the reservations in a list. P09 adds two concurrency tests,
P10 three queue tests.

Run them with the other tests from the hotel-booking folder:  python -m unittest -v
"""
import threading
import time
import unittest
from contextlib import contextmanager
from datetime import date

from fastapi.testclient import TestClient

from hotel_booking.api import Stats, create_app
from hotel_booking.notifications import Confirmation
from hotel_booking.notifications.internal import EmailNotificationSender, QueuedNotificationSender
from hotel_booking.reservations import BookingService, DateRange, Guest, OverlapRejected, Reservation
from hotel_booking.reservations.internal import InMemoryReservationStore
from hotel_booking.rooms import Room

R7 = Room("R7", "Standard")
R8 = Room("R8", "Deluxe")
SEARCH = "/rooms/availability?checkIn=2026-11-12&checkOut=2026-11-14"
MAYA = {"guestName": "Maya", "guestEmail": "maya@example.com", "room": "R7", "checkIn": "2026-11-12", "checkOut": "2026-11-14"}
OMAR = {"guestName": "Omar", "guestEmail": "omar@example.com", "room": "R7", "checkIn": "2026-11-13", "checkOut": "2026-11-15"}


def new_app(slow_step_seconds: float = 0):
    """The web app with the in-memory store, and the store itself so a test can look inside it."""
    store = InMemoryReservationStore()
    service = BookingService([R7, R8], store, EmailNotificationSender(), slow_step_seconds=slow_step_seconds)

    @contextmanager
    def unit_of_work():
        yield service  # a list in memory has nothing to save at the end of a request

    return create_app([R7, R8], unit_of_work, Stats()), store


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


if __name__ == "__main__":
    unittest.main()
