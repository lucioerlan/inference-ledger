"""Turn one reviewed OpenCost allocation export into a finance snapshot.

This tool never sends data. Export a single UTC window, apply the ownership
map outside this process and pipe the result into stdin.
"""
import argparse
import json
import re
import sys
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, ROUND_HALF_EVEN

NAME = re.compile(r"[a-z0-9][a-z0-9._-]{0,62}")


def field(value):
    if not isinstance(value, str) or not NAME.fullmatch(value):
        raise ValueError("Invalid allocation label")
    return value


def snapshot(rows, day, revision, owners):
    if not isinstance(rows, list) or len(rows) > 250 or not 1 <= revision <= 2_000_000_000:
        raise ValueError("Check snapshot bounds")
    start = datetime.combine(day, time(), timezone.utc)
    seen = {}
    for row in rows:
        if row["currency"] != "USD":
            raise ValueError("Unexpected currency")
        window = row["window"]
        if (datetime.fromisoformat(window["start"]) != start
                or datetime.fromisoformat(window["end"]) != start + timedelta(days=1)):
            raise ValueError("Unexpected window")
        props = row["properties"]
        cluster, namespace, workload = (field(props[k]) for k in ("cluster", "namespace", "controller"))
        if (cluster, namespace) not in owners:
            raise ValueError("Unmapped namespace")
        key = (cluster, namespace, workload)
        if key in seen:
            raise ValueError("Group by cluster, namespace and controller before export")
        amount = Decimal(str(row["totalCost"]))
        if not amount.is_finite() or not 0 <= amount <= 10**9:
            raise ValueError("Invalid cost")
        nano = int((amount * 10**9).to_integral_value(rounding=ROUND_HALF_EVEN))
        seen[key] = dict(cluster=cluster, namespace=namespace, workload=workload, nano_usd=nano)
    if not seen:
        raise ValueError("Submit a deliberate empty reset directly to the API")
    return dict(event_id=f"oc-{day.isoformat()}-{revision}", kind="allocation",
                occurred_at=start.isoformat(), revision=revision,
                items=[seen[key] for key in sorted(seen)])


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--day", type=date.fromisoformat, required=True)
    parser.add_argument("--revision", type=int, required=True)
    parser.add_argument("--owner", action="append", required=True, metavar="CLUSTER:NAMESPACE")
    args = parser.parse_args()
    try:
        payload = json.dumps(snapshot(
            json.load(sys.stdin, parse_float=Decimal), args.day, args.revision,
            {tuple(x.split(":")) for x in args.owner},
        ), separators=(",", ":"))
        # Include the newline from print for callers sending stdout verbatim.
        # Splitting one replacement into multiple revisions would erase costs.
        if len(payload.encode("utf-8")) + 1 > 65536:
            raise SystemExit("Allocation exceeds 64 KiB. Regroup the complete export before delivery.")
        print(payload)
    except (KeyError, TypeError, ValueError, ArithmeticError) as exc:
        raise SystemExit(f"Rejected allocation export ({type(exc).__name__})") from None
