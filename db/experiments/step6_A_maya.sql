-- Terminal A: plain reads, then run ALL of terminal B, then come back for the UPDATE.
BEGIN;
SELECT version FROM room_booking_guard WHERE room = 'R7';  -- 0, no lock
SELECT count(*) FROM reservations
WHERE room = 'R7' AND status = 'Confirmed' AND check_in < '2026-11-14' AND '2026-11-12' < check_out;  -- 0
-- >>> run all of terminal B now <<<
UPDATE room_booking_guard SET version = version + 1 WHERE room = 'R7' AND version = 0;  -- UPDATE 0: lost
ROLLBACK;
-- Retry from the start, re-reading EVERYTHING (also the overlap check):
BEGIN;
SELECT version FROM room_booking_guard WHERE room = 'R7';  -- 1
SELECT count(*) FROM reservations
WHERE room = 'R7' AND status = 'Confirmed' AND check_in < '2026-11-14' AND '2026-11-12' < check_out;  -- 1: refuse
COMMIT;
