"""Smoke test against a running stack (docker compose up): the demo questions over /v1/chat.

Usage: python scripts/smoke.py [base_url]     (default http://localhost:8090). Stdlib only.
Checks the tool results (deterministic), not the model's wording.
"""

from __future__ import annotations

import json
import sys
import urllib.request

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8090"


def chat(message: str) -> list[tuple[str, dict]]:
    req = urllib.request.Request(
        f"{BASE}/v1/chat",
        data=json.dumps({"session_id": "smoke", "message": message}).encode(),
        headers={"Content-Type": "application/json"},
    )
    events, name = [], None
    with urllib.request.urlopen(req, timeout=90) as resp:  # noqa: S310
        for raw in resp:
            line = raw.decode("utf-8").rstrip("\n")
            if line.startswith("event:"):
                name = line.split(":", 1)[1].strip()
            elif line.startswith("data:") and name:
                events.append((name, json.loads(line.split(":", 1)[1])))
                name = None
    return events


def tool_data(events, tool):
    calls = {d["id"]: d["name"] for e, d in events if e == "tool_call"}
    return [d["data"] for e, d in events if e == "tool_result" and calls.get(d["id"]) == tool]


def text(events) -> str:
    return "".join(d["text"] for e, d in events if e == "token")


CASES = [
    (
        "Can I fly from Berlin to Lisbon directly?",
        lambda ev: (
            any(
                r["origin"]["code"] == "SXF"
                for d in tool_data(ev, "find_direct_routes")
                for r in d["results"]
            )
            and "histor" in text(ev).lower()
        ),
    ),
    (
        "Flights from Portland to San Jose?",
        lambda ev: any(d["status"] == "ambiguous" for d in tool_data(ev, "find_direct_routes")),
    ),
    (
        "I want to go from Berlin Tegel (TXL) to Lisbon. If there is no direct flight, what are my "
        "options with one stop?",
        lambda ev: bool(tool_data(ev, "suggest_alternative_routes")),
    ),
    (
        "Are there seats tomorrow, and what does it cost?",
        lambda ev: any(
            w in text(ev).lower() for w in ("not have", "don't have", "no price", "cannot")
        ),
    ),
]

failed = 0
for question, check in CASES:
    events = chat(question)
    ok = events and events[-1][0] == "final" and check(events)
    failed += not ok
    print(f"{'PASS' if ok else 'FAIL'}  {question}")
    if not ok:
        print("      last events:", [e for e, _ in events][-5:], "|", text(events)[:200])
sys.exit(1 if failed else 0)
