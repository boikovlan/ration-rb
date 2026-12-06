import asyncio
import json
import re
from collections import defaultdict
from datetime import date
from pathlib import Path
from typing import Dict, List
from urllib.parse import urljoin

from bs4 import BeautifulSoup
from adapters.base import RawOffer
from core.fallback import merge_with_previous
from core.matcher import match_offer
from core.normalize import parse_price

BASE_DIR = Path(__file__).resolve().parent
CATALOG_PATH = BASE_DIR / "config/catalog_map.json"
OUT_PATH = BASE_DIR / "docs/prices.json"

PRICE_PATTERN = re.compile(
    r"(?<![A-Za-zА-Яа-яЁё0-9])(\d{1,3}[.,]\d{2})(?!\s*(?:%|л\b|кг\b|г\b|гр\b|мл\b))\s*(?:руб\.?|р\.?|BYN|ƃ)?(?:\s*/\s*(кг|шт|л))?",
    re.IGNORECASE,
)

FOOD_LINK_KEYWORDS = (
    "овощ", "фрукт", "молок", "кефир", "ряженк", "творог", "яйц", "сыр",
    "мяс", "птиц", "рыб", "круп", "макарон", "хлоп", "масл", "хлеб",
    "консерв", "соль", "орех", "семечк", "квашен", "бобов", "бакале",
)

GREEN_URLS = [
    "https://green-dostavka.by/catalog/ovoshi-frukty-griby-zelen-yagody/ovoshi/",
    "https://green-dostavka.by/catalog/ovoshi-frukty-griby-zelen-yagody/frukty/",
    "https://green-dostavka.by/catalog/molochnye-produkty-syr-yajca/moloko-slivki/",
    "https://green-dostavka.by/catalog/molochnye-produkty-syr-yajca/kefir-ryazhenka-prostokvasha/",
    "https://green-dostavka.by/catalog/molochnye-produkty-syr-yajca/tvorog/",
    "https://green-dostavka.by/catalog/molochnye-produkty-syr-yajca/yajca/",
    "https://green-dostavka.by/catalog/molochnye-produkty-syr-yajca/syry/",
    "https://green-dostavka.by/catalog/myaso-ptica-myasnaya-gastronomiya/",
    "https://green-dostavka.by/catalog/ryba-ikra-moreprodukty/",
    "https://green-dostavka.by/catalog/makarony-krupy-muka/krupy-bobovye/",
    "https://green-dostavka.by/catalog/makarony-krupy-muka/makaronnye-izdeliya/",
    "https://green-dostavka.by/catalog/hlopya-kashi-bystroe-pitanie/",
    "https://green-dostavka.by/catalog/masla-specii-sahar/",
    "https://green-dostavka.by/catalog/hlebobulochnye-izdeliya/",
]

EDOSTAVKA_SEED_URLS = [
    "https://edostavka.by/category/5062",
    "https://edostavka.by/category/5131",
    "https://edostavka.by/category/5139",
    "https://edostavka.by/category/5193",
    "https://edostavka.by/category/4941",
    "https://edostavka.by/category/5093",
    "https://edostavka.by/category/5194",
]

EMALL_SEED_URLS = [
    "https://emall.by/category/4505",
    "https://emall.by/category/4015",
]

PAKUPNIK_CHAINS = [
    ("Корона", [
        "https://pakupnik.by/korona/catalog/",
        "https://pakupnik.by/korona/catalog/korona-molochnye-produkty/",
        "https://pakupnik.by/korona/catalog/korona-syry/",
    ], 8),
    ("Санта", ["https://pakupnik.by/santa/catalog/"], 8),
    ("Соседи", ["https://pakupnik.by/sosedi/catalog/"], 5),
    ("Гиппо", ["https://pakupnik.by/gippo/catalog/"], 5),
    ("Алми", ["https://pakupnik.by/almi/catalog/"], 5),
    ("Грошик", ["https://pakupnik.by/groshyk/catalog/"], 5),
    ("Копеечка", ["https://pakupnik.by/kopeechka/catalog/"], 5),
]


def clean_sku_title(text: str) -> str:
    t = PRICE_PATTERN.sub(" ", text)
    t = re.sub(
        r"\b(оплата частями|в корзину|купить|акция|новинка|похожие|подробнее|см\.?\s*все|-\d+%|руб\.?|р\.?|byn|ƃ)\b",
        " ",
        t,
        flags=re.IGNORECASE,
    )
    t = re.sub(r"[■□•|]+", " ", t)
    return " ".join(t.split())[:130]


def parse_generic_product_cards(html: str, store_name: str, url: str) -> List[RawOffer]:
    soup = BeautifulSoup(html, "lxml")
    offers: List[RawOffer] = []
    seen = set()
    selectors = (
        "a[href*='/product/'], a[href*='/catalog/'], "
        "[class*='ProductCard'], [class*='product-card'], "
        "[class*='vertical_card'], [class*='card_card'], [class*='catalog-item'], "
        "[class*='goods'], [class*='item'], article, li"
    )
    for el in soup.select(selectors):
        card = el
        if el.name == "a" and el.parent:
            p_txt = " ".join(el.parent.get_text(" ", strip=True).split())
            if 10 <= len(p_txt) <= 450:
                card = el.parent
                if card.parent and not PRICE_PATTERN.search(p_txt):
                    gp_txt = " ".join(card.parent.get_text(" ", strip=True).split())
                    if 10 <= len(gp_txt) <= 450:
                        card = card.parent
        text = " ".join(card.get_text(" ", strip=True).split())
        if len(text) < 8 or len(text) > 450:
            continue
        prices = PRICE_PATTERN.findall(text)
        if not prices:
            continue
        parsed_prices = []
        for num_str, unit_tag in prices:
            p = parse_price(num_str.replace(" ", ""))
            if p and 0.35 <= p <= 120.0:
                parsed_prices.append((p, unit_tag or ""))
        if not parsed_prices:
            continue
        price_val, unit_tag = min(parsed_prices, key=lambda x: x[0])
        title = clean_sku_title(text)
        if len(title) < 4:
            continue
        unit_hint = f"1 {unit_tag}" if unit_tag.lower() in ("кг", "л") else ""
        dedupe_key = (title.lower()[:50], price_val)
        if dedupe_key in seen:
            continue
        seen.add(dedupe_key)
        offers.append(RawOffer(store=store_name, sku=title, price_byn=price_val, unit_text=unit_hint, url=url))
    return offers


def discover_food_links(html: str, base_url: str, path_hint: str, limit: int = 10) -> List[str]:
    soup = BeautifulSoup(html, "lxml")
    found, seen = [], set()
    for a in soup.select(f"a[href*='{path_hint}']"):
        label = a.get_text(" ", strip=True).lower()
        href = a.get("href", "")
        if not href or not any(kw in label for kw in FOOD_LINK_KEYWORDS):
            continue
        full = urljoin(base_url, href).split("#")[0]
        if full not in seen:
            seen.add(full)
            found.append(full)
        if len(found) >= limit:
            break
    return found


async def scan_site(page, store_name: str, seed_urls: List[str], discover_hint: str = "", max_extra: int = 0) -> List[RawOffer]:
    offers: List[RawOffer] = []
    visited, queue = set(), list(seed_urls)
    discovered, fails = False, 0

    while queue:
        url = queue.pop(0)
        if url in visited:
            continue
        visited.add(url)
        try:
            resp = await page.goto(url, wait_until="domcontentloaded")
            await page.wait_for_timeout(1300)
            status = resp.status if resp else 0
            if status >= 400:
                fails += 1
                if fails >= 1 and len(offers) == 0 and len(visited) == 1:
                    break
                if fails >= 2:
                    break
                continue
            fails = 0
            html = await page.content()
            offers.extend(parse_generic_product_cards(html, store_name, url))
            if discover_hint and max_extra > 0 and not discovered:
                discovered = True
                for ex in discover_food_links(html, url, discover_hint, limit=max_extra):
                    if ex not in visited and ex not in queue:
                        queue.append(ex)
        except Exception:
            fails += 1
            if fails >= 2:
                break

    if offers:
        print(f"[{store_name}] собрано карточек: {len(offers)} (страниц: {len(visited)})", flush=True)
        for sample in offers[:2]:
            print(f"   пример: {sample.sku[:58]} -> {sample.price_byn} BYN", flush=True)
    else:
        print(f"[{store_name}] 0 карточек (пропущено)", flush=True)
    return offers


async def scan_all_stores() -> List[RawOffer]:
    from playwright.async_api import async_playwright

    all_offers: List[RawOffer] = []
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True, args=["--no-sandbox", "--disable-dev-shm-usage"])
        context = await browser.new_context(
            locale="ru-BY",
            viewport={"width": 1366, "height": 900},
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        )
        page = await context.new_page()
        page.set_default_timeout(11000)

        print("=== ПРЯМЫЕ КАТАЛОГИ СЕТЕЙ ===", flush=True)
        all_offers.extend(await scan_site(page, "Green", GREEN_URLS))
        all_offers.extend(await scan_site(page, "Евроопт", EDOSTAVKA_SEED_URLS, discover_hint="/category/", max_extra=12))
        all_offers.extend(await scan_site(page, "Грошик / Emall", EMALL_SEED_URLS, discover_hint="/category/", max_extra=8))

        print("\n=== АГРЕГАТОР PAKUPNIK.BY (САНТА, КОРОНА И ДР.) ===", flush=True)
        for ch_name, urls, extra_n in PAKUPNIK_CHAINS:
            all_offers.extend(await scan_site(page, ch_name, urls, discover_hint="/catalog/", max_extra=extra_n))

        await browser.close()
    return all_offers


def aggregate_offers(raw_offers: List[RawOffer], catalog_map: Dict) -> Dict[str, List[dict]]:
    by_pid_store = defaultdict(dict)
    for raw in raw_offers:
        sku_norm = raw.sku.replace("сельди", "сельдь").replace("Сельди", "Сельдь")
        matched = match_offer(sku_norm, raw.price_byn, raw.unit_text, catalog_map)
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


async def main():
    catalog_map = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
    prev_data = json.loads(OUT_PATH.read_text(encoding="utf-8")) if OUT_PATH.exists() else {"products": {}}

    raw_offers = await scan_all_stores()
    fresh_products = aggregate_offers(raw_offers, catalog_map)
    merged_products = merge_with_previous(prev_data.get("products", {}), fresh_products)

    if len(merged_products) < len(catalog_map):
        raise RuntimeError(f"Аварийная остановка: товаров {len(merged_products)} < {len(catalog_map)}")

    payload = {
        "generatedAt": date.today().isoformat(),
        "currency": "BYN",
        "products": merged_products,
    }
    OUT_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    chains_found = sorted({o["store"] for lst in fresh_products.values() for o in lst})
    print(
        f"\n=== ИТОГ СКАНИРОВАНИЯ v5 ({date.today().isoformat()}) ===\n"
        f"Сырых карточек всего: {len(raw_offers)}\n"
        f"Обновлено товаров из 46: {len(fresh_products)}\n"
        f"Живые сети сегодня ({len(chains_found)}): {', '.join(chains_found) if chains_found else 'нет'}\n"
        f"Всего товаров в docs/prices.json: {len(merged_products)}",
        flush=True,
    )


if __name__ == "__main__":
    asyncio.run(main())
