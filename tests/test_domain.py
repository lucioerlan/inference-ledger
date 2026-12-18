import unittest
from datetime import date, datetime, timedelta, timezone

from pydantic import ValidationError

from ledger.domain import AllocationSnapshot, Rejected, Usage, signals, validate_window
from scripts.opencost import snapshot


def usage(**overrides):
    return Usage.model_validate({
        "kind": "usage", "event_id": "a", "model": "remote",
        "input_tokens": 21, "output_tokens": 9, "occurred_at": "2026-03-01T22:34:59-03:00",
        **overrides,
    })


class Accounting(unittest.TestCase):
    def test_boundary_and_missing_invoice(self):
        self.assertEqual(signals(79, 100, None, 2), ("normal", "pending"))
        self.assertEqual(signals(80, 100, -2, 2), ("warning", "matched"))
        self.assertEqual(signals(100, 100, -3, 2), ("over", "drift"))
        self.assertEqual(signals(10**22, 10**22, 0, 0), ("over", "matched"))

    def test_event_day_and_window(self):
        now = datetime(2026, 3, 2, 12, tzinfo=timezone.utc)
        self.assertEqual(validate_window(usage(), now), now.date())
        self.assertEqual(validate_window(usage(), now + timedelta(days=90)), now.date())
        with self.assertRaises(Rejected):
            validate_window(usage(), now + timedelta(days=91))
        with self.assertRaises(Rejected):
            validate_window(usage(), now - timedelta(days=1))

    def test_no_prompts_or_coercion(self):
        for patch in [{"prompt": "text"}, {"tenant": "east"}, {"input_tokens": True},
                      {"output_tokens": -1}, {"occurred_at": "2026-01-02T01:00:00"}]:
            with self.assertRaises(ValidationError):
                usage(**patch)

    def test_snapshot_requires_one_row_per_workload(self):
        row = {"properties": {"cluster": "c", "namespace": "ns", "controller": "app"},
               "window": {"start": "2026-01-01T00:00:00Z", "end": "2026-01-02T00:00:00Z"},
               "currency": "USD", "totalCost": "0.0000000015"}
        def convert(rows):
            return snapshot(rows, date(2026, 1, 1), 1, {("c", "ns")})
        allocation = AllocationSnapshot.model_validate(convert([row]))
        self.assertEqual(allocation.items[0].nano_usd, 2)
        for rows in [[row, row], [dict(row, currency="EUR")], [dict(row, totalCost="-1")]]:
            with self.assertRaises(ValueError):
                convert(rows)
