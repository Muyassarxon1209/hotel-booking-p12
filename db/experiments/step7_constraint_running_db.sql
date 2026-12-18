-- Step 7 on the RUNNING database. init.sql only runs when a database is created.
-- 1) Try the ALTER below first and read the error: Step 1 left two Confirmed rows for R7.
-- 2) Find the second booking and cancel it (use YOUR id: the sequence may be past 102):
--      SELECT id FROM reservations WHERE room='R7' AND status='Confirmed' ORDER BY id;
--      UPDATE reservations SET status = 'Cancelled' WHERE id = '<the second id>';
-- 3) Then run this:
CREATE EXTENSION IF NOT EXISTS btree_gist;
ALTER TABLE reservations
    ADD CONSTRAINT reservations_no_overlap
    EXCLUDE USING gist (
        room WITH =,
        daterange(check_in, check_out, '[)') WITH &&
    ) WHERE (status = 'Confirmed');
-- 4) The guard table is no longer needed:
DROP TABLE IF EXISTS room_booking_guard;
-- 5) Prove no code path can get round it. This must be refused:
--    INSERT INTO reservations VALUES ('R999','Direct Insert','direct@example.com','R7','2026-11-13','2026-11-15','Confirmed');
