"""Главный скрипт ежедневного сканера цен по сетям РБ -> docs/prices.json."""
import argparse
import asyncio
import json
import os
from collections import defaultdict
from datetime import date
from pathlib import Path
from typing import Dict, List

from adapters.base import RawOffer
from core.fallback import merge_with_previous
from core.matcher import match_offer

BASE_DIR = Path(__file__).resolve().parent
CATALOG_PATH = BASE_DIR / "config/catalog_map.json"
STORES_PATH = BASE_DIR / "config/stores.json"
OUT_PATH = BASE_DIR / "docs/prices.json"


def build_demo_offers() -> List[RawOffer]:
    """Офлайн-демо для мгновенной проверки конвейера без интернета."""
    today = date.today().isoformat()
    return [
        RawOffer("Алми", "Морковь свежая РБ 1 кг", 1.65, "1 кг", "", today),
        RawOffer("Евроопт", "Морковь крупная РБ 1 кг", 0.99, "1 кг", "", today),
        RawOffer("Green", "Морковь весовая 1 кг", 1.24, "1 кг", "", today),
        RawOffer("Копеечка", "Яйца куриные С1 10 шт", 2.79, "10 шт", "", today),
        RawOffer("Евроопт", "Яйца куриные С1 10 шт", 3.39, "10 шт", "", today),
        RawOffer("Грошик", "Лопатка свиная на кости 1 кг", 8.99, "1 кг", "", today),
        RawOffer("Green", "Морковь по-корейски 200 г", 3.50, "200 г", "", today),  # Должно отсеяться!
    ]


async def collect_live(queries: List[str]) -> List[RawOffer]:
    import httpx
    from adapters.generic_store import GenericStoreAdapter

    stores_cfg = json.loads(STORES_PATH.read_text(encoding="utf-8"))
    adapters = [GenericStoreAdapter(s) for s in stores_cfg["stores"] if s.get("enabled", True)]
    raw_offers: List[RawOffer] = []

    async with httpx.AsyncClient(follow_redirects=True) as client:
        for adapter in adapters:
            try:
                found = await adapter.collect(client, queries)
                print(f"[{adapter.store_name}] собрано сырых карточек: {len(found)}")
                raw_offers.extend(found)
            except Exception as e:
                print(f"[{adapter.store_name}] ошибка адаптера (сохраняем прошлые цены): {e}")
    return raw_offers


def aggregate_offers(raw_offers: List[RawOffer], catalog_map: Dict) -> Dict[str, List[dict]]:
    by_pid_store = defaultdict(dict)
    for raw in raw_offers:
        matched = match_offer(raw.sku, raw.price_byn, raw.unit_text, catalog_map)
        if not matched:
            continue
        pid, price_kg = matched
        prev = by_pid_store[pid].get(raw.store)
        if not prev or price_kg < prev["priceKg"]:
            by_pid_store[pid][raw.store] = {
                "store": raw.store,
                "sku": raw.sku,
                "priceKg": price_kg,
                "date": raw.scanned_at,
            }
    return {
        pid: sorted(store_map.values(), key=lambda x: x["priceKg"])
        for pid, store_map in by_pid_store.items()
    }


def notify_telegram(text: str):
    token = os.getenv("TG_BOT_TOKEN")
    chat_id = os.getenv("TG_CHAT_ID")
    if not token or not chat_id:
        return
    try:
        import httpx
        httpx.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": chat_id, "text": text},
            timeout=10.0,
        )
    except Exception as e:
        print(f"[Telegram] не удалось отправить уведомление: {e}")


async def run(demo: bool = False):
    catalog_map = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
    prev_data = json.loads(OUT_PATH.read_text(encoding="utf-8")) if OUT_PATH.exists() else {"products": {}}

    if demo:
        raw_offers = build_demo_offers()
    else:
        queries = sorted({q for r in catalog_map.values() for q in r["queries"]})
        raw_offers = await collect_live(queries)

    fresh_products = aggregate_offers(raw_offers, catalog_map)
    merged_products = merge_with_previous(prev_data.get("products", {}), fresh_products)

    payload = {
        "generatedAt": date.today().isoformat(),
        "currency": "BYN",
        "products": merged_products,
    }
    if not demo:
        OUT_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    summary = (
        f"Скан цен ({'DEMO' if demo else 'LIVE'}) завершён: "
        f"сырых карточек={len(raw_offers)}, обновлено товаров={len(fresh_products)}, "
        f"всего в prices.json={len(merged_products)}."
    )
    print(summary)
    if not demo:
        notify_telegram(summary)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Сканер цен продуктов по торговым сетям РБ")
    parser.add_argument("--demo", action="store_true", help="Офлайн-тест без сетевых запросов")
    args = parser.parse_args()
    asyncio.run(run(demo=args.demo))
