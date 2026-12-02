import asyncio
import os
import time
import logging
import sqlite3
from datetime import datetime, timedelta
from typing import Callable, Dict, Any, Awaitable
from aiogram import Bot, Dispatcher, F, types, BaseMiddleware
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    ReplyKeyboardMarkup,
    KeyboardButton,
    InlineKeyboardMarkup,
    InlineKeyboardButton,
    TelegramObject
)
from apscheduler.schedulers.asyncio import AsyncIOScheduler

BOT_TOKEN = os.getenv("BOT_TOKEN")
ADMIN_IDS = (7689176502,)
TOTAL_PCS = 9

logging.basicConfig(level=logging.INFO)
bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()
scheduler = AsyncIOScheduler(timezone="Europe/Moscow")


def is_user_banned(user_id: int) -> bool:
    conn = sqlite3.connect("pc_club.db")
    cur = conn.cursor()
    cur.execute("SELECT 1 FROM banned_users WHERE user_id = ?", (user_id,))
    result = cur.fetchone()
    conn.close()
    return result is not None


class AntiSpamAndBanMiddleware(BaseMiddleware):
    def __init__(self, rate_limit: float = 0.7):
        self.rate_limit = rate_limit
        self.last_time: Dict[int, float] = {}

    async def __call__(
        self,
        handler: Callable[[TelegramObject, Dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: Dict[str, Any]
    ) -> Any:
        user = data.get("event_from_user")
        if user:
            if user.id in ADMIN_IDS:
                return await handler(event, data)
            if is_user_banned(user.id):
                return
            now = time.time()
            if user.id in self.last_time and (now - self.last_time[user.id]) < self.rate_limit:
                return
            self.last_time[user.id] = now
        return await handler(event, data)


dp.message.middleware(AntiSpamAndBanMiddleware())
dp.callback_query.middleware(AntiSpamAndBanMiddleware())


def calc_price(hours: int) -> int:
    if hours == 1:
        return 150
    elif hours == 2:
        return 300
    elif hours == 3:
        return 400
    return 400 + (hours - 3) * 100


def init_db():
    conn = sqlite3.connect("pc_club.db")
    cur = conn.cursor()
    cur.execute("""
        CREATE TABLE IF NOT EXISTS bookings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            username TEXT,
            pc_number INTEGER,
            start_datetime TEXT,
            duration INTEGER,
            status TEXT DEFAULT 'pending'
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS banned_users (
            user_id INTEGER PRIMARY KEY,
            reason TEXT,
            banned_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.commit()

    conn.close()

def check_pc_conflict(pc_num: int, new_start: datetime, duration_hours: int):
    new_end = new_start + timedelta(hours=duration_hours)
    conn = sqlite3.connect("pc_club.db")
    cur = conn.cursor()
    cur.execute(
        "SELECT start_datetime, duration FROM bookings WHERE pc_number = ? AND status IN ('Ожидает', 'Подтверждена ✅')",
        (pc_num,)
    )
    rows = cur.fetchall()
    conn.close()
    for start_str, dur in rows:
        try:
            ex_start = datetime.strptime(start_str, "%d.%m.%Y %H:%M")
            ex_end = ex_start + timedelta(hours=dur)
            if new_start < ex_end and new_end > ex_start:
                return ex_start, ex_end
        except Exception:
            pass
    return None

class BookingState(StatesGroup):
    choosing_pc = State()
    choosing_date = State()
    choosing_time = State()
    choosing_duration = State()

async def send_reminder(booking_id: int, user_id: int, pc_number: int, start_str: str):
    conn = sqlite3.connect("pc_club.db")
    cur = conn.cursor()
    cur.execute("SELECT status, reminded FROM bookings WHERE id = ?", (booking_id,))
    row = cur.fetchone()
    if row:
        status, reminded = row
        if status == "Подтверждена ✅" and reminded == 0:
            try:
                _, time_part = start_str.split(" ")
                await bot.send_message(
                    user_id,
                    f"⏰ <b>Напоминание о брони #{booking_id}!</b>\n\n"
                    f"Через 1 час (в <b>{time_part}</b>) начинается ваша игровая сессия.\n"
                    f"Ваш компьютер: <b>ПК №{pc_number}</b>.\n\nЖдем вас по адресу: Карла Маркса 127! 🎮",
                    parse_mode="HTML"
                )
                cur.execute("UPDATE bookings SET reminded = 1 WHERE id = ?", (booking_id,))
                conn.commit()
            except Exception as e:
                logging.error(f"Ошибка напоминания: {e}")
    conn.close()

def schedule_booking_reminder(booking_id: int, user_id: int, pc_number: int, start_dt: datetime):
    remind_time = start_dt - timedelta(hours=1)
    if remind_time > datetime.now():
        scheduler.add_job(
            send_reminder, "date", run_date=remind_time,
            args=(booking_id, user_id, pc_number, start_dt.strftime("%d.%m.%Y %H:%M")),
            id=f"remind_{booking_id}", replace_existing=True
        )
def get_main_kb(user_id: int):
    buttons = list((
        list((KeyboardButton(text="🖥 Забронировать ПК"),)),
        list((KeyboardButton(text="📋 Мои брони"), KeyboardButton(text="💰 Прайс и железо"))),
        list((KeyboardButton(text="📍 Адрес и контакты"),))
    ))
    if user_id in ADMIN_IDS:
        buttons.append(list((KeyboardButton(text="⚙️ Админ-панель"),)))
    return ReplyKeyboardMarkup(keyboard=buttons, resize_keyboard=True)

def get_pcs_kb():
    buttons = list()
    row = list()
    for i in range(1, TOTAL_PCS + 1):
        gpu = "1060 Ti" if i == 9 else "2070 Super"
        row.append(InlineKeyboardButton(text=f"ПК №{i} ({gpu})", callback_data=f"pc_{i}"))
        if len(row) == 3:
            buttons.append(row)
            row = list()
    if row:
        buttons.append(row)
    return InlineKeyboardMarkup(inline_keyboard=buttons)

def get_date_kb():
    today = datetime.now().strftime("%d.%m.%Y")
    tomorrow = (datetime.now() + timedelta(days=1)).strftime("%d.%m.%Y")
    kb = list((
        list((InlineKeyboardButton(text=f"Сегодня ({today})", callback_data=f"date_{today}"),)),
        list((InlineKeyboardButton(text=f"Завтра ({tomorrow})", callback_data=f"date_{tomorrow}"),))
    ))
    return InlineKeyboardMarkup(inline_keyboard=kb)

def get_duration_kb():
    kb = list((
        list((
            InlineKeyboardButton(text=f"1 ч ({calc_price(1)}₽)", callback_data="dur_1"),
            InlineKeyboardButton(text=f"2 ч ({calc_price(2)}₽)", callback_data="dur_2"),
            InlineKeyboardButton(text=f"3 ч ({calc_price(3)}₽)", callback_data="dur_3"),
            InlineKeyboardButton(text=f"4 ч ({calc_price(4)}₽)", callback_data="dur_4")
        )),
        list((
            InlineKeyboardButton(text=f"5 ч ({calc_price(5)}₽)", callback_data="dur_5"),
            InlineKeyboardButton(text=f"6 ч ({calc_price(6)}₽)", callback_data="dur_6"),
            InlineKeyboardButton(text=f"7 ч ({calc_price(7)}₽)", callback_data="dur_7"),
            InlineKeyboardButton(text=f"8 ч ({calc_price(8)}₽)", callback_data="dur_8")
        ))
    ))
    return InlineKeyboardMarkup(inline_keyboard=kb)

def get_admin_kb():
    kb = list((
        list((InlineKeyboardButton(text="📥 Ожидают подтверждения", callback_data="admin_pending"),)),
        list((InlineKeyboardButton(text="✅ Подтвержденные сегодня", callback_data="admin_today"),)),
        list((InlineKeyboardButton(text="🗑 Отменить активную бронь", callback_data="admin_cancel_list"),)),
        list((InlineKeyboardButton(text="📊 История всех броней", callback_data="admin_all"),))
    ))
    return InlineKeyboardMarkup(inline_keyboard=kb)

@dp.message(Command("start"))
async def cmd_start(message: types.Message, state: FSMContext):
    await state.clear()
    await message.answer(
        f"Привет, {message.from_user.first_name}! 👋\nДобро пожаловать в <b>kunteynir x | pc club</b>.\nВыберите нужное действие в меню ниже:",
        parse_mode="HTML",
        reply_markup=get_main_kb(message.from_user.id)
    )

@dp.message(F.text == "💰 Прайс и железо")
async def show_prices(message: types.Message):
    text = (
        "<b>🖥 Наше железо (Всего 9 ПК):</b>\n"
        "• <b>ПК №1 – №8:</b> NVIDIA RTX 2070 Super\n"
        "• <b>ПК №9:</b> NVIDIA GTX 1060 Ti\n\n"
        "<b>💰 Тарифы:</b>\n"
        "🔹 1 час — <b>150 ₽</b>\n"
        "🔹 2 часа — <b>300 ₽</b>\n"
        "🔹 3 часа — <b>400 ₽</b>\n"
        "🔹 Далее — <b>+100 ₽</b> за каждый следующий час (4 ч = 500 ₽, 5 ч = 600 ₽)"
    )
    await message.answer(text, parse_mode="HTML")

@dp.message(F.text == "📍 Адрес и контакты")
async def show_contacts(message: types.Message):
    await message.answer(
        "📍 <b>Наш адрес:</b> Карла Маркса 127",
        parse_mode="HTML"
    )

@dp.message(F.text == "🖥 Забронировать ПК")
async def start_booking(message: types.Message, state: FSMContext):
    await state.clear()
    await message.answer("Шаг 1/4. Выберите компьютер:", reply_markup=get_pcs_kb())
    await state.set_state(BookingState.choosing_pc)

@dp.callback_query(BookingState.choosing_pc, F.data.startswith("pc_"))
async def pc_chosen(callback: types.CallbackQuery, state: FSMContext):
    _, pc_str = callback.data.split("_")
    pc_num = int(pc_str)
    gpu = "1060 Ti" if pc_num == 9 else "2070 Super"
    await state.update_data(pc_number=pc_num)
    await callback.message.edit_text(f"Выбран: <b>ПК №{pc_num} ({gpu})</b>\n\nШаг 2/4. Выберите дату:", parse_mode="HTML", reply_markup=get_date_kb())
    await state.set_state(BookingState.choosing_date)

@dp.callback_query(BookingState.choosing_date, F.data.startswith("date_"))
async def date_chosen(callback: types.CallbackQuery, state: FSMContext):
    _, date_str = callback.data.split("_")
    await state.update_data(date=date_str)
    await callback.message.edit_text(f"Дата: <b>{date_str}</b>\n\nШаг 3/4. Введите время начала игры в формате <b>ЧЧ:ММ</b>\n<i>Например: 18:30 или 21:00</i>", parse_mode="HTML")
    await state.set_state(BookingState.choosing_time)
@dp.message(BookingState.choosing_time)
async def time_chosen(message: types.Message, state: FSMContext):
    time_text = message.text.strip()
    data = await state.get_data()
    pc_num = data.get("pc_number")
    try:
        full_dt_str = f"{data.get('date')} {time_text}"
        start_dt = datetime.strptime(full_dt_str, "%d.%m.%Y %H:%M")
        if start_dt < datetime.now():
            await message.answer("❌ Это время уже прошло! Введите корректное время:")
            return
    except ValueError:
        await message.answer("❌ Неверный формат! Введите время строго в формате ЧЧ:ММ (например, 19:00):")
        return

    conflict = check_pc_conflict(pc_num, start_dt, 1)
    if conflict:
        ex_start, ex_end = conflict
        await message.answer(
            f"❌ <b>ПК №{pc_num} занят в это время!</b>\n"
            f"Бронь действует с <b>{ex_start.strftime('%H:%M')}</b> до <b>{ex_end.strftime('%H:%M')}</b>.\n\n"
            f"Введите другое время (например, начиная с <b>{ex_end.strftime('%H:%M')}</b>) или выберите другой ПК в меню.",
            parse_mode="HTML"
        )
        return

    await state.update_data(start_datetime=full_dt_str)
    await message.answer(f"Начало игры: <b>{full_dt_str}</b>\n\nШаг 4/4. На сколько часов бронируем?", parse_mode="HTML", reply_markup=get_duration_kb())
    await state.set_state(BookingState.choosing_duration)

@dp.callback_query(BookingState.choosing_duration, F.data.startswith("dur_"))
async def duration_chosen(callback: types.CallbackQuery, state: FSMContext):
    _, dur_str = callback.data.split("_")
    duration = int(dur_str)
    data = await state.get_data()
    pc_num = data.get("pc_number")
    start_dt_str = data.get("start_datetime")
    start_dt = datetime.strptime(start_dt_str, "%d.%m.%Y %H:%M")

    conflict = check_pc_conflict(pc_num, start_dt, duration)
    if conflict:
        ex_start, ex_end = conflict
        max_free_hours = int((ex_start - start_dt).total_seconds() // 3600)
        hint = f"Доступно максимум <b>{max_free_hours} ч.</b> до следующей брони." if max_free_hours > 0 else f"ПК освободится в <b>{ex_end.strftime('%H:%M')}</b>."
        await callback.answer("На выбранную длительность есть пересечение с другой бронью!", show_alert=True)
        await callback.message.edit_text(
            f"⚠️ На <b>{duration} ч.</b> этот ПК забронировать нельзя — следующая бронь начинается в <b>{ex_start.strftime('%H:%M')}</b>.\n{hint}\n\nВыберите меньшее количество часов:",
            parse_mode="HTML",
            reply_markup=get_duration_kb()
        )
        return

    total_cost = calc_price(duration)
    end_time_str = (start_dt + timedelta(hours=duration)).strftime("%H:%M")
    user_id = callback.from_user.id
    username = f"@{callback.from_user.username}" if callback.from_user.username else callback.from_user.full_name
    gpu = "1060 Ti" if pc_num == 9 else "2070 Super"

    conn = sqlite3.connect("pc_club.db")
    cur = conn.cursor()
    cur.execute("INSERT INTO bookings (user_id, username, pc_number, start_datetime, duration) VALUES (?, ?, ?, ?, ?)", (user_id, username, pc_num, start_dt_str, duration))
    booking_id = cur.lastrowid
    conn.commit()
    conn.close()

    await state.clear()
    await callback.message.edit_text(
        f"✅ <b>Заявка #{booking_id} отправлена!</b>\n"
        f"🖥 Место: <b>ПК №{pc_num} ({gpu})</b>\n"
        f"📅 Время: <b>{start_dt_str} – {end_time_str}</b> ({duration} ч.)\n"
        f"💰 К оплате в клубе: <b>{total_cost} ₽</b>\n\n"
        "Ожидайте подтверждения. За 1 час до начала я напомню об игре.",
        parse_mode="HTML"
    )

        admin_kb = InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="✅ Подтвердить", callback_data=f"approve_{booking_id}"),
            InlineKeyboardButton(text="❌ Отклонить", callback_data=f"reject_{booking_id}")
        ],
        [
            InlineKeyboardButton(text="🚫 Забанить и удалить брони", callback_data=f"ban_user:{user_id}")
        ]
    ])

    for admin_id in ADMIN_IDS:
        try:
            await bot.send_message(
                admin_id,
                f"🔔 <b>Новая бронь #{booking_id}!</b>\n"
                f"👤 Клиент: {username}\n"
                f"🖥 Место: <b>ПК №{pc_num} ({gpu})</b>\n"
                f"🕒 Время: <b>{start_dt_str} – {end_time_str}</b> ({duration} ч.)\n"
                f"💰 Сумма: <b>{total_cost} ₽</b>",
                parse_mode="HTML",
                reply_markup=admin_kb
            )
        except Exception:
            pass

@dp.message(F.text == "📋 Мои брони")
async def my_bookings(message: types.Message):
    conn = sqlite3.connect("pc_club.db")
    cur = conn.cursor()
    cur.execute("SELECT id, pc_number, start_datetime, duration, status FROM bookings WHERE user_id = ? ORDER BY id DESC LIMIT 5", (message.from_user.id,))
    rows = cur.fetchall()
    conn.close()
    if not rows:
        await message.answer("У вас пока нет бронирований.")
        return
    text = "<b>Ваши последние брони:</b>\n\n" + "\n\n".join([f"🔹 <b>#{b_id}</b> | ПК №{pc}\n🕒 {dt} ({dur} ч. / {calc_price(dur)}₽) — <b>{st}</b>" for b_id, pc, dt, dur, st in rows])
    await message.answer(text, parse_mode="HTML")

@dp.message(F.text == "⚙️ Админ-панель")
async def admin_panel(message: types.Message):
    if message.from_user.id in ADMIN_IDS:
        await message.answer("⚙️ <b>Панель администратора</b>", parse_mode="HTML", reply_markup=get_admin_kb())

@dp.callback_query(F.data.startswith("approve_") | F.data.startswith("reject_"))
async def process_booking_status(callback: types.CallbackQuery):
    if callback.from_user.id not in ADMIN_IDS:
        return
    action, booking_id_str = callback.data.split("_")
    booking_id = int(booking_id_str)
    new_status = "Подтверждена ✅" if action == "approve" else "Отклонена ❌"
    conn = sqlite3.connect("pc_club.db")
    cur = conn.cursor()
    cur.execute("SELECT user_id, pc_number, start_datetime FROM bookings WHERE id = ?", (booking_id,))
    row = cur.fetchone()
    if row:
        user_id, pc_num, start_dt_str = row
        cur.execute("UPDATE bookings SET status = ? WHERE id = ?", (new_status, booking_id))
        conn.commit()
        await callback.message.edit_text(f"{callback.message.text}\n\n<b>Итог: {new_status}</b>", parse_mode="HTML")
        try:
            await bot.send_message(user_id, f"📢 Статус вашей брони <b>#{booking_id}</b> (ПК №{pc_num} на {start_dt_str}): <b>{new_status}</b>", parse_mode="HTML")
        except Exception:
            pass
        if action == "approve":
            schedule_booking_reminder(booking_id, user_id, pc_num, datetime.strptime(start_dt_str, "%d.%m.%Y %H:%M"))
    conn.close()
    await callback.answer("Готово!")

@dp.callback_query(F.data == "admin_cancel_list")
async def show_cancel_list(callback: types.CallbackQuery):
    if callback.from_user.id not in ADMIN_IDS:
        return
    conn = sqlite3.connect("pc_club.db")
    cur = conn.cursor()
    cur.execute("SELECT id, username, pc_number, start_datetime, duration FROM bookings WHERE status = 'Подтверждена ✅' ORDER BY id DESC")
    rows = cur.fetchall()
    conn.close()
    
    now = datetime.now()
    active_rows = list()
    for b_id, uname, pc, dt_str, dur in rows:
        try:
            end_dt = datetime.strptime(dt_str, "%d.%m.%Y %H:%M") + timedelta(hours=dur)
            if end_dt > now:
                active_rows.append((b_id, uname, pc, dt_str, dur))
        except Exception:
            pass

    if not active_rows:
        await callback.answer("Активных подтверждённых броней нет!", show_alert=True)
        return

    for b_id, uname, pc, dt_str, dur in active_rows:
        kb = InlineKeyboardMarkup(inline_keyboard=list((list((InlineKeyboardButton(text=f"❌ Отменить бронь #{b_id} (Не пришёл)", callback_data=f"admincancel_{b_id}"),)),)))
        await callback.message.answer(
            f"🖥 <b>Бронь #{b_id} — ПК №{pc}</b>\n"
            f"👤 Клиент: {uname}\n"
            f"🕒 Время: {dt_str} ({dur} ч.)",
            parse_mode="HTML",
            reply_markup=kb
        )
    await callback.answer()

@dp.callback_query(F.data.startswith("admincancel_"))
async def process_admin_cancel(callback: types.CallbackQuery):
    if callback.from_user.id not in ADMIN_IDS:
        return
    _, booking_id_str = callback.data.split("_")
    booking_id = int(booking_id_str)
    conn = sqlite3.connect("pc_club.db")
    cur = conn.cursor()
    cur.execute("SELECT user_id, pc_number, start_datetime FROM bookings WHERE id = ?", (booking_id,))
    row = cur.fetchone()
    if row:
        user_id, pc_num, start_dt_str = row
        cur.execute("UPDATE bookings SET status = 'Отменена админом 🚫' WHERE id = ?", (booking_id,))
        conn.commit()
        await callback.message.edit_text(
            f"{callback.message.text}\n\n<b>🚫 Бронь отменена (ПК №{pc_num} снова свободен!)</b>",
            parse_mode="HTML"
        )
        try:
            await bot.send_message(
                user_id,
                f"🚫 Ваша бронь <b>#{booking_id}</b> (ПК №{pc_num} на {start_dt_str}) была отменена администратором.",
                parse_mode="HTML"
            )
        except Exception:
            pass
    conn.close()
    await callback.answer("Бронь отменена, ПК освобождён!")

@dp.callback_query(F.data == "admin_pending")
async def show_pending_bookings(callback: types.CallbackQuery):
    conn = sqlite3.connect("pc_club.db")
    cur = conn.cursor()
    cur.execute("SELECT id, username, pc_number, start_datetime, duration FROM bookings WHERE status = 'Ожидает'")
    rows = cur.fetchall()
    conn.close()
    if not rows:
        await callback.answer("Новых заявок нет!", show_alert=True)
        return
    for b_id, uname, pc_num, start_dt, dur in rows:
        kb = InlineKeyboardMarkup(inline_keyboard=list((list((InlineKeyboardButton(text="✅ Подтвердить", callback_data=f"approve_{b_id}"), InlineKeyboardButton(text="❌ Отклонить", callback_data=f"reject_{b_id}"))),)))
        await callback.message.answer(f"📌 <b>Заявка #{b_id}</b>\nКлиент: {uname}\nМесто: ПК №{pc_num}\nВремя: {start_dt} ({dur} ч. / {calc_price(dur)}₽)", parse_mode="HTML", reply_markup=kb)
    await callback.answer()

@dp.callback_query(F.data == "admin_today")
async def show_today_bookings(callback: types.CallbackQuery):
    today_str = datetime.now().strftime("%d.%m.%Y")
    conn = sqlite3.connect("pc_club.db")
    cur = conn.cursor()
    cur.execute("SELECT id, username, pc_number, start_datetime, duration FROM bookings WHERE status = 'Подтверждена ✅' AND start_datetime LIKE ?", (f"{today_str}%",))
    rows = cur.fetchall()
    conn.close()
    if not rows:
        await callback.message.answer(f"На сегодня ({today_str}) броней нет.")
    else:
        lines = list()
        for _, uname, pc, dt, dur in rows:
            s_dt = datetime.strptime(dt, "%d.%m.%Y %H:%M")
            e_str = (s_dt + timedelta(hours=dur)).strftime("%H:%M")
            lines.append(f"• <b>{s_dt.strftime('%H:%M')}–{e_str}</b> ({dur} ч. / {calc_price(dur)}₽) — ПК №{pc} ({uname})")
        text = f"<b>Брони на сегодня ({today_str}):</b>\n\n" + "\n".join(lines)
        await callback.message.answer(text, parse_mode="HTML")
    await callback.answer()

@dp.callback_query(F.data == "admin_all")
async def show_all_bookings(callback: types.CallbackQuery):
    conn = sqlite3.connect("pc_club.db")
    cur = conn.cursor()
    cur.execute("SELECT id, username, pc_number, start_datetime, status FROM bookings ORDER BY id DESC LIMIT 15")
    rows = cur.fetchall()
    conn.close()
    text = "<b>Последние 15 броней:</b>\n\n" + "\n".join([f"#{b_id} | ПК №{pc} | {uname} | {dt} -> {st}" for b_id, uname, pc, dt, st in rows]) if rows else "История пуста."
    await callback.message.answer(text, parse_mode="HTML")
    await callback.answer()

def restore_reminders():
    conn = sqlite3.connect("pc_club.db")
    cur = conn.cursor()
    cur.execute("SELECT id, user_id, pc_number, start_datetime FROM bookings WHERE status = 'Подтверждена ✅' AND reminded = 0")
    for b_id, u_id, pc, dt_str in cur.fetchall():
        try:
            schedule_booking_reminder(b_id, u_id, pc, datetime.strptime(dt_str, "%d.%m.%Y %H:%M"))
        except Exception:
            pass
    conn.close()

@dp.callback_query(F.data.startswith("ban_user:"))
async def cb_ban_user(callback: types.CallbackQuery):
    if callback.from_user.id not in ADMIN_IDS:
        await callback.answer("Нет доступа", show_alert=True)
        return

    target_id = int(callback.data.split(":")[1])
    if target_id in ADMIN_IDS:
        await callback.answer("Нельзя забанить администратора!", show_alert=True)
        return

    conn = sqlite3.connect("pc_club.db")
    cur = conn.cursor()
    cur.execute(
        "INSERT OR REPLACE INTO banned_users (user_id, reason) VALUES (?, ?)",
        (target_id, "Бан по кнопке из заявки")
    )
    cur.execute("DELETE FROM bookings WHERE user_id = ?", (target_id,))
    conn.commit()
    conn.close()

    unban_kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ Разбанить", callback_data=f"unban_user:{target_id}")]
    ])
    await callback.message.edit_text(
        f"{callback.message.text}\n\n🚫 Пользователь заблокирован, его брони удалены.",
        reply_markup=unban_kb
    )
    await callback.answer("Пользователь забанен, брони удалены!", show_alert=True)


@dp.callback_query(F.data.startswith("unban_user:"))
async def cb_unban_user(callback: types.CallbackQuery):
    if callback.from_user.id not in ADMIN_IDS:
        await callback.answer("Нет доступа", show_alert=True)
        return

    target_id = int(callback.data.split(":")[1])
    conn = sqlite3.connect("pc_club.db")
    cur = conn.cursor()
    cur.execute("DELETE FROM banned_users WHERE user_id = ?", (target_id,))
    conn.commit()
    conn.close()

    ban_kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🚫 Забанить и удалить брони", callback_data=f"ban_user:{target_id}")]
    ])
    clean_text = callback.message.text.replace("\n\n🚫 Пользователь заблокирован, его брони удалены.", "")
    await callback.message.edit_text(
        f"{clean_text}\n\n✅ Пользователь разблокирован.",
        reply_markup=ban_kb
    )
    await callback.answer("Пользователь разблокирован!")


async def main():
    init_db()
    restore_reminders()
    scheduler.start()
    print("БОТ УСПЕШНО ЗАПУЩЕН!")
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
