# P03 design notes

## Why design before code
Low-level design decides which classes exist, what information each class keeps and which methods it has, and which class calls which, before we type the code. Drawing it first means a rule such as "does this stay share a night?" is written once (in DateRange.Overlaps) and every screen uses that one copy.

## Where the methods live
- **Cancel()** lives in **Reservation**, because cancelling changes the reservation's own status, and only the reservation knows and owns that status. (Nothing is deleted, so the history is kept.)
- **HasOverlap(room, stay)** lives in **ReservationStore**, because only the store can see all the reservations and so can answer "does anyone already have this room on these nights?".

## Activity traces
**Omar, R7, 13–15 November (Maya has 12–14).** First diamond: is check-out after check-in? Yes. Second diamond: does a Confirmed booking share a night? Yes, the 13th. The request ends at "Unavailable · save nothing".

**Nora, R7, 14–16 November.** First diamond: is check-out after check-in? Yes. Second diamond: does a Confirmed booking share a night? No (Maya leaves on the 14th, so there is no shared night). The request continues: save as Confirmed, send the confirmation email, and ends at "Accepted + reservation id" (R102).

**Omar, R8, 15–15 November.** First diamond: is check-out after check-in? No (15 is not after 15). The request ends at "InvalidDates · save nothing". The second diamond is never reached.

## Prediction
I expect Nora's line to be **Accepted R102**: her stay 14–16 does not share a night with Maya's 12–14, and Maya's R101 is already saved, so the next id is R102.

## The race
Prediction: R7 will have **2** Confirmed reservations for 12–14 November.

What happened: Maya's and Omar's requests both asked "is R7 free?" before either one saved, so both got "false" (no overlap) and both saved, giving R101 and R102 for the same room and nights. The problem appears between the two calls in `Reserve`: between `HasOverlap(...)` (the check) and `Save(...)` (the act), where another request can change the answer. This is a race condition, and requirement R3 is broken. P09 will fix it in the database.


# P04 design notes

## Refactoring
In a refactoring the structure of the code changes (names, files, what depends on what), but what the app does does not change.

Must stay the same:
- The tests from Step 2: all 6 still pass after every move.
- The demo output: the same nine lines as in P03.
- The race demo: still "Double booking!", because refactoring does not fix bugs.

## What our code breaks
- BookingService asks for exactly ReservationStore (D: dependency inversion).
  In P07 we would have to edit BookingService just to use a database.
- BookingService asks for exactly EmailSender (D and O: dependency inversion and open/closed).
  Adding SMS confirmations would mean editing BookingService's constructor and Reserve(), and in a test we could not make the email fail to prove that the booking is kept.

## Proof
- Tests: 6 passed (python -m unittest -v), before adding R6 and SMS.
- Demo: the same nine lines as in P03.
- Race: still double-booked ("Double booking!"), as expected; P09 fixes it.


# P06 design notes

## Before
- Tests: 8 passed (python -m unittest -v).
- Demo: the nine lines, the same as in P03.
- Race: still double-booked ("Double booking!").

## Modules

| Module | Public contract (others may use) | Internal code (only the module, the wiring and the tests) |
|---|---|---|
| Rooms | Room, the room catalog promise | InMemoryRoomCatalog |
| Reservations | BookingService, BookingResult, Reservation, DateRange, Guest, ReservationStatus, the store promise | InMemoryReservationStore |
| Payments | PaymentStatus, the payment service promise | SimulatedPaymentService |
| Notifications | Confirmation, the notification sender promise | EmailNotificationSender, SmsNotificationSender |

## Architecture rules
1. Reservations uses only the public contracts of other modules: BookingService may use the Notifications contract, never the email sender.
2. Rooms does not depend on any other module: it knows nothing about reservations, money or messages.
3. Payments and Notifications do not depend on Reservations: the arrows point one way, from Reservations outwards.

## Broken on purpose
Rule 1 failed ("Reservations uses only the public contracts of other modules"): the message named hotel_booking.reservations.booking importing hotel_booking.notifications.internal. The tests stayed green, so only the architecture check caught it. I removed the line and all checks were green again.

## After
- Tests and checks: 8 tests passed and 3 import-linter contracts kept (11 green).
- Demo: the same nine lines as before.
- Race: still double-booked, as expected; P09 fixes it.


# P07 design notes

## API decisions
- **Order of the free rooms:** they come in text order of the room number, so R10 comes before R7. The `after` value is compared as text too, so a client passes the last room number it saw (the `next` value) to get the next page.
- **Which key a client compares:** only `title` (Unavailable, InvalidDates, UnknownRoom, InvalidRequest, NotFound). `detail` is a sentence for people and may change, so a client never matches on it.
- **Room type is not a fixed list:** it is catalog data from the `rooms` table (Standard, Deluxe, ...). A new type is a new row, so the API does not change.

## API tests
- Search: `GET /rooms/availability?checkIn=2026-11-12&checkOut=2026-11-14` answers 200 with the exact body listing R7 and R8.
- Book, then book again: Maya books R7 for 12–14 Nov and gets 201 `{"id":"R101",...}`; Omar asks for R7 for 13–15 Nov and gets 409 Unavailable.
- Wrong dates: a booking whose check-out equals its check-in answers 400 InvalidDates as `application/problem+json`.
- Cancel twice: Maya books, `DELETE /reservations/R101` answers 204, and the second `DELETE` answers 404 NotFound.

## After
- Checks: 15 green (12 tests: 8 behaviour and 4 API, plus 3 import-linter contracts kept).
- The seven requests: every answer matched docs/api-check.md exactly.
- Restart check: Maya's second booking (R102) was still there after restarting the app, and R7 stayed booked, because the reservations live in PostgreSQL. The race still double-books; P09 fixes it.

# P09 design notes

- Reservation ids come from a PostgreSQL sequence (`reservation_ids`); the list store uses a counter. Counting rows is itself a race.
- The in-process lock protects the threads of one process only. Two instances have two locks, so the rule has to live in the shared database.
- Chosen repair: exclusion constraint `reservations_no_overlap`, with the pre-check kept for a clean 409. Rejected: the in-process lock, `FOR UPDATE` on a guard row (waited 0.89 s), optimistic version check (loser redoes its work).
- The PostgreSQL store runs the INSERT in a SAVEPOINT and maps SQLSTATE 23P01 on that constraint to `OverlapRejected`; any other IntegrityError is re-raised.

# P10 design notes

- Actor: would serialise bookings per room and move the booking rule out of the database (ADR-003). Rejected.
- Reactive pipeline: built for many stages with backpressure in the protocol; there is only one stage. Rejected.
- Fork-join: nobody waits for the email and it is not part of the booking. Rejected.
- Structured concurrency: right for work the request owns; this work must outlive the request. Rejected.
- Software transactional memory: there is no shared state to compose. Rejected.
- Kept: one bounded queue with a worker, because it is the simplest shape with a limit for one fire-and-forget stage.
- It still cannot survive the process being killed; the transactional outbox (P17) fixes that.

# P11 design notes

- Step 1: the test sends Maya's booking twice with `Idempotency-Key: k-7f3a` and asserts two 201s with identical bodies and one reservation. On the P10 app the retry got `409 Unavailable`: P09's rule sees R7 taken, by Maya.
- Step 4: a duplicate-key error (SQLSTATE 23505 on idempotency_keys) no longer means "something failed". It means "this request has been seen", so the app reads the row stored under the key and answers with that booking.
- Step 5: the same key with a different body is a client bug, so the app answers `422 IdempotencyKeyReused` instead of guessing.
- The key is claimed in the booking's own transaction. A refused booking (409) rolls back and leaves no key behind.

# P12 design notes

- Step 3: the refresh said 404 because the booking was committed on the primary, and the page read the replica, which had not replayed it yet (replay paused to make the moment last).
- Step 4: a write sets a cookie with its time; for 5 seconds that client's reads go to the primary, everybody else's to the replica. The promise is per device, not per person.
- Step 5: a stopped replica costs the app nothing (reads fall back, bookings never needed it). Making every commit wait for the replica turns a stopped replica into bookings that hang and are then saved without an answer.
