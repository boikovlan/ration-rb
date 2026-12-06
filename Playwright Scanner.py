"""Мультисетевой Playwright-сканер цен по Беларуси:
1. InfoPrice.by (сразу до 10 сетей: Евроопт, Грин, Соседи, Санта, Копеечка, Корона, Гиппо, Emall, Маяк, Олива)
2. Green-dostavka.by (прямой обход каталога продуктов)
3. Emall.by (прямой обход каталога бакалеи/продуктов)
"""
import asyncio
import json
import re
import sys
from collections import defaultdict
from datetime import date
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from bs4 import BeautifulSoup
from adapters.base import RawOffer
from core.fallback import merge_with_previous
from core.matcher import match_offer
from core.normalize import parse_price

BASE_DIR = Path(__file__).resolve().parent
CATALOG_PATH = BASE_DIR / "config/catalog_map.json"
OUT_PATH = BASE_DIR / "docs/prices.json"

PRICE_PATTERN = re.compile(r"(\d{1,3}[.,]\d{2})\s*(?:руб\.?|р\.?|BYN)?(?:\s*/\s*(кг|шт|л))?", re.IGNORECASE)

KNOWN_CHAINS = {
    "евроопт": "Евроопт",
    "грин": "Green",
    "green": "Green",
    "соседи": "Соседи",
    "санта": "Санта",
    "копеечка": "Копеечка",
    "корона": "Корона",
    "гиппо": "Гиппо",
    "emall": "Грошик / Emall",
    "маяк": "Маяк",
    "олива": "Олива",
    "алми": "Алми",
    "грошик": "Грошик",
}

GREEN_CATALOG_URLS = [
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

INFOPRICE_CAT_KEYWORDS = (
    "круп", "макарон", "молок", "кефир", "ряженк", "творог", "яйц", "сыр",
    "мяс", "птиц", "рыб", "овощ", "фрукт", "масл", "хлеб", "консерв", "соль", "орех", "семечк", "квашен"
)


def normalize_chain_name(header_text: str) -> Optional[str]:
    low = header_text.lower()
    for key, canonical in KNOWN_CHAINS.items():
        if key in low:
            return canonical
    return None


def parse_generic_product_cards(html: str, store_name: str, url: str) -> List[RawOffer]:
    """Универсальный извлекатель карточек товаров без привязки к хрупким CSS-классам."""
    soup = BeautifulSoup(html, "lxml")
    offers: List[RawOffer] = []
    seen = set()

    # Ищем блоки-карточки, содержащие ссылку на /product/ или класс с card/product/item
    candidates = soup.select("a[href*='/product/'], [class*='ProductCard'], [class*='product-card'], [class*='vertical_card'], article")
    for el in candidates:
        # Поднимаемся к ближайшему контейнеру карточки, если это просто ссылка
        card = el.parent if el.name == "a" and el.parent and len(el.parent.get_text(" ", strip=True)) < 400 else el
        text = " ".join(card.get_text(" ", strip=True).split())
        if len(text) < 8 or len(text) > 450:
            continue
        prices = PRICE_PATTERN.findall(text)
        if not prices:
            continue
        # Берём минимальную актуальную цену на карточке (если есть старая зачёркнутая + акционная)
        parsed_prices = []
        for num_str, unit_tag in prices:
            p = parse_price(num_str)
            if p and 0.3 <= p <= 120.0:
                parsed_prices.append((p, unit_tag or ""))
        if not parsed_prices:
            continue
        price_val, unit_tag = min(parsed_prices, key=lambda x: x[0])

        # Вычищаем название от цен и служебных кнопок
        title = PRICE_PATTERN.sub(" ", text)
        title = re.sub(r"\b(в корзину|купить|акция|новинка|-\d+%|руб\.?|р\.?|byn)\b", " ", title, flags=re.IGNORECASE)
        title = " ".join(title.split())[:140]
        if len(title) < 4:
            continue

        unit_hint = f"1 {unit_tag}" if unit_tag.lower() in ("кг", "л") else ""
        dedupe_key = (title.lower()[:50], price_val)
        if dedupe_key in seen:
            continue
        seen.add(dedupe_key)
        offers.append(RawOffer(store=store_name, sku=title, price_byn=price_val, unit_text=unit_hint, url=url))

    return offers


def parse_infoprice_table(html: str, url: str) -> List[RawOffer]:
    """Разбор сводной таблицы InfoPrice.by (строки = товары, столбцы = торговые сети Минска)."""
    soup = BeautifulSoup(html, "lxml")
    offers: List[RawOffer] = []

    for table in soup.find_all("table"):
        rows = table.find_all("tr")
        if len(rows) < 2:
            continue
        # Определяем индексы колонок для сетей из заголовка таблицы
        header_cells = rows[0].find_all(["th", "td"])
        col_to_chain: Dict[int, str] = {}
        for idx, cell in enumerate(header_cells):
            ch = normalize_chain_name(cell.get_text(" ", strip=True))
            if ch:
                col_to_chain[idx] = ch
        if not col_to_chain:
            continue

        for row in rows[1:]:
            cells = row.find_all(["td", "th"])
            if len(cells) < 2:
                continue
            sku = " ".join(cells[0].get_text(" ", strip=True).split())
            if len(sku) < 4:
                continue
            for col_idx, chain in col_to_chain.items():
                if col_idx >= len(cells):
                    continue
                val = parse_price(cells[col_idx].get_text(" ", strip=True))
                if val and 0.3 <= val <= 120.0:
                    offers.append(RawOffer(store=chain, sku=sku, price_byn=val, unit_text="", url=url))

    return offers


def extract_infoprice_category_urls(html: str) -> List[str]:
    soup = BeautifulSoup(html, "lxml")
    urls = []
    seen = set()
    for a in soup.select("a[href*='goods=']"):
        label = a.get_text(" ", strip=True).lower()
        href = a.get("href", "")
        if not href or not any(kw in label for kw in INFOPRICE_CAT_KEYWORDS):
            continue
        full = href if href.startswith("http") else f"https://infoprice.by/{href.lstrip('/')}"
        if full not in seen:
            seen.add(full)
            urls.append(full)
    return urls[:20]


async def scan_with_playwright(catalog_map: Dict) -> List[RawOffer]:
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
        page.set_default_timeout(15000)

        # --- 1. INFOPRICE.BY (до 10 сетей сразу) ---
        print("\n=== [1/3] Сканирование InfoPrice.by (10 сетей Минска) ===", flush=True)
        try:
            resp = await page.goto("https://infoprice.by/", wait_until="domcontentloaded")
            await page.wait_for_timeout(2000)
            home_html = await page.content()
            print(f"[InfoPrice] Главная HTTP {resp.status if resp else '?'} | title: {await page.title()}", flush=True)
            ip_offers = parse_infoprice_table(home_html, "https://infoprice.by/")
            cat_urls = extract_infoprice_category_urls(home_html)
            print(f"[InfoPrice] Найдено продуктовых категорий: {len(cat_urls)}", flush=True)
            for cu in cat_urls:
                try:
                    await page.goto(cu, wait_until="domcontentloaded")
                    await page.wait_for_timeout(1200)
                    ip_offers.extend(parse_infoprice_table(await page.content(), cu))
                except Exception as e:
                    print(f"[InfoPrice] skip {cu}: {type(e).__name__}", flush=True)
            print(f"[InfoPrice] Итого сырых цен по сетям: {len(ip_offers)}", flush=True)
            for sample in ip_offers[:3]:
                print(f"   пример: [{sample.store}] {sample.sku[:55]} -> {sample.price_byn} BYN", flush=True)
            all_offers.extend(ip_offers)
        except Exception as e:
            print(f"[InfoPrice] ошибка: {type(e).__name__}: {e}", flush=True)

        # --- 2. GREEN-DOSTAVKA.BY ---
        print("\n=== [2/3] Сканирование Green-dostavka.by ===", flush=True)
        green_offers: List[RawOffer] = []
        green_fails = 0
        for gurl in GREEN_CATALOG_URLS:
            try:
                resp = await page.goto(gurl, wait_until="domcontentloaded")
                await page.wait_for_timeout(2200)
                if resp and resp.status >= 400:
                    green_fails += 1
                    print(f"[Green] HTTP {resp.status} ({gurl})", flush=True)
                    if green_fails >= 3:
                        break
                    continue
                green_fails = 0
                cards = parse_generic_product_cards(await page.content(), "Green", gurl)
                green_offers.extend(cards)
            except Exception as e:
                green_fails += 1
                print(f"[Green] ошибка ({gurl}): {type(e).__name__}", flush=True)
                if green_fails >= 3:
                    break
        print(f"[Green] Итого сырых карточек: {len(green_offers)}", flush=True)
        for sample in green_offers[:3]:
            print(f"   пример: {sample.sku[:55]} -> {sample.price_byn} BYN", flush=True)
        all_offers.extend(green_offers)

        # --- 3. EMALL.BY (Грошик / Emall) ---
        print("\n=== [3/3] Сканирование Emall.by ===", flush=True)
        emall_offers: List[RawOffer] = []
        emall_queries = ["морковь", "картофель", "овсяные хлопья", "гречка", "макароны", "горох", "масло рапсовое", "томатная паста", "яйца"]
        emall_fails = 0
        for q in emall_queries:
            eurl = f"https://emall.by/search?q={q}"
            try:
                resp = await page.goto(eurl, wait_until="domcontentloaded")
                await page.wait_for_timeout(2200)
                if resp and resp.status >= 400:
                    emall_fails += 1
                    print(f"[Emall] HTTP {resp.status} ({q})", flush=True)
                    if emall_fails >= 2:
                        break
                    continue
                emall_fails = 0
                cards = parse_generic_product_cards(await page.content(), "Грошик / Emall", eurl)
                emall_offers.extend(cards)
            except Exception as e:
                emall_fails += 1
                print(f"[Emall] ошибка ({q}): {type(e).__name__}", flush=True)
                if emall_fails >= 2:
                    break
        print(f"[Emall] Итого сырых карточек: {len(emall_offers)}", flush=True)
        for sample in emall_offers[:3]:
            print(f"   пример: {sample.sku[:55]} -> {sample.price_byn} BYN", flush=True)
        all_offers.extend(emall_offers)

        await browser.close()
    return all_offers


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


async def main():
    catalog_map = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
    prev_data = json.loads(OUT_PATH.read_text(encoding="utf-8")) if OUT_PATH.exists() else {"products": {}}

    raw_offers = await scan_with_playwright(catalog_map)
    fresh_products = aggregate_offers(raw_offers, catalog_map)
    merged_products = merge_with_previous(prev_data.get("products", {}), fresh_products)

    payload = {
        "generatedAt": date.today().isoformat(),
        "currency": "BYN",
        "products": merged_products,
    }
    OUT_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    chains_found = sorted({o["store"] for lst in fresh_products.values() for o in lst})
    print(
        f"\n=== ИТОГ СКАНИРОВАНИЯ ({date.today().isoformat()}) ===\n"
        f"Сырых карточек: {len(raw_offers)}\n"
        f"Обновлено товаров из 46: {len(fresh_products)}\n"
        f"Активные сети: {', '.join(chains_found) if chains_found else 'нет (сохранены прошлые цены)'}\n"
        f"Всего товаров в docs/prices.json: {len(merged_products)}",
        flush=True,
    )


if __name__ == "__main__":
    asyncio.run(main())