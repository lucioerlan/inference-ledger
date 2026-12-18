-- Loaded only by the disposable Compose database on first boot.
\set ON_ERROR_STOP on
\getenv dbpass LEDGER_PASSWORD
CREATE ROLE ledger_runtime NOLOGIN;
CREATE ROLE meter LOGIN PASSWORD :'dbpass' IN ROLE ledger_runtime;
\i /migrations/001_ledger.sql
INSERT INTO inference.price (model, effective_at, input_rate, output_rate) VALUES
    ('remote', '2020-01-01T00:00:00Z', 800, 2000),
    ('remote', '2024-01-01T00:00:00Z', 1000, 3000),
    ('local-gpu', '2020-01-01T00:00:00Z', 0, 0);
