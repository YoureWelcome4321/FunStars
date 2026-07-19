#!/usr/bin/env python3
"""
funpay_pricing.py — консольная обёртка над pricing_core.py.
Спрашивает курс доллара и себестоимость звезды, печатает разбор рынка
по каждому тарифу с рекомендованной ценой для FunPay.
"""

from __future__ import annotations
import sys

from pricing_core import (
    FRAGMENT_PRICE_PER_STAR_USD,
    FUNPAY_MARKUP,
    analyze_market,
    fetch_offers,
)


def get_fragment_price_per_star_usd() -> float:
    print(f"[Fragment] Цена за звезду: ${FRAGMENT_PRICE_PER_STAR_USD:.4f} "
          f"(фиксированная, см. fragment.com/stars)")
    confirm = input(
        "Enter — использовать это значение, или введите новую цену за звезду в $: "
    ).strip()
    if not confirm:
        return FRAGMENT_PRICE_PER_STAR_USD
    try:
        value = float(confirm.replace(",", "."))
        if value <= 0:
            raise ValueError
        return value
    except ValueError:
        print("Некорректное значение, использую значение по умолчанию.")
        return FRAGMENT_PRICE_PER_STAR_USD


def get_usd_rub_rate() -> float:
    while True:
        raw = input("Введите текущий курс доллара (₽ за $1): ").strip().replace(",", ".")
        try:
            rate = float(raw)
            if rate <= 0:
                raise ValueError
            return rate
        except ValueError:
            print("Некорректное значение курса, попробуйте ещё раз.")


def main() -> None:
    print("=== Расчёт цен для FunPay: Звёзды Telegram ===\n")

    price_per_star_usd = get_fragment_price_per_star_usd()
    usd_rub = get_usd_rub_rate()

    print(
        f"\nСебестоимость звезды: ${price_per_star_usd:.5f} × {usd_rub:.2f} ₽/$ "
        f"= {price_per_star_usd * usd_rub:.4f} ₽/звезда\n"
    )

    print("Запрос данных с FunPay...")
    try:
        offers = fetch_offers()
    except Exception as e:
        print(f"Произошла ошибка при получении данных с FunPay: {e}")
        sys.exit(1)

    results = analyze_market(usd_rub, price_per_star_usd, offers=offers)

    for r in results:
        print(f"\n=== {r.tier} звёзд ===")
        print(f"Себестоимость: {r.cost_rub:.2f} ₽ | Найдено лотов: {r.lots_found}")

        if not r.top_lots:
            print(r.note)
            continue

        print(f"Топ-{len(r.top_lots)}:")
        for i, lot in enumerate(r.top_lots, start=1):
            print(f"  {i}. {lot}")

        if not r.is_priceable:
            print(f"  -> {r.note}")
            continue

        print(f"  -> Цель ({r.note}): {r.target_display_price:.2f} ₽ на витрине")
        print(f"  -> ВВЕДИТЕ В ПОЛЕ ЦЕНЫ НА FUNPAY: {r.input_price:.2f}")
        print(f"     (FunPay покажет покупателю: {r.input_price * FUNPAY_MARKUP:.2f} ₽)")
        print(f"     Прибыль (введённая цена − себестоимость): "
              f"{r.profit_rub:.2f} ₽ ({r.profit_pct:.1f}% от себестоимости)")


if __name__ == "__main__":
    main()
