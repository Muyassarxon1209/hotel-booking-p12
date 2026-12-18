-- Terminal B. Run \timing on first: the time of the FOR UPDATE line is the wait.
\timing on
BEGIN;
SELECT version FROM room_booking_guard WHERE room = 'R7' FOR UPDATE;  -- stops here until A commits
SELECT count(*) FROM reservations
WHERE room = 'R7' AND status = 'Confirmed' AND check_in < '2026-11-14' AND '2026-11-12' < check_out;  -- 1
COMMIT;
