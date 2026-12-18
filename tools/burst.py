# tools/burst.py
"""Sends bookings one after another to http://localhost:5080 and reads GET /stats at the end.

  python tools/burst.py        30 bookings (the burst of Steps 3 and 5)
  python tools/burst.py 1      one booking (Step 1: what does a single booking cost?)

Every booking is for room R7, one night each, on 30 different nights of 2027, so none of them
clashes with another. The bookings are cancelled again at the end, so you can run it repeatedly.
Start the app first (HOTEL_EMAIL_SECONDS=1 makes every confirmation email take a second).
"""
from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.request
from datetime import date, timedelta

BASE = "http://localhost:5080"


def call(method: str, path: str, body: dict | None = None) -> tuple[int, str]:
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(f"{BASE}{path}", method=method, data=data,
                                     headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request) as response:
            return response.status, response.read().decode()
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode()


def main() -> None:
    count = int(sys.argv[1]) if len(sys.argv) > 1 else 30
    first_night = date(2027, 1, 1)
    accepted, rejected, slowest, created = 0, 0, 0.0, []

    call("GET", "/stats")  # warm-up: the first request to a fresh app is always the slowest
    print(f"Sending {count} bookings, one after another...\n")
    started = time.perf_counter()
    for number in range(count):
        night = first_night + timedelta(days=number)
        body = {"guestName": f"Guest {number}", "guestEmail": f"guest{number}@example.com", "room": "R7",
                "checkIn": night.isoformat(), "checkOut": (night + timedelta(days=1)).isoformat()}
        begun = time.perf_counter()
        status, text = call("POST", "/reservations", body)
        slowest = max(slowest, time.perf_counter() - begun)
        if status == 201:
            accepted += 1
            created.append(json.loads(text)["id"])
        else:
            rejected += 1
    total = time.perf_counter() - started

    print(f"Accepted: {accepted}")
    print(f"Rejected: {rejected}")
    print(f"Slowest booking: {slowest * 1000:.0f} ms")
    print(f"Total: {total:.1f} s\n")

    _, stats_text = call("GET", "/stats")
    print("GET /stats")
    stats = json.loads(stats_text)
    print(json.dumps({key: value for key, value in stats.items() if key.startswith("notifications")},
                     separators=(",", ":")) if "notificationsAccepted" in stats else stats_text)
    print()

    if "notificationsAccepted" in stats:
        if stats["notificationsRejected"] > 0:
            print(f"Every booking was accepted - all {accepted} guests have their rooms - and "
                  f"{stats['notificationsRejected']} confirmation emails were refused on purpose, because the queue "
                  "was full. The booking and the email now succeed and fail separately, which is the whole point.")
        elif stats["notificationsQueued"] > 0:
            print(f"Every guest was answered at once - and {stats['notificationsQueued']} emails are sitting in "
                  "memory, waiting for a worker. Nothing refused them, and nothing would have refused 30,000.")
        else:
            print("The queue kept up: nothing is waiting and nothing was refused.")
    else:
        print("This app has no queue: each booking waited for its own email.")

    for reservation_id in created:  # tidy up, so the next run finds the nights free
        call("DELETE", f"/reservations/{reservation_id}")


if __name__ == "__main__":
    main()
