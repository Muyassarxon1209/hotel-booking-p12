# ADR-006: reads that may be a moment old go to a replica

## Status
Accepted (P12)

## Context
The hotel app sends every read and every write to one PostgreSQL. Reads far outnumber writes: every
booking is preceded by searches, and every booking page is refreshed. A second PostgreSQL that copies the
first (a replica) can take the reads - but it copies a moment later. Measured (docs/replica-lag.md) the
replica was caught up when nothing was happening and about 138 ms behind one second after a burst of
200 000 rows (32 MB behind straight after it). A guest who books and refreshes within that moment is told
her booking does not exist.

## Decision
Writes, and every read inside a write, go to the primary: the pre-check, the idempotency key and the
INSERT all run in the booking's transaction there.

Reads that may be a moment old go to the replica:
  - GET /rooms/availability (on a cache miss)
  - GET /reservations/{id}

Except for a guest who has just written. A booking (201) or a cancel (204) sets the cookie
hotel-wrote-at; for 5 seconds after it, that client's reads go to the primary. 5 s is far more than the
worst lag measured.

If the replica is stopped, restarting or refusing connections, the read is asked again on the primary.
Every read that a database answered carries Hotel-Read-From: primary or replica (a search that Redis
answered has none).

The primary does not wait for the replica before it confirms a booking (asynchronous replication).

## Consequences
The replica takes every read except those of guests who wrote in the last five seconds. A guest always
sees her own booking and her own cancel on the device she made them from.

Someone else may see the hotel up to the replica's lag behind. A search that misses the cache straight
after a booking can read the replica before it has the booking and put that answer in the cache, where it
stays for the cache's 30 seconds. The guest who acts on it is refused with 409 by the primary's exclusion
constraint, so the room is never sold twice - she is told late. That cached answer reaches the guest who
booked too: her search with the cookie still asks Redis first. Her booking page is never cached, so it is
always right.

The promise belongs to the device. Maya on her laptop has no cookie and reads the replica like anybody
else.

Five seconds is a guess about the future: a replica that falls further behind than that (a long burst, a
replica restarting) breaks the promise again.

A replica that takes the connection and then never answers - frozen, or behind a network that drops
packets silently - is not detected. Reads sent to it wait, and where waiting reads hold threads the
bookings also need, that can stall the bookings too. Limiting that wait is a timeout (L06.1); P12 does not
add one.

If the primary is lost, bookings the replica had not received yet are lost with it: the guest was told
they were made. A replica for reads does not protect bookings.

## Rejected
Every read on the primary: correct, and the replica does nothing.

Waiting for the replica before confirming (synchronous_commit = remote_apply): no read is ever stale, but
every booking waits for a second machine, and while the replica is down no booking is confirmed at all -
Step 5 shows the booking waiting with no answer, and then saved without the guest being told.

Remembering the guest's last write position (the LSN) and using the replica only once it has replayed that
far: precise, and no window to guess. It needs a query to the replica on every read and the position
carried in the cookie; worth it when five seconds is too long or too short to be safe.
