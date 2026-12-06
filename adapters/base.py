"""Базовый асинхронный адаптер с вежливыми паузами и изоляцией ошибок."""
from dataclasses import dataclass
from datetime import date
import asyncio
import random
from typing import List


@dataclass
class RawOffer:
    store: str
    sku: str
    price_byn: float
    unit_text: str = ""
    url: str = ""
    scanned_at: str = ""

    def __post_init__(self):
        if not self.scanned_at:
            self.scanned_at = date.today().isoformat()


class BaseAdapter:
    store_name: str = "Unknown"
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36",
        "Accept-Language": "ru-BY,ru;q=0.9",
    }

    async def polite_pause(self):
        await asyncio.sleep(random.uniform(1.2, 2.4))

    async def collect(self, client, queries: List[str]) -> List[RawOffer]:
        raise NotImplementedError
