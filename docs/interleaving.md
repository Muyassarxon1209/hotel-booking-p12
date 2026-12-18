# The interleaving that double-books R7

## What I ran

`tools/race_http.py` sends two `POST /reservations` for room R7, 2026-11-12 to
2026-11-14, at the same moment: one for Maya, one for Omar. The app was started with
`HOTEL_SLOW_STEP=1`.

```
Two bookings for R7, 2026-11-12 to 2026-11-14, sent at the same moment.

Maya -> 201 Created   {"id":"R101","status":"Confirmed","notificationFailed":false}
Omar -> 201 Created   {"id":"R102","status":"Confirmed","notificationFailed":false}

Accepted (201) bookings for R7 on 12-14 Nov: 2
DOUBLE BOOKED: the room has two confirmed reservations for the same nights.
```

```
  id  | room |  check_in  | check_out  |  status
------+------+------------+------------+-----------
 R101 | R7   | 2026-11-12 | 2026-11-14 | Confirmed
 R102 | R7   | 2026-11-12 | 2026-11-14 | Confirmed
(2 rows)
```

## The interleaving, statement by statement

| # | Maya's request | Omar's request | What the database holds |
|---|---|---|---|
| 1 | `BEGIN` | | no confirmed reservation for R7 |
| 2 | `SELECT count(*)` -> 0 | | unchanged |
| 3 | | `BEGIN` | unchanged |
| 4 | | `SELECT count(*)` -> 0 | unchanged: Maya has inserted nothing yet |
| 5 | `INSERT R101` | | R101 exists, uncommitted and invisible to Omar |
| 6 | | `INSERT R102` | both rows exist, each invisible to the other |
| 7 | `COMMIT` | | R101 is now visible to everyone |
| 8 | | `COMMIT` | R101 and R102 are both Confirmed for the same nights |

Both requests read "no clash" and both told the truth when they read it. The gap
between step 2 and step 5 is the whole bug: the check and the save are two
statements, and another transaction fits between them.

## Which anomaly this is

Write skew. Each transaction reads a set of rows (the confirmed reservations that
overlap the stay), finds it empty, and then inserts a different row. It is not a lost
update: neither transaction overwrites the other's row. Repeatable Read does not stop
it, because it only promises that a row you read does not change under you, and no
row either request read changed. Serializable stops it by aborting one transaction.

## The invariant this breaks

> A room never has two Confirmed reservations covering the same night.

## Why SELECT ... FOR UPDATE on the reservations does not help

At step 2 there are no overlapping reservations to lock. `FOR UPDATE` locks the rows a
query returns, and this query returns none. You cannot lock a row that does not exist
yet. That is why Step 5 locks a guard row instead.

## The four repairs, and what each one cost

| Repair | Did it stop the double booking? | What it cost, measured |
|---|---|---|
| In-process lock | With one instance, yes. With two, no. | Nothing, and it is worth nothing: with a second process each has its own lock and the rule is broken again (Step 4: R7 double-booked across ports 5080 and 5081). |
| `SELECT ... FOR UPDATE` on a guard row | Yes | Omar waited **0.89 seconds** at his `FOR UPDATE` for a room he never got. Every booking for a room queues behind the one in front. |
| Optimistic version checking | Yes | **Nobody waited.** Both sessions read `version = 0`; the loser's `UPDATE ... WHERE version = 0` matched 0 rows, so it rolled back and redid its work, including the overlap check. Needs a retry limit. |
| Exclusion constraint | Yes | Covers only a rule inside one table; the violation (SQLSTATE 23P01) must be mapped to a readable 409; it would not switch on until the existing duplicate rows were cleaned up. |

Pessimistic makes the loser wait, optimistic makes the loser redo. Which is better
depends on how often two guests reach for the same room at the same moment.

## Step 4: a second instance (ports 5080 and 5081, one database)

```
Maya -> http://localhost:5080   Omar -> http://localhost:5081

Maya -> 201 Created   {"id":"R103","status":"Confirmed","notificationFailed":false}
Omar -> 201 Created   {"id":"R104","status":"Confirmed","notificationFailed":false}

Accepted (201) bookings for R7 on 12-14 Nov: 2
DOUBLE BOOKED: the room has two confirmed reservations for the same nights.
```

The in-process lock was still there and still working, in each process. Two processes, two locks,
no connection between them.

## Where must a rule live if several processes must obey it?

In something they all share: the database. A lock in each process's memory cannot
make two processes wait for each other.

## What it took to turn the constraint on

The constraint could not simply be added. The table already held the two confirmed
reservations Step 1 created, and PostgreSQL refuses a constraint that existing rows
already break:

```
ERROR:  could not create exclusion constraint "reservations_no_overlap"
DETAIL:  Key (room, daterange(check_in, check_out, '[)'::text))=(R7, [2026-11-12,2026-11-14)) conflicts with key (room, daterange(check_in, check_out, '[)'::text))=(R7, [2026-11-12,2026-11-14)).
```

One of the two bookings had to be cancelled first (the second one, by its real id:
the sequence may already be past R102). In a real hotel somebody would telephone one
of the two guests.

## What I kept

The exclusion constraint, with the pre-check in front of it. It is the only repair no
code path can forget: a new endpoint, a background job, a migration or somebody typing
`INSERT` into `psql` all hit it. The pre-check stays so the ordinary case answers a
clean `409 Unavailable` instead of the app explaining a database error.

## After the repair (run it yourself and paste your ids here)

```
Maya -> 201 Created   {"id":"R1xx","status":"Confirmed","notificationFailed":false}
Omar -> 409 Conflict  {"title":"Unavailable","status":409,"detail":"The room is booked for at least one night of this stay."}

Accepted (201) bookings for R7 on 12-14 Nov: 1
CORRECT: one booking was accepted and one was refused.
```

The same result with both guests on one instance, and with Omar on a second instance
(`python tools/race_http.py http://localhost:5081`). A direct `INSERT` in psql is refused
with `conflicting key value violates exclusion constraint "reservations_no_overlap"`.
