import asyncio
import io
import json
import re
from collections import defaultdict
from datetime import date
from pathlib import Path
from typing import Any, Dict, List, Optional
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
    r"(\d{1,3}[.,]\s*\d{2})\s*(?:руб\.?|р\.?|BYN|ƃ)?(?:\s*/\s*(кг|шт|л))?",
    re.IGNORECASE,
)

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

FOOD_LINK_KEYWORDS = (
    "овощ", "фрукт", "молок", "кефир", "ряженк", "творог", "яйц", "сыр",
    "мяс", "птиц", "рыб", "круп", "макарон", "хлоп", "масл", "хлеб",
    "консерв", "соль", "орех", "семечк", "квашен", "бобов", "бакале",
    "ай да", "сочное", "особое", "выгодн",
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

SANTA_SEED_URLS = [
    "https://santaretail.by/pokupatelyam/vygodnye-predlozheniya/",
    "https://santaretail.by/pokupatelyam/vygodnye-predlozheniya/goods/?Id=42",
]

EMALL_SEED_URLS = [
    "https://emall.by/category/4505",
    "https://emall.by/category/4015",
]

EDOSTAVKA_SEED_URLS = [
    "https://edostavka.by/category/5062",
    "https://edostavka.by/category/5193",
    "https://edostavka.by/category/4941",
    "https://edostavka.by/category/5093",
    "https://edostavka.by/category/5194",
]


def normalize_chain_name(text: str) -> Optional[str]:
    low = text.lower()
    for key, canonical in KNOWN_CHAINS.items():
        if key in low:
            return canonical
    return None


def parse_generic_product_cards(html: str, store_name: str, url: str) -> List[RawOffer]:
    soup = BeautifulSoup(html, "lxml")
    offers: List[RawOffer] = []
    seen = set()
    selectors = (
        "a[href*='/product/'], a[href*='/catalog/'], "
        "[class*='ProductCard'], [class*='product-card'], "
        "[class*='vertical_card'], [class*='card_card'], [class*='catalog-item'], "
        "[class*='goods'], [class*='offer'], [class*='promo'], article, li"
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
        title = PRICE_PATTERN.sub(" ", text)
        title = re.sub(
            r"\b(в корзину|купить|акция|новинка|похожие|-\d+%|руб\.?|р\.?|byn|ƃ)\b",
            " ",
            title,
            flags=re.IGNORECASE,
        )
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


def parse_pdf_flyer_text(text: str, store_name: str, url: str) -> List[RawOffer]:
    offers: List[RawOffer] = []
    seen = set()
    lines = [" ".join(ln.split()) for ln in text.splitlines() if ln.strip()]
    for i, ln in enumerate(lines):
        window = ln if i + 1 >= len(lines) else f"{ln} {lines[i + 1]}"
        if len(window) > 220:
            window = ln
        prices = PRICE_PATTERN.findall(window)
        if not prices:
            continue
        p_vals = [parse_price(num.replace(" ", "")) for num, _ in prices]
        p_vals = [p for p in p_vals if p and 0.35 <= p <= 90.0]
        if not p_vals:
            continue
        price_val = min(p_vals)
        title = PRICE_PATTERN.sub(" ", window)
        title = re.sub(r"\b(руб\.?|р\.?|byn|акция|скидка|-\d+%)\b", " ", title, flags=re.IGNORECASE)
        title = " ".join(title.split())[:130]
        if len(title) < 5:
            continue
        key = (title.lower()[:45], price_val)
        if key in seen:
            continue
        seen.add(key)
        offers.append(RawOffer(store=store_name, sku=title, price_byn=price_val, unit_text="", url=url))
    return offers


def discover_food_links(html: str, base_url: str, path_hint: str, limit: int = 12) -> List[str]:
    soup = BeautifulSoup(html, "lxml")
    found, seen = [], set()
    for a in soup.select(f"a[href*='{path_hint}']"):
        label = a.get_text(" ", strip=True).lower()
        href = a.get("href", "")
        if not href:
            continue
        if path_hint not in ("goods/?Id=", ".pdf") and not any(kw in label for kw in FOOD_LINK_KEYWORDS):
            continue
        full = urljoin(base_url, href).split("#")[0]
        if full not in seen:
            seen.add(full)
            found.append(full)
        if len(found) >= limit:
            break
    return found


def extract_offers_from_json_blob(data: Any, default_store: str, url: str) -> List[RawOffer]:
    offers: List[RawOffer] = []

    def walk(node: Any):
        if isinstance(node, list):
            for x in node[:200]:
                walk(x)
        elif isinstance(node, dict):
            title = node.get("name") or node.get("title") or node.get("product_name") or node.get("full_name")
            price = node.get("price") or node.get("actual_price") or node.get("current_price") or node.get("min_price")
            if isinstance(price, dict):
                price = price.get("value") or price.get("amount") or price.get("price")
            if isinstance(title, str) and price is not None:
                p_val = parse_price(str(price))
                if p_val and 0.35 <= p_val <= 120.0 and len(title) >= 4:
                    st = default_store
                    if isinstance(node.get("shop"), str):
                        st = normalize_chain_name(node["shop"]) or default_store
                    elif isinstance(node.get("store"), str):
                        st = normalize_chain_name(node["store"]) or default_store
                    unit = str(node.get("weight") or node.get("unit") or "")
                    offers.append(RawOffer(store=st, sku=title[:140], price_byn=p_val, unit_text=unit, url=url))
            if isinstance(title, str) and isinstance(node.get("prices"), (list, dict)):
                pr = node["prices"]
                items = pr.items() if isinstance(pr, dict) else enumerate(pr)
                for k, v in items:
                    if isinstance(v, dict):
                        st_name = normalize_chain_name(str(v.get("shop") or v.get("store") or v.get("name") or k))
                        p_val = parse_price(str(v.get("price") or v.get("value") or ""))
                        if st_name and p_val and 0.35 <= p_val <= 120.0:
                            offers.append(RawOffer(store=st_name, sku=title[:140], price_byn=p_val, unit_text="", url=url))
            for v in node.values():
                if isinstance(v, (dict, list)):
                    walk(v)

    walk(data)
    return offers


async def scan_catalog_site(page, store_name: str, seed_urls: List[str], discover_hint: str = "", max_extra: int = 8) -> List[RawOffer]:
    print(f"\n=== Сканирование {store_name} ===", flush=True)
    offers, xhr_offers = [], []
    visited, queue = set(), list(seed_urls)
    discovered, fails = False, 0

    async def on_response(resp):
        try:
            ct = resp.headers.get("content-type", "")
            if "json" in ct and resp.status == 200:
                body = await resp.json()
                xhr_offers.extend(extract_offers_from_json_blob(body, store_name, resp.url))
        except Exception:
            pass

    page.on("response", on_response)
    try:
        while queue:
            url = queue.pop(0)
            if url in visited:
                continue
            visited.add(url)
            try:
                resp = await page.goto(url, wait_until="domcontentloaded")
                await page.wait_for_timeout(1800)
                status = resp.status if resp else 0
                if status >= 400:
                    fails += 1
                    print(f"[{store_name}] HTTP {status} ({url})", flush=True)
                    if fails >= 2:
                        print(f"[{store_name}] пропущен (защита/гео-блок)", flush=True)
                        break
                    continue
                fails = 0
                html = await page.content()
                offers.extend(parse_generic_product_cards(html, store_name, url))
                if discover_hint and not discovered:
                    discovered = True
                    for ex in discover_food_links(html, url, discover_hint, limit=max_extra):
                        if ex not in visited and ex not in queue:
                            queue.append(ex)
            except Exception as e:
                fails += 1
                print(f"[{store_name}] ошибка ({url}): {type(e).__name__}", flush=True)
                if fails >= 2:
                    break
    finally:
        page.remove_listener("response", on_response)

    combined = offers + xhr_offers
    print(f"[{store_name}] HTML-карточек: {len(offers)} | JSON-карточек: {len(xhr_offers)} | Всего: {len(combined)}", flush=True)
    for sample in combined[:3]:
        print(f"   пример: [{sample.store}] {sample.sku[:55]} -> {sample.price_byn} BYN", flush=True)
    return combined


async def scan_pdf_catalog_site(page, store_name: str, catalog_page_url: str, max_pdfs: int = 2) -> List[RawOffer]:
    print(f"\n=== Сканирование PDF-каталогов {store_name} ===", flush=True)
    offers: List[RawOffer] = []
    try:
        import httpx
        from pypdf import PdfReader

        resp = await page.goto(catalog_page_url, wait_until="domcontentloaded")
        await page.wait_for_timeout(1500)
        if resp and resp.status >= 400:
            print(f"[{store_name}] HTTP {resp.status}", flush=True)
            return []
        pdf_urls = discover_food_links(await page.content(), catalog_page_url, ".pdf", limit=max_pdfs)
        print(f"[{store_name}] Найдено PDF-каталогов: {len(pdf_urls)}", flush=True)
        async with httpx.AsyncClient(follow_redirects=True, timeout=20.0) as client:
            for purl in pdf_urls:
                try:
                    r = await client.get(purl)
                    if r.status_code != 200 or len(r.content) < 5000:
                        continue
                    reader = PdfReader(io.BytesIO(r.content))
                    full_text = "\n".join((pg.extract_text() or "") for pg in reader.pages[:25])
                    parsed = parse_pdf_flyer_text(full_text, store_name, purl)
                    offers.extend(parsed)
                    print(f"[{store_name}] PDF ({len(reader.pages)} стр.) -> {len(parsed)} позиций", flush=True)
                except Exception as e:
                    print(f"[{store_name}] ошибка PDF {purl}: {type(e).__name__}", flush=True)
    except Exception as e:
        print(f"[{store_name}] ошибка: {type(e).__name__}: {e}", flush=True)
    for sample in offers[:3]:
        print(f"   пример: [{sample.store}] {sample.sku[:55]} -> {sample.price_byn} BYN", flush=True)
    return offers


async def scan_all_stores(catalog_map: Dict) -> List[RawOffer]:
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
        page.set_default_timeout(12000)

        all_offers.extend(await scan_catalog_site(page, "Green", GREEN_URLS))
        all_offers.extend(await scan_catalog_site(page, "Санта", SANTA_SEED_URLS, discover_hint="goods/?Id=", max_extra=5))
        all_offers.extend(await scan_catalog_site(page, "Грошик / Emall", EMALL_SEED_URLS, discover_hint="/category/", max_extra=6))
        all_offers.extend(await scan_catalog_site(page, "Евроопт", EDOSTAVKA_SEED_URLS, discover_hint="/category/", max_extra=6))
        all_offers.extend(await scan_catalog_site(page, "Гиппо", ["https://gippo-market.by/"], discover_hint="/catalog/", max_extra=6))
        all_offers.extend(await scan_pdf_catalog_site(page, "Алми", "https://almi.by/catalog/", max_pdfs=2))
        all_offers.extend(await scan_catalog_site(page, "InfoPrice", ["https://infoprice.by/"], discover_hint="goods=", max_extra=8))

        await browser.close()
    return all_offers


def aggregate_offers(raw_offers: List[RawOffer], catalog_map: Dict) -> Dict[str, List[dict]]:
    by_pid_store = defaultdict(dict)
    for raw in raw_offers:
        if raw.store == "InfoPrice":
            continue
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

    raw_offers = await scan_all_stores(catalog_map)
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
        f"Сырых карточек всего: {len(raw_offers)}\n"
        f"Обновлено товаров из 46: {len(fresh_products)}\n"
        f"Живые сети сегодня: {', '.join(chains_found) if chains_found else 'нет (сохранены прошлые цены)'}\n"
        f"Всего товаров в docs/prices.json: {len(merged_products)}",
        flush=True,
    )


if __name__ == "__main__":
    asyncio.run(main())
