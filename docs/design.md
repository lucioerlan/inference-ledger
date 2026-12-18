# Event time, retries and reconciliation

## Three clocks

An event carries a timestamp with an explicit offset. The API converts it to UTC and assigns the corresponding billing day. PostgreSQL provides receipt time and the authoritative current day. A monotonically increasing version records the order of accepted writes within a tenant and day.

The [window check](../ledger/domain.py) accepts the current day and 90 previous UTC days. It rejects new facts for a future date or more than five minutes ahead of the database clock. A known ID can still be replayed after that window. Replaying a matching event returns the original receipt, even when today's projection differs.

## Serialization under contention

```mermaid
sequenceDiagram
  participant P as Producer
  participant R as Replica
  participant D as PostgreSQL
  P->>R: Fact with stable ID
  R->>D: Begin and set transaction-local tenant
  R->>D: Transaction lock on tenant and event ID
  alt Known event
    D-->>R: Original payload and receipt
    R-->>P: Original receipt or conflict
  else New event
    R->>D: Insert day if absent and lock day row
    R->>D: Evaluate rates or check snapshot revision
    R->>D: Update projection and append receipt
    opt Signal changed
      R->>D: Record transition
    end
    R->>D: Commit
    R-->>P: Created
  end
```

[The transaction](../ledger/store.py) always takes the event lock before the day lock. Hash collisions can serialize unrelated writes. The primary key on tenant and event ID remains authoritative. Under READ COMMITTED the statement following a lock wait sees the previous writer's commit. Each transaction touches one day. A hot account can saturate a single row, even after adding application replicas.

A lost commit response leaves the producer uncertain. Store each fact durably before sending, retain its ID across retries and acknowledge the queue only after 200 or 201. Back off with jitter after 503. Route an ID conflict to manual inspection. A revision conflict can mean an earlier snapshot is still in flight. An exporter that creates new IDs on retry can still double charge.

## Cost arithmetic

One USD is one billion nano-USD. Rates are integer nano-USD per token. The [price table](../migrations/001_ledger.sql) uses a model identifier and effective timestamp as its primary key. The latest row effective at or before usage time wins. Model names must distinguish provider, billing agreement and region if their prices differ.

```text
provider estimate = sum(input tokens × input rate + output tokens × output rate)
estimated total   = provider estimate + latest infrastructure snapshot
invoice variance  = latest provider invoice − provider estimate
```

A usage receipt includes its rates, effective instant and charge. Publish rates before their first applicable event. Treat the price catalog as append-only. Backdating a new rate can cause previously accepted and late usage to use different prices. Reconcile any such change outside the live ledger and retain the source invoices. The runtime role can only read prices.

Charges and totals in receipts are decimal strings for clients with limited integer precision. Input amounts are JSON integers. The allocation adapter rounds each grouped cost to the nearest nano-USD, ties to even. Zero allocation and a missing allocation are distinguishable by `allocation_revision`. A missing invoice yields null variance. The monetary policy for an account is frozen on its first accepted event of each day.

## Independent revisions

```json
{"kind":"invoice","event_id":"bill-2026-01-01-r1","occurred_at":"2026-01-01T00:00:00Z","revision":1,"nano_usd":1000000000}
```

```json
{"kind":"allocation","event_id":"infra-2026-01-01-r1","occurred_at":"2026-01-01T00:00:00Z","revision":1,"items":[{"cluster":"east","namespace":"search","workload":"api","nano_usd":300000000}]}
```

Each snapshot stream starts at revision 1 and advances by exactly one. For a correction, assign a fresh event ID and send the full replacement at the next revision. Allocation lists contain at most 250 distinct workload tuples. Sorting the tuples before persistence makes retries insensitive to list order. An empty list intentionally resets infrastructure cost. Usage events stay immutable. Reversals, tax, credits, currencies other than USD and provider-specific cache billing require upstream accounting controls.

## Durable signals

Budget warning begins at 80 percent. Reaching the budget enters the over state. Invoice drift means the absolute variance exceeds the tenant tolerance. A transition persists when either state changes, including recovery after a delayed event. Every day has its own version sequence, so a reader can checkpoint the last consumed version per tenant and day. Poll all open days and deduplicate downstream notifications by those three fields.

The journal stores complete receipts and payloads for audit. The runtime role has no update or delete permission on journal rows. Row security restricts ordinary queries to a transaction-local tenant. A compromised database login can change this session setting. Separate database credentials and isolated deployments are warranted for stronger trust boundaries.

## Reproducible model reports

The [attribution contract](specs/cost-attribution.md) treats a committed day version as a high-water mark. Omit `version` for the first page to read the latest receipt. Reuse its `version` on subsequent calls and pass the previous `next_after` as `after`. A null cursor ends the report. Keep the tenant and UTC day fixed.

The [query](../ledger/attribution.sql) selects a receipt and groups the earlier rows including that receipt in a single snapshot. It uses the charge stored with each usage event. Non-usage facts participate in the version count. Their effect is already reflected in the selected receipt's infrastructure, invoice and variance. Model totals deliberately exclude overhead. A local model with a zero token rate still contributes its attempt and token counts.

The unique journal key, a minimum version of one and an entry count equal to the selected version establish a contiguous prefix. Each usage group must have one recorded charge per attempt. The sum across every model must match the pinned provider estimate before pagination. These checks detect missing rows or mismatched totals. Independent verification of rates and provenance remains a separate audit.

The daily key bounds the scan to one account and one day. Every page recomputes the group totals and validates the entire prefix, even for an empty last page. Large exports belong on a read replica with sufficient capacity. Wait for the selected version to reach the replica before paging.
