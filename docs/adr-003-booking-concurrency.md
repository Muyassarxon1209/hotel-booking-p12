# ADR-003: Protect the booking rule in the database

- Status: accepted
- Date: 2026-12-09
- Supersedes: nothing. Extends ADR-001 (the modular monolith).

## Context

The booking rule is: a room never has two Confirmed reservations covering the same
night. Until now that rule lived only in `BookingService.reserve`, which checks for an
overlap and then saves. With one request at a time it holds. With two requests at the
same moment it does not: both read "no clash", both insert, both commit, and the room
is double-booked. `tools/race_http.py` reproduces it every run, and
`docs/interleaving.md` has the statement-by-statement trace.

The anomaly is write skew, so Repeatable Read does not stop it, and
`SELECT ... FOR UPDATE` on the reservations does not either: at check time there is no
overlapping row to lock.

## Decision

Enforce the rule in PostgreSQL with an exclusion constraint:

```sql
CREATE EXTENSION IF NOT EXISTS btree_gist;

ALTER TABLE reservations
    ADD CONSTRAINT reservations_no_overlap
    EXCLUDE USING gist (
        room WITH =,
        daterange(check_in, check_out, '[)') WITH &&
    ) WHERE (status = 'Confirmed');
```

Keep the pre-check in `BookingService.reserve`: it answers the ordinary case with a
readable `409 Unavailable`; the constraint is what makes the rule true. When the
constraint fires, the PostgreSQL store recognises it by SQLSTATE `23P01` and constraint
name, raises `OverlapRejected`, and the service answers the same `Unavailable`. The
INSERT runs inside a SAVEPOINT so a refused row does not poison the request's
transaction. Reservation ids come from a sequence, because counting rows is a second
race.

## Alternatives considered

**An in-process lock.** A mutex around check-then-save. Correct with one instance and
worthless with two: each process has its own mutex. We ran that experiment in Step 4
and watched the double booking return. Rejected: `docs/capacity.md` assumes we can add
instances.

**`SELECT ... FOR UPDATE` on a guard row.** One row per room in `room_booking_guard`,
locked at the start of every booking. Correct, and the one to reach for when a rule is
too complicated for a constraint. Measured: the second booking waited **0.89 s** for a
room it never got. Rejected here because it serialises every booking for a room, holds
the lock until commit, and needs a guard row for every room forever, including rooms
added later.

**Optimistic version checking.** The same guard row with a `version` column, updated
with the old version in the `WHERE`; no match means someone else booked first. Measured:
nobody waited, the loser rolled back and did its work twice. Correct, and better than a
lock when clashes are rare. Rejected because it costs more code in every write path,
needs a retry limit, and still leaves the rule enforceable only by code that remembers.

**Serializable isolation.** Correct and needs no schema change. Rejected for now:
every transaction would have to handle serialization failures and retry. Worth
revisiting if a second write-skew rule appears.

## Consequences

- The rule is true however a reservation is written: the app, a `psql` session, a
  future endpoint or a background job.
- A booking can now fail with a constraint violation. The store maps it to
  `OverlapRejected` and the guest gets `409`; this is covered by tests.
- The constraint only covers a rule inside the `reservations` table. A rule that spans
  tables needs one of the rejected alternatives.
- Writing a reservation also maintains a GiST index, so writes are slightly more
  expensive. At the load in `docs/capacity.md` this does not matter.
- `db/init.sql` and the running database must both change, because `init.sql` runs
  only when the database is created.
- The constraint could not be added while two Confirmed reservations already overlapped.
  We had to cancel the second one first. Any future constraint on live data needs the
  same clean-up.
- The constraint is checked when a row is inserted or its status changes. Re-confirming
  a cancelled booking would be checked at commit and surface as a raw `IntegrityError`;
  map it if such a flow is ever added.

## When to revisit

- When a second rule needs protecting that does not fit in one table.
- When bookings become frequent enough for the GiST index writes to show up in a
  measurement.
- When more than one service writes reservations, at which point the constraint stops
  being an optimisation and becomes the only thing holding the rule.
