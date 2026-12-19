# How far behind the replica runs

> The numbers in this file were measured by an automated run of the course steps on Linux with
> PostgreSQL 16, primary and replica on one machine. Re-run Step 2 and Step 5 on your own laptop
> (PostgreSQL 18 in Docker) and replace them with yours. The pattern will not change.

## Step 2: the lag, quiet and under a burst

| Moment | replay_lag | bytes_behind |
| --- | --- | --- |
| Nothing happening | empty (caught up) | 0 |
| Straight after inserting 200 000 rows | 0.5 ms (old) | 32,094,304 |
| One second later | 137.8 ms | 0 |

Three bursts took 359, 323 and 325 ms until the replica had the last row (measured by polling the
replica, so these include the polling).

Straight after the burst, replay_lag still showed the last quiet measurement: it is the lag of the last
change the replica confirmed, not of the change it is still applying. **bytes_behind is the number to
trust right after a large write.**

So a read sent to the replica within a few hundred milliseconds of a large write can miss it, and a read
within a millisecond or two of a single booking can too.

## What one commit costs with the replica involved

Median of 100 single-row commits (95th percentile in brackets), both servers on one machine:

| Setting | Time per commit |
| --- | --- |
| Do not wait for the replica (local) | 0.3 ms (0.4) |
| Wait until the replica has it on disk (on) | 0.3 ms (0.4) |
| Wait until the replica has applied it (remote_apply) | 0.3 ms (0.4) |

On one machine the replica is a few microseconds away, so the waiting barely shows. Between two cities
every one of those waits would add a network round trip to every booking.

## Step 5: when a machine stops

- **Experiment 1: stop the replica.** Reads answer from the primary (`Hotel-Read-From: primary`) and the
  app prints "The replica did not answer ... reading from the primary". Bookings never needed the replica:
  a booking answered 201 in about 5 ms. Nothing broke; the replica only lost its reads.
- **Experiment 2: every commit waits for the replica (`remote_apply`), then stop it.** With the wait on,
  `sync_state` was `sync` and a booking answered 201 in 36.9 ms; a read with no cookie straight
  after it already found the booking on the replica. After `docker compose stop replica`, a booking got **no
  answer at all** (`curl` gave up: `000 in 10.001880 s`). In psql the booking's COMMIT was in wait_event `SyncRep`,
  and the guest's reservation count was 0 while it waited. When the replica came back, the count became
  1: the booking was made, and the guest was never told.
- Put back: `ALTER SYSTEM RESET synchronous_standby_names; ALTER SYSTEM RESET synchronous_commit;
  SELECT pg_reload_conf();` and `sync_state` is `async` again.
