# main.py
"""P12 - Hotel booking: the P11 app, with reads that may be a moment old served by a replica.

python main.py          -> the API on http://localhost:5080 (first: docker compose up -d)
                           HOTEL_PORT changes the port, HOTEL_SLOW_STEP=1 widens the check-to-save gap
                           HOTEL_EMAIL_SECONDS=1 makes every confirmation email take a second
                           HOTEL_QUEUE_CAPACITY (default 10; 0 = no queue, send inside the request)
                           HOTEL_QUEUE_WORKERS (default 1)
python main.py --demo   -> the P06 demo, with the data in lists
python main.py --race   -> two guests book the same room at the same moment (list in memory)
"""
from __future__ import annotations

import os
import sys
import threading
import time
from datetime import date, datetime, timedelta, timezone
from typing import Callable

import uvicorn
from fastapi.responses import Response
from sqlalchemy import Engine, create_engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session
from redis import Redis

from hotel_booking.api import CountingReservationStore, Stats, create_app
from hotel_booking.api_cache import AvailabilityCache, RedisKeyValueStore
from hotel_booking.api_reads import ReadAnswer, ReadFrom, ReadYourWrites
from hotel_booking.notifications.internal import EmailNotificationSender, QueuedNotificationSender
from hotel_booking.reservations import BookingResult, BookingService, DateRange, Guest
from hotel_booking.reservations.internal import (InMemoryReservationStore, PostgresIdempotencyStore,
                                                 PostgresReservationStore)
from hotel_booking.rooms import Room
from hotel_booking.rooms.internal import InMemoryRoomCatalog, PostgresRoomCatalog

R7 = Room("R7", "Standard")
R8 = Room("R8", "Deluxe")
MAYA = Guest("Maya", "maya@example.com")
OMAR = Guest("Omar", "omar@example.com")
NORA = Guest("Nora", "nora@example.com")

# The wiring: the only app code that imports the internal modules.
CATALOG = InMemoryRoomCatalog([R7, R8])


def nov(check_in: int, check_out: int) -> DateRange:
    return DateRange(date(2026, 11, check_in), date(2026, 11, check_out))


def names(rooms: list[Room]) -> str:
    return ", ".join(room.number for room in rooms)


def run_demo() -> None:
    store = InMemoryReservationStore()
    email = EmailNotificationSender()
    service = BookingService(CATALOG.all(), store, email)

    print(f"Free rooms 12-14 Nov: {names(service.find_free_rooms(nov(12, 14)))}")
    print(f"Maya books R7 12-14 Nov: {service.reserve(MAYA, R7, nov(12, 14))}")
    print(f"Omar books R7 13-15 Nov: {service.reserve(OMAR, R7, nov(13, 15))}")
    print(f"Nora books R7 14-16 Nov: {service.reserve(NORA, R7, nov(14, 16))}")
    print(f"Omar books R8 15-15 Nov: {service.reserve(OMAR, R8, nov(15, 15))}")
    print(f"Free rooms 12-14 Nov: {names(service.find_free_rooms(nov(12, 14)))}")
    print(f"Maya cancels R101: {service.cancel('R101')}")
    print(f"Free rooms 12-14 Nov: {names(service.find_free_rooms(nov(12, 14)))}")
    print(f"Confirmation emails sent: {email.sent}")


def run_race() -> None:
    store = InMemoryReservationStore()
    # Each request now spends half a second between checking and saving.
    service = BookingService(CATALOG.all(), store, EmailNotificationSender(), slow_step_seconds=0.5)
    stay = nov(12, 14)
    results: dict[str, BookingResult] = {}

    print("Maya and Omar both book R7 for 12-14 Nov at the same moment...")
    maya_request = threading.Thread(target=lambda: results.update(Maya=service.reserve(MAYA, R7, stay)))
    omar_request = threading.Thread(target=lambda: results.update(Omar=service.reserve(OMAR, R7, stay)))
    maya_request.start()
    time.sleep(0.1)  # Omar clicks a moment after Maya
    omar_request.start()
    maya_request.join()
    omar_request.join()

    print(f"Maya: {results['Maya']}")
    print(f"Omar: {results['Omar']}")
    confirmed = store.count_confirmed(R7, stay)
    print(f"Confirmed reservations for R7 on 12-14 Nov: {confirmed}")
    print("Double booking! Both requests checked before either one saved."
          if confirmed > 1 else "Only one guest has R7.")


def run_api() -> None:
    # The wiring for the web app: PostgreSQL from docker-compose.yml (HOTEL_DB_PORT only if 5432 is taken).
    engine = create_engine(f"postgresql+psycopg://hotel:hotel@localhost:{os.getenv('HOTEL_DB_PORT', '5433')}/hotel")
    rooms = PostgresRoomCatalog(engine).all()
    email = EmailNotificationSender(send_seconds=float(os.getenv("HOTEL_EMAIL_SECONDS", "0")))
    # P10: the email goes on a bounded queue and a worker sends it. Capacity 0 means no queue at all,
    # so the request waits for the mail server again (that is Step 1's measurement).
    capacity = int(os.getenv("HOTEL_QUEUE_CAPACITY", "10"))
    queued = QueuedNotificationSender(email, capacity, int(os.getenv("HOTEL_QUEUE_WORKERS", "1"))) if capacity > 0 else None
    notifications = queued if queued is not None else email
    stats = Stats()
    # Step 1 widens the gap between the check and the save, so the race happens on every run.
    slow_step = float(os.getenv("HOTEL_SLOW_STEP", "0"))

    # P08: copies of search answers for 30 seconds. A cache that cannot be reached is skipped, never an error.
    cache = AvailabilityCache(RedisKeyValueStore(Redis(
        host="localhost", port=int(os.getenv("HOTEL_REDIS_PORT", "6379")), decode_responses=True,
        socket_connect_timeout=1, socket_timeout=1)))

    # P12: the same tables on the replica, through a second engine: one engine is one database.
    replica = create_engine(f"postgresql+psycopg://hotel:hotel@localhost:{os.getenv('HOTEL_REPLICA_PORT', '5434')}/hotel")
    # P12: how long a guest's own reads stay on the primary after she writes. It must be far longer
    # than the lag you measured in Step 2; HOTEL_READ_YOUR_WRITES_SECONDS changes it.
    own_writes = ReadYourWrites(lambda: datetime.now(timezone.utc),
                                timedelta(seconds=int(os.getenv("HOTEL_READ_YOUR_WRITES_SECONDS", "5"))))

    # P12: one read, on the database the API asked for. No transaction is committed and nothing is
    # saved: a read changes nothing. If the replica fails to answer - stopped, restarting, refusing
    # connections - the read is asked again on the primary, which always has the answer, and
    # Hotel-Read-From says so.
    def reads(wanted: ReadFrom, work: Callable[[BookingService], Response]) -> ReadAnswer:
        if wanted == ReadFrom.REPLICA:
            try:
                return ReadAnswer(read_on(replica, work), ReadFrom.REPLICA)
            except OperationalError as error:
                # OperationalError is what psycopg raises for a database that cannot be reached or stops
                # mid-query. Anything else is a bug and is not caught. The message spans several lines.
                print(f"The replica did not answer ({' '.join(str(error.orig).split())}); reading from the primary.",
                      flush=True)
        return ReadAnswer(read_on(engine, work), ReadFrom.PRIMARY)

    def read_on(database: Engine, work: Callable[[BookingService], Response]) -> Response:
        # Closing the session ends the read's implicit transaction without saving anything.
        with Session(database) as session:
            store = PostgresReservationStore(session, rooms)
            return work(BookingService(rooms, CountingReservationStore(store, stats), notifications))

    def unit_of_work(work):
        # One request: a fresh store over its own session, counted for GET /stats; save what changed
        # at the end. P11 makes it one transaction, shared by the reservations and the idempotency
        # keys, and commits only when the request succeeded - so a refused booking leaves no key
        # behind, and a crash midway leaves neither the key nor the booking.
        # If work raises, closing the session rolls the transaction back.
        with Session(engine) as session:
            transaction = session.begin()
            store = PostgresReservationStore(session, rooms)
            keys = PostgresIdempotencyStore(session)
            answer = work(BookingService(rooms, CountingReservationStore(store, stats), notifications,
                                         slow_step_seconds=slow_step), keys)
            store.save_changes()
            if 200 <= answer.status_code < 300:
                transaction.commit()
            else:
                transaction.rollback()
            return answer

    # Step 4 starts a second instance with HOTEL_PORT=5081, against the same database.
    app = create_app(rooms, unit_of_work, reads, own_writes, stats, cache, queued.counts if queued is not None else None)
    try:
        uvicorn.run(app, host="localhost", port=int(os.getenv("HOTEL_PORT", "5080")))
    finally:
        if queued is not None:  # Step 6: a polite shutdown owes nobody an email
            counts = queued.counts()
            print(f"\nStopping the app with {counts.accepted} confirmations accepted and {counts.completed} sent so far...")
            print(f"Draining the notification queue: {counts.queued} to go")
            queued.close(drain=True)
            print("Notification worker stopped.")
            counts = queued.counts()
            print(f"accepted={counts.accepted}  completed={counts.completed}  queued={counts.queued}")
            print("Nobody was owed an email." if counts.accepted == counts.completed else "Some emails were not sent.")


if __name__ == "__main__":
    if "--race" in sys.argv:
        run_race()
    elif "--demo" in sys.argv:
        run_demo()
    else:
        run_api()
