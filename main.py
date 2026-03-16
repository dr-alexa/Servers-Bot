import asyncio
import logging
import os
import re
from aiogram import Bot, Dispatcher, types, F
from aiogram.filters import Command
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram_calendar import SimpleCalendar, SimpleCalendarCallback
from datetime import datetime, timedelta
import aiosqlite
from dotenv import load_dotenv


DB_NAME = "salon.db"

load_dotenv()
token = os.getenv('TOKEN')
logging.basicConfig(level=logging.INFO)
bot = Bot(token)
dp = Dispatcher()

#колбэк для админского календаря (управлять днями)
ADMIN_BLOCK_DATE = "admin_block_date_"
ADMIN_UNBLOCK_DATE = "admin_unblock_date_"
ADMIN_BLOCK_TIME = "admin_block_time_"
ADMIN_UNBLOCK_TIME = "admin_unblock_time_"
ADMIN_OCCUPY_DATE = "admin_occupy_date_"
ADMIN_OCCUPY_TIME = "admin_occupy_time_"


class BookingState(StatesGroup):
    selecting_date = State()
    selecting_time = State()


class AdminState(StatesGroup):
    setting_working_hours = State()
    setting_duration = State()
    admin_selecting_client = State()


class AdminCalendarState(StatesGroup):
    viewing_month = State()
    viewing_day = State()
    viewing_times = State()


#бд

async def init_db():
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                telegram_id INTEGER UNIQUE,
                name TEXT,
                visits_count INTEGER DEFAULT 0,
                no_show_count INTEGER DEFAULT 0
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS bookings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                booking_date TEXT,
                booking_time TEXT,
                status TEXT DEFAULT 'active',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS blocked_slots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                block_type TEXT,
                date TEXT,
                time TEXT,
                reason TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(date, time)
            )
        """)
        await db.execute("INSERT OR IGNORE INTO settings (key, value) VALUES ('working_hours', '10:00 - 20:00')")
        await db.execute("INSERT OR IGNORE INTO settings (key, value) VALUES ('session_duration', '60')")
        await db.commit()


async def register_user(telegram_id, name):
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute("INSERT OR IGNORE INTO users (telegram_id, name) VALUES (?, ?)", (telegram_id, name))
        await db.commit()


async def create_booking(telegram_id, date, time):
    async with aiosqlite.connect(DB_NAME) as db:
        cursor = await db.execute(
            "SELECT id FROM blocked_slots WHERE block_type = 'time' AND date = ? AND time = ?", (date, time))
        if await cursor.fetchone():
            return False, "blocked_by_admin"
        cursor = await db.execute(
            "SELECT id FROM bookings WHERE booking_date = ? AND booking_time = ? AND status = 'active'", (date, time))
        if await cursor.fetchone():
            return False, "already_booked"
        await db.execute("INSERT INTO bookings (user_id, booking_date, booking_time) VALUES (?, ?, ?)",
                         (telegram_id, date, time))
        await db.execute("UPDATE users SET visits_count = visits_count + 1 WHERE telegram_id = ?", (telegram_id,))
        await db.commit()
        return True, "success"


async def get_user_bookings(telegram_id):
    async with aiosqlite.connect(DB_NAME) as db:
        cursor = await db.execute(
            "SELECT id, booking_date, booking_time, status FROM bookings WHERE user_id = ? AND status = 'active'",
            (telegram_id,))
        return await cursor.fetchall()


async def cancel_booking(booking_id):
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute("UPDATE bookings SET status = 'cancelled' WHERE id = ?", (booking_id,))
        await db.commit()


async def update_setting(key, value):
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (key, value))
        await db.commit()


async def get_setting(key):
    async with aiosqlite.connect(DB_NAME) as db:
        cursor = await db.execute("SELECT value FROM settings WHERE key = ?", (key,))
        res = await cursor.fetchone()
        return res[0] if res else None


async def get_all_bookings():
    async with aiosqlite.connect(DB_NAME) as db:
        cursor = await db.execute(
            "SELECT b.id, u.name, b.booking_date, b.booking_time, b.status FROM bookings b "
            "JOIN users u ON b.user_id = u.telegram_id WHERE b.status = 'active' ORDER BY b.booking_date")
        return await cursor.fetchall()


async def get_user_stats():
    async with aiosqlite.connect(DB_NAME) as db:
        cursor = await db.execute("SELECT name, visits_count, no_show_count FROM users ORDER BY visits_count DESC")
        return await cursor.fetchall()


async def get_bookings_for_date(date: str):
    async with aiosqlite.connect(DB_NAME) as db:
        cursor = await db.execute("SELECT booking_time, status FROM bookings WHERE booking_date = ?", (date,))
        return await cursor.fetchall()


async def get_bookings_for_month(year: int, month: int):
    async with aiosqlite.connect(DB_NAME) as db:
        first_day = f"{year}-{month:02d}-01"
        last_day = f"{year + 1}-01-01" if month == 12 else f"{year}-{month + 1:02d}-01"
        cursor = await db.execute(
            "SELECT booking_date, COUNT(*) FROM bookings WHERE booking_date >= ? AND booking_date < ? GROUP BY booking_date",
            (first_day, last_day))
        return dict(await cursor.fetchall())


async def get_blocked_dates_for_month(year: int, month: int):
    async with aiosqlite.connect(DB_NAME) as db:
        first_day = f"{year}-{month:02d}-01"
        last_day = f"{year + 1}-01-01" if month == 12 else f"{year}-{month + 1:02d}-01"
        cursor = await db.execute(
            "SELECT date FROM blocked_slots WHERE block_type = 'date' AND date >= ? AND date < ?",
            (first_day, last_day))
        return {row[0] for row in await cursor.fetchall()}


async def get_blocked_times_for_date(date: str):
    async with aiosqlite.connect(DB_NAME) as db:
        cursor = await db.execute(
            "SELECT time FROM blocked_slots WHERE block_type = 'time' AND date = ?", (date,))
        return {row[0] for row in await cursor.fetchall()}


async def toggle_block_date(date: str, reason: str = "Заблокировано"):
    async with aiosqlite.connect(DB_NAME) as db:
        cursor = await db.execute("SELECT id FROM blocked_slots WHERE block_type = 'date' AND date = ?", (date,))
        if await cursor.fetchone():
            await db.execute("DELETE FROM blocked_slots WHERE block_type = 'date' AND date = ?", (date,))
            action = "unblocked"
        else:
            await db.execute("INSERT INTO blocked_slots (block_type, date, reason) VALUES ('date', ?, ?)",
                             (date, reason))
            action = "blocked"
        await db.commit()
        return action


async def toggle_block_time(date: str, time: str, reason: str = "Заблокировано"):
    async with aiosqlite.connect(DB_NAME) as db:
        cursor = await db.execute(
            "SELECT id FROM blocked_slots WHERE block_type = 'time' AND date = ? AND time = ?", (date, time))
        if await cursor.fetchone():
            await db.execute("DELETE FROM blocked_slots WHERE block_type = 'time' AND date = ? AND time = ?",
                             (date, time))
            action = "unblocked"
        else:
            await db.execute("INSERT INTO blocked_slots (block_type, date, time, reason) VALUES ('time', ?, ?, ?)",
                             (date, time, reason))
            action = "blocked"
        await db.commit()
        return action


async def get_time_slots_status(date: str, start_hour: int = 10, end_hour: int = 20):
    bookings = await get_bookings_for_date(date)
    booked_times = {time for time, status in bookings if status == 'active'}
    slots = []
    for hour in range(start_hour, end_hour):
        time_str = f"{hour:02d}:00"
        is_busy = time_str in booked_times
        slots.append({'time': time_str, 'is_busy': is_busy, 'client': None})
    return slots

#проверяем все на все

async def is_working_date(date) -> bool:
    today = datetime.now().date()

    if isinstance(date, datetime):
        check_date = date.date()
    else:
        check_date = date

    if check_date < today:
        return False

    if check_date.weekday() == 6:
        return False

    non_working_dates = {
        (2024, 12, 31),
        (2025, 1, 1),
        (2025, 1, 7),
        (2025, 5, 1),
        (2025, 5, 9),
    }
    if (check_date.year, check_date.month, check_date.day) in non_working_dates:
        return False

    if check_date.weekday() == 5:
        return False

    async with aiosqlite.connect(DB_NAME) as db:
        date_str = check_date.strftime("%Y-%m-%d")
        cursor = await db.execute(
            "SELECT id FROM blocked_slots WHERE block_type = 'date' AND date = ?",
            (date_str,)
        )
        if await cursor.fetchone():
            return False

    return True

#клава

def m_m():
    menu_mai = [
        [InlineKeyboardButton(text="ℹ️ Меню клиента", callback_data="menuu")],
        [InlineKeyboardButton(text="⚙️ Панель управления", callback_data="main_menu")]
    ]
    return InlineKeyboardMarkup(inline_keyboard=menu_mai)


def get_client_menu():
    kb = [
        [InlineKeyboardButton(text="ℹ️ Информация", callback_data="info")],
        [InlineKeyboardButton(text="📅 Записаться", callback_data="book_start")],
        [InlineKeyboardButton(text="🖼 Примеры работ", url="https://t.me/your_channel")],
        [InlineKeyboardButton(text="⭐ Отзывы", url="https://t.me/your_reviews")],
        [InlineKeyboardButton(text="📋 Мои записи", callback_data="my_bookings")]
    ]
    return InlineKeyboardMarkup(inline_keyboard=kb)


def get_admin_menu():
    kb = [
        [InlineKeyboardButton(text="📅 Календарь записей", callback_data="admin_calendar")],
        [InlineKeyboardButton(text="⏰ Рабочее время", callback_data="admin_working_hours")],
        [InlineKeyboardButton(text="📊 Все записи", callback_data="admin_stats_bookings")],
        [InlineKeyboardButton(text="👥 Клиенты", callback_data="admin_stats_users")],
        [InlineKeyboardButton(text="🔙 Меню клиента", callback_data="client_menu")]
    ]
    return InlineKeyboardMarkup(inline_keyboard=kb)


def get_main_menu():
    return get_admin_menu()


async def get_time_keyboard(date_str: str, working_hours: str, blocked_times: set = None):
    import re
    match = re.match(r'(\d{2}:\d{2})\s*-\s*(\d{2}:\d{2})', working_hours)
    start_hour = int(match.group(1).split(':')[0]) if match else 10
    end_hour = int(match.group(2).split(':')[0]) if match else 20

    kb = []
    row = []
    for hour in range(start_hour, end_hour):
        time_str = f"{hour:02d}:00"

        if blocked_times and time_str in blocked_times:
            btn_text = f"{time_str} 🚫"
            callback = f"time_blocked_{date_str}_{time_str}"
        else:
            btn_text = time_str
            callback = f"time_{date_str}_{time_str}"

        row.append(InlineKeyboardButton(text=btn_text, callback_data=callback))
        if len(row) == 3:
            kb.append(row)
            row = []
    if row:
        kb.append(row)
    kb.append([InlineKeyboardButton(text="🔙 К выбору даты", callback_data="book_start")])
    return InlineKeyboardMarkup(inline_keyboard=kb)


def get_admin_calendar_keyboard(year: int, month: int, busy_days: dict, blocked_dates: set):
    from calendar import monthrange
    ru_days = ['Пн', 'Вт', 'Ср', 'Чт', 'Пт', 'Сб', 'Вс']
    month_names = ['Январь', 'Февраль', 'Март', 'Апрель', 'Май', 'Июнь',
                   'Июль', 'Август', 'Сентябрь', 'Октябрь', 'Ноябрь', 'Декабрь']
    header = f"📅 {month_names[month - 1]} {year}"
    first_weekday, days_in_month = monthrange(year, month)
    offset = first_weekday
    kb = []

    week_header = [InlineKeyboardButton(text=day, callback_data="day_header") for day in ru_days]
    kb.append(week_header)

    current_day = 1
    week_row = []
    for _ in range(offset):
        week_row.append(InlineKeyboardButton(text="·", callback_data="empty"))

    while current_day <= days_in_month:
        date_str = f"{year}-{month:02d}-{current_day:02d}"
        day_of_week = datetime(year, month, current_day).weekday()
        bookings_count = busy_days.get(date_str, 0)
        is_blocked = date_str in blocked_dates

        if is_blocked:
            btn_text = f"{current_day}🚫"
        elif day_of_week >= 5:
            btn_text = f"{current_day}·"
        elif bookings_count > 0:
            btn_text = f"{current_day}({bookings_count})"
        else:
            btn_text = f"{current_day}✓"

        callback = f"admin_day_{date_str}"
        week_row.append(InlineKeyboardButton(text=btn_text, callback_data=callback))

        if len(week_row) == 7:
            kb.append(week_row)
            week_row = []
        current_day += 1

    if week_row:
        while len(week_row) < 7:
            week_row.append(InlineKeyboardButton(text="·", callback_data="empty"))
        kb.append(week_row)

    prev_month = month - 1 if month > 1 else 12
    prev_year = year - 1 if month == 1 else year
    next_month = month + 1 if month < 12 else 1
    next_year = year + 1 if month == 12 else year

    nav_row = [
        InlineKeyboardButton(text="◀️", callback_data=f"admin_month_{prev_year}_{prev_month}"),
        InlineKeyboardButton(text=f"{month_names[month - 1]}", callback_data="current_month"),
        InlineKeyboardButton(text="▶️", callback_data=f"admin_month_{next_year}_{next_month}")
    ]
    kb.append(nav_row)
    kb.append([InlineKeyboardButton(text="🔙 Назад", callback_data="main_menu")])

    return InlineKeyboardMarkup(inline_keyboard=kb), header


def get_day_view_keyboard(date_str: str, time_slots: list, blocked_times: set, is_date_blocked: bool = False):
    date_obj = datetime.strptime(date_str, "%Y-%m-%d")
    date_display = date_obj.strftime("%d.%m.%Y (%A)")
    kb = []

    kb.append([InlineKeyboardButton(text=f"📅 {date_display}", callback_data="day_title")])


    day_action_row = []
    if is_date_blocked:
        day_action_row.append(InlineKeyboardButton(
            text="✅ Освободить день",
            callback_data=f"{ADMIN_UNBLOCK_DATE}{date_str}"
        ))
    else:
        day_action_row.append(InlineKeyboardButton(
            text="🚫 Заблокировать день",
            callback_data=f"{ADMIN_BLOCK_DATE}{date_str}"
        ))
    day_action_row.append(InlineKeyboardButton(
        text="🔒 Занять день",
        callback_data=f"{ADMIN_OCCUPY_DATE}{date_str}"
    ))
    kb.append(day_action_row)

#время
    row = []
    for slot in time_slots:
        time_str = slot['time']
        is_busy = slot['is_busy']
        is_blocked = time_str in blocked_times

        if is_blocked:
            btn_text = f"{time_str} 🚫"
            callback = f"{ADMIN_UNBLOCK_TIME}{date_str}_{time_str}"
        elif is_busy:
            btn_text = f"{time_str} ➖"
            callback = f"{ADMIN_OCCUPY_TIME}{date_str}_{time_str}"
        else:
            btn_text = f"{time_str} ➕"
            callback = f"{ADMIN_BLOCK_TIME}{date_str}_{time_str}"

        row.append(InlineKeyboardButton(text=btn_text, callback_data=callback))
        if len(row) == 2:
            kb.append(row)
            row = []
    if row:
        kb.append(row)
#статистика
    busy_count = sum(1 for s in time_slots if s['is_busy'])
    free_count = len(time_slots) - busy_count
    blocked_count = len(blocked_times)

    kb.append([
        InlineKeyboardButton(text=f"✅ {free_count}", callback_data="stats_free"),
        InlineKeyboardButton(text=f"❌ {busy_count}", callback_data="stats_busy"),
        InlineKeyboardButton(text=f"🚫 {blocked_count}", callback_data="stats_blocked")
    ])

    kb.append([InlineKeyboardButton(
        text="🔙 К месяцу",
        callback_data=f"admin_month_{date_obj.year}_{date_obj.month}"
    )])
    kb.append([InlineKeyboardButton(text="🔙 В меню", callback_data="main_menu")])

    return InlineKeyboardMarkup(inline_keyboard=kb), date_display


#обработчики

@dp.message(Command("start"))
async def cmd_start(message: types.Message):
    await register_user(message.from_user.id, message.from_user.full_name)
    await message.answer('Добро пожаловать! Выберите меню:', reply_markup=m_m())


@dp.callback_query(F.data == 'main_menu')
async def cmd_main_m(callback: types.CallbackQuery):
    menu = get_main_menu()
    await callback.message.edit_text("Добро пожаловать! ⚙️ Панель управления", reply_markup=menu)


@dp.callback_query(F.data == "menuu")
async def cmd_menuu(callback: types.CallbackQuery):
    await callback.message.edit_text("Главное меню:", reply_markup=get_client_menu())


@dp.callback_query(F.data == "client_menu")
async def cmd_client_menu(callback: types.CallbackQuery):
    await callback.message.edit_text("Клиентское меню:", reply_markup=get_client_menu())


@dp.callback_query(F.data == "main_menu")
async def cmd_admin_menu(callback: types.CallbackQuery):
    await callback.message.edit_text("⚙️ Панель управления:", reply_markup=get_admin_menu())



@dp.callback_query(F.data == "info")
async def cmd_info(callback: types.CallbackQuery):
    text = "📍 **Адрес:** ул. Пушкина, д. Колотушкина\n👨‍🎨 **Мастера:** Иван, Мария\n💰 **Прайс:** Стрижка - 500р"
    await callback.message.answer(text, parse_mode="Markdown")
    await callback.answer()


@dp.callback_query(F.data == "book_start")
async def cmd_book_start(callback: types.CallbackQuery, state: FSMContext):
    await state.set_state(BookingState.selecting_date)
    calendar = SimpleCalendar(locale='ru_RU')

    today = datetime.now()
    max_date = datetime.now() + timedelta(days=90)
    min_date = datetime(2025, 1, 1)
    calendar.set_dates_range(min_date, max_date)

    logging.info(f"today тип: {type(today)}, значение: {today}")
    logging.info(f"max_date тип: {type(max_date)}, значение: {max_date}")

    await callback.message.edit_text(
        "📅 Выберите дату записи:\n❌ Выходные: Сб, Вс, праздники",
        reply_markup=await calendar.start_calendar()
    )


@dp.callback_query(SimpleCalendarCallback.filter(), BookingState.selecting_date)
async def process_calendar_selection(
        callback: types.CallbackQuery,
        callback_data: SimpleCalendarCallback,
        state: FSMContext
):
    try:
        calendar = SimpleCalendar(locale='ru_RU')
        selected, date = await calendar.process_selection(callback, callback_data)

        if selected:
            logging.info(f"Тип даты: {type(date)}, Значение: {date}")

            if not await is_working_date(date):
                kb = [[InlineKeyboardButton(text="🔙 Вернуться к календарю", callback_data="book_start")]]
                await callback.message.answer(
                    "❌ Этот день нерабочий! Выберите другую дату.",
                    reply_markup=InlineKeyboardMarkup(inline_keyboard=kb)
                )
                await callback.answer()
                return

            date_str = date.strftime("%Y-%m-%d")
            await state.update_data(selected_date=date_str)
            await state.set_state(BookingState.selecting_time)

            working_hours = await get_setting('working_hours') or "10:00 - 20:00"
            blocked_times = await get_blocked_times_for_date(date_str)

            await callback.message.edit_text(
                f"✅ Дата: {date.strftime('%d.%m.%Y')}\n⏰ Выберите время:\n🚫 — заблокировано",
                reply_markup=await get_time_keyboard(date_str, working_hours, blocked_times)
            )
        else:
            await callback.answer()
    except Exception as e:
        logging.error(f"Ошибка календаря: {e}", exc_info=True)
        await callback.answer("Ошибка календаря. Попробуйте позже.", show_alert=True)


@dp.callback_query(F.data.startswith("time_blocked_"), BookingState.selecting_time)
async def process_blocked_time(callback: types.CallbackQuery):
    await callback.answer("❌ Это время заблокировано", show_alert=True)


@dp.callback_query(F.data.startswith("time_"), BookingState.selecting_time)
async def process_time(callback: types.CallbackQuery, state: FSMContext):
    data = callback.data[5:]  # '2025-03-16_10:00'
    date, time = data.rsplit("_", 1)
    success, reason = await create_booking(callback.from_user.id, date, time)

    if success:
        await callback.message.edit_text(f"✅ Записаны на {date} в {time}!")
        await asyncio.sleep(2)
        await cmd_main_m(callback)
    elif reason == "blocked_by_admin":
        await callback.answer("❌ Это время заблокировано", show_alert=True)
    else:
        await callback.answer("❌ Время уже занято!", show_alert=True)
    await state.clear()


@dp.callback_query(F.data == "my_bookings")
async def cmd_my_bookings(callback: types.CallbackQuery):
    bookings = await get_user_bookings(callback.from_user.id)
    if not bookings:
        await callback.message.answer("Нет активных записей.")
        return
    text = "📋 **Ваши записи:**\n"
    kb = []
    for b_id, b_date, b_time, status in bookings:
        text += f"🗓 {b_date} в {b_time}\n"
        kb.append([InlineKeyboardButton(text=f"❌ Отменить", callback_data=f"cancel_{b_id}")])
    kb.append([InlineKeyboardButton(text="🔙 Меню", callback_data="main_menu")])
    await callback.message.answer(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=kb), parse_mode="Markdown")


@dp.callback_query(F.data.startswith("cancel_"))
async def process_cancel(callback: types.CallbackQuery):
    b_id = int(callback.data.split("_")[1])
    await cancel_booking(b_id)
    await callback.message.answer("Запись отменена.")
    await cmd_my_bookings(callback)


@dp.callback_query(F.data == "admin_working_hours")
async def cmd_working_hours(callback: types.CallbackQuery, state: FSMContext):
    hours = await get_setting('working_hours') or "10:00 - 20:00"
    duration = await get_setting('session_duration') or "60"
    text = f"⏰ **Рабочее время:** {hours}\n🕐 **Длительность сеанса:** {duration} мин.\n\nФормат: `ЧЧ:ММ - ЧЧ:ММ`"
    kb = [
        [InlineKeyboardButton(text="✏️ Изменить", callback_data="edit_working_hours")],
        [InlineKeyboardButton(text="✏️ Длительность", callback_data="set_duration")],
        [InlineKeyboardButton(text="🔙 Назад", callback_data="main_menu")]
    ]
    await callback.message.answer(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=kb), parse_mode="Markdown")


@dp.callback_query(F.data == "edit_working_hours")
async def ask_working_hours(callback: types.CallbackQuery, state: FSMContext):
    await callback.message.answer("Введите рабочее время в формате `11:00 - 20:00`:")
    await state.set_state(AdminState.setting_working_hours)


@dp.message(AdminState.setting_working_hours)
async def save_working_hours(message: types.Message, state: FSMContext):
    if re.match(r'^\d{2}:\d{2}\s*-\s*\d{2}:\d{2}$', message.text):
        await update_setting('working_hours', message.text)
        await message.answer("✅ Рабочее время обновлено!")
    else:
        await message.answer("❌ Неверный формат! Пример: `11:00 - 20:00`")
    await state.clear()


@dp.callback_query(F.data == "set_duration")
async def ask_duration(callback: types.CallbackQuery, state: FSMContext):
    await callback.message.answer("Введите длительность сеанса в минутах:")
    await state.set_state(AdminState.setting_duration)


@dp.message(AdminState.setting_duration)
async def save_duration(message: types.Message, state: FSMContext):
    if message.text.isdigit():
        await update_setting('session_duration', message.text)
        await message.answer("✅ Длительность обновлена!")
    else:
        await message.answer("❌ Введите число!")
    await state.clear()


@dp.callback_query(F.data == "admin_calendar")
async def open_admin_calendar(callback: types.CallbackQuery, state: FSMContext):
    now = datetime.now()
    year, month = now.year, now.month
    busy_days = await get_bookings_for_month(year, month)
    blocked_dates = await get_blocked_dates_for_month(year, month)
    keyboard, header = get_admin_calendar_keyboard(year, month, busy_days, blocked_dates)
    await state.set_state(AdminCalendarState.viewing_month)
    await state.update_data(current_year=year, current_month=month)
    await callback.message.edit_text(
        f"📊 **Календарь**\n{header}\n\n🚫 — заблокировано\n(3) — 3 записи\n✓ — свободно",
        reply_markup=keyboard, parse_mode="Markdown"
    )
    await callback.answer()


@dp.callback_query(F.data.startswith("admin_month_"))
async def navigate_month(callback: types.CallbackQuery, state: FSMContext):
    parts = callback.data.split("_")
    year, month = int(parts[2]), int(parts[3])
    busy_days = await get_bookings_for_month(year, month)
    blocked_dates = await get_blocked_dates_for_month(year, month)
    keyboard, header = get_admin_calendar_keyboard(year, month, busy_days, blocked_dates)
    await state.update_data(current_year=year, current_month=month)
    await callback.message.edit_text(
        f"📊 **Календарь**\n{header}\n\n🚫 — заблокировано",
        reply_markup=keyboard, parse_mode="Markdown"
    )
    await callback.answer()


@dp.callback_query(F.data.startswith("admin_day_"))
async def view_day_schedule(callback: types.CallbackQuery, state: FSMContext):
    date_str = callback.data.replace("admin_day_", "")
    time_slots = await get_time_slots_status(date_str)
    blocked_times = await get_blocked_times_for_date(date_str)
    bookings = await get_bookings_for_date(date_str)

    async with aiosqlite.connect(DB_NAME) as db:
        cursor = await db.execute(
            "SELECT id FROM blocked_slots WHERE block_type = 'date' AND date = ?", (date_str,))
        is_date_blocked = await cursor.fetchone() is not None

    keyboard, date_display = get_day_view_keyboard(date_str, time_slots, blocked_times, is_date_blocked)

    await state.update_data(selected_date=date_str)
    await state.set_state(AdminCalendarState.viewing_day)

    text = f"📅 **Расписание на {date_display}**\n\n"
    if bookings:
        text += "📝 **Записи:**\n"
        for time, status in sorted(bookings):
            emoji = "✅" if status == "active" else "❌"
            text += f"{emoji} {time}\n"
    else:
        text += "ℹ️ Нет записей на этот день\n"
    text += "\n➕ — свободно\n➖ — занято\n🚫 — заблокировано"

    await callback.message.edit_text(text, reply_markup=keyboard, parse_mode="Markdown")
    await callback.answer()

#изменять занятость админов/мастеров

@dp.callback_query(F.data.startswith(ADMIN_BLOCK_DATE))
async def admin_block_date(callback: types.CallbackQuery, state: FSMContext):
    date_str = callback.data.replace(ADMIN_BLOCK_DATE, "")
    action = await toggle_block_date(date_str, reason="Заблокировано")

    msg = "🚫 День заблокирован" if action == "blocked" else "✅ День уже был заблокирован"
    await callback.answer(msg, show_alert=True)
    await refresh_day_view(callback, state, date_str)


@dp.callback_query(F.data.startswith(ADMIN_UNBLOCK_DATE))
async def admin_unblock_date(callback: types.CallbackQuery, state: FSMContext):
    date_str = callback.data.replace(ADMIN_UNBLOCK_DATE, "")
    action = await toggle_block_date(date_str)

    msg = "✅ День освобождён" if action == "unblocked" else "✅ День уже был свободен"
    await callback.answer(msg, show_alert=True)
    await refresh_day_view(callback, state, date_str)


@dp.callback_query(F.data.startswith(ADMIN_BLOCK_TIME))
async def admin_block_time(callback: types.CallbackQuery, state: FSMContext):
    parts = callback.data.replace(ADMIN_BLOCK_TIME, "").split("_")
    date_str, time_str = parts[0], parts[1]

    action = await toggle_block_time(date_str, time_str, reason="Заблокировано")
    msg = f"🚫 {time_str} заблокировано" if action == "blocked" else "✅ Время уже было заблокировано"

    await callback.answer(msg, show_alert=True)
    await refresh_day_view(callback, state, date_str)


@dp.callback_query(F.data.startswith(ADMIN_UNBLOCK_TIME))
async def admin_unblock_time(callback: types.CallbackQuery, state: FSMContext):
    parts = callback.data.replace(ADMIN_UNBLOCK_TIME, "").split("_")
    date_str, time_str = parts[0], parts[1]

    action = await toggle_block_time(date_str, time_str)
    msg = f"✅ {time_str} освобождено" if action == "unblocked" else "✅ Время уже было свободно"

    await callback.answer(msg, show_alert=True)
    await refresh_day_view(callback, state, date_str)


@dp.callback_query(F.data.startswith(ADMIN_OCCUPY_DATE))
async def admin_occupy_date(callback: types.CallbackQuery, state: FSMContext):
    date_str = callback.data.replace(ADMIN_OCCUPY_DATE, "")

    working_hours = await get_setting('working_hours') or "10:00 - 20:00"
    match = re.match(r'(\d{2}:\d{2})\s*-\s*(\d{2}:\d{2})', working_hours)
    start_hour = int(match.group(1).split(':')[0]) if match else 10
    end_hour = int(match.group(2).split(':')[0]) if match else 20

    async with aiosqlite.connect(DB_NAME) as db:
        for hour in range(start_hour, end_hour):
            time_str = f"{hour:02d}:00"
            await db.execute(
                "INSERT OR IGNORE INTO blocked_slots (block_type, date, time, reason) VALUES ('time', ?, ?, ?)",
                (date_str, time_str, "Занято (день)")
            )
        await db.commit()

    await callback.answer(f"🔒 Все слоты на {date_str} заняты", show_alert=True)
    await refresh_day_view(callback, state, date_str)



@dp.callback_query(F.data.startswith(ADMIN_OCCUPY_TIME))
async def admin_occupy_time(callback: types.CallbackQuery, state: FSMContext):
    parts = callback.data.replace(ADMIN_OCCUPY_TIME, "").split("_")
    date_str, time_str = parts[0], parts[1]

    async with aiosqlite.connect(DB_NAME) as db:
        cursor = await db.execute(
            "SELECT b.id, u.name, b.status FROM bookings b JOIN users u ON b.user_id = u.telegram_id "
            "WHERE b.booking_date = ? AND b.booking_time = ?", (date_str, time_str))
        booking = await cursor.fetchone()

    date_display = datetime.strptime(date_str, "%Y-%m-%d").strftime("%d.%m.%Y")

    if booking:
        text = f"⏰ {time_str}\n📅 {date_display}\n\n❌ **ЗАНЯТО**\n👤 {booking[1]}\n🔢 ID записи: {booking[0]}"
        kb = [
            [InlineKeyboardButton(text="❌ Отменить запись", callback_data=f"cancel_booking_{booking[0]}")],
            [InlineKeyboardButton(text="🚫 Заблокировать слот", callback_data=f"{ADMIN_BLOCK_TIME}{date_str}_{time_str}")],
            [InlineKeyboardButton(text="🔙 Назад", callback_data=f"admin_day_{date_str}")]
        ]
    else:
        text = f"⏰ {time_str}\n📅 {date_display}\n\n✅ **СВОБОДНО**\nНажмите 'Заблокировать время' чтобы занять"
        kb = [
            [InlineKeyboardButton(text="🚫 Заблокировать время", callback_data=f"{ADMIN_BLOCK_TIME}{date_str}_{time_str}")],
            [InlineKeyboardButton(text="🔙 Назад", callback_data=f"admin_day_{date_str}")]
        ]

    await callback.message.edit_text(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=kb), parse_mode="Markdown")
    await callback.answer()

#вспом. функция
async def refresh_day_view(callback: types.CallbackQuery, state: FSMContext, date_str: str):
    time_slots = await get_time_slots_status(date_str)
    blocked_times = await get_blocked_times_for_date(date_str)
    bookings = await get_bookings_for_date(date_str)

    async with aiosqlite.connect(DB_NAME) as db:
        cursor = await db.execute(
            "SELECT id FROM blocked_slots WHERE block_type = 'date' AND date = ?", (date_str,))
        is_date_blocked = await cursor.fetchone() is not None

    keyboard, date_display = get_day_view_keyboard(date_str, time_slots, blocked_times, is_date_blocked)

    text = f"📅 **Расписание на {date_display}**\n\n"
    if bookings:
        text += "📝 **Записи:**\n"
        for time, status in sorted(bookings):
            emoji = "✅" if status == "active" else "❌"
            text += f"{emoji} {time}\n"
    else:
        text += "ℹ️ Нет записей на этот день\n"
    text += "\n➕ — свободно\n➖ — занято\n🚫 — заблокировано"

    await callback.message.edit_text(text, reply_markup=keyboard, parse_mode="Markdown")


@dp.callback_query(F.data.startswith("admin_toggle_time_"))
async def toggle_time_block(callback: types.CallbackQuery, state: FSMContext):
    parts = callback.data.split("_")
    date_str, time_str = parts[3], parts[4]
    action = await toggle_block_time(date_str, time_str)
    msg = "🚫 Заблокировано" if action == "blocked" else "✅ Разблокировано"
    await callback.answer(f"{msg} {time_str}", show_alert=True)
    await view_day_schedule(callback, state)


@dp.callback_query(F.data.startswith("admin_time_"))
async def view_time_details(callback: types.CallbackQuery, state: FSMContext):
    parts = callback.data.split("_")
    status, date_str, time_str = parts[2], parts[3], parts[4]
    is_busy = status == "busy"

    async with aiosqlite.connect(DB_NAME) as db:
        cursor = await db.execute(
            "SELECT b.id, u.name, b.status FROM bookings b JOIN users u ON b.user_id = u.telegram_id "
            "WHERE b.booking_date = ? AND b.booking_time = ?", (date_str, time_str))
        booking = await cursor.fetchone()

    date_display = datetime.strptime(date_str, "%Y-%m-%d").strftime("%d.%m.%Y")

    if is_busy and booking:
        text = f"⏰ {time_str}\n📅 {date_display}\n\n❌ **ЗАНЯТО**\n👤 {booking[1]}\n🔢 ID: {booking[0]}"
        kb = [
            [InlineKeyboardButton(text="❌ Отменить", callback_data=f"cancel_booking_{booking[0]}")],
            [InlineKeyboardButton(text="🔙 Назад", callback_data=f"admin_day_{date_str}")]
        ]
    else:
        text = f"⏰ {time_str}\n📅 {date_display}\n\n✅ **СВОБОДНО**"
        kb = [[InlineKeyboardButton(text="🔙 Назад", callback_data=f"admin_day_{date_str}")]]

    await callback.message.edit_text(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=kb), parse_mode="Markdown")
    await callback.answer()


@dp.callback_query(F.data.startswith("cancel_booking_"))
async def admin_cancel_booking(callback: types.CallbackQuery, state: FSMContext):
    booking_id = int(callback.data.split("_")[-1])
    await cancel_booking(booking_id)
    await callback.answer("✅ Запись отменена!", show_alert=True)

    data = await state.get_data()
    if 'selected_date' in data:
        await view_day_schedule(callback, state)


@dp.callback_query(F.data == "admin_stats_bookings")
async def cmd_stats_bookings(callback: types.CallbackQuery):
    bookings = await get_all_bookings()
    text = "📅 **Все записи:**\n" + (
        "\n".join(f"👤 {n}\n🗓 {d} {t}" for _, n, d, t, _ in bookings) if bookings else "Нет записей")
    await callback.message.answer(text, parse_mode="Markdown")


@dp.callback_query(F.data == "admin_stats_users")
async def cmd_stats_users(callback: types.CallbackQuery):
    users = await get_user_stats()
    text = "🏆 **Клиенты:**\n" + ("\n".join(f"👤 {n}: {v} визитов" for n, v, _ in users) if users else "Нет клиентов")
    await callback.message.answer(text, parse_mode="Markdown")


@dp.callback_query(F.data.in_({"empty", "day_header", "current_month", "stats_free", "stats_busy", "stats_blocked", "day_title"}))
async def handle_decorative(callback: types.CallbackQuery):
    await callback.answer()


async def main():
    await init_db()
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())