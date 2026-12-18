# hotel_booking/reservations/internal.py
from __future__ import annotations

import itertools
import threading
from datetime import date, datetime

from sqlalchemy import exists, func, select, text
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

from hotel_booking.reservations.booking import OverlapRejected
from hotel_booking.reservations.idempotency import KeyClaim
from hotel_booking.reservations.domain import DateRange, Guest, Reservation
from hotel_booking.rooms import Room

# The exclusion constraint in db/init.sql and PostgreSQL's SQLSTATE for an exclusion violation.
# The store recognises exactly this violation; any other IntegrityError is a real fault and is re-raised.
NO_OVERLAP_CONSTRAINT = "reservations_no_overlap"
EXCLUSION_VIOLATION = "23P01"
UNIQUE_VIOLATION = "23505"   # P11: a second claim of the same idempotency key
DEADLOCK_DETECTED = "40P01"  # P11: two requests inserting overlapping rows wait for each other


class InMemoryReservationStore:
    """Keeps reservations in a list. PostgresReservationStore below has the same methods."""

    def __init__(self) -> None:
        self._rows: list[Reservation] = []
        # save checks and appends as one step: this list is the whole database here, so this lock
        # is this store's version of the exclusion constraint (it only protects one process).
        self._lock = threading.Lock()
        # A counter, not len(rows): two ids handed out before either save must still differ.
        self._ids = itertools.count(101)

    def count(self) -> int:
        return len(self._rows)

    def next_reservation_id(self) -> str:
        with self._lock:
            return f"R{next(self._ids)}"

    def has_overlap(self, room: Room, stay: DateRange) -> bool:
        return any(row.blocks(room, stay) for row in self._rows)

    def save(self, reservation: Reservation) -> None:
        with self._lock:
            if self.has_overlap(reservation.room, reservation.stay):
                raise OverlapRejected(
                    f"{reservation.room.number} already has a confirmed reservation for these nights.")
            self._rows.append(reservation)

    def find(self, reservation_id: str) -> Reservation | None:
        return next((row for row in self._rows if row.id == reservation_id), None)

    def count_confirmed(self, room: Room, stay: DateRange) -> int:
        return sum(1 for row in self._rows if row.blocks(room, stay))


class InMemoryIdempotencyStore:
    """Keeps idempotency keys in a dictionary, the way InMemoryReservationStore keeps reservations in
    a list. The tests use it; the real app uses PostgresIdempotencyStore below."""

    def __init__(self) -> None:
        # key -> (request hash, reservation id once the booking is made)
        self._keys: dict[str, tuple[str, str | None]] = {}
        # The dictionary is the whole table here, so checking and adding under one lock is this
        # store's version of the primary key: two simultaneous claims cannot both succeed.
        self._lock = threading.Lock()

    def claim(self, key: str, request_hash: str) -> KeyClaim:
        with self._lock:
            if key in self._keys:
                stored_hash, stored_reservation_id = self._keys[key]
                return KeyClaim(False, stored_hash, stored_reservation_id)
            self._keys[key] = (request_hash, None)
            return KeyClaim(True)

    def complete(self, key: str, reservation_id: str) -> None:
        with self._lock:
            self._keys[key] = (self._keys[key][0], reservation_id)

    def release(self, key: str) -> None:
        # The booking was refused, so the key must not stay: a later attempt has to be free to try
        # again. In PostgreSQL the rolled-back transaction does this; here it is explicit.
        with self._lock:
            self._keys.pop(key, None)


class ReservationsTables(DeclarativeBase):
    """The tables the Reservations module owns."""


class ReservationRow(ReservationsTables):
    """One row of the reservations table in db/init.sql."""
    __tablename__ = "reservations"
    id: Mapped[str] = mapped_column(primary_key=True)
    guest_name: Mapped[str]
    guest_email: Mapped[str]
    room: Mapped[str]
    check_in: Mapped[date]
    check_out: Mapped[date]
    status: Mapped[str]


class IdempotencyKeyRow(ReservationsTables):
    """One row of the idempotency_keys table in db/init.sql."""
    __tablename__ = "idempotency_keys"
    key: Mapped[str] = mapped_column(primary_key=True)
    request_hash: Mapped[str]
    reservation_id: Mapped[str | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


def _is_overlap_violation(error: IntegrityError) -> bool:
    """True only for SQLSTATE 23P01 on reservations_no_overlap, not for any other violation."""
    original = error.orig
    diag = getattr(original, "diag", None)
    return (getattr(original, "sqlstate", None) == EXCLUSION_VIOLATION
            and getattr(diag, "constraint_name", None) == NO_OVERLAP_CONSTRAINT)


class PostgresReservationStore:
    """Keeps reservations in PostgreSQL. main.py creates one per request (a unit of work): it
    remembers the reservations it hands out, and save_changes writes their changes (P11: the unit of work commits)."""

    def __init__(self, session: Session, rooms: list[Room]) -> None:
        self._session = session
        self._rooms = {room.number: room for room in rooms}
        self._loaded: list[tuple[ReservationRow, Reservation]] = []

    def count(self) -> int:
        return self._session.scalar(select(func.count()).select_from(ReservationRow))

    def has_overlap(self, room: Room, stay: DateRange) -> bool:
        return self._session.scalar(select(exists(self._confirmed(room, stay))))

    def next_reservation_id(self) -> str:
        # nextval never hands the same number to two callers, and it is not rolled back with the
        # transaction that asked for it. That is exactly what an id needs.
        number = self._session.scalar(text("SELECT nextval('reservation_ids')"))
        return f"R{number}"

    def save(self, reservation: Reservation) -> None:
        # A deadlocked INSERT is retried once: PostgreSQL ended one of two requests that were waiting
        # for each other, and the one it ended may simply try again.
        for attempt in (1, 2):
            row = ReservationRow(id=reservation.id, guest_name=reservation.guest.name,
                                 guest_email=reservation.guest.email, room=reservation.room.number,
                                 check_in=reservation.stay.check_in, check_out=reservation.stay.check_out,
                                 status=reservation.status.value)
            try:
                # A SAVEPOINT, so a refused INSERT rolls back only this statement. Without it the whole
                # request's transaction would be poisoned and could not commit.
                with self._session.begin_nested():
                    self._session.add(row)
                    self._session.flush()  # INSERT now: the constraint answers here, not at commit
                return
            except IntegrityError as error:
                if _is_overlap_violation(error):
                    raise OverlapRejected(
                        f"{reservation.room.number} already has a confirmed reservation for these nights.") from error
                raise  # a duplicate id, or anything else: a real fault, not a double booking
            except OperationalError as error:
                if attempt == 2 or getattr(error.orig, "sqlstate", None) != DEADLOCK_DETECTED:
                    raise

    def find(self, reservation_id: str) -> Reservation | None:
        row = self._session.get(ReservationRow, reservation_id)
        if row is None:
            return None
        reservation = Reservation(row.id, Guest(row.guest_name, row.guest_email), self._rooms[row.room],
                                  DateRange(row.check_in, row.check_out))
        if row.status == "Cancelled":
            reservation.cancel()
        self._loaded.append((row, reservation))
        return reservation

    def count_confirmed(self, room: Room, stay: DateRange) -> int:
        return self._session.scalar(select(func.count()).select_from(self._confirmed(room, stay).subquery()))

    def save_changes(self) -> None:
        """The end of the request: copy each loaded reservation's status to its row; SQLAlchemy writes what changed."""
        for row, reservation in self._loaded:
            row.status = reservation.status.value
        # P11: flush, not commit. The idempotency key shares this transaction, so the unit of work
        # in main.py commits the two together, or rolls the two back together.
        self._session.flush()

    @staticmethod
    def _confirmed(room: Room, stay: DateRange):
        # Confirmed reservations of this room that share at least one night with the stay.
        return select(ReservationRow.id).where(
            ReservationRow.room == room.number, ReservationRow.status == "Confirmed",
            ReservationRow.check_in < stay.check_out, stay.check_in < ReservationRow.check_out)


class PostgresIdempotencyStore:
    """Keeps idempotency keys in PostgreSQL, on the SAME session as PostgresReservationStore - which
    is what puts the key and the booking in one transaction."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def claim(self, key: str, request_hash: str) -> KeyClaim:
        try:
            # A SAVEPOINT, as in PostgresReservationStore.save: in PostgreSQL a failed statement
            # poisons the whole transaction, so without it the SELECT below could not run.
            with self._session.begin_nested():
                self._session.add(IdempotencyKeyRow(key=key, request_hash=request_hash))
                self._session.flush()  # INSERT now: the primary key answers here
        except IntegrityError as error:
            if getattr(error.orig, "sqlstate", None) != UNIQUE_VIOLATION:
                raise  # anything else is a real fault, not a retry
            # Seen before. Rolling back to the savepoint has already forgotten the refused row.
            stored = self._session.execute(
                select(IdempotencyKeyRow.request_hash, IdempotencyKeyRow.reservation_id)
                .where(IdempotencyKeyRow.key == key)).one()
            return KeyClaim(False, stored.request_hash, stored.reservation_id)
        return KeyClaim(True)

    def complete(self, key: str, reservation_id: str) -> None:
        row = self._session.get(IdempotencyKeyRow, key)
        row.reservation_id = reservation_id
        self._session.flush()

    def release(self, key: str) -> None:
        row = self._session.get(IdempotencyKeyRow, key)
        if row is None:
            return
        self._session.delete(row)
        self._session.flush()
