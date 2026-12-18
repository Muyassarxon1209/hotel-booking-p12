BEGIN;
SELECT version FROM room_booking_guard WHERE room = 'R7';  -- 0, the same 0 A read
SELECT count(*) FROM reservations
WHERE room = 'R7' AND status = 'Confirmed' AND check_in < '2026-11-14' AND '2026-11-12' < check_out;  -- 0
UPDATE room_booking_guard SET version = version + 1 WHERE room = 'R7' AND version = 0;  -- UPDATE 1
INSERT INTO reservations (id, guest_name, guest_email, room, check_in, check_out, status)
VALUES ('R102', 'Omar', 'omar@example.com', 'R7', '2026-11-12', '2026-11-14', 'Confirmed');
COMMIT;
