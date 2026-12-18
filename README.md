# Inference Ledger

How do you explain a provider invoice when the last usage event arrives a day late? Inference Ledger keeps the original bill, the rate charged for each request and the sequence of changes that brought the account back into balance.

A Python API records token usage, provider invoices and workload costs in PostgreSQL. Multiple replicas share one journal. The daily projection separates external inference charges from the infrastructure used to serve a model on Kubernetes.

[Accounting model](docs/design.md) · [Runbook](docs/operations.md) · [Helm chart](chart) · [Prometheus rules](deploy/alerts.yml) · [Independent audit](scripts/audit.sql)

```mermaid
flowchart LR
  G[Gateway usage exporter] -->|Meter key| A[Ledger replicas]
  K[Kubernetes] --> O[OpenCost]
  O -->|Reviewed daily export| F[Finance importer]
  I[Provider invoice] --> F
  F -->|Finance key| A
  A -->|Transaction| P[(PostgreSQL)]
  P --> J[Journal and daily totals]
  P --> T[Budget and invoice changes]
  C[Cost reporting] -->|Reader key| A
  M[Prometheus] -->|Private metrics port| A
```

## Reproduce a late delivery

The example uses synthetic prices, a local PostgreSQL instance and three randomly generated keys. Python 3.12 and Docker Compose are sufficient. Run these commands from the repository root. Generate credentials once per local database.

```sh
python3 scripts/bootstrap.py
docker compose up --build -d --wait
python3 examples/reconcile.py
```

[The example](examples/reconcile.py) uses yesterday's UTC date. A remote provider charges $1 per million input tokens and $3 per million output tokens. Each usage event represents 200,000 input and 100,000 output tokens. The daily budget is $1.

| Delivery | Provider estimate | Infrastructure | Invoice less estimate | Budget |
| --- | ---: | ---: | ---: | --- |
| First usage | $0.50 | $0.00 | Pending | Normal |
| Identical retry | $0.50 | $0.00 | Pending | Normal |
| Workload allocation | $0.50 | $0.30 | Pending | Warning |
| Provider invoice for $1 | $0.50 | $0.30 | $0.50 | Warning |
| Late usage | $1.00 | $0.30 | $0.00 | Over |

These are expected values for an empty demo account. The client asserts receipt equality on retry and checks the three state changes. The final cost estimate is $1.30. Adding the invoice again would report $2.30.

Inspect [metrics](http://127.0.0.1:19095/metrics) and use `docker compose down` to stop the services. The volume keeps the journal. Keep the matching credentials under `.local` out of version control.

## Which model changed the bill?

An operator looking at the day after the fourth receipt sees a balanced invoice. Finance may still have an export taken at the third receipt. Use a reader key to recover the earlier view.

```http
GET /v1/days/2026-01-01/attribution?version=3
```

The demo above writes yesterday's date. Substitute that UTC day in the request.

| Saved view | Attempts for `remote` | Model charge | Infrastructure | Invoice variance |
| --- | ---: | ---: | ---: | ---: |
| Version 3 | 1 | $0.50 | $0.30 | +$0.50 |
| Version 4 | 2 | $1.00 | $0.30 | $0.00 |

One late attempt explains the entire difference. Replaying the first attempt never consumed a version. Both views use the original recorded prices. [The query](ledger/attribution.sql) aggregates usage by model and checks the sum against the selected journal receipt.

## HTTP contract

The service listens on port 8080, mapped to loopback port 18085 by Compose. Pass a bearer key with each request. The digest determines the tenant and scope. A payload containing an extra tenant, prompt or response field fails validation.

| Request | Scope | Semantics |
| --- | --- | --- |
| `POST /v1/events` with `usage` | meter | One final token count per billable provider attempt |
| `POST /v1/events` with `allocation` | finance | Complete replacement of the day's infrastructure allocation |
| `POST /v1/events` with `invoice` | finance | Complete daily provider total in USD |
| `GET /v1/days/{day}` | reader | Current projection for one UTC day |
| `GET /v1/days/{day}/attribution` | reader | Model charges at an optional day version, up to 50 models per page |
| `GET /v1/days/{day}/changes?after=0` | reader | Up to 100 state changes in version order |
| `GET /v1/days/{day}/entries?after=0` | reader | Up to 50 original facts and their receipts |

```json
{
  "kind": "usage",
  "event_id": "attempt-72e5",
  "occurred_at": "2026-01-01T18:40:00Z",
  "model": "remote",
  "input_tokens": 200000,
  "output_tokens": 100000
}
```

Use dates in the current 90-day backfill window when submitting sample payloads. Each event needs a stable ID of up to 63 lowercase letters, digits, dots, underscores or hyphens, beginning with a letter or digit. Identifiers share a tenant-wide namespace. Each token count is an integer between zero and one billion. Requests are limited to 64 KiB.

The first write returns 201. A replay returns 200 with the original receipt. Conflicting IDs or revisions return 409. A missing price or invalid event returns 422. On a timeout or 503, retry with the same ID and payload. See the [transaction model](docs/design.md) for the late-arrival and retry rules.

## Include Kubernetes costs

[The adapter](scripts/opencost.py) converts a **reviewed export** of OpenCost allocations to one daily snapshot. The expected input is a flat JSON array grouped by cluster, namespace and controller, with an explicit UTC window and USD currency on each row. The finance importer owns grouping, attribution of shared capacity and delivery. The converter writes JSON to stdout.

```sh
python3 scripts/opencost.py --day 2026-01-01 --revision 1 --owner east:search < examples/allocation.json
```

The complete snapshot must fit both limits of 250 workload tuples and 64 KiB. If it exceeds either limit, aggregate the export upstream. Splitting a single day across revisions would replace earlier entries and understate the total.

Use a zero token rate for a model whose entire serving cost is already in the cluster allocation. Keep the cost of an external inference API separate from the resources of its gateway. The [pricing example](examples/initialize.sql) illustrates both policies.

## Engineering checks

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
python -m unittest discover -s tests
helm lint ./chart --strict
helm template costs ./chart --set autoscaling.enabled=false
promtool check rules deploy/alerts.yml
```

[Concurrency tests](tests/test_database.py) require `TEST_DATABASE_URL` for a disposable PostgreSQL instance initialized with the synthetic prices and a restricted login. They insert data under random tenant IDs. Without the variable, the database suite is skipped. No benchmark or runtime verification is claimed here.

This is an asynchronous accounting service. Use separate gateway admission limits to prevent overspending. Read the [deployment prerequisites](docs/operations.md) before sending billable data.
