-- Run once against the ALREADY RUNNING database (init.sql only runs when the database is created).
CREATE SEQUENCE reservation_ids START 101;
SELECT setval('reservation_ids', GREATEST(101, (SELECT count(*) FROM reservations) + 101), false);
