import json
import unittest
from pathlib import Path
from core.normalize import parse_grams, to_price_per_kg, parse_price
from core.matcher import match_offer
from core.fallback import merge_with_previous

BASE_DIR = Path(__file__).resolve().parent.parent


class TestPriceScanner(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = json.loads((BASE_DIR / "config/catalog_map.json").read_text(encoding="utf-8"))
        cls.seed = json.loads((BASE_DIR / "docs/prices.json").read_text(encoding="utf-8"))

    def test_catalog_has_all_46_products(self):
        self.assertEqual(len(self.catalog), 46)
        self.assertEqual(len(self.seed["products"]), 46)

    def test_weight_and_price_normalization(self):
        self.assertAlmostEqual(parse_grams("Овсяные хлопья 500 г"), 500.0)
        self.assertAlmostEqual(parse_grams("Яйца куриные С1 10 шт"), 600.0)
        self.assertAlmostEqual(to_price_per_kg(2.79, "Яйца куриные С1 10 шт"), 4.65)
        self.assertAlmostEqual(to_price_per_kg(1.35, "Овсянка 500 г"), 2.70)
        self.assertAlmostEqual(parse_price("1,65 р."), 1.65)

    def test_matcher_filters_junk(self):
        self.assertEqual(match_offer("Морковь свежая РБ 1 кг", 1.65, "1 кг", self.catalog), ("carrot", 1.65))
        self.assertIsNone(match_offer("Морковь по-корейски 200 г", 3.50, "200 г", self.catalog))
        self.assertIsNone(match_offer("Морковь золотая 1 кг", 99.00, "1 кг", self.catalog))

    def test_fallback_preserves_missing_chain(self):
        prev = {"carrot": [{"store": "Алми", "sku": "Морковь", "priceKg": 1.65, "date": "2026-12-05"}]}
        fresh = {"carrot": [{"store": "Евроопт", "sku": "Морковь", "priceKg": 0.99, "date": "2026-12-06"}]}
        merged = merge_with_previous(prev, fresh)
        self.assertEqual([x["store"] for x in merged["carrot"]], ["Евроопт", "Алми"])


if __name__ == "__main__":
    unittest.main()
