"""Нормализация фасовок (г, кг, мл, л, шт) в единую цену BYN/кг."""
import re
from typing import Optional

WEIGHT_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*(кг|г|гр|л|мл|шт)\b", re.IGNORECASE)
PRICE_RE = re.compile(r"(\d+(?:[.,]\d{1,2})?)")


def parse_price(text: str) -> Optional[float]:
    if text is None:
        return None
    cleaned = str(text).replace("\xa0", " ").replace(" ", "")
    m = PRICE_RE.search(cleaned)
    if not m:
        return None
    val = float(m.group(1).replace(",", "."))
    return val if val > 0 else None


def parse_grams(sku: str, unit_text: str = "", egg_grams: float = 60.0) -> Optional[float]:
    text = f"{sku} {unit_text}".lower().replace(",", ".")
    if ("весов" in text or "за 1 кг" in text or "/кг" in text) and not WEIGHT_RE.search(text):
        return 1000.0
    m = WEIGHT_RE.search(text)
    if not m:
        # Для овощей/фруктов на развес без указания массы по умолчанию 1 кг
        if any(k in text for k in ("морков", "картофел", "капуст", "свекл", "яблок", "лук", "груш", "апельсин")):
            return 1000.0
        return None
    val = float(m.group(1))
    unit = m.group(2)
    if unit == "кг":
        return val * 1000.0
    if unit in ("г", "гр"):
        return val
    if unit == "л":
        return val * (920.0 if "масло" in text else 1000.0)
    if unit == "мл":
        return val * (0.92 if "масло" in text else 1.0)
    if unit == "шт" and "яйц" in text:
        return val * egg_grams
    return None


def to_price_per_kg(price_byn: float, sku: str, unit_text: str = "") -> Optional[float]:
    if not price_byn or price_byn <= 0:
        return None
    grams = parse_grams(sku, unit_text)
    if not grams or grams <= 0:
        return None
    return round((price_byn / grams) * 1000.0, 2)
