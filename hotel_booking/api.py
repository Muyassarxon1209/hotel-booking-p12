# hotel_booking/api.py
"""The HTTP API: endpoints that turn HTTP requests into BookingService calls and back,
and GET /stats with what the searches cost.

It lives outside the four modules and uses only their public contracts. main.py decides
which store the endpoints use, through unit_of_work.
"""

from __future__ import annotations

import hashlib
import re
import threading

from datetime import date
from pathlib import Path
from typing import Any, Callable

from fastapi import Body, FastAPI, Header, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response

from hotel_booking.api_cache import AvailabilityCache
from hotel_booking.api_reads import ReadAnswer, ReadWork, ReadYourWrites, answered, READ_FROM_HEADER
from hotel_booking.notifications import NotificationCounts
from hotel_booking.reservations import (
    BookingResult,
    BookingService,
    DateRange,
    Guest,
    IdempotencyStore,
    Reservation,
    ReservationStore,
)
from hotel_booking.rooms import Room


# P11: one request's work. unit_of_work(work) hands work a BookingService and the idempotency keys,
# both on one transaction; it commits only when the answer is a success and rolls back otherwise.
Work = Callable[[BookingService, IdempotencyStore], Response]
UnitOfWork = Callable[[Work], Response]

FIELDS = ("guestName", "guestEmail", "room", "checkIn", "checkOut")
BODY_DETAIL = "The body must be JSON with guestName, guestEmail, room, checkIn and checkOut."
DATE_DETAIL = "checkIn and checkOut must be dates such as 2026-11-12."


class Stats:
    """The four counters of GET /stats. FastAPI runs requests on several threads at once,
    so a lock makes every += 1 exact."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counts = {
            "searches": 0,
            "databaseQueries": 0,
            "cacheHits": 0,
            "cacheMisses": 0,
        }

    def add(self, name: str) -> None:
        with self._lock:
            self._counts[name] += 1

    def as_dict(self) -> dict[str, int]:
        with self._lock:
            return dict(self._counts)


class CountingReservationStore:
    """Passes every call on to the real store and counts it:
    each call is one question to the database."""

    def __init__(self, store: ReservationStore, stats: Stats) -> None:
        self._store = store
        self._stats = stats

    def count(self) -> int:
        self._stats.add("databaseQueries")
        return self._store.count()

    # P09: the store hands out the reservation id (PostgreSQL: from a sequence).
    def next_reservation_id(self) -> str:
        self._stats.add("databaseQueries")
        return self._store.next_reservation_id()

    def has_overlap(self, room: Room, stay: DateRange) -> bool:
        self._stats.add("databaseQueries")
        return self._store.has_overlap(room, stay)

    def save(self, reservation: Reservation) -> None:
        self._stats.add("databaseQueries")
        self._store.save(reservation)

    def find(self, reservation_id: str) -> Reservation | None:
        self._stats.add("databaseQueries")
        return self._store.find(reservation_id)

    def count_confirmed(self, room: Room, stay: DateRange) -> int:
        self._stats.add("databaseQueries")
        return self._store.count_confirmed(room, stay)


def problem(status: int, title: str, detail: str) -> JSONResponse:
    """Problem details (RFC 9457): every error has the same three keys."""
    return JSONResponse(
        {"title": title, "status": status, "detail": detail},
        status,
        media_type="application/problem+json",
    )


def parse_date(text: Any) -> date | None:
    """A date written exactly like 2026-11-12, otherwise None."""
    if not isinstance(text, str) or not re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}", text
    ):
        return None

    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def hash_request(*fields: str) -> str:
    """P11: what makes a key's request recognisable. md5 of the five fields joined with |, in order."""
    return hashlib.md5("|".join(fields).encode(), usedforsecurity=False).hexdigest()


def to_http(result: BookingResult) -> JSONResponse:
    """Turns a booking answer into an HTTP status code and a JSON body (L04)."""
    if result.outcome == "Accepted":
        return JSONResponse(
            {
                "id": result.reservation_id,
                "status": "Confirmed",
                "notificationFailed": result.notification_failed,
            },
            201,
        )

    if result.outcome == "Unavailable":
        return problem(
            409,
            "Unavailable",
            "The room is booked for at least one night of this stay.",
        )

    return problem(
        400,
        "InvalidDates",
        "checkOut must be after checkIn.",
    )


def create_app(
    rooms: list[Room],
    unit_of_work: UnitOfWork,
    reads: ReadWork,
    own_writes: ReadYourWrites,
    stats: Stats,
    cache: AvailabilityCache,
    notification_counts: Callable[[], NotificationCounts] | None = None,
) -> FastAPI:
    # docs/openapi.yaml is the contract, so FastAPI must not publish one of its own.
    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)

    @app.exception_handler(RequestValidationError)
    def not_json(request, error) -> JSONResponse:
        return problem(400, "InvalidRequest", BODY_DETAIL)

    @app.get("/openapi.yaml")
    def contract() -> Response:
        return Response(
            Path("docs/openapi.yaml").read_text(encoding="utf-8"),
            media_type="application/yaml",
        )

    @app.get("/stats")
    def read_stats() -> JSONResponse:
        body: dict[str, int] = stats.as_dict()
        if notification_counts is not None:  # the app was wired with a queue (P10)
            counts = notification_counts()
            body.update(
                notificationsAccepted=counts.accepted,
                notificationsRejected=counts.rejected,
                notificationsCompleted=counts.completed,
                notificationsQueued=counts.queued,
            )
        return JSONResponse(body)

    @app.get("/rooms/availability")
    def find_free_rooms(
        request: Request,
        checkIn: str = "",
        checkOut: str = "",
        limit: str = "20",
        after: str = "",
    ) -> JSONResponse:

        check_in, check_out = parse_date(checkIn), parse_date(checkOut)

        if check_in is None or check_out is None:
            return problem(400, "InvalidDates", DATE_DETAIL)

        stay = DateRange(check_in, check_out)

        if not stay.is_valid():
            return problem(
                400,
                "InvalidDates",
                "checkOut must be after checkIn.",
            )

        if not re.fullmatch(r"[0-9]{1,3}", limit) or not 1 <= int(limit) <= 100:
            return problem(
                400,
                "InvalidRequest",
                "limit must be a whole number from 1 to 100.",
            )

        # Count every valid search request.
        stats.add("searches")

        numbers = cache.get(checkIn, checkOut)
        from_database: ReadAnswer | None = None
        if numbers is None:
            stats.add("cacheMisses")
            found: list[str] = []

            def search(service: BookingService) -> Response:
                found.extend(room.number for room in service.find_free_rooms(stay))
                return Response(status_code=200)

            # P12: a search that misses the cache is a read that may be a moment old: the replica
            # answers it, unless this guest has just written (then the router says primary).
            from_database = reads(own_writes.choose(request), search)
            numbers = found
            cache.put(checkIn, checkOut, numbers)
        else:
            stats.add("cacheHits")
        by_number = {room.number: room for room in rooms}
        free = [by_number[number] for number in numbers if number in by_number]

        # Cursor pagination (L04): rooms after the last room the client has seen.
        rest = sorted(
            (room for room in free if room.number > after),
            key=lambda room: room.number,
        )

        page = rest[:int(limit)]

        response = JSONResponse(
            {
                "checkIn": checkIn,
                "checkOut": checkOut,
                "rooms": [
                    {"number": room.number, "type": room.type}
                    for room in page
                ],
                "next": page[-1].number if len(rest) > len(page) else None,
            }
        )
        if from_database is not None:  # a search that Redis answered has no header
            response.headers[READ_FROM_HEADER] = from_database.read_from.value
        return response

    # P12: one reservation - the guest's booking page. It reads the replica, except for a guest who
    # has just written: she reads the primary, which certainly has her booking.
    @app.get("/reservations/{reservation_id}")
    def read_reservation(request: Request, reservation_id: str) -> Response:
        def find(service: BookingService) -> Response:
            found = service.find_reservation(reservation_id)
            if found is None:
                return problem(404, "NotFound", f"There is no reservation {reservation_id}.")
            return JSONResponse({"id": found.id, "room": found.room.number,
                                 "checkIn": found.stay.check_in.isoformat(),
                                 "checkOut": found.stay.check_out.isoformat(), "status": found.status.value})

        return answered(reads(own_writes.choose(request), find))

    @app.post("/reservations")
    def reserve(body: Any = Body(None), idempotency_key: str | None = Header(default=None)) -> Response:

        if not isinstance(body, dict) or not all(
            isinstance(body.get(field), str) and body[field]
            for field in FIELDS
        ):
            return problem(400, "InvalidRequest", BODY_DETAIL)

        check_in, check_out = (
            parse_date(body["checkIn"]),
            parse_date(body["checkOut"]),
        )

        if check_in is None or check_out is None:
            return problem(400, "InvalidDates", DATE_DETAIL)

        room = next(
            (room for room in rooms if room.number == body["room"]),
            None,
        )

        if room is None:
            return problem(
                400,
                "UnknownRoom",
                f"There is no room {body['room']}.",
            )

        guest, stay = Guest(body["guestName"], body["guestEmail"]), DateRange(check_in, check_out)
        # P11: no Idempotency-Key header means exactly the P10 behaviour. Only a request that
        # carries one takes the new path.
        key = idempotency_key or None
        request_hash = hash_request(*(body[field] for field in FIELDS))

        def book(service: BookingService, keys: IdempotencyStore) -> Response:
            if key is None:
                return to_http(service.reserve(guest, room, stay))

            # 1. Claim the key. The database decides who was first.
            claim = keys.claim(key, request_hash)
            if not claim.claimed:
                # 2. Seen before. Is it the same request, or the same key on a different one?
                if claim.stored_hash != request_hash:
                    return problem(422, "IdempotencyKeyReused", "This key was used for a different request.")
                return JSONResponse({"id": claim.stored_reservation_id, "status": "Confirmed",
                                     "notificationFailed": False}, 201)

            # 3. A new key: do the booking exactly as P10 does.
            booking = service.reserve(guest, room, stay)
            if booking.outcome == "Accepted" and booking.reservation_id is not None:
                keys.complete(key, booking.reservation_id)  # 4. the key now answers for this reservation
            else:
                keys.release(key)  # refused: let a later attempt try again
            return to_http(booking)

        answer = unit_of_work(book)
        if answer.status_code == 201:
            cache.invalidate()  # after the unit of work: the booking is saved in PostgreSQL
            own_writes.remember(answer)  # P12: her next reads go to the primary for a while
        return answer

    @app.delete("/reservations/{reservation_id}")
    def cancel(reservation_id: str) -> Response:

        def cancel_it(service: BookingService, keys: IdempotencyStore) -> Response:
            if not service.cancel(reservation_id):
                return problem(
                    404,
                    "NotFound",
                    f"There is no confirmed reservation {reservation_id}.",
                )
            return Response(status_code=204)

        answer = unit_of_work(cancel_it)
        if answer.status_code == 204:
            cache.invalidate()
            own_writes.remember(answer)  # a cancel is a write too
        return answer

    return app
