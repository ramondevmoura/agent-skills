"""Tests for scripts/import_catalog.py with small Shopify, WooCommerce and Nuvemshop exports."""
import csv
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2] / "skills"
sys.path.insert(0, str(ROOT / "retail-customer-service" / "scripts"))
import import_catalog  # noqa: E402
import store  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def run(mod, argv):
    buf = io.StringIO()
    with redirect_stdout(buf):
        mod.main(argv)
    return json.loads(buf.getvalue())


class ImportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def load(self, platform):
        result = run(import_catalog, [str(FIXTURES / f"{platform}.csv"), "--store", str(self.dir)])
        with (self.dir / "products.csv").open(encoding="utf-8") as f:
            products = {r["id"]: r for r in csv.DictReader(f)}
        return result, products

    def test_parse_price_formats(self):
        for text, expected in [("1290.00", "1290.00"), ("1.290,00", "1290.00"), ("1,290.00", "1290.00"),
                               ("990,00", "990.00"), ("R$ 79,9", "79.90"), ("1,290", "1290.00")]:
            self.assertEqual(import_catalog.parse_price(text), Decimal(expected), text)
        self.assertIsNone(import_catalog.parse_price("-"))

    def test_shopify(self):
        result, p = self.load("shopify")
        self.assertEqual(result["platform"], "shopify")
        self.assertEqual(set(p), {"CAM-P", "CAM-M", "CAN-1", "ANT-1"})  # draft skipped, image row ignored
        self.assertEqual(p["CAM-M"]["name"], "Camiseta Básica - M / Preta")
        self.assertEqual(p["CAM-P"]["price"], "99.90")  # compare-at becomes list price
        self.assertEqual(p["CAM-P"]["description"], "Algodão 100%")
        self.assertEqual(p["ANT-1"]["status"], "discontinued")

    def test_woocommerce(self):
        result, p = self.load("woocommerce")
        self.assertEqual(result["platform"], "woocommerce")
        self.assertEqual(set(p), {"TENIS-40", "TENIS-41", "MEIA", "BONE"})  # variable parent and private skipped
        self.assertEqual(p["TENIS-41"]["name"], "Tênis Corrida - 41")
        self.assertEqual(p["TENIS-40"]["category"], "Calçados > Tênis")
        self.assertEqual(p["BONE"]["stock"], "0")  # "In stock?" = 0
        self.assertEqual(p["MEIA"]["stock"], "")  # not tracked

    def test_woocommerce_expired_sale_is_ignored(self):
        self.load("woocommerce")
        s = store.Store(self.dir)
        self.assertIsNone(s.active_promo("BONE"))
        self.assertEqual(s.quote(s.products["MEIA"])["price"], "R$ 19,90")

    def test_nuvemshop_cp1252_semicolon_and_unlimited_stock(self):
        result, p = self.load("nuvemshop")
        self.assertEqual(result["platform"], "nuvemshop")
        self.assertEqual(set(p), {"VES-P", "VES-M", "BOL-1"})  # hidden product skipped
        self.assertEqual(p["VES-P"]["price"], "1290.00")
        self.assertEqual(p["VES-M"]["stock"], "")  # "-" = unlimited
        self.assertEqual(p["VES-P"]["category"], "Moda > Feminino")

    def test_exact_promo_price_and_variants_collapse_in_search(self):
        self.load("nuvemshop")
        s = store.Store(self.dir)
        self.assertEqual(s.quote(s.products["VES-P"])["price"], "R$ 990,00")
        hits = s.search("vestido")
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["other_variants"], 1)
        self.assertEqual(s.availability(s.products["VES-M"]), "in_stock")

    def test_refuses_to_overwrite_without_force(self):
        self.load("shopify")
        with self.assertRaises(SystemExit):
            import_catalog.main([str(FIXTURES / "shopify.csv"), "--store", str(self.dir)])


if __name__ == "__main__":
    unittest.main()
