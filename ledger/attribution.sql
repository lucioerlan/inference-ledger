-- Resolve the selected version and its journal prefix in one visibility snapshot.
WITH target AS (
    SELECT tenant, day, version, receipt
      FROM inference.journal
     WHERE tenant = %(tenant)s AND day = %(day)s
       AND (%(version)s::bigint IS NULL OR version = %(version)s::bigint)
     ORDER BY version DESC LIMIT 1
), grouped AS (
    SELECT CASE WHEN j.payload->>'kind' = 'usage'
                THEN (j.payload->>'model') COLLATE "C" END AS model,
           count(*) AS attempts,
           count(j.receipt #>> '{pricing,cost_nano_usd}') AS priced,
           sum((j.payload->>'input_tokens')::numeric) AS input_tokens,
           sum((j.payload->>'output_tokens')::numeric) AS output_tokens,
           sum((j.receipt #>> '{pricing,cost_nano_usd}')::numeric) AS charge,
           min(j.version) AS first_version
      FROM target t
      JOIN inference.journal j
        ON j.tenant = t.tenant AND j.day = t.day AND j.version <= t.version
     GROUP BY 1
), audit AS (
    -- Non-usage facts share the NULL group. Count them for continuity only.
    SELECT sum(attempts) AS entries, min(first_version) AS first_version,
           coalesce(sum(charge) FILTER (WHERE model IS NOT NULL), 0) AS provider,
           coalesce(bool_and(priced = attempts) FILTER (WHERE model IS NOT NULL), true) AS complete
      FROM grouped
), page AS (
    SELECT model, attempts, input_tokens, output_tokens, charge
      FROM grouped
     WHERE model IS NOT NULL
       AND (%(after)s::text IS NULL OR model > %(after)s::text COLLATE "C")
     ORDER BY model COLLATE "C"
     LIMIT %(limit)s
)
SELECT t.version, t.receipt, a.entries, a.first_version, a.provider, a.complete,
       p.model, p.attempts, p.input_tokens, p.output_tokens, p.charge
  FROM target t
 CROSS JOIN audit a
  LEFT JOIN page p ON true
 ORDER BY p.model COLLATE "C"
