"""Безопасное слияние свежих цен с предыдущим prices.json (защита от сбоев сетей)."""
from typing import Dict, List


def merge_with_previous(previous_products: Dict[str, List[dict]], fresh_products: Dict[str, List[dict]]) -> Dict[str, List[dict]]:
    all_pids = sorted(set(previous_products.keys()) | set(fresh_products.keys()))
    merged: Dict[str, List[dict]] = {}

    for pid in all_pids:
        by_store: Dict[str, dict] = {}
        # Сначала кладём прошлые проверенные цены
        for item in previous_products.get(pid, []):
            by_store[item["store"]] = dict(item)
        # Свежие цены перезаписывают только те сети, которые реально ответили сегодня
        for item in fresh_products.get(pid, []):
            st = item["store"]
            prev = by_store.get(st)
            if not prev or item["date"] >= prev.get("date", "") or item["priceKg"] < prev["priceKg"]:
                by_store[st] = dict(item)
        merged[pid] = sorted(by_store.values(), key=lambda x: x["priceKg"])

    return merged
