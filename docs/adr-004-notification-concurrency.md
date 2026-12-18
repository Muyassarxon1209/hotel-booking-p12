# ADR-004: Send confirmation emails from a bounded queue

- Status: accepted
- Date: 2026-12-17
- Supersedes: nothing. Extends ADR-003 (the booking rule in the database).

## Context

Sending the confirmation email inside the booking request made a booking of about 3 ms of real
work take a full second (`docs/queue-trace.md`: 1057 ms). The guest waits for a mail server for no
reason: the room is theirs the moment the reservation is committed, and the email only repeats what
the 201 response already said.

Taking it out of the request needs somewhere to put it, and the obvious first answer, an unbounded
queue, trades a slow request for an unbounded memory leak. A burst of 30 bookings left 29 jobs in
memory; a burst of 30,000 would leave 30,000, and the process would die taking the bookings with it.

## Decision

Send confirmations from a **bounded in-memory queue** drained by a background worker.

- The queue holds 10 jobs (`HOTEL_QUEUE_CAPACITY`) and there is 1 worker (`HOTEL_QUEUE_WORKERS`).
- When the queue is full a job is **refused and counted**, not waited for. The booking still
  succeeds: a confirmation is not a booking.
- Four counters are published on `GET /stats`: accepted, rejected, completed and queued, with the
  invariant `accepted = completed + queued` once nothing is in flight.
- Stopping the app drains the queue before the worker stops.

The concurrency model is **one bounded queue with a worker**: the simplest thing that has a limit.
The alternatives below are reasonable and all bigger.

## Alternatives considered

**No queue: keep sending inside the request.** Simplest, and rejected by the measurement: every
guest waits a second, and a mail-server outage becomes a booking outage.

**An unbounded queue.** One line shorter, and it has no answer to a consumer that is slower than
the producer for long enough: memory grows until the process dies. The limit would be the machine,
chosen by accident.

**An actor per room.** Messages per room handled one at a time. It would also serialise a room's
bookings, which moves the booking rule out of the database that ADR-003 just chose, and it is a far
larger change than sending an email needs.

**A reactive pipeline.** Backpressure is part of the protocol and it composes well across many
stages. We have one stage, and the library and operators are a lot to take on for one email.

**Fork-join.** Wrong shape twice over: the email is not part of the booking, and nobody waits for it.

**Structured concurrency.** The right default for work the request owns, because the task cannot
outlive its scope. That is exactly why it does not fit: the email must outlive the request.

**Software transactional memory.** Composes shared in-memory state without locks. There is no
shared state to compose; the queue is the only shared thing and it is already thread-safe.

## Consequences

- A booking answers in milliseconds and no longer depends on the mail server being up.
- Under a burst some guests get a room and no email. That is now a counted, visible number
  (`notificationsRejected`: 19 of 30 in our burst) instead of a silent delay.
- The counters are the monitoring. A rejected count above zero in normal running means the bound or
  the worker count is wrong.
- The queue is in memory. A clean shutdown drains it; `kill -9` loses it, and nothing records what
  was lost.
- The booking and the confirmation now succeed and fail independently.

## When to revisit

- When a lost confirmation stops being acceptable: that is the transactional outbox, and P17.
- When `notificationsRejected` is regularly above zero.
- When a second kind of background job appears; two hand-rolled queues is where a real job runner
  starts to be cheaper.
