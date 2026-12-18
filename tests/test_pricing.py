import unittest

from ledger.domain import Rejected, Usage
from ledger.store import apply


class Missing:
    def execute(self, query, values):
        return self

    def fetchone(self):
        return None


class Catalog(unittest.TestCase):
    def test_unknown_model_never_settles_at_zero(self):
        fact = Usage(event_id="x", kind="usage", model="absent",
                     input_tokens=10, output_tokens=3, occurred_at="2026-05-01T00:00:00Z")
        with self.assertRaisesRegex(Rejected, "price_missing"):
            apply(Missing(), {}, fact)
