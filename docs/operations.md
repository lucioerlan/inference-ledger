# Deploying and operating the ledger

## Prepare PostgreSQL

Use a dedicated PostgreSQL database and a trusted migration owner. The chart expects an existing database. Keep schema migrations outside pod startup to avoid running DDL from every replica.

1. Create a `ledger_runtime` group role with NOLOGIN and grant it to the restricted application login. The login needs database CONNECT and membership inheritance. Keep it separate from schema ownership, superuser privileges and BYPASSRLS.
2. Apply the [first migration](../migrations/001_ledger.sql) once. It creates the schema, grants and row policies in one transaction.
3. Load the approved model rates, including zero rates for workloads fully attributed through infrastructure. [The local initialization file](../examples/initialize.sql) contains fictional amounts for the example only.
4. Validate point-in-time recovery on an isolated restore. Set recovery objectives from the producer queue's retention and the audit policy. Keep event IDs available throughout the retry horizon.

```sh
psql "$OWNER_URL" -v ON_ERROR_STOP=1 -f migrations/001_ledger.sql
```

Never pass the owner URL to the running application. Set `sslmode=verify-full` on the runtime DSN. The chart mounts the database CA and sets PGSSLROOTCERT. Ensure the database hostname matches the certificate.

## Keys, scopes and policy

The Secret named `ledger-credentials` must supply `database-url`, `keys.json` and `ca.crt`. Provision these through the cluster's secret manager. Use independent random bearer credentials with at least 256 bits of entropy. Each token must contain 32 to 128 ASCII letters, digits, hyphens or underscores. Store only its lowercase SHA-256 digest in the key map. The [local bootstrap](../scripts/bootstrap.py) demonstrates the format.

```json
{
  "tenants": [
    {
      "name": "search",
      "daily_budget": 150000000000,
      "tolerance": 1000000,
      "keys": {
        "<replace with meter key digest>": "meter",
        "<replace with finance key digest>": "finance",
        "<replace with reader key digest>": "reader"
      }
    }
  ]
}
```

Values above represent a $150 daily budget and $0.001 tolerance. Replace the placeholder strings before use. Write credentials can see the projection in their own receipts. Grant them only to trusted metering and finance producers. Reader credentials expose the tenant's historical usage and financial records.

The process loads keys at startup. Rotate by temporarily accepting two digests for the same scope, restarting the deployment, migrating producers and rolling once more after removing the previous digest. Synchronize budget policy changes before the next UTC day opens. During a mixed rollout the first accepted event sets the daily policy.

## Kubernetes release

Build and scan the image in your own registry. Resolve the release to a digest and use a lock file or approved dependency mirror before promoting it. The reference image uses dependency ranges. The chart installs a ClusterIP service, deployment, disruption budget, network policy and optional CPU-based autoscaler. It creates no external endpoint.

```sh
helm upgrade --install costs ./chart \
  --namespace accounting \
  --set-string image.repository="$REGISTRY/inference-ledger" \
  --set-string image.digest="$IMAGE_DIGEST" \
  --set-string secretName=ledger-credentials \
  --wait --timeout 5m
```

The accounting namespace and Secret must already exist. The default policy allows port 8080 from pods carrying `inference-ledger-client=true` in namespace `inference` and port 9090 from `monitoring`. Egress permits DNS and PostgreSQL. Adjust the DNS selector for node-local DNS and the database selector or private database CIDR for your topology. Ensure the CNI enforces NetworkPolicy. Apply authenticated transport with a service mesh or trusted TLS proxy, strict request deadlines, rate limits and a request size limit. Keep public ingress disabled. Disable payload and authorization-header capture in logs and traces.

Use one ASGI worker per pod. The private metrics listener owns port 9090. Configure Prometheus discovery for annotated pods and load [the example rules](../deploy/alerts.yml). Check for absent scrape targets separately. Health checks use `/live` for process responsiveness and `/ready` for database access. The autoscaler needs a resource metrics provider. The default maximum of six replicas, one surge pod and eight connections per pool yields 56 connections before draining pods, maintenance or migration headroom. Reserve additional capacity for these operations.

## Incident response

| Symptom | First action | Recovery check |
| --- | --- | --- |
| Repeated 503 responses | Inspect pool waiters, database connections, locks and recent deploys. Slow the producer and retain queued events. | Replay a known ID. Its original receipt should return with 200. |
| Missing price | Compare the UTC event instant and model key with catalog coverage. Quarantine the event. | Publish an approved rate where coverage is absent. Submit the original event again. |
| Revision conflict | Read the current day and compare its revision with the exported snapshot. | Restore a missing predecessor or correct the producer's sequencing. Never turn a stale snapshot into a newer revision automatically. |
| Invoice drift | Check provider timezone, missing final usage, discounts and the invoice basis. | Confirm the variance in the latest report, then check the transition history. |
| Cost spike | Break down journal entries by model and workload. Check for a self-hosted model charged twice. | Review the gateway's admission limits and confirm owner attribution before revising allocations. |
| Duplicate ID conflict | Compare the stored payload with the producer's original fact. | Reconcile the upstream identity mapping before accepting additional writes. |

Metrics count responses observed by the process. A crash after commit can omit a metric. Counter increases can describe a condition that already recovered. Use the changes endpoint for durable state changes. During a database failover, retain the producer backlog until receipt checks and an independent audit agree.

## Replay audit

[The audit query](../scripts/audit.sql) uses one read-only snapshot. It reconstructs costs from the immutable journal and the rates in receipts. It also checks the latest invoice, allocation and event count against the projection.

```sh
psql "$RUNTIME_URL" -v ON_ERROR_STOP=1 -v tenant=demo -v day="$BILLING_DAY" -f scripts/audit.sql
```

An empty result indicates an absent day or missing visibility. A false consistency flag warrants freezing downstream financial exports, preserving the source stream and comparing against a restored database. The query checks internal consistency. External invoice accuracy still depends on provider exports and trustworthy producers. Keep source records and apply an explicit retention policy to the journal, backups and downstream copies.

## Investigate an attribution mismatch

1. Record the UTC day, requested version and response code. Keep model names and customer identifiers out of monitoring labels.
2. A 422 with `version_required` means the exporter lost its snapshot. Start a fresh export or recover the original version before continuing. A 404 means the pinned receipt is unavailable to this reader.
3. On 503 with `journal_mismatch`, pause exports for the affected day. Check receipt sequence, usage pricing fields and recorded charges with a restricted reader. Compare with the [independent audit](../scripts/audit.sql). Escalate discrepancies to the ledger owner. Never fix an export by dropping an unmatched model.
4. For `storage_unavailable`, inspect `inference_ledger_attribution_seconds`, pool wait and database plans. Reads share the four-second statement timeout with ingestion. Limit exporter concurrency before changing timeouts.
