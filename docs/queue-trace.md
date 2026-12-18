# What the confirmation email costs, and what a queue does about it

All numbers below come from `python tools/burst.py` against the running app
(`HOTEL_EMAIL_SECONDS=1`: every confirmation email takes one second).
Replace them with the numbers from your own laptop.

## Before: the booking waits for the mail server

`HOTEL_QUEUE_CAPACITY=0` (no queue), `python tools/burst.py 1`:

```
Accepted: 1
Slowest booking: 1057 ms
```

About three milliseconds of real work, and the guest waits a full second because the request
sends the email before it answers. If the mail server were down instead of slow, a booking that
really succeeded would look to the guest like one that failed.

## With a queue: the request answers at once

The email is handed to a background worker. The same booking now takes about 12 ms
(`Slowest booking: 12 ms` in the bounded burst below).

## Why an unbounded queue is not the answer

`HOTEL_QUEUE_CAPACITY=10000`, `python tools/burst.py`:

```
Accepted: 30
Rejected: 0
Slowest booking: 14 ms
Total: 0.1 s

GET /stats
{"notificationsAccepted":30,"notificationsRejected":0,"notificationsCompleted":0,"notificationsQueued":29}
```

Every guest was answered at once, and 29 emails are sitting in memory waiting for a worker that
sends one a second. Nothing refused them.

With a burst of thirty thousand the queue would hold thirty thousand jobs and the process would
run out of memory, taking the bookings down with the emails. A mail-server problem would become a
booking outage, which is exactly what moving the email out of the request was meant to prevent.

## With a bound, and counted rejections

Default capacity of 10, `python tools/burst.py`:

```
Accepted: 30
Rejected: 0
Slowest booking: 12 ms

GET /stats
{"notificationsAccepted":11,"notificationsRejected":19,"notificationsCompleted":0,"notificationsQueued":10}
```

Eleven seconds later:

```
{"notificationsAccepted":11,"notificationsRejected":19,"notificationsCompleted":11,"notificationsQueued":0}
```

All 30 bookings succeeded: a refused email is not a refused room. 19 guests have a reservation
nobody told them about, which is a real cost, but a counted and visible one. accepted (11) =
completed (11) + queued (0): everything the queue took, it finished.

`notificationsRejected` above zero in normal running means the bound, the worker count or the
sender is wrong, and `notificationsQueued` tells you which.

## What stopping the app does

Ctrl+C right after a burst, with the drain:

```
Stopping the app with 11 confirmations accepted and 1 sent so far...
Draining the notification queue: 9 to go
Notification worker stopped.
accepted=11  completed=11  queued=0
Nobody was owed an email.
```

Without the drain the queued jobs would be thrown away with the process.

## What this design still loses

A polite shutdown (Ctrl+C, a normal deploy) loses nothing. A killed process (`kill -9`, a crashed
container, a power cut) loses everything still on the queue, and no counter changes and nothing
is logged: nobody remembers that those guests were owed an email. The honest fix is to write the
job into the database in the same transaction as the booking, so the two are saved or lost
together. That is the transactional outbox, and P17 builds it.
