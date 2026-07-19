#!/usr/bin/env python3
"""
funpay_bot.py — Telegram-бот-обёртка над pricing_core.py.

Как получить токен:
  1. Написать @BotFather в Telegram -> /newbot -> следовать инструкциям.
  2. Полученный токен положить в переменную окружения BOT_TOKEN
     (или в файл .env рядом со скриптом: BOT_TOKEN=123456:AAAA...).

Запуск:
  pip install -r requirements.txt
  export BOT_TOKEN=123456:AAAA...   # или создать .env
  python3 funpay_bot.py

Команды бота:
  /start   — приветствие и краткая инструкция
  /cost    — показать/изменить текущую себестоимость звезды в $
             (по умолчанию — константа FRAGMENT_PRICE_PER_STAR_USD)
  /price   — запустить расчёт: бот спросит курс доллара, затем пришлёт
             разбор по каждому тарифу с рекомендованной ценой
  /price 78.5 — то же самое, но без лишнего вопроса, если курс уже известен

Себестоимость и последний использованный курс хранятся в памяти процесса
отдельно для каждого пользователя (per user_id) — при перезапуске бота
сбрасываются.
"""

from __future__ import annotations
import asyncio
import logging
import os

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.filters import Command, CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import Message

from pricing_core import (
    FRAGMENT_PRICE_PER_STAR_USD,
    FUNPAY_MARKUP,
    STARS_TIERS,
    TierResult,
    analyze_market,
    fetch_offers,
)

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

router = Router()

# per-user переопределённая себестоимость звезды в USD (если не задано — константа)
user_cost_override: dict[int, float] = {}
# запоминаем последний введённый курс, чтобы не спрашивать каждый раз заново
user_last_rate: dict[int, float] = {}


class PriceFlow(StatesGroup):
    waiting_for_rate = State()


def get_user_cost(user_id: int) -> float:
    return user_cost_override.get(user_id, FRAGMENT_PRICE_PER_STAR_USD)


def parse_float(raw: str) -> float | None:
    try:
        value = float(raw.strip().replace(",", "."))
        return value if value > 0 else None
    except ValueError:
        return None


def format_tier(r: TierResult) -> str:
    lines = [f"<b>{r.tier} звёзд</b>"]
    lines.append(f"Себестоимость: {r.cost_rub:.2f} ₽ | Лотов на рынке: {r.lots_found}")

    if not r.top_lots:
        lines.append(r.note)
        return "\n".join(lines)

    lines.append("Топ конкурентов:")
    for i, lot in enumerate(r.top_lots, start=1):
        lines.append(f"  {i}. {lot.username} — {lot.price:.2f} {lot.currency}")

    if not r.is_priceable:
        lines.append(f"⚠️ {r.note}")
        return "\n".join(lines)

    lines.append(f"Цель: {r.target_display_price:.2f} ₽ на витрине ({r.note})")
    lines.append(f"👉 <b>Ввести в поле цены на FunPay: {r.input_price:.2f}</b>")
    lines.append(f"(FunPay покажет покупателю: {r.input_price * FUNPAY_MARKUP:.2f} ₽)")
    lines.append(f"💰 Прибыль: {r.profit_rub:.2f} ₽ ({r.profit_pct:.1f}% от себестоимости)")

    return "\n".join(lines)


def chunk_messages(results: list[TierResult], max_len: int = 3500) -> list[str]:
    """Собирает отчёты по тарифам в сообщения так, чтобы не превысить лимит Telegram (4096)."""
    chunks: list[str] = []
    current = ""
    for r in results:
        block = format_tier(r) + "\n\n"
        if len(current) + len(block) > max_len and current:
            chunks.append(current.strip())
            current = ""
        current += block
    if current.strip():
        chunks.append(current.strip())
    return chunks


async def run_analysis(message: Message, usd_rub_rate: float, user_id: int) -> None:
    cost_usd = get_user_cost(user_id)
    user_last_rate[user_id] = usd_rub_rate

    await message.answer(
        f"Себестоимость: ${cost_usd:.5f} × {usd_rub_rate:.2f} ₽/$ "
        f"= {cost_usd * usd_rub_rate:.4f} ₽/звезда\n"
        f"Запрашиваю данные с FunPay, это может занять несколько секунд..."
    )

    try:
        offers = await asyncio.to_thread(fetch_offers)
        results = await asyncio.to_thread(analyze_market, usd_rub_rate, cost_usd, STARS_TIERS, offers)
    except Exception as e:
        logger.exception("Ошибка при анализе рынка")
        await message.answer(f"❌ Не удалось получить данные с FunPay: {e}")
        return

    for chunk in chunk_messages(results):
        await message.answer(chunk)


@router.message(Command("start"))
async def cmd_start(message: Message) -> None:
    await message.answer(
        "Привет! Я считаю рыночную цену на тариф звёзд для FunPay "
        "(funpay.com/lots/2418/, доставка «по username»).\n\n"
        "Команды:\n"
        "/price — рассчитать цены по всем тарифам (спрошу курс доллара)\n"
        "/price 78.5 — то же самое, но с курсом сразу\n"
        "/cost — посмотреть/изменить себестоимость звезды в $ "
        f"(сейчас по умолчанию ${FRAGMENT_PRICE_PER_STAR_USD}/звезда)"
    )


@router.message(Command("cost"))
async def cmd_cost(message: Message, command: CommandObject) -> None:
    user_id = message.from_user.id
    if not command.args:
        await message.answer(
            f"Текущая себестоимость: ${get_user_cost(user_id):.5f}/звезда\n"
            f"Чтобы изменить, напишите: /cost 0.015"
        )
        return

    value = parse_float(command.args)
    if value is None:
        await message.answer("Не понял число. Пример: /cost 0.015")
        return

    user_cost_override[user_id] = value
    await message.answer(f"Ок, себестоимость обновлена: ${value:.5f}/звезда")


@router.message(Command("price"))
async def cmd_price(message: Message, command: CommandObject, state: FSMContext) -> None:
    user_id = message.from_user.id

    if command.args:
        rate = parse_float(command.args)
        if rate is None:
            await message.answer("Не понял курс. Пример: /price 78.5")
            return
        await run_analysis(message, rate, user_id)
        return

    last_rate = user_last_rate.get(user_id)
    hint = f" (в прошлый раз был {last_rate:.2f} — можно прислать его же)" if last_rate else ""
    await message.answer(f"Введите текущий курс доллара, ₽ за $1{hint}:")
    await state.set_state(PriceFlow.waiting_for_rate)


@router.message(PriceFlow.waiting_for_rate, F.text)
async def on_rate_entered(message: Message, state: FSMContext) -> None:
    rate = parse_float(message.text)
    if rate is None:
        await message.answer("Не понял курс, введите число, например 78.5")
        return

    await state.clear()
    await run_analysis(message, rate, message.from_user.id)


async def main() -> None:
    token = os.getenv("BOT_TOKEN")
    if not token:
        raise SystemExit(
            "Не найден BOT_TOKEN. Установите переменную окружения BOT_TOKEN "
            "с токеном от @BotFather (export BOT_TOKEN=... или файл .env)."
        )

    bot = Bot(token=token, default=DefaultBotProperties(parse_mode="HTML"))
    dp = Dispatcher(storage=MemoryStorage())
    dp.include_router(router)

    logger.info("Бот запущен, жду сообщений...")
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
