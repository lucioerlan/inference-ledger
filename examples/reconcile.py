"""Show an invoice drifting out of balance and matching after late delivery."""
import json
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

base = "http://127.0.0.1:18085/v1"
keys = json.loads(Path(".local/tokens.json").read_text())
day = (datetime.now(timezone.utc) - timedelta(days=1)).date().isoformat()


def send(role, fact=None, report="changes"):
    path = "/events" if fact else f"/days/{day}/{report}"
    body = json.dumps({"occurred_at": day + "T12:00:00Z", **fact}).encode() if fact else None
    headers = {"Authorization": "Bearer " + keys[role], "Content-Type": "application/json"}
    with urllib.request.urlopen(urllib.request.Request(base + path, body, headers), timeout=6) as r:
        value = json.load(r)
        print(r.status, value)
        return value


def usage(name):
    return {"kind": "usage", "event_id": name + "-" + day, "model": "remote",
            "input_tokens": 200_000, "output_tokens": 100_000}


first = send("meter", usage("first"))
assert first == send("meter", usage("first"))
send("finance", {"kind": "allocation", "revision": 1, "event_id": "infra-" + day,
                 "items": [{"cluster": "east", "namespace": "search", "workload": "api",
                            "nano_usd": 300_000_000}]})
send("finance", {"kind": "invoice", "revision": 1, "event_id": "bill-" + day,
                 "nano_usd": 1_000_000_000})
before = send("reader", report="attribution?version=3")
last = send("meter", usage("late"))
assert last["estimated_total_nano_usd"] == "1300000000"
assert last["variance_nano_usd"] == "0"
assert [x["reconciliation"] for x in send("reader")] == ["pending", "drift", "matched"]
assert before == send("reader", report="attribution?version=3")
assert before["models"][0]["charge_nano_usd"] == "500000000"
assert send("reader", report="attribution")["models"][0]["attempts"] == "2"
