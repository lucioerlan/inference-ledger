"""The page includes one lookahead model. Audit totals cover the full prefix."""
import unittest

from ledger.attribution import breakdown, render
from ledger.domain import Rejected


def row(model="remote"):
    return dict(
        version=3, first_version=1, entries=3, complete=True, provider=12_000,
        model=model, attempts=2, input_tokens=6, output_tokens=2, charge=12_000,
        receipt=dict(day="2026-01-01", version=3, provider_nano_usd="12000",
                     infrastructure_nano_usd="20", estimated_total_nano_usd="12020",
                     invoice_nano_usd=None, variance_nano_usd=None),
    )


class AttributionTest(unittest.TestCase):
    def test_needs_version_before_accessing_storage(self):
        with self.assertRaisesRegex(Rejected, "version_required"):
            breakdown(None, None, None, None, "remote")

    def test_reject_partial_or_inconsistent_receipts(self):
        with self.assertRaisesRegex(Rejected, "snapshot_missing"):
            render([])
        for fault in ({"entries": 2}, {"first_version": 0}, {"provider": 0},
                      {"complete": False}, {"receipt": {"version": 1}}):
            with self.subTest(fault=fault), self.assertRaisesRegex(Rejected, "journal_mismatch"):
                render([dict(row(), **fault)])

    def test_model_pagination_and_precision(self):
        rows = [row(f"model-{i:03d}") for i in range(51)]
        rows[0]["input_tokens"] = 2**60 + 1
        first = render(rows)
        self.assertEqual(first["next_after"], "model-049")
        self.assertEqual(len(first["models"]), 50)
        self.assertEqual(first["models"][0]["input_tokens"], "1152921504606846977")
        self.assertIsNone(render(rows[:50])["next_after"])
        self.assertEqual(render([row(None)])["models"], [])
