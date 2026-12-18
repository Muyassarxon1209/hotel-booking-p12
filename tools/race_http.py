# tools/race_http.py
"""Sends two POST /reservations for the same room and the same nights at the same moment, and
prints what each one got back.

  python tools/race_http.py                          both requests to http://localhost:5080
  python tools/race_http.py http://localhost:5081    Omar's request to the second instance

Start the app with HOTEL_SLOW_STEP=1 first. Without it the gap between the check and the save is
too small to land in reliably, and the race shows up only now and then.

Maya's request goes first and Omar's 500 ms later, so the two reach the gap together and leave it
in a known order. That makes the output the same on every run; it is not what makes the bug
possible. The bug is possible because checking and saving are two separate statements.

A warm-up GET is sent first: the first request to a freshly started app pays for connection pools
and imports, which could cost more than Maya's head start. The count printed at the end is the
number of 201 answers; the database has the final word, so check it in psql too.
"""
from __future__ import annotations

import json
import sys
import threading
import urllib.error
import urllib.request

MAYA = {"guestName": "Maya", "guestEmail": "maya@example.com", "room": "R7",
        "checkIn": "2026-11-12", "checkOut": "2026-11-14"}
OMAR = {**MAYA, "guestName": "Omar", "guestEmail": "omar@example.com"}
REASONS = {201: "201 Created", 409: "409 Conflict", 400: "400 Bad Request"}


def book(base: str, body: dict) -> str:
    request = urllib.request.Request(f"{base}/reservations", method="POST",
                                     data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request) as response:
            return f"{REASONS.get(response.status, response.status)}   {response.read().decode()}"
    except urllib.error.HTTPError as error:
        return f"{REASONS.get(error.code, error.code)}  {error.read().decode()}"


def warm_up(base: str) -> None:
    """A search touches the connection pool and the query path without inserting anything."""
    with urllib.request.urlopen(f"{base}/rooms/availability?checkIn=2030-01-01&checkOut=2030-01-02") as response:
        response.read()


def main() -> None:
    maya_base = "http://localhost:5080"
    omar_base = sys.argv[1] if len(sys.argv) > 1 else maya_base
    answers: dict[str, str] = {}

    warm_up(maya_base)
    if omar_base != maya_base:
        warm_up(omar_base)

    print("Two bookings for R7, 2026-11-12 to 2026-11-14, sent at the same moment.")
    if omar_base != maya_base:
        print(f"Maya -> {maya_base}   Omar -> {omar_base}")
    print()

    maya_request = threading.Thread(target=lambda: answers.update(Maya=book(maya_base, MAYA)))
    omar_request = threading.Thread(target=lambda: answers.update(Omar=book(omar_base, OMAR)))
    maya_request.start()
    threading.Event().wait(0.5)  # Omar clicks a moment after Maya
    omar_request.start()
    maya_request.join()
    omar_request.join()

    print(f"Maya -> {answers['Maya']}")
    print(f"Omar -> {answers['Omar']}")
    print()
    accepted = sum(1 for answer in answers.values() if answer.startswith("201"))
    print(f"Accepted (201) bookings for R7 on 12-14 Nov: {accepted}")
    print("DOUBLE BOOKED: the room has two confirmed reservations for the same nights."
          if accepted > 1 else "CORRECT: one booking was accepted and one was refused.")


if __name__ == "__main__":
    main()
