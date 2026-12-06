"""Сопоставление сырых карточек SKU с 46 ID приложения и отбраковка аномалий."""
from typing import Dict, Optional, Tuple
from core.normalize import to_price_per_kg


def match_offer(sku: str, price_byn: float, unit_text: str, catalog_map: Dict) -> Optional[Tuple[str, float]]:
    sku_low = sku.lower()
    for pid, rule in catalog_map.items():
        if not all(w in sku_low for w in rule.get("include", [])):
            continue
        if any(ex in sku_low for ex in rule.get("exclude", [])):
            continue
        price_kg = to_price_per_kg(price_byn, sku, unit_text)
        if price_kg is None:
            continue
        if not (rule["min_kg"] <= price_kg <= rule["max_kg"]):
            continue
        return pid, price_kg
    return None
