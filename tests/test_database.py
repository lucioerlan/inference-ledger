"""Requires the schema, runtime login and synthetic prices in examples/initialize.sql."""
import os
import secrets
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import psycopg
from psycopg.rows import dict_row

from ledger.attribution import breakdown
from ledger.domain import Invoice, Rejected, Tenant, Usage
from ledger.store import context, record

URL = os.environ.get("TEST_DATABASE_URL")


def account():
    return Tenant(name="t-" + secrets.token_hex(12), keys={"a" * 64: "reader"},
                  daily_budget=10_000, tolerance=0)


@unittest.skipUnless(URL, "Set TEST_DATABASE_URL to a disposable database")
class ConcurrentIngestion(unittest.TestCase):
    def setUp(self):
        self.tenant = account()
        self.when = datetime.now(timezone.utc).isoformat()

    def usage(self, eid="same", count=3):
        return Usage(event_id=eid, kind="usage", model="remote", input_tokens=count,
                     output_tokens=1, occurred_at=self.when)

    def write(self, event):
        with psycopg.connect(URL, row_factory=dict_row) as conn:
            return record(conn, self.tenant, event)

    def test_same_id_across_connections(self):
        with ThreadPoolExecutor(max_workers=6) as pool:
            responses = list(pool.map(self.write, [self.usage()] * 6))
        self.assertEqual(sum(created for _, created in responses), 1)
        self.assertTrue(all(receipt == responses[0][0] for receipt, _ in responses))
        with self.assertRaisesRegex(Rejected, "event_id_conflict"):
            self.write(self.usage(count=4))

    def test_parallel_unique_charges(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            writes = list(pool.map(self.write, [self.usage(str(i)) for i in range(12)]))
        self.assertEqual(sorted(r["version"] for r, _ in writes), list(range(1, 13)))
        final = max(writes, key=lambda x: x[0]["version"])[0]
        self.assertEqual(final["provider_nano_usd"], "72000")

    def test_late_delivery_and_replayed_receipt(self):
        invoice = Invoice(event_id="bill", kind="invoice", revision=1,
                          occurred_at=self.when, nano_usd=6_000)
        original, _ = self.write(invoice)
        self.assertEqual(original["reconciliation"], "drift")
        self.assertEqual(self.write(self.usage())[0]["reconciliation"], "matched")
        self.assertEqual(self.write(invoice), (original, False))
        with self.assertRaisesRegex(Rejected, "revision_conflict"):
            self.write(invoice.model_copy(update={"event_id": "other"}))

    def test_cross_tenant_visibility_and_id_reuse(self):
        self.write(self.usage())
        self.tenant = account()
        with psycopg.connect(URL, row_factory=dict_row) as conn:
            context(conn, self.tenant)
            self.assertEqual(conn.execute("SELECT count(*) AS n FROM inference.journal")
                             .fetchone()["n"], 0)
        self.assertTrue(self.write(self.usage())[1])

    def test_pinned_attribution_survives_late_usage_and_new_invoice(self):
        day = datetime.fromisoformat(self.when).date()

        def read(version=None, after=None):
            with psycopg.connect(URL, row_factory=dict_row) as db:
                return breakdown(db, self.tenant, day, version, after)

        invoice = Invoice(event_id="bill", kind="invoice", revision=1,
                          occurred_at=self.when, nano_usd=6_000)
        self.write(invoice)
        self.assertEqual(read()["models"], [])
        self.write(self.usage())
        saved = read()
        self.assertEqual(saved["version"], 2)
        self.assertEqual(saved["models"], [
            dict(model="remote", attempts="1", input_tokens="3", output_tokens="1",
                 charge_nano_usd="6000")
        ])
        self.write(self.usage("late"))
        self.write(self.usage("gpu").model_copy(update={"model": "local-gpu"}))
        self.write(invoice.model_copy(update={"event_id": "bill-r2", "revision": 2,
                                               "nano_usd": 12_000}))
        self.assertEqual(read(2), saved)
        current = read()
        self.assertEqual(current["provider_nano_usd"], "12000")
        self.assertEqual(current["variance_nano_usd"], "0")
        self.assertEqual(current["models"][0]["charge_nano_usd"], "0")
        self.assertEqual(read(5, "local-gpu")["models"], current["models"][1:])
        self.assertEqual(read(5, "remote")["models"], [])
        with self.assertRaisesRegex(Rejected, "snapshot_missing"):
            read(6)
        self.tenant = account()
        with self.assertRaisesRegex(Rejected, "snapshot_missing"):
            read(2)
