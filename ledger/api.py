import hashlib
import logging
import os
import re
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from typing import Annotated

import psycopg
from fastapi import Depends, FastAPI, Header, Query, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from prometheus_client import Counter, Histogram, start_http_server
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool, PoolTimeout, TooManyRequests
from pydantic import TypeAdapter, ValidationError

from . import store
from .attribution import breakdown
from .domain import Configuration, Fact, Rejected, Tenant

EVENT = TypeAdapter(Fact)
EVENTS = Counter("inference_ledger_events", "Metering decisions", ["kind", "result"])
FAILURES = Counter("inference_ledger_db_errors", "Storage requests that did not complete")
LATENCY = Histogram("inference_ledger_write_seconds", "Pool wait through commit")
CHANGES = Counter("inference_ledger_changes", "Observed state changes", ["budget", "invoice"])
MAX_BYTES = 65536

# Publish the zero baseline before a first transition. Otherwise Prometheus
# observes the first event as the initial sample and increase() can miss it.
EVENTS.labels("request", "price_missing")
for budget_state in ("normal", "warning", "over"):
    for reconciliation in ("pending", "matched", "drift"):
        CHANGES.labels(budget_state, reconciliation)


@asynccontextmanager
async def lifespan(app: FastAPI):
    try:
        config = Configuration.model_validate_json(Path(os.environ["KEY_FILE"]).read_bytes())
    except (KeyError, OSError, ValueError):
        raise RuntimeError("Check KEY_FILE configuration") from None
    app.state.access = {
        digest: (tenant, scope)
        for tenant in config.tenants for digest, scope in tenant.keys.items()
    }
    # Keep connection strings out of reconnect logs.
    logging.getLogger("psycopg.pool").setLevel(logging.ERROR)
    with ConnectionPool(
        os.environ["DATABASE_URL"], min_size=1, max_size=8, timeout=2,
        max_waiting=32, kwargs={"row_factory": dict_row, "connect_timeout": 5},
        open=False,
    ) as pool:
        app.state.pool = pool
        server, thread = start_http_server(9090)
        try:
            yield
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)


app = FastAPI(lifespan=lifespan, openapi_url=None, docs_url=None, redoc_url=None)


@app.exception_handler(Rejected)
async def reject(request, exc):
    if request.method == "POST":
        EVENTS.labels("request", exc.code).inc()
    return JSONResponse({"error": exc.code}, status_code=exc.status)


@app.exception_handler(psycopg.Error)
@app.exception_handler(PoolTimeout)
@app.exception_handler(TooManyRequests)
async def unavailable(request, exc):
    FAILURES.inc()
    return JSONResponse({"error": "storage_unavailable"}, status_code=503,
                        headers={"Retry-After": "2"})


def identify(request: Request, authorization: Annotated[str, Header()] = ""):
    if not re.fullmatch(r"Bearer [a-zA-Z0-9_-]{32,128}", authorization):
        raise Rejected("unauthorized", 401)
    digest = hashlib.sha256(authorization[7:].encode("ascii")).hexdigest()
    principal = request.app.state.access.get(digest)
    if not principal:
        raise Rejected("unauthorized", 401)
    return principal


def reader(principal=Depends(identify)) -> Tenant:
    tenant, scope = principal
    if scope != "reader":
        raise Rejected("forbidden", 403)
    return tenant


@app.get("/live")
async def live():
    return {"ok": True}


@app.get("/ready")
def ready(request: Request):
    with request.app.state.pool.connection() as db:
        db.execute("SET LOCAL statement_timeout='2s'")
        db.execute("SELECT version FROM inference.daily LIMIT 0")
    return {"ok": True}


def persist(pool, tenant, fact):
    with LATENCY.time(), pool.connection() as db:
        result, created = store.record(db, tenant, fact)
    # Increment only after commit returns. Metrics are operational signals.
    EVENTS.labels(fact.kind, "applied" if created else "replay").inc()
    if created and result["changed"]:
        CHANGES.labels(result["budget_state"], result["reconciliation"]).inc()
    return result, created


@app.post("/v1/events")
async def ingest(request: Request, response: Response, principal=Depends(identify)):
    tenant, scope = principal
    if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
        raise Rejected("content_type", 415)
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > MAX_BYTES:
            raise Rejected("too_large", 413)
        data.extend(chunk)
    try:
        fact = EVENT.validate_json(data)
    except ValidationError:
        raise Rejected("invalid_event", 422) from None
    if scope != ("meter" if fact.kind == "usage" else "finance"):
        raise Rejected("forbidden", 403)
    result, created = await run_in_threadpool(persist, request.app.state.pool, tenant, fact)
    response.status_code = 201 if created else 200
    return result


@app.get("/v1/days/{day}")
def report(request: Request, day: date, tenant: Tenant = Depends(reader)):
    with request.app.state.pool.connection() as db:
        store.context(db, tenant)
        row = db.execute("SELECT * FROM inference.daily WHERE tenant=%s AND day=%s",
                         (tenant.name, day)).fetchone()
        if not row:
            raise Rejected("day_missing", 404)
        return store.summary(row)


@app.get("/v1/days/{day}/changes")
def changes(request: Request, day: date, after: Annotated[int, Query(ge=0, le=2**63-1)] = 0,
            tenant: Tenant = Depends(reader)):
    with request.app.state.pool.connection() as db:
        store.context(db, tenant)
        rows = db.execute("""
            SELECT j.receipt FROM inference.transition t
            JOIN inference.journal j USING (tenant,event_id)
            WHERE t.tenant=%s AND t.day=%s AND t.version>%s
            ORDER BY t.version LIMIT 100
        """, (tenant.name, day, after))
        return [row["receipt"] for row in rows]


@app.get("/v1/days/{day}/entries")
def entries(request: Request, day: date, after: Annotated[int, Query(ge=0, le=2**63-1)] = 0,
            tenant: Tenant = Depends(reader)):
    with request.app.state.pool.connection() as db:
        store.context(db, tenant)
        rows = db.execute("""
            SELECT observed_at, payload, receipt FROM inference.journal
            WHERE tenant=%s AND day=%s AND version>%s ORDER BY version LIMIT 50
        """, (tenant.name, day, after))
        return list(rows)


ATTRIBUTION_LATENCY = Histogram("inference_ledger_attribution_seconds",
                                "Model attribution latency including pool wait")
MISMATCH = Counter("inference_ledger_journal_mismatches",
                   "Attribution reads blocked by an inconsistent journal")


@app.get("/v1/days/{day}/attribution")
def attribution(
    request: Request, response: Response, day: date,
    version: Annotated[int | None, Query(ge=1, le=2**63 - 1)] = None,
    after: Annotated[str | None, Query(pattern=r"^[a-z0-9][a-z0-9._-]{0,62}$")] = None,
    tenant: Tenant = Depends(reader),
):
    response.headers["Cache-Control"] = "private, no-store"
    try:
        with ATTRIBUTION_LATENCY.time(), request.app.state.pool.connection() as db:
            return breakdown(db, tenant, day, version, after)
    except Rejected as exc:
        if exc.code == "journal_mismatch":
            MISMATCH.inc()
        raise
