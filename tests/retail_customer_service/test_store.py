"""Tests for scripts/store.py against the bundled example store (stdlib unittest)."""
import io
import json
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path

SKILL = Path(__file__).resolve().parents[2] / "skills" / "retail-customer-service"
sys.path.insert(0, str(SKILL / "scripts"))
import store  # noqa: E402

STORE = str(SKILL / "assets" / "example-store")


def run(*args):
    buf = io.StringIO()
    with redirect_stdout(buf):
        try:
            store.main(["--store", STORE, *args])
        except SystemExit:
            pass
    return json.loads(buf.getvalue())


class StoreTests(unittest.TestCase):
    def test_pix_discount_without_promotion(self):
        r = run("product", "1")
        self.assertEqual(r["cash"], "R$ 1.225,50 with PIX (5% off)")

    def test_pix_does_not_stack_with_promotion(self):
        r = run("product", "3")
        self.assertIn("does not apply", r["cash"])
        self.assertEqual(r["price_to_show"], "from R$ 3.490,00 to R$ 3.141,00 (10% off)")

    def test_inactive_promotion_is_ignored(self):
        r = run("product", "6")
        self.assertNotIn("promotion", r)
        self.assertEqual(r["price"], "R$ 4.290,00")

    def test_installment_minimum_per_tier(self):
        # 690 * 0.85 = 586.50 -> 5x of 117.30 (>=100); 6x would be 97.75 (<100)
        r = run("product", "7")
        self.assertEqual(r["card"], "up to 5x of R$ 117,30 interest-free")

    def test_out_of_stock_returns_alternatives(self):
        r = run("product", "4")
        self.assertEqual(r["availability"], "out_of_stock")
        self.assertEqual([a["id"] for a in r["alternatives"]], ["3"])

    def test_status_labels(self):
        self.assertEqual(run("product", "8")["availability"], "coming_soon")
        self.assertEqual(run("product", "9")["availability"], "discontinued")

    def test_search_by_price_and_accents(self):
        r = run("search", "--category", "infantil", "--max-price", "700")
        self.assertEqual([x["id"] for x in r["results"]], ["7"])
        self.assertEqual(run("search", "dobravel")["results"][0]["id"], "2")

    def test_quote_local_shipping(self):
        small = run("quote", "--item", "7", "--local")
        self.assertEqual(small["shipping"], "R$ 30,00")
        big = run("quote", "--item", "1", "--local")
        self.assertEqual(big["shipping"], "free")
        self.assertFalse(big["can_mix_payment_methods"])

    def test_order_requires_matching_contact(self):
        self.assertTrue(run("order", "--id", "1001", "--email", "ANA@example.com")["found"])
        self.assertTrue(run("order", "--id", "1001", "--phone", "+55 11 91111-2222")["found"])
        wrong = run("order", "--id", "1001", "--email", "x@example.com")
        missing = run("order", "--id", "9999", "--email", "x@example.com")
        self.assertEqual(wrong, missing)  # no leak about which orders exist

    def test_validate_flags_active_without_stock(self):
        r = run("validate")
        self.assertTrue(r["ok"])
        self.assertTrue(any("Trilha 29 Sport" in w for w in r["warnings"]))


if __name__ == "__main__":
    unittest.main()
