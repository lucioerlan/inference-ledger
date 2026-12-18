"""Reconstruct a pinned provider breakdown from immutable journal receipts."""
from datetime import date
from pathlib import Path

from .domain import Rejected, Tenant
from .store import context

QUERY = Path(__file__).with_suffix(".sql").read_text(encoding="utf-8")
PAGE_SIZE = 50


def render(rows):
    if not rows:
        raise Rejected("snapshot_missing", 404)

    head = rows[0]
    receipt = head["receipt"]
    if (head["first_version"] != 1 or head["entries"] != head["version"]
            or receipt.get("version") != head["version"] or not head["complete"]
            or str(head["provider"]) != receipt.get("provider_nano_usd")):
        raise Rejected("journal_mismatch", 503)

    models = [
        {
            "model": row["model"],
            "attempts": str(row["attempts"]),
            "input_tokens": str(row["input_tokens"]),
            "output_tokens": str(row["output_tokens"]),
            "charge_nano_usd": str(row["charge"]),
        }
        for row in rows[:PAGE_SIZE] if row["model"] is not None
    ]
    return {
        "day": receipt["day"],
        "version": head["version"],
        "provider_nano_usd": receipt["provider_nano_usd"],
        "infrastructure_nano_usd": receipt["infrastructure_nano_usd"],
        "estimated_total_nano_usd": receipt["estimated_total_nano_usd"],
        "invoice_nano_usd": receipt["invoice_nano_usd"],
        "variance_nano_usd": receipt["variance_nano_usd"],
        "models": models,
        "next_after": models[-1]["model"] if len(rows) > PAGE_SIZE else None,
    }


def breakdown(db, tenant: Tenant, day: date, version: int | None, after: str | None):
    if after is not None and version is None:
        raise Rejected("version_required", 422)
    context(db, tenant)
    rows = db.execute(QUERY, {
        "tenant": tenant.name, "day": day, "version": version,
        "after": after, "limit": PAGE_SIZE + 1,
    }).fetchall()
    return render(rows)
