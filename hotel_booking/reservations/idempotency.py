# hotel_booking/reservations/idempotency.py
from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class KeyClaim:
    """What the server found when it tried to claim a key.

      claimed = True     nobody had used this key: this is a new request, so do the work
      claimed = False    the key is already there, with the hash and the answer stored under it
    """
    claimed: bool
    stored_hash: str | None = None
    stored_reservation_id: str | None = None


class IdempotencyStore(Protocol):
    """P11: the store of idempotency keys.

    It lives in the Reservations module, next to the reservations themselves, for one reason: the
    key and the booking must be written in the SAME transaction, and two modules holding two
    database connections cannot promise that. The key records which booking request produced which
    reservation, so this is its data.
    """

    def claim(self, key: str, request_hash: str) -> KeyClaim:
        """Try to claim the key.

        The key is the primary key of its table, so a second claim collides in the database rather
        than in application code - which is also what makes two SIMULTANEOUS attempts safe: the
        second waits for the first transaction to finish before it finds out.
        """
        ...

    def complete(self, key: str, reservation_id: str) -> None:
        """The booking succeeded: record which reservation this key produced."""
        ...

    def release(self, key: str) -> None:
        """The booking was refused, so the key must not stay behind: a later attempt has to be free
        to try again. A rolled-back transaction would also undo the claim - this is the orderly
        case, where nothing crashed and the server simply answered 409."""
        ...
