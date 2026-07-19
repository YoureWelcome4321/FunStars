#!/usr/bin/env python3
"""
pricing_core.py — общая логика анализа рынка FunPay "Звёзды Telegram"
(funpay.com/lots/2418/) и подбора цены под топ 2-3 места.

Ничего не печатает и не спрашивает input() — только вычисляет и возвращает
структурированные данные (TierResult). CLI-скрипт (funpay_pricing.py) и
Telegram-бот (bot.py) импортируют это и просто по-разному форматируют вывод.

Логика:
  1. Себестоимость звезды — фиксированная константа $0.015/звезда. Проверено
     по факту на fragment.com/stars (19.07.2026): 50 звёзд = $0.75,
     100 = $1.50, 250 = $3.75, 500 = $7.50 — везде ровно $0.015/звезда.
     Telegram держит цену фиксированной в USD (TON-эквивалент под капотом
     пересчитывается сам), поэтому парсить страницу не нужно.
  2. Курс USD/RUB передаётся снаружи (вводится пользователем/в боте) —
     он меняется чаще, чем стоит хардкодить.
  3. Себестоимость звезды в рублях = цена_на_fragment_usd * курс_usd_rub.
  4. С FunPay парсятся все офферы по каждому тарифу (50/75/.../500 звёзд,
     доставка "по username"), берутся топ-5 самых дешёвых.
  5. Целевая цена на витрине = чуть дешевле 3-го места в топе (не быть
     самым дешёвым — подозрительно и часто демпинг у ноунеймов; но и не
     задирать цену выше конкурентов).
  6. FunPay применяет комиссионную накрутку: если ввести цену X, на витрине
     покажется X * 1.1405 (проверено эмпирически: 100 -> 114.05). Поэтому
     цена, которую нужно ВВЕСТИ в форму FunPay, получается обратным
     пересчётом: input_price = target_display_price / FUNPAY_MARKUP.
  7. Прибыль = input_price − cost_rub (именно та цена, что реально вводится
     в поле FunPay, минус себестоимость — а не витринная цена с накруткой,
     которую видит покупатель).
"""

from __future__ import annotations
from dataclasses import dataclass, field
import requests
from funpayparsers.parsers.page_parsers import SubcategoryPageParser

# ---------------------------------------------------------------------------
# Константы
# ---------------------------------------------------------------------------

FUNPAY_URL = "https://funpay.com/lots/2418/"
DELIVERY_METHOD = "по username"
STARS_TIERS = [50, 75, 85, 100, 150, 200, 250, 300, 350, 500]
TOP_N = 5

# Эмпирический коэффициент наценки FunPay: ввёл 100 -> показали 114.05
FUNPAY_MARKUP = 114.05 / 100  # = 1.1405

# Фиксированная цена звезды на Fragment в USD (проверено 19.07.2026, см. докстринг выше)
FRAGMENT_PRICE_PER_STAR_USD = 0.015

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    )
}


# ---------------------------------------------------------------------------
# Модели данных
# ---------------------------------------------------------------------------

@dataclass(slots=True)
class StarsLot:
    username: str
    stars: int
    price: float
    currency: str

    @property
    def price_per_star(self) -> float:
        return self.price / self.stars if self.stars else 0.0

    def __str__(self) -> str:
        return (
            f"{self.username:<20} "
            f"{self.stars:>5} звёзд "
            f"{self.price:>10.2f} {self.currency} "
            f"({self.price_per_star:.4f} {self.currency}/звезда)"
        )


@dataclass(slots=True)
class TierResult:
    tier: int
    cost_rub: float
    lots_found: int
    top_lots: list[StarsLot] = field(default_factory=list)
    target_display_price: float | None = None   # цена на витрине FunPay
    input_price: float | None = None            # цена, которую вводим в поле
    profit_rub: float | None = None
    profit_pct: float | None = None
    note: str = ""                               # причина, если цену не удалось подобрать

    @property
    def is_priceable(self) -> bool:
        return self.target_display_price is not None


# ---------------------------------------------------------------------------
# FunPay: парсинг рынка
# ---------------------------------------------------------------------------

def fetch_offers(url: str = FUNPAY_URL):
    resp = requests.get(url, headers=HEADERS, timeout=15)
    resp.raise_for_status()
    page = SubcategoryPageParser(resp.text).parse()

    for attr in ("offers", "offer_previews", "previews", "lots"):
        offers = getattr(page, attr, None)
        if offers:
            return offers

    available = [a for a in dir(page) if not a.startswith("_")]
    raise AttributeError(
        "Не нашёл список лотов в объекте страницы. "
        f"Доступные поля: {available}"
    )


def extract_stars_string(offer) -> str | None:
    other = getattr(offer, "other_data", None) or {}
    quantity_field = other.get("f-quantity")
    if quantity_field:
        return str(quantity_field).strip()
    return None


def to_stars_lot(offer, expected_stars: int, expected_str: str) -> StarsLot | None:
    other = getattr(offer, "other_data", None) or {}

    if other.get("f-method") != DELIVERY_METHOD:
        return None

    stars_str = extract_stars_string(offer)
    if stars_str != expected_str:
        return None

    price = getattr(offer, "price", None)
    seller = getattr(offer, "seller", None)
    if price is None or seller is None:
        return None

    return StarsLot(
        username=seller.username,
        stars=expected_stars,
        price=price.value,
        currency=price.character,
    )


# ---------------------------------------------------------------------------
# Расчёт целевой цены
# ---------------------------------------------------------------------------

def _suggest_target_price(top_lots: list[StarsLot], cost_rub: float) -> tuple[float | None, str]:
    """
    Возвращает (целевая_цена_на_витрине, пояснение) для попадания на 2-3 место.
    Прибыльность проверяется по input_price (= target / FUNPAY_MARKUP), а не
    по target напрямую — input_price всегда меньше витринной цены.
    """
    if len(top_lots) < 2:
        return None, "Недостаточно конкурентов в топе, чтобы позиционироваться (нужно ≥2)."

    price_rank2 = top_lots[1].price
    if len(top_lots) >= 3:
        price_rank3 = top_lots[2].price
        target = round(price_rank3 - 0.01, 2)
        explanation = f"чуть дешевле 3-го места ({price_rank3:.2f})"
    else:
        target = round(price_rank2 - 0.01, 2)
        explanation = f"чуть дешевле 2-го места ({price_rank2:.2f})"

    input_price = target / FUNPAY_MARKUP
    if input_price <= cost_rub:
        return None, (
            f"Цена в поле FunPay при этой позиции ({input_price:.2f} ₽) была бы "
            f"НИЖЕ себестоимости ({cost_rub:.2f} ₽). Продавать по рынку невыгодно."
        )

    return target, f"позиция 2-3, {explanation}"


# ---------------------------------------------------------------------------
# Главная точка входа для расчёта
# ---------------------------------------------------------------------------

def analyze_market(
    usd_rub_rate: float,
    price_per_star_usd: float = FRAGMENT_PRICE_PER_STAR_USD,
    tiers: list[int] | None = None,
    offers=None,
) -> list[TierResult]:
    """
    Считает TierResult для каждого тарифа звёзд.

    offers можно передать заранее (например, если уже спарсили страницу
    и не хотим лишний раз дёргать FunPay) — иначе спарсится сама.
    """
    tiers = tiers if tiers is not None else STARS_TIERS
    if offers is None:
        offers = fetch_offers()

    cost_per_star_rub = price_per_star_usd * usd_rub_rate
    results: list[TierResult] = []

    for tier in tiers:
        tier_str = f"{tier} звёзд"
        cost_rub = cost_per_star_rub * tier

        lots = [
            lot
            for lot in (to_stars_lot(o, tier, tier_str) for o in offers)
            if lot is not None
        ]
        lots.sort(key=lambda l: l.price)
        top_lots = lots[:TOP_N]

        result = TierResult(
            tier=tier,
            cost_rub=cost_rub,
            lots_found=len(lots),
            top_lots=top_lots,
        )

        if not top_lots:
            result.note = "Конкурентов не найдено — можно ставить любую цену выше себестоимости."
            results.append(result)
            continue

        target, note = _suggest_target_price(top_lots, cost_rub)
        result.note = note

        if target is not None:
            input_price = round(target / FUNPAY_MARKUP, 2)
            profit_rub = input_price - cost_rub
            profit_pct = (profit_rub / cost_rub * 100) if cost_rub else 0.0

            result.target_display_price = target
            result.input_price = input_price
            result.profit_rub = profit_rub
            result.profit_pct = profit_pct

        results.append(result)

    return results
