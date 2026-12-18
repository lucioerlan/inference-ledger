-- Run with psql -v ON_ERROR_STOP=1 -v tenant=... -v day=YYYY-MM-DD.
-- One snapshot. Recompute using the rates frozen into each receipt.
BEGIN TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY;
SET LOCAL statement_timeout = '30s';
SELECT set_config('inference.tenant', :'tenant', true);
WITH facts AS (
    SELECT version, payload, receipt
    FROM inference.journal WHERE tenant = :'tenant' AND day = :'day'::date
), computed AS (
    SELECT
        count(*) AS entries, max(version) AS last_version,
        coalesce(sum(
            (payload->>'input_tokens')::numeric * (receipt#>>'{pricing,input_rate}')::numeric +
            (payload->>'output_tokens')::numeric * (receipt#>>'{pricing,output_rate}')::numeric
        ) FILTER (WHERE payload->>'kind' = 'usage'), 0) AS provider,
        (SELECT (payload->>'nano_usd')::numeric FROM facts WHERE payload->>'kind' = 'invoice'
         ORDER BY version DESC LIMIT 1) AS invoice,
        coalesce((SELECT sum((item->>'nano_usd')::numeric) FROM jsonb_array_elements(
            (SELECT payload->'items' FROM facts WHERE payload->>'kind' = 'allocation'
             ORDER BY version DESC LIMIT 1)
        ) AS a(item)),0) AS infra
    FROM facts
)
SELECT d.day, c.entries, d.version, d.provider - c.provider AS provider_delta,
       d.infrastructure - c.infra AS allocation_delta,
       d.invoice IS DISTINCT FROM c.invoice AS invoice_mismatch,
       (c.entries = d.version AND c.last_version = d.version AND d.provider = c.provider
        AND d.infrastructure = c.infra AND d.invoice IS NOT DISTINCT FROM c.invoice) AS consistent
FROM computed c CROSS JOIN inference.daily d
WHERE d.tenant = :'tenant' AND d.day = :'day'::date;
COMMIT;
