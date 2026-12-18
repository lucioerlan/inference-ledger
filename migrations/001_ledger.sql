-- Apply once as a non-runtime owner. Provision the ledger_runtime group first.
BEGIN;
CREATE SCHEMA inference;
REVOKE ALL ON SCHEMA inference FROM PUBLIC;
GRANT USAGE ON SCHEMA inference TO ledger_runtime;
SET LOCAL search_path = inference, pg_catalog;

CREATE TABLE price (
    model text NOT NULL,
    effective_at timestamptz NOT NULL,
    input_rate bigint NOT NULL CHECK (input_rate BETWEEN 0 AND 1000000000),
    output_rate bigint NOT NULL CHECK (output_rate BETWEEN 0 AND 1000000000),
    PRIMARY KEY (model, effective_at)
);

CREATE TABLE daily (
    tenant text NOT NULL,
    day date NOT NULL,
    version bigint NOT NULL DEFAULT 0,
    budget numeric(30,0) NOT NULL CHECK (budget > 0),
    tolerance numeric(30,0) NOT NULL CHECK (tolerance >= 0),
    provider numeric(30,0) NOT NULL DEFAULT 0,
    infrastructure numeric(30,0) NOT NULL DEFAULT 0,
    invoice numeric(30,0),
    allocation_revision integer NOT NULL DEFAULT 0,
    invoice_revision integer NOT NULL DEFAULT 0,
    budget_state text NOT NULL DEFAULT 'normal',
    reconciliation text NOT NULL DEFAULT 'pending',
    PRIMARY KEY (tenant, day)
);

CREATE TABLE journal (
    tenant text NOT NULL,
    event_id text NOT NULL,
    day date NOT NULL,
    version bigint NOT NULL,
    observed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    payload jsonb NOT NULL,
    receipt jsonb NOT NULL,
    PRIMARY KEY (tenant, event_id),
    UNIQUE (tenant, day, version),
    FOREIGN KEY (tenant, day) REFERENCES daily
);

CREATE TABLE transition (
    tenant text NOT NULL,
    day date NOT NULL,
    version bigint NOT NULL,
    event_id text NOT NULL,
    budget_state text NOT NULL,
    reconciliation text NOT NULL,
    PRIMARY KEY (tenant, day, version),
    FOREIGN KEY (tenant, event_id) REFERENCES journal
);

DO $setup$
DECLARE item text;
BEGIN
    FOREACH item IN ARRAY ARRAY['daily','journal','transition'] LOOP
        EXECUTE format('ALTER TABLE inference.%I ENABLE ROW LEVEL SECURITY', item);
        EXECUTE format('ALTER TABLE inference.%I FORCE ROW LEVEL SECURITY', item);
        EXECUTE format(
          'CREATE POLICY tenant_boundary ON inference.%I USING (tenant = current_setting(''inference.tenant'', true)) WITH CHECK (tenant = current_setting(''inference.tenant'', true))',
          item);
    END LOOP;
END;
$setup$;
GRANT SELECT ON price TO ledger_runtime;
GRANT SELECT, INSERT ON journal, transition, daily TO ledger_runtime;
GRANT UPDATE (version, provider, infrastructure, invoice, allocation_revision,
              invoice_revision, budget_state, reconciliation) ON daily TO ledger_runtime;
COMMIT;
