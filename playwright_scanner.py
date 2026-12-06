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
    "evroopt": "Евроопт",
    "грин": "Green",
    "green": "Green",
    "соседи": "Соседи",
    "sosedi": "Соседи",
    "санта": "Санта",
    "santa": "Санта",
    "копеечка": "Копеечка",
    "kopeechka": "Копеечка",
    "корона": "Корона",
    "korona": "Корона",
    "гиппо": "Гиппо",
    "gippo": "Гиппо",
    "emall": "Грошик / Emall",
    "грошик": "Грошик",
    "groshyk": "Грошик",
    "маяк": "Маяк",
    "олива": "Олива",
    "алми": "Алми",
    "almi": "Алми",
    "светофор": "Светофор",
    "unistore": "Unistore",
    "доброном": "Доброном",
    "хит": "Хит!",
}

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
    "https://edostavka.by/category/5193",
    "https://edostavka.by/category/4941",
    "https://edostavka.by/category/5093",
    "https://edostavka.by/category/5194",
    "https://edostavka.by/catalog",
]

EMALL_SEED_URLS = [
    "https://emall.by/category/4505",
    "https://emall.by/category/4015",
]

MAGAZINY_SU_CHAINS = [
    ("Санта", "https://magaziny.su/santa/ceny/"),
    ("Соседи", "https://magaziny.su/sosedi/ceny/"),
    ("Корона", "https://magaziny.su/korona/ceny/"),
    ("Алми", "https://magaziny.su/almi/ceny/"),
    ("Гиппо", "https://magaziny.su/gippo/ceny/"),
    ("Грошик", "https://magaziny.su/groshyk/ceny/"),
    ("Копеечка", "https://magaziny.su/kopeechka/ceny/"),
    ("Евроопт", "https://magaziny.su/evroopt/ceny/"),
    ("Green", "https://magaziny.su/green/ceny/"),
]

PAKUPNIK_URLS = [
    ("Корона", "https://pakupnik.by/korona/catalog/"),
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
        "a[href*='/product/'], a[href*='/ceny/'], a[href*='/catalog/'], "
        "[class*='ProductCard'], [class*='product-card'], "
        "[class*='vertical_card'], [class*='card_card'], [class*='catalog-item'], "
        "[class*='goods'], [class*='offer'], [class*='item'], article, li"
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

        effective_store = store_name
        if store_name in ("Cenu", "InfoPrice"):
            detected = normalize_chain_name(text)
            if detected:
                effective_store = detected
            else:
                continue

        title = PRICE_PATTERN.sub(" ", text)
        title = re.sub(
            r"\b(в корзину|купить|акция|новинка|похожие|подробнее|-\d+%|руб\.?|р\.?|byn|ƃ)\b",
            " ",
            title,
            flags=re.IGNORECASE,
        )
        title = " ".join(title.split())[:140]
        if len(title) < 4:
            continue
        unit_hint = f"1 {unit_tag}" if unit_tag.lower() in ("кг", "л") else ""
        dedupe_key = (effective_store, title.lower()[:50], price_val)
        if dedupe_key in seen:
            continue
        seen.add(dedupe_key)
        offers.append(RawOffer(store=effective_store, sku=title, price_byn=price_val, unit_text=unit_hint, url=url))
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


def discover_food_links(html: str, base_url: str, path_hint: str, limit: int = 10) -> List[str]:
    soup = BeautifulSoup(html, "lxml")
    found, seen = [], set()
    for a in soup.select(f"a[href*='{path_hint}']"):
        label = a.get_text(" ", strip=True).lower()
        href = a.get("href", "")
        if not href:
            continue
        if path_hint != ".pdf" and not any(kw in label for kw in FOOD_LINK_KEYWORDS):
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
                    for k in ("shop", "store", "chain", "retailer", "market"):
                        if isinstance(node.get(k), str):
                            st = normalize_chain_name(node[k]) or st
                    if st not in ("InfoPrice", "Cenu"):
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
                await page.wait_for_timeout(1500)
                status = resp.status if resp else 0
                if status >= 400:
                    fails += 1
                    print(f"[{store_name}] HTTP {status} ({url})", flush=True)
                    if fails >= 2:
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
    print(f"[{store_name}] HTML: {len(offers)} | JSON: {len(xhr_offers)} | Всего: {len(combined)}", flush=True)
    for sample in combined[:2]:
        print(f"   пример: [{sample.store}] {sample.sku[:55]} -> {sample.price_byn} BYN", flush=True)
    return combined


async def scan_infoprice_div_grid(page) -> List[RawOffer]:
    print("\n=== Сканирование InfoPrice.by (DOM + JSON по 10 сетям) ===", flush=True)
    offers, xhr_offers = [], []

    async def on_response(resp):
        try:
            if "json" in resp.headers.get("content-type", "") and resp.status == 200:
                xhr_offers.extend(extract_offers_from_json_blob(await resp.json(), "InfoPrice", resp.url))
        except Exception:
            pass

    page.on("response", on_response)
    try:
        await page.goto("https://infoprice.by/", wait_until="domcontentloaded")
        await page.wait_for_timeout(2000)
        cat_urls = discover_food_links(await page.content(), "https://infoprice.by/", "goods=", limit=10)
        for cu in ["https://infoprice.by/"] + cat_urls:
            try:
                await page.goto(cu, wait_until="domcontentloaded")
                await page.wait_for_timeout(1400)
                rows_data = await page.evaluate("""() => {
                    const out = [];
                    const headers = Array.from(document.querySelectorAll('th, [class*="shop"], [class*="store"], [class*="header"]'))
                        .map(e => (e.innerText || '').trim()).filter(t => t.length > 1 && t.length < 40);
                    document.querySelectorAll('tr, [class*="row"], [class*="goods-item"], [class*="product"]').forEach(r => {
                        const txt = (r.innerText || '').trim();
                        if (txt.length > 10 && txt.length < 400 && /\\d+[.,]\\d{2}/.test(txt)) {
                            const parts = Array.from(r.children).map(c => (c.innerText || '').trim()).filter(Boolean);
                            if (parts.length >= 2) out.push(parts);
                        }
                    });
                    return { headers: headers.slice(0, 20), rows: out.slice(0, 80) };
                }""")
                chain_order = []
                for h in rows_data.get("headers", []):
                    ch = normalize_chain_name(h)
                    if ch and ch not in chain_order:
                        chain_order.append(ch)
                for parts in rows_data.get("rows", []):
                    sku = parts[0]
                    if len(sku) < 4:
                        continue
                    for idx, cell in enumerate(parts[1:]):
                        p = parse_price(cell)
                        if p and 0.35 <= p <= 120.0 and idx < len(chain_order):
                            offers.append(RawOffer(store=chain_order[idx], sku=sku[:140], price_byn=p, unit_text="", url=cu))
            except Exception:
                continue
    finally:
        page.remove_listener("response", on_response)

    combined = offers + xhr_offers
    print(f"[InfoPrice] DOM-цен: {len(offers)} | JSON-цен: {len(xhr_offers)} | Всего: {len(combined)}", flush=True)
    for sample in combined[:3]:
        print(f"   пример: [{sample.store}] {sample.sku[:55]} -> {sample.price_byn} BYN", flush=True)
    return combined


async def scan_pdf_via_playwright(page, store_name: str, catalog_page_url: str, max_pdfs: int = 2) -> List[RawOffer]:
    print(f"\n=== Сканирование PDF {store_name} (через Playwright) ===", flush=True)
    offers: List[RawOffer] = []
    try:
        from pypdf import PdfReader

        resp = await page.goto(catalog_page_url, wait_until="domcontentloaded")
        await page.wait_for_timeout(1500)
        if resp and resp.status >= 400:
            print(f"[{store_name}] HTTP {resp.status}", flush=True)
            return []
        pdf_urls = discover_food_links(await page.content(), catalog_page_url, ".pdf", limit=max_pdfs)
        print(f"[{store_name}] Найдено PDF: {len(pdf_urls)}", flush=True)
        for purl in pdf_urls:
            try:
                api_resp = await page.request.get(purl, timeout=20000)
                if api_resp.status != 200:
                    continue
                body = await api_resp.body()
                if len(body) < 5000:
                    continue
                reader = PdfReader(io.BytesIO(body))
                full_text = "\n".join((pg.extract_text() or "") for pg in reader.pages[:25])
                parsed = parse_pdf_flyer_text(full_text, store_name, purl)
                offers.extend(parsed)
                print(f"[{store_name}] PDF ({len(reader.pages)} стр.) -> {len(parsed)} позиций", flush=True)
            except Exception as e:
                print(f"[{store_name}] ошибка PDF: {type(e).__name__}", flush=True)
    except Exception as e:
        print(f"[{store_name}] ошибка: {type(e).__name__}", flush=True)
    return offers


async def scan_all_sources(catalog_map: Dict) -> List[RawOffer]:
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
        all_offers.extend(await scan_catalog_site(page, "Евроопт", EDOSTAVKA_SEED_URLS, discover_hint="/category/", max_extra=10))
        all_offers.extend(await scan_catalog_site(page, "Грошик / Emall", EMALL_SEED_URLS, discover_hint="/category/", max_extra=6))
        all_offers.extend(await scan_catalog_site(page, "Unistore", ["https://opt.unistore.by/"], discover_hint="/catalog/", max_extra=6))
        all_offers.extend(await scan_pdf_via_playwright(page, "Алми", "https://almi.by/catalog/", max_pdfs=2))

        print("\n=== Агрегатор Magaziny.su (9 сетей РБ) ===", flush=True)
        mag_total = 0
        for ch_name, murl in MAGAZINY_SU_CHAINS:
            try:
                resp = await page.goto(murl, wait_until="domcontentloaded")
                await page.wait_for_timeout(1000)
                if resp and resp.status == 200:
                    cards = parse_generic_product_cards(await page.content(), ch_name, murl)
                    all_offers.extend(cards)
                    mag_total += len(cards)
                    if cards:
                        print(f"  [Magaziny.su -> {ch_name}]: {len(cards)} позиций", flush=True)
            except Exception as e:
                print(f"  [Magaziny.su -> {ch_name}]: {type(e).__name__}", flush=True)
        print(f"[Magaziny.su] Итого: {mag_total}", flush=True)

        all_offers.extend(await scan_catalog_site(page, "Cenu", ["https://cenu.by/"], discover_hint="/", max_extra=6))
        for ch_name, purl in PAKUPNIK_URLS:
            all_offers.extend(await scan_catalog_site(page, ch_name, [purl], discover_hint="/catalog/", max_extra=6))
        all_offers.extend(await scan_infoprice_div_grid(page))

        await browser.close()
    return all_offers


def aggregate_offers(raw_offers: List[RawOffer], catalog_map: Dict) -> Dict[str, List[dict]]:
    by_pid_store = defaultdict(dict)
    for raw in raw_offers:
        if raw.store in ("InfoPrice", "Cenu"):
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

    raw_offers = await scan_all_sources(catalog_map)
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
        f"Живые сети сегодня ({len(chains_found)}): {', '.join(chains_found) if chains_found else 'нет'}\n"
        f"Всего товаров в docs/prices.json: {len(merged_products)}",
        flush=True,
    )


if __name__ == "__main__":
    asyncio.run(main())
