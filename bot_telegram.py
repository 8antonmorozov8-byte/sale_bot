# -*- coding: utf-8 -*-
"""
Конкурс «Угадай скидку» — Telegram (aiogram 2.x)
Полный рабочий вариант со всеми доработками.
"""
import os
import logging
import random
from datetime import datetime, timedelta
import asyncio

from dotenv import load_dotenv

load_dotenv()

TOKEN = os.environ["TG_BOT_TOKEN"]
CHANNEL_ID = os.environ["TG_CHANNEL_ID"]  # "@sale_news_ru"
ADMIN_ID = int(os.environ.get("TG_ADMIN_ID"))  # твой личный ID для отчётов админу

# ДАТЫ КОНКУРСА
CONTEST_START = datetime(2026, 12, 7, 10, 0)
CONTEST_END = datetime(2026, 12, 20, 23, 59)

REAL_DISCOUNTS = [45, 62, 38]
REAL_SUM = sum(REAL_DISCOUNTS)
BASE_PRIZE = 1000
MAX_BONUS = 500

PARTICIPANTS_FILE = "participants.txt"
waiting_for_bets = {}
bet_attempts = {}
participants = {}
last_report = datetime.now()
REPORT_INTERVAL = timedelta(hours=24)  # отчёт раз в 24 часа
final_report_sent = False

logging.basicConfig(level=logging.INFO,
                    format='%(asctime)s - %(levelname)s - %(message)s')
log = logging.getLogger(__name__)

from aiogram import Bot, Dispatcher, types
from aiogram.types import ParseMode
from aiogram.contrib.fsm_storage.memory import MemoryStorage
from aiogram.dispatcher import FSMContext
from aiogram.dispatcher.filters.state import State, StatesGroup


class ContestStates(StatesGroup):
    waiting_bets = State()


def load_participants():
    if not os.path.exists(PARTICIPANTS_FILE):
        return {}
    res = {}
    try:
        with open(PARTICIPANTS_FILE, 'r', encoding='utf-8') as f:
            for line in f:
                parts = line.strip().split('|')
                if len(parts) >= 3:
                    uid = int(parts[0])
                    res[uid] = {
                        'name': parts[1],
                        'date': parts[2],
                        'guesses': list(map(int, parts[3].split(','))) if len(parts) > 3 else None,
                        'difference': int(parts[4]) if len(parts) > 4 else None,
                    }
    except Exception as e:
        log.error(f"Ошибка чтения файла: {e}")
    return res


def save_participant(uid, name, guesses=None, difference=None):
    participants_local = load_participants()
    participants_local[uid] = {
        'name': name,
        'date': datetime.now().strftime('%Y-%m-%d %H:%M'),
        'guesses': guesses,
        'difference': difference,
    }
    with open(PARTICIPANTS_FILE, 'w', encoding='utf-8') as f:
        for u, d in participants_local.items():
            line = f"{u}|{d['name']}|{d['date']}"
            if d['guesses']:
                line += f"|{','.join(map(str, d['guesses']))}|{d['difference']}"
            f.write(line + "\n")


async def is_subscribed(user_id: int) -> bool:
    """Проверяет подписку пользователя на канал конкурса"""
    try:
        member = await bot.get_chat_member(chat_id=CHANNEL_ID, user_id=user_id)
        return member.status in ("creator", "administrator", "member")
    except Exception:
        return False


async def is_admin_in_channel(user_id: int) -> bool:
    """Проверяет права администратора/владельца в канале конкурса"""
    try:
        member = await bot.get_chat_member(chat_id=CHANNEL_ID, user_id=user_id)
        return member.status in ("creator", "administrator")
    except Exception:
        return False


async def send_to_admins(text: str):
    """Отправляет отчёт админу канала"""
    try:
        await bot.send_message(ADMIN_ID, text)
    except Exception as e:
        log.error(f"Не отправил отчёт админу: {e}")


async def periodic_report():
    """Ежедневный отчёт админу: новые участники за сутки + топ-10"""
    global last_report
    now = datetime.now()

    # Отправляем отчёт раз в 24 часа
    if now - last_report < REPORT_INTERVAL:
        return

    participants_local = load_participants()
    total_count = len(participants_local)

    # Кто добавился за последние 24 часа
    new_today = []
    for uid, data in participants_local.items():
        joined_time = datetime.strptime(data['date'], '%Y-%m-%d %H:%M')
        if now - joined_time <= timedelta(hours=24):
            new_today.append((uid, data))

    report = (
        f"📊 ЕЖЕДНЕВНЫЙ ОТЧЁТ О КОНКУРСЕ\n\n"
        f"🕐 Время отчёта: {now.strftime('%d.%m.%Y %H:%M')}\n\n"
        f"👥 Всего участников: {total_count} человек\n\n"
    )

    if new_today:
        report += "🆕 НОВЫЕ УЧАСТНИКИ ЗА ПОСЛЕДНИЕ 24 ЧАСА:\n\n"
        for i, (uid, data) in enumerate(new_today, 1):
            s = sum(data['guesses']) if data['guesses'] else 0
            report += f"{i}. {data['name']} (ID: {uid})\n"
            report += f"   Ставки: {data['guesses'][0]}% | {data['guesses'][1]}% | {data['guesses'][2]}%\n"
            report += f"   Сумма: {s}%\n"
            report += f"   Вступил: {data['date']}\n\n"
    else:
        report += "✅ За последние 24 часа новых участников не было.\n\n"

    # Топ-10 по близости к реальной сумме
    sorted_p = sorted(participants_local.items(), key=lambda x: x[1]['difference'])
    report += "🏆 ТОП-10 БЛИЖАЙШИХ К РЕАЛЬНОЙ СУММЕ:\n\n"
    for i, (uid, data) in enumerate(sorted_p[:10], 1):
        s = sum(data['guesses']) if data['guesses'] else 0
        report += f"{i}. {data['name']} (ID: {uid})\n"
        report += f"   Ставки: {data['guesses'][0]}% | {data['guesses'][1]}% | {data['guesses'][2]}%\n"
        report += f"   Сумма: {s}% | Отклонение: {data['difference']}%\n\n"

    await send_to_admins(report)
    last_report = now


async def send_final_results():
    """Итоговый отчёт после завершения конкурса: топ-3 с призами + статистика"""
    participants_local = load_participants()
    if not participants_local:
        await send_to_admins("🏆 ИТОГИ КОНКУРСА\n\n❌ Участников не было.")
        return

    # Сортируем по отклонению (чем меньше, тем ближе к реальной сумме)
    sorted_p = sorted(participants_local.items(), key=lambda x: x[1]['difference'])
    total_count = len(participants_local)

    report = (
        "🏆 ИТОГИ КОНКУРСА «УГАДАЙ СКИДКУ»\n\n"
        f"🕐 Время подведения итогов: {datetime.now().strftime('%d.%m.%Y %H:%M')}\n\n"
        f"🎯 Реальная сумма скидок: {REAL_SUM}%\n\n"
        f"👥 Всего участников: {total_count} человек\n\n"
    )

    # ТОП-3 победителей с призами
    prizes = [("🥇 ПЕРВОЕ МЕСТО", BASE_PRIZE),
              ("🥈 ВТОРОЕ МЕСТО", BASE_PRIZE // 2),
              ("🥉 ТРЕТЬЕ МЕСТО", BASE_PRIZE // 4)]

    report += "🏅 ПРИЗОВЫЕ МЕСТА:\n\n"
    for i, (place, prize_amount) in enumerate(prizes):
        if i < len(sorted_p):
            uid, data = sorted_p[i]
            s = sum(data['guesses']) if data['guesses'] else 0
            report += (
                f"{place}\n"
                f"👤 Победитель: {data['name']} (ID: {uid})\n"
                f"🎯 Ставки: {data['guesses'][0]}% | {data['guesses'][1]}% | {data['guesses'][2]}%\n"
                f"📊 Сумма ставок: {s}%\n"
                f"⚡ Отклонение от реальной суммы: {data['difference']}%\n"
                f"🏆 Приз: {prize_amount} ₽\n"
                f"💰 Бонус за подписку: +{MAX_BONUS} ₽\n"
                f"💎 Итого получит: {prize_amount + MAX_BONUS} ₽\n\n"
            )
        else:
            report += f"{place}\n❌ Нет участника\n\n"

    # Топ-10 ближайших к реальной сумме (для общей картины)
    report += "📋 ТОП-10 БЛИЖАЙШИХ К РЕАЛЬНОЙ СУММЕ:\n\n"
    for i, (uid, data) in enumerate(sorted_p[:10], 1):
        s = sum(data['guesses']) if data['guesses'] else 0
        report += f"{i}. {data['name']} (ID: {uid})\n"
        report += f"   Ставки: {data['guesses'][0]}% | {data['guesses'][1]}% | {data['guesses'][2]}%\n"
        report += f"   Сумма: {s}% | Отклонение: {data['difference']}%\n\n"

    await send_to_admins(report)


bot = Bot(token=TOKEN, parse_mode=ParseMode.HTML)
storage = MemoryStorage()
dp = Dispatcher(bot, storage=storage)


@dp.message_handler(commands=['start'])
async def start(m: types.Message):
    if not await is_subscribed(m.from_user.id):
        await m.answer(
            "🚫 Подпишись на канал: https://t.me/sale_news_ru",
            reply_markup=types.InlineKeyboardMarkup().add(
                types.InlineKeyboardButton(text="Подписаться", url=f"https://t.me/{CHANNEL_ID.lstrip('@')}")
            )
        )
        return
    await m.answer(
        "🎯 ДОБРО ПОЖАЛОВАТЬ В КОНКУРС «УГАДАЙ СКИДКУ»!\n\n"
        f"🏆 ПРИЗ ПОБЕДИТЕЛЮ: ДО {BASE_PRIZE + MAX_BONUS} ₽ КЭШБЭКА!\n\n"
        "📝 ЧТО НУЖНО СДЕЛАТЬ:\n"
        "1️⃣ Подпишись на канал ✅\n"
        "2️⃣ Напиши мне: участвую\n\n"
        "🚀 Жду твои ставки!"
    )


@dp.message_handler(lambda m: m.text == "правила")
async def rules(m: types.Message):
    await m.answer(
        "🏆 ПРАВИЛА КОНКУРСА\n\n"
        "🎯 Найди 3 товара со скидкой, угадай размер скидки на каждый (в %)\n"
        "🎯 Пришли три числа через пробел\n"
        "🎯 Побеждает ближайший к реальной сумме скидок!\n\n"
        f"🥇 Победитель: {BASE_PRIZE} ₽\n"
        f"🔥 Бонус за подписку на MAX: +{MAX_BONUS} ₽\n"
        f"🏅 Итого максимум: {BASE_PRIZE + MAX_BONUS} ₽!\n\n"
        f"📅 Старт: {CONTEST_START.strftime('%d.%m.%Y %H:%M')}\n"
        f"📅 Окончание: {CONTEST_END.strftime('%d.%m.%Y %H:%M')}"
    )


@dp.message_handler(lambda m: m.text == "помощь")
async def help_cmd(m: types.Message):
    await m.answer(
        "🤖 **КОМАНДЫ БОТА:**\n\n"
        "🏆 участвую — начать участие в конкурсе\n"
        "📝 правила — условия участия и призы\n"
        "📋 список — список всех участников (только админ)\n"
        "🏆 победитель — определить победителя (только админ)\n"
        "❓ помощь — эта справка\n\n"
        "🏆 Конкурс стартовал! Удачи! 🍀"
    )


@dp.message_handler(lambda m: m.text == "список")
async def list_cmd(m: types.Message):
    # Доступно только админам канала
    if not await is_admin_in_channel(m.from_user.id):
        await m.answer("❌ Эта команда только для администраторов канала.")
        return

    participants_local = load_participants()
    if not participants_local:
        await m.answer("📋 Список пуст!")
        return

    text = "📋 **УЧАСТНИКИ КОНКУРСА:**\n\n"
    for i, (uid, data) in enumerate(participants_local.items(), 1):
        text += f"{i}. {data['name']} (ID: {uid}) — вступил {data['date']}\n"
        if data['guesses']:
            text += f"   Ставки: {data['guesses'][0]}% | {data['guesses'][1]}% | {data['guesses'][2]}%\n"
    await m.answer(text)


@dp.message_handler(lambda m: m.text == "победитель")
async def winner_cmd(m: types.Message):
    # Доступно только админам канала
    if not await is_admin_in_channel(m.from_user.id):
        await m.answer("❌ Эта команда только для администраторов канала.")
        return

    participants_local = load_participants()
    if not participants_local:
        await m.answer("🏆 Нет участников!")
        return

    winner_uid = min(participants_local.keys(),
                     key=lambda u: participants_local[u]['difference'])
    winner = participants_local[winner_uid]

    await m.answer(
        f"🏆 ПОБЕДИТЕЛЬ: {winner['name']} (ID: {winner_uid})\n"
        f"Ставки: {winner['guesses'][0]}% | {winner['guesses'][1]}% | {winner['guesses'][2]}%\n"
        f"Отклонение от реальной суммы: {winner['difference']}%"
    )


@dp.message_handler(lambda m: m.text == "участвую")
async def join(m: types.Message):
    uid = m.from_user.id
    if uid in participants:
        d = participants[uid]
        await m.answer(
            f"👋 Привет, {d['name']}!\n\n"
            "❌ Ты уже отправил свои ставки!\n\n"
            f"🎯 Твои ставки были: {d['guesses'][0]}% | {d['guesses'][1]}% | {d['guesses'][2]}%\n\n"
            "🏆 Жди итогов конкурса!"
        )
        return
    if not await is_subscribed(uid):
        await m.answer("🚫 Сначала подпишись на канал!")
        return
    waiting_for_bets[uid] = True
    bet_attempts[uid] = 0
    await m.answer(
        "📝 Отлично! Теперь пришли три числа через пробел — твои ставки.\n"
        "Пример: 45 60 35\n\n"
        "Где:\n"
        "- первое число — скидка на Товар 1\n"
        "- второе — на Товар 2\n"
        "- третье — на Товар 3\n\n"
        "⚠️ Отправить ставки можно только ОДИН раз!"
    )


@dp.message_handler()
async def handle_text(m: types.Message):
    uid = m.from_user.id
    now = datetime.now()

    if now < CONTEST_START:
        await m.answer(
            f"🕒 КОНКУРС СТАРТУЕТ {CONTEST_START.strftime('%d.%m.%Y %H:%M')}!\n"
            "Дождись старта и напиши 'участвую'."
        )
        return

    if now >= CONTEST_END:
        await m.answer("🏁 Конкурс завершён! Итоги подведены.")
        return

    if not await is_subscribed(uid):
        await m.answer("🚫 Подпишись на канал!")
        return

    if uid in participants:
        d = participants[uid]
        await m.answer(
            f"👋 Привет, {d['name']}!\n\n"
            "❌ Ты уже отправил ставки!\n\n"
            f"🎯 Твои ставки: {d['guesses'][0]}% | {d['guesses'][1]}% | {d['guesses'][2]}%\n\n"
            "🏆 Жди итогов!"
        )
        return

    if waiting_for_bets.get(uid):
        parts = m.text.strip().split()
        if len(parts) != 3:
            bet_attempts[uid] = bet_attempts.get(uid, 0) + 1
            await m.answer("❌ Нужно именно ТРИ числа через пробел! Пример: 45 60 35")
            return
        try:
            g1, g2, g3 = map(int, parts)
            if not all(0 <= d <= 100 for d in (g1, g2, g3)):
                raise ValueError
        except ValueError:
            bet_attempts[uid] = bet_attempts.get(uid, 0) + 1
            await m.answer("❌ Введи только числа от 0 до 100!")
            return

        user_sum = g1 + g2 + g3
        difference = abs(REAL_SUM - user_sum)
        save_participant(uid, m.from_user.full_name, [g1, g2, g3], difference)
        waiting_for_bets.pop(uid, None)

        await m.answer(
            f"✨ СТАВКИ ПРИНЯТЫ, {m.from_user.full_name.upper()}!\n\n"
            f"🎯 Твои ставки: {g1}% | {g2}% | {g3}%\n"
            f"📊 Сумма: {user_sum}%\n\n"
            "🏆 Победит тот, чья сумма ближе всего к реальной!\n"
            "📅 Итоги — после завершения конкурса.\n"
            "⚠️ Изменить ставки нельзя — участвуешь один раз!"
        )
        return

    await m.answer(
        "🤔 Не понял команду.\n\n"
        "Напиши:\n"
        "🏆 участвую — чтобы участвовать\n"
        "📝 правила — условия участия\n"
        "📋 список — список участников (админ)\n"
        "🏆 победитель — определить победителя (админ)\n"
        "❓ помощь — эта справка"
    )


async def main_loop():
    global final_report_sent
    while True:
        now = datetime.now()
        if now >= CONTEST_END and not final_report_sent:
            await send_final_results()
            final_report_sent = True
            log.info("Итоговый отчёт отправлен")
        await periodic_report()
        await asyncio.sleep(60)


async def run():
    asyncio.create_task(main_loop())
    await dp.start_polling(bot)


if __name__ == "__main__":
    log.info(f"Бот запущен. Старт: {CONTEST_START}, Окончание: {CONTEST_END}")
    asyncio.run(run())