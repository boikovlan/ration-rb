from typing import List
from urllib.parse import quote_plus
from bs4 import BeautifulSoup
from adapters.base import BaseAdapter, RawOffer
from core.normalize import parse_price

class GenericStoreAdapter(BaseAdapter):
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.store_name = cfg["name"]

    def parse_html_cards(self, html: str, url: str) -> List[RawOffer]:
        soup = BeautifulSoup(html, "lxml")
        out: List[RawOffer] = []
        for card in soup.select(self.cfg["card_selector"])[:25]:
            t_el = card.select_one(self.cfg["title_selector"])
            p_el = card.select_one(self.cfg["price_selector"])
            u_el = card.select_one(self.cfg.get("unit_selector", "")) if self.cfg.get("unit_selector") else None
            if not t_el or not p_el:
                continue
            title = " ".join(t_el.get_text(" ", strip=True).split())
            price = parse_price(p_el.get_text(" ", strip=True))
            unit_txt = " ".join(u_el.get_text(" ", strip=True).split()) if u_el else ""
            if title and price:
                out.append(RawOffer(store=self.store_name, sku=title, price_byn=price, unit_text=unit_txt, url=url))
        return out

    async def collect(self, client, queries: List[str]) -> List[RawOffer]:
        out, fails = [], 0
        for q in queries:
            url = self.cfg["search_url"].format(query=quote_plus(q))
            try:
                r = await client.get(url, headers=self.headers, timeout=6.0)
                if r.status_code != 200:
                    fails += 1
                    print(f"[{self.store_name}] HTTP {r.status_code} ({q})", flush=True)
                    if fails >= 2:
                        print(f"[{self.store_name}] пропущен (блок)", flush=True)
                        break
                    continue
                fails = 0
                out.extend(self.parse_html_cards(r.text, url))
            except Exception as e:
                fails += 1
                print(f"[{self.store_name}] таймаут/ошибка ({q}): {type(e).__name__}", flush=True)
                if fails >= 2:
                    print(f"[{self.store_name}] пропущен после 2 таймаутов", flush=True)
                    break
        return out
