"""One transaction per event. No external calls inside the row lock."""
from psycopg.types.json import Jsonb

from .domain import AllocationSnapshot, Fact, Invoice, Rejected, Tenant, Usage, signals, validate_window


def context(db, tenant: Tenant):
    db.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
    db.execute("SET LOCAL TIME ZONE 'UTC'")
    db.execute("SET LOCAL statement_timeout = '4s'")
    db.execute("SET LOCAL lock_timeout = '1500ms'")
    db.execute("SELECT set_config('inference.tenant', %s, true)", (tenant.name,))


def summary(row):
    provider, infra = int(row["provider"]), int(row["infrastructure"])
    invoice = None if row["invoice"] is None else int(row["invoice"])
    return {
        "day": row["day"].isoformat(),
        "version": row["version"],
        "provider_nano_usd": str(provider),
        "infrastructure_nano_usd": str(infra),
        "estimated_total_nano_usd": str(provider + infra),
        "invoice_nano_usd": None if invoice is None else str(invoice),
        "variance_nano_usd": None if invoice is None else str(invoice - provider),
        "budget_nano_usd": str(row["budget"]),
        "tolerance_nano_usd": str(row["tolerance"]),
        "budget_state": row["budget_state"],
        "reconciliation": row["reconciliation"],
        "allocation_revision": row["allocation_revision"],
        "invoice_revision": row["invoice_revision"],
    }


def apply(db, row, fact: Fact):
    pricing = None
    if isinstance(fact, Usage):
        price = db.execute("""
            SELECT * FROM inference.price WHERE model = %s AND effective_at <= %s
            ORDER BY effective_at DESC LIMIT 1
        """, (fact.model, fact.occurred_at)).fetchone()
        if not price:
            raise Rejected("price_missing", 422)
        cost = fact.input_tokens * price["input_rate"] + fact.output_tokens * price["output_rate"]
        row["provider"] = int(row["provider"]) + cost
        pricing = {
            "effective_at": price["effective_at"].isoformat(),
            "input_rate": price["input_rate"],
            "output_rate": price["output_rate"],
            "cost_nano_usd": str(cost),
        }
    else:
        key = fact.kind + "_revision"
        if fact.revision != row[key] + 1:
            raise Rejected("revision_conflict")
        row[key] = fact.revision
        if isinstance(fact, Invoice):
            row["invoice"] = fact.nano_usd
        elif isinstance(fact, AllocationSnapshot):
            row["infrastructure"] = sum(item.nano_usd for item in fact.items)
    row["version"] += 1
    variance = None if row["invoice"] is None else int(row["invoice"]) - int(row["provider"])
    row["budget_state"], row["reconciliation"] = signals(
        int(row["provider"]) + int(row["infrastructure"]), int(row["budget"]),
        variance, int(row["tolerance"]),
    )
    return pricing


def record(db, tenant: Tenant, fact: Fact):
    """Caller owns a READ COMMITTED transaction and a dict_row connection."""
    context(db, tenant)
    payload = fact.model_dump(mode="json")
    # Lock by ID before checking age. A concurrent replay gets the original
    # receipt even when the 90-day acceptance window has just closed.
    db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
               (tenant.name + ":" + fact.event_id,))
    existing = db.execute("""
        SELECT payload, receipt FROM inference.journal WHERE tenant=%s AND event_id=%s
    """, (tenant.name, fact.event_id)).fetchone()
    if existing:
        if payload != existing["payload"]:
            raise Rejected("event_id_conflict")
        return existing["receipt"], False

    now = db.execute("SELECT clock_timestamp() AS current_time_utc").fetchone()["current_time_utc"]
    day = validate_window(fact, now)
    db.execute("""
        INSERT INTO inference.daily (tenant, day, budget, tolerance)
        VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING
    """, (tenant.name, day, tenant.daily_budget, tenant.tolerance))
    row = db.execute("""
        SELECT * FROM inference.daily WHERE tenant=%s AND day=%s FOR UPDATE
    """, (tenant.name, day)).fetchone()
    previous = row["budget_state"], row["reconciliation"]
    pricing = apply(db, row, fact)
    changed = previous != (row["budget_state"], row["reconciliation"])
    receipt = {"event_id": fact.event_id, "pricing": pricing, "changed": changed, **summary(row)}
    db.execute("""
        UPDATE inference.daily SET
            version=%(version)s, provider=%(provider)s, infrastructure=%(infrastructure)s,
            invoice=%(invoice)s, allocation_revision=%(allocation_revision)s,
            invoice_revision=%(invoice_revision)s, budget_state=%(budget_state)s,
            reconciliation=%(reconciliation)s WHERE tenant=%(tenant)s AND day=%(day)s
    """, row)
    db.execute("""
        INSERT INTO inference.journal (tenant,event_id,day,version,payload,receipt)
        VALUES (%s,%s,%s,%s,%s,%s)
    """, (tenant.name, fact.event_id, day, row["version"], Jsonb(payload), Jsonb(receipt)))
    if changed:
        db.execute("""
            INSERT INTO inference.transition
            (tenant,day,version,event_id,budget_state,reconciliation)
            VALUES (%s,%s,%s,%s,%s,%s)
        """, (tenant.name, day, row["version"], fact.event_id,
              row["budget_state"], row["reconciliation"]))
    return receipt, True
