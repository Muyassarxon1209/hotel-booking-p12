# tools/measure_locks.py - Step 5 and Step 6 measured automatically (one command, no psql windows)
import os, threading, time, psycopg

DSN = f"host=localhost port={os.getenv('HOTEL_DB_PORT', '5433')} user=hotel password=hotel dbname=hotel"
OVERLAP = ("SELECT count(*) FROM reservations WHERE room='R7' AND status='Confirmed' "
           "AND check_in < '2026-11-14' AND '2026-11-12' < check_out")
INSERT = ("INSERT INTO reservations (id, guest_name, guest_email, room, check_in, check_out, status) "
          "VALUES (%s, %s, %s, 'R7', '2026-11-12', '2026-11-14', 'Confirmed')")


def reset():
    with psycopg.connect(DSN, autocommit=True) as c:
        c.execute("CREATE TABLE IF NOT EXISTS room_booking_guard (room text PRIMARY KEY, version integer NOT NULL DEFAULT 0)")
        c.execute("INSERT INTO room_booking_guard (room) VALUES ('R7'),('R8') ON CONFLICT DO NOTHING")
        c.execute("UPDATE room_booking_guard SET version = 0")
        c.execute("DELETE FROM reservations")


def run(maya, omar):
    t0 = time.time(); log = []
    def say(who, msg): log.append((time.time() - t0, f"{time.time() - t0:5.2f}s  {who:5} {msg}"))
    a, b = threading.Thread(target=maya, args=(say,)), threading.Thread(target=omar, args=(say,))
    a.start(); b.start(); a.join(); b.join()
    print("\n".join(line for _, line in sorted(log)))


def step5():
    print("=== STEP 5: SELECT ... FOR UPDATE on a guard row (Maya holds her transaction open for 1 s)")
    waited = {}
    def maya(say):
        c = psycopg.connect(DSN); cur = c.cursor(); say("Maya", "BEGIN")
        cur.execute("SELECT version FROM room_booking_guard WHERE room='R7' FOR UPDATE"); say("Maya", "FOR UPDATE returned: Maya holds the lock")
        cur.execute(OVERLAP); say("Maya", f"overlap check sees {cur.fetchone()[0]}")
        time.sleep(1.0)
        cur.execute(INSERT, ("R101", "Maya", "maya@example.com")); say("Maya", "INSERT R101")
        c.commit(); say("Maya", "COMMIT, which releases the lock")
    def omar(say):
        time.sleep(0.1)
        c = psycopg.connect(DSN); cur = c.cursor(); say("Omar", "BEGIN"); say("Omar", "SELECT ... FOR UPDATE ... waiting ...")
        start = time.time(); cur.execute("SELECT version FROM room_booking_guard WHERE room='R7' FOR UPDATE"); waited["s"] = time.time() - start
        say("Omar", "the wait ends, Omar now holds the lock")
        cur.execute(OVERLAP); n = cur.fetchone()[0]; say("Omar", f"overlap check sees {n}")
        say("Omar", "refuses: Unavailable" if n else "would insert"); c.rollback()
    reset(); run(maya, omar)
    print(f"\nOmar waited {waited['s']:.2f} seconds for a room he was never going to get.\n")
    return waited["s"]


def step6():
    print("=== STEP 6: optimistic version check (nobody takes a lock)")
    claim = "UPDATE room_booking_guard SET version = version + 1 WHERE room='R7' AND version = %s"
    def maya(say):
        c = psycopg.connect(DSN); cur = c.cursor(); say("Maya", "BEGIN")
        cur.execute("SELECT version FROM room_booking_guard WHERE room='R7'"); v = cur.fetchone()[0]; say("Maya", f"reads version = {v} (plain SELECT: no lock, no wait)")
        cur.execute(OVERLAP); say("Maya", f"overlap check sees {cur.fetchone()[0]}")
        time.sleep(1.0)
        cur.execute(claim, (v,)); say("Maya", f"UPDATE ... WHERE version = {v} matched {cur.rowcount} rows, so somebody else booked first")
        c.rollback(); say("Maya", "ROLLBACK, then try again")
        cur.execute("SELECT version FROM room_booking_guard WHERE room='R7'"); say("Maya", f"reads version = {cur.fetchone()[0]}")
        cur.execute(OVERLAP); say("Maya", f"overlap check sees {cur.fetchone()[0]} -> refuses: Unavailable"); c.rollback()
    def omar(say):
        time.sleep(0.1)
        c = psycopg.connect(DSN); cur = c.cursor(); say("Omar", "BEGIN")
        cur.execute("SELECT version FROM room_booking_guard WHERE room='R7'"); v = cur.fetchone()[0]; say("Omar", f"reads version = {v} (Omar did not wait either)")
        cur.execute(OVERLAP); say("Omar", f"overlap check sees {cur.fetchone()[0]}")
        cur.execute(claim, (v,)); say("Omar", f"UPDATE matched {cur.rowcount} row, so Omar owns the claim")
        cur.execute(INSERT, ("R102", "Omar", "omar@example.com")); c.commit(); say("Omar", "INSERT R102, COMMIT")
    reset(); run(maya, omar)
    print("\nNobody waited for a lock. The request that lost did its work twice instead.\n")


if __name__ == "__main__":
    step5(); step6()
