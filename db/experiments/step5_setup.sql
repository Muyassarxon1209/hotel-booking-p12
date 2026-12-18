-- Reservations owns this table, so the module boundary of L03 holds: it never writes the rooms table.
CREATE TABLE room_booking_guard (
    room    text PRIMARY KEY,
    version integer NOT NULL DEFAULT 0
);
INSERT INTO room_booking_guard (room) VALUES ('R7'), ('R8');
