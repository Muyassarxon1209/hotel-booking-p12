# hotel_booking/reservations/__init__.py
"""Reservations: who has which room for which nights. Owns the booking rule."""
from hotel_booking.reservations.booking import BookingResult, BookingService, OverlapRejected, ReservationStore
from hotel_booking.reservations.idempotency import IdempotencyStore, KeyClaim
from hotel_booking.reservations.domain import DateRange, Guest, Reservation, ReservationStatus

__all__ = ["BookingResult", "BookingService", "DateRange", "Guest", "IdempotencyStore", "KeyClaim", "OverlapRejected", "Reservation", "ReservationStatus", "ReservationStore"]
