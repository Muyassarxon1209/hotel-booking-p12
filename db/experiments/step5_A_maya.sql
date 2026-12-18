-- Terminal A. Run down to the overlap check, then start terminal B, wait ~1 s, then finish.
BEGIN;
SELECT version FROM room_booking_guard WHERE room = 'R7' FOR UPDATE;
SELECT count(*) FROM reservations
WHERE room = 'R7' AND status = 'Confirmed' AND check_in < '2026-11-14' AND '2026-11-12' < check_out;  -- 0
-- >>> start terminal B now <<<
INSERT INTO reservations (id, guest_name, guest_email, room, check_in, check_out, status)
VALUES ('R101', 'Maya', 'maya@example.com', 'R7', '2026-11-12', '2026-11-14', 'Confirmed');
COMMIT;  -- the lock is released here; only now does terminal B move
