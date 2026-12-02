import logging
import asyncio
import re
import os
import hashlib
from dotenv import load_dotenv
from datetime import datetime, date, time, timedelta, timezone
from telegram import Update, ReplyKeyboardMarkup, KeyboardButton, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    ApplicationBuilder, 
    CommandHandler, 
    ContextTypes, 
    MessageHandler, 
    filters, 
    ConversationHandler,
    CallbackQueryHandler
)
import database
import scraper

# Configure logging
logging.basicConfig(
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    level=logging.INFO
)
# httpx logs request URLs at INFO, which leak the bot token from api.telegram.org URLs
logging.getLogger("httpx").setLevel(logging.WARNING)

# Load environment variables
load_dotenv()
TOKEN = os.getenv("BOT_TOKEN")
ADMIN_TG_ID = os.getenv("ADMIN_TG_ID")

# Conversation states
SET_STREET, CONFIRM_YAKUTSK, SET_DISTRICT = range(3)


def get_main_keyboard():
    keyboard = [
        [KeyboardButton("🔍 Проверить сейчас")],
        [KeyboardButton("➕ Добавить адрес"), KeyboardButton("➖ Удалить адрес")],
        [KeyboardButton("📋 Мои адреса"), KeyboardButton("❓ Справка")],
        [KeyboardButton("📩 Поддержка")]
    ]
    return ReplyKeyboardMarkup(keyboard, resize_keyboard=True)

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    addresses = database.get_user_addresses(chat_id)
    if addresses:
        addr_list = "\n".join([f"  • [{a[1]}] {a[2]}" for a in addresses])
        msg = f"📍 *Ваши сохранённые адреса ({len(addresses)}/{database.MAX_ADDRESSES}):*\n{addr_list}"
    else:
        msg = "📍 *У вас пока нет сохранённых адресов для отслеживания.*"
    await update.message.reply_text(
        f"👋 *Привет! Я бот для оповещения о плановых отключениях электроэнергии ПАО «Якутскэнерго».*\n\n"
        f"{msg}\n\n"
        "⚡️ *Как пользоваться:*\n"
        "• *➕ Добавить адрес* — укажите улицу и дом (г. Якутск или районы РС(Я))\n"
        "• *🔍 Проверить сейчас* — мгновенная проверка графика по вашим адресам\n"
        "• *📋 Мои адреса* / *➖ Удалить адрес* — управление списком\n"
        "• *⏰ Уведомления* — бот регулярно проверяет сайт и заранее предупредит вас (ровно один раз) при публикации графика\n\n"
        "Для добавления нажмите кнопку ниже 👇",
        reply_markup=get_main_keyboard(),
        parse_mode='Markdown'
    )

async def start_setup(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    count = database.get_address_count(chat_id)
    if count >= database.MAX_ADDRESSES:
        await update.message.reply_text(
            f"⚠️ Достигнут лимит адресов ({database.MAX_ADDRESSES}).\n"
            "Удалите ненужный адрес кнопкой «➖ Удалить адрес»."
        )
        return ConversationHandler.END
    await update.message.reply_text(
        f"Добавление адреса ({count + 1}/{database.MAX_ADDRESSES}).\n\n"
        "Шаг 1: Введите вашу улицу и номер дома.\n"
        "Примеры: Лермонтова 45, переулок Сединский, Вилюйский тракт 4 км, 203 мкр 17"
    )
    return SET_STREET

async def process_street_first(update: Update, context: ContextTypes.DEFAULT_TYPE):
    street = update.message.text
    valid, error_msg = validate_address_input(street, "Улица")
    if not valid:
        await update.message.reply_text(f"⚠️ {error_msg}")
        return SET_STREET
    context.user_data['temp_street'] = street.strip()

    keyboard = [
        [
            InlineKeyboardButton("✅ Да, Якутск", callback_data="ykt_yes"),
            InlineKeyboardButton("📍 Нет, другой район", callback_data="ykt_no")
        ]
    ]
    await update.message.reply_text(
        f"Вы ввели: {street}\n\nЭто адрес в г. Якутске?",
        reply_markup=InlineKeyboardMarkup(keyboard)
    )
    return CONFIRM_YAKUTSK

async def confirm_yakutsk(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    street = context.user_data.get('temp_street')

    if query.data == "ykt_yes":
        district = "ЯКУТСК"
        result = database.add_address(query.message.chat_id, district=district, street=street)
        if result is False:
            await query.edit_message_text(f"⚠️ Достигнут лимит адресов ({database.MAX_ADDRESSES}).")
        else:
            await query.edit_message_text(
                f"✅ Адрес добавлен!\n"
                f"Район: {district}\n"
                f"Улица: {street}\n\n"
                "Бот заранее уведомит вас при появлении плановых отключений по этому адресу."
            )
        return ConversationHandler.END
    else:
        await query.edit_message_text(
            f"Улица: {street}\n\n"
            "Теперь введите название вашего района (улуса).\n"
            "Примеры: Жатай, Намский, Хангаласский, Мирнинский"
        )
        return SET_DISTRICT

async def process_district_after(update: Update, context: ContextTypes.DEFAULT_TYPE):
    raw_district = update.message.text
    valid, error_msg = validate_address_input(raw_district, "Район")
    if not valid:
        await update.message.reply_text(f"⚠️ {error_msg}")
        return SET_DISTRICT
    district = normalize_district(raw_district)
    street = context.user_data.get('temp_street')

    result = database.add_address(update.effective_chat.id, district=district, street=street)
    if result is False:
        await update.message.reply_text(
            f"⚠️ Достигнут лимит адресов ({database.MAX_ADDRESSES}).",
            reply_markup=get_main_keyboard()
        )
    else:
        await update.message.reply_text(
            f"✅ Адрес добавлен!\n"
            f"Район: {district}\n"
            f"Улица: {street}\n\n"
            "Бот заранее уведомит вас при появлении плановых отключений по этому адресу.",
            reply_markup=get_main_keyboard()
        )
    return ConversationHandler.END

async def _save_and_forward_ticket(update: Update, context: ContextTypes.DEFAULT_TYPE, text: str):
    chat_id = update.effective_chat.id
    user = update.effective_user

    user_info = f"@{user.username}" if user.username else (user.first_name or "")
    username = user.username or None
    admin_text = f"💬 Поддержка от {user_info} (ID: {chat_id}):\n\n{text}"

    ticket_id = database.create_support_ticket(chat_id, text, username)
    admin_text += f"\n\n#ticket{ticket_id}"

    if ADMIN_TG_ID:
        try:
            await context.bot.send_message(chat_id=int(ADMIN_TG_ID), text=admin_text)
        except Exception as e:
            logging.error(f"Support forward error: {e}")

    context.user_data.pop('support_mode', None)
    await update.message.reply_text(
        f"✅ Ваше сообщение принято как обращение в поддержку (#{ticket_id})!\nМы проверим информацию и ответим вам здесь.",
        reply_markup=get_main_keyboard()
    )

async def cmd_ticket(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обработчик команд /ticket и /support."""
    if context.args:
        text = " ".join(context.args).strip()
        await _save_and_forward_ticket(update, context, text)
    else:
        await start_support(update, context)

async def start_support(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data['support_mode'] = True
    await update.message.reply_text(
        "📩 Напишите ваше сообщение (вопрос, отзыв или неточность в расписании) — оно будет передано в поддержку.\n\n"
        "Для отмены: /cancel или ❌ Отмена",
        reply_markup=ReplyKeyboardMarkup([["❌ Отмена"]], resize_keyboard=True)
    )

async def process_support(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text

    if text == "❌ Отмена" or text == "/cancel":
        context.user_data.pop('support_mode', None)
        await update.message.reply_text("Отменено.", reply_markup=get_main_keyboard())
        return

    await _save_and_forward_ticket(update, context, text)

async def admin_reply(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_chat.id != int(ADMIN_TG_ID):
        return
    if not update.message.reply_to_message:
        return
    orig = update.message.reply_to_message.text or ""
    m = re.search(r"ID:\s*(\d+)", orig)
    if not m:
        await update.message.reply_text("⚠️ Не найден ID пользователя в сообщении.")
        return
    target_chat_id = int(m.group(1))
    reply_text = update.message.text
    if not reply_text:
        return
    ticket_id = re.search(r"#ticket(\d+)", orig)
    if ticket_id:
        database.reply_support_ticket(int(ticket_id.group(1)), reply_text)
    try:
        await context.bot.send_message(
            chat_id=target_chat_id,
            text=f"📩 Ответ от поддержки:\n\n{reply_text}"
        )
        await update.message.reply_text("✅ Ответ отправлен.")
    except Exception as e:
        logging.error(f"Admin reply error: {e}")
        await update.message.reply_text(f"⚠️ Ошибка: {e}")

async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.pop('support_mode', None)
    await update.message.reply_text("Отменено.", reply_markup=get_main_keyboard())
    return ConversationHandler.END

async def status(update: Update, context: ContextTypes.DEFAULT_TYPE):
    addresses = database.get_user_addresses(update.effective_chat.id)
    if addresses:
        lines = []
        for i, (aid, district, street) in enumerate(addresses):
            lines.append(f"{i+1}. [{district}] {street}")
        await update.message.reply_text(
            f"📋 Ваши адреса ({len(addresses)}/{database.MAX_ADDRESSES}):\n\n" + "\n".join(lines)
        )
    else:
        await update.message.reply_text("У вас пока нет адресов. Нажмите «➕ Добавить адрес».")

# Rate limiting
user_cooldowns = {}
CHECK_COOLDOWN = 300 

async def check_now(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    now = datetime.now().timestamp()
    if user_id in user_cooldowns:
        if now - user_cooldowns[user_id] < CHECK_COOLDOWN:
            rem = int(CHECK_COOLDOWN - (now - user_cooldowns[user_id]))
            await update.message.reply_text(f"Пожалуйста, подождите {rem} сек.")
            return
    user_cooldowns[user_id] = now
    await update.message.reply_text("Запускаю проверку обновлений...")
    await check_updates(context.application, target_chat_id=update.effective_chat.id, is_manual=True)

async def cmd_list_addresses(update: Update, context: ContextTypes.DEFAULT_TYPE):
    addresses = database.get_user_addresses(update.effective_chat.id)
    if addresses:
        lines = []
        for i, (aid, district, street) in enumerate(addresses):
            lines.append(f"{i+1}. [{district}] {street}")
        await update.message.reply_text(
            f"📋 Ваши адреса ({len(addresses)}/{database.MAX_ADDRESSES}):\n\n" + "\n".join(lines)
        )
    else:
        await update.message.reply_text("У вас пока нет адресов. Нажмите «➕ Добавить адрес».")

async def cmd_remove_address(update: Update, context: ContextTypes.DEFAULT_TYPE):
    addresses = database.get_user_addresses(update.effective_chat.id)
    if not addresses:
        await update.message.reply_text("У вас нет адресов для удаления.")
        return
    if not context.args:
        lines = []
        for i, (aid, district, street) in enumerate(addresses):
            lines.append(f"{i+1}. [{district}] {street}")
        await update.message.reply_text(
            "📋 Ваши адреса:\n\n" + "\n".join(lines) +
            "\n\nДля удаления: /remove <номер>"
        )
        return
    try:
        arg = context.args[0]
        if arg.isdigit() and len(arg) <= 3:
            idx = int(arg) - 1
            if 0 <= idx < len(addresses):
                aid = addresses[idx][0]
            else:
                await update.message.reply_text("⚠️ Неверный номер.")
                return
        else:
            aid = int(arg)
        if database.remove_address(update.effective_chat.id, aid):
            await update.message.reply_text("✅ Адрес удалён.")
        else:
            await update.message.reply_text("⚠️ Адрес не найден.")
    except (ValueError, IndexError):
        await update.message.reply_text("⚠️ Используйте: /remove <номер> или /remove <ID>")

async def start_remove(update: Update, context: ContextTypes.DEFAULT_TYPE):
    addresses = database.get_user_addresses(update.effective_chat.id)
    if not addresses:
        await update.message.reply_text("У вас нет адресов для удаления.")
        return
    keyboard = []
    for i, (aid, district, street) in enumerate(addresses):
        keyboard.append([InlineKeyboardButton(
            f"{i+1}. [{district}] {street}",
            callback_data=f"remove_{aid}"
        )])
    await update.message.reply_text(
        "Выберите адрес для удаления:",
        reply_markup=InlineKeyboardMarkup(keyboard)
    )

async def confirm_remove(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    aid = int(query.data.split("_")[1])
    if database.remove_address(query.message.chat_id, aid):
        await query.edit_message_text("✅ Адрес удалён.")
    else:
        await query.edit_message_text("⚠️ Адрес не найден.")

async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text
    if not text:
        return

    # Кнопки главного меню
    if text in ("🔍 Проверить сейчас", "➕ Добавить адрес", "➖ Удалить адрес", "📋 Мои адреса", "❓ Справка"):
        context.user_data.pop('support_mode', None)
        if text == "🔍 Проверить сейчас": await check_now(update, context)
        elif text == "➕ Добавить адрес": await start_setup(update, context)
        elif text == "➖ Удалить адрес": await start_remove(update, context)
        elif text == "📋 Мои адреса": await cmd_list_addresses(update, context)
        elif text == "❓ Справка": await start(update, context)
        return

    if text in ("📩 Поддержка", "поддержка", "тикет", "Поддержка", "Тикет"):
        await start_support(update, context)
        return

    if text in ("❌ Отмена", "/cancel"):
        context.user_data.pop('support_mode', None)
        await update.message.reply_text("Отменено.", reply_markup=get_main_keyboard())
        return

    # Принимаем любое сообщение от пользователя как обращение в поддержку
    await _save_and_forward_ticket(update, context, text)

def validate_address_input(text, field_name="Поле"):
    if not text or not text.strip():
        return False, f"{field_name} не может быть пустым. Попробуйте ещё раз."
    text = text.strip()
    if len(text) > 200:
        return False, f"{field_name} слишком длинное (макс. 200 символов). Попробуйте короче."
    if re.search(r'[a-zA-Z]', text):
        return False, f"{field_name} должно быть на русском языке без латинских букв. Попробуйте ещё раз."
    if re.search(r'[^\w\sа-яА-ЯёЁ0-9 ./,\-–()№"«»]', text):
        return False, f"{field_name} содержит недопустимые символы. Используйте только буквы, цифры и знаки препинания."
    if not re.match(r'^[а-яА-ЯёЁ0-9«"[({]', text):
        return False, f"{field_name} должно начинаться с буквы или цифры. Попробуйте ещё раз."
    return True, ""


def normalize_district(text):
    if not text: return ""
    text = text.upper().replace('Ё', 'Е')
    prefixes = ["Г.", "ПГТ", "ПОС.", "ПОСЕЛОК", "С.", "СЕЛО", "УЛУС", "РАЙОН", "Р-Н"]
    for p in prefixes: text = re.sub(rf'\b{re.escape(p)}\b', ' ', text)
    text = re.sub(r'[^А-Я0-9\s-]', '', text)
    return re.sub(r'\s+', ' ', text).strip()

def _expand_single_letter(token):
    return re.escape(token)

def build_street_pattern(core_name):
    tokens = re.split(r'([\s-])', core_name)
    pattern_parts = []
    for i, tok in enumerate(tokens):
        if i == 0 and tok == "":
            continue
        if tok in (" ", "-"):
            pattern_parts.append(r"-?\s*")
        else:
            pattern_parts.append(_expand_single_letter(tok))
    pattern = "".join(pattern_parts)
    return re.compile(r'(?:^|[\s,/])' + pattern + r'(?:\s|$|[^\wа-яё])', re.IGNORECASE)

_ADDR_REPLACE = {
    "переулок": "пер", "микрорайон": "мкр", "набережная": "наб",
    "товарищество": "ст", "километр": "км", "проспект": "пр",
    "просп": "пр", "пр-т": "пр", "пр": "пр",
    "бульвар": "б-р", "площадь": "пл", "проезд": "пр-д",
    "пр-д": "пр-д", "участок": "уч", "корпус": "корп", "улица": "ул",
    "шоссе": "ш", "тупик": "туп", "тракт": "тр",
    "бул": "б-р",
}

_ADDR_PATTERN = re.compile(
    r'\b(' + '|'.join(re.escape(k) for k in sorted(_ADDR_REPLACE, key=len, reverse=True)) + r')\b'
)

_HOUSE_RANGE_PATTERN = re.compile(
    r'(?<![\d/])(\d+)(?:\s*(?!км\b)[а-я]|\s*/\s*\d+[а-я]?)?\s*[-–]\s*(\d+)(?:\s*(?!км\b)[а-я]|\s*/\s*\d+[а-я]?)?(?![\d/])(?!\s*км\b)'
)


def normalize_address(text):
    if not text: return ""
    text = text.lower()
    text = text.replace('ё', 'е')
    text = re.sub(r'\s*(кв|квартира|подъезд|этаж)\s*\d+.*$', '', text)
    text = text.replace(".", " ").replace(",", " ")
    text = re.sub(r'\b(дом|д|уч|участка)\b', ' ', text)
    text = _ADDR_PATTERN.sub(lambda m: _ADDR_REPLACE[m.group(1)], text)
    text = re.sub(r'\bкорп\b', ' корп ', text)
    text = re.sub(r'[^а-я0-9\s\/\-–]', '', text)
    text = re.sub(r'(\d+)\s+([а-я])(?=[\s,;\-–/]|$)', r'\1\2', text)
    return re.sub(r'\s+', ' ', text).strip()

def parse_russian_date(date_str, ref_date=None):
    if not date_str: return None
    if not ref_date:
        ykt_tz = timezone(timedelta(hours=9))
        ref_date = datetime.now(ykt_tz)
    months = {
        'января': 1, 'февраля': 2, 'марта': 3, 'апреля': 4, 'мая': 5, 'июня': 6,
        'июля': 7, 'августа': 8, 'сентября': 9, 'октября': 10, 'ноября': 11, 'декабря': 12
    }
    try:
        match = re.search(r'(\d+)\s*([а-яА-Я]+)', date_str)
        if not match:
            range_match = re.search(r'(\d+)\s*[–-]\s*(\d+)\s+([а-яА-Я]+)', date_str)
            if range_match: day, month_name = int(range_match.group(2)), range_match.group(3).lower()
            else: return None
        else: day, month_name = int(match.group(1)), match.group(2).lower()
        month = months.get(month_name)
        if not month: return None
        year = ref_date.year + 1 if ref_date.month == 12 and month == 1 else ref_date.year
        return datetime(year, month, day).date()
    except: return None

def parse_user_address_v1(street):
    original_lower = street.lower()
    korpus_val = None
    mkr_val = None
    mkr_m = re.match(r'^(\d{3})\s*(?:мкр|микрорайон)?\b', original_lower)
    if mkr_m:
        mkr_val = mkr_m.group(1)
        after_mkr = original_lower[mkr_m.end():].strip()
        korpus_m = re.search(r'[кк]орп(?:ус)?\s*(\d+)', after_mkr)
        if korpus_m:
            korpus_val = korpus_m.group(1)
            after_korpus = (after_mkr[:korpus_m.start()] + ' ' + after_mkr[korpus_m.end():]).strip()
        else:
            korpus_m2 = re.search(r'\bк(\d+)', after_mkr)
            if korpus_m2:
                korpus_val = korpus_m2.group(1)
                after_korpus = (after_mkr[:korpus_m2.start()] + ' ' + after_mkr[korpus_m2.end():]).strip()
            else:
                after_korpus = after_mkr
        norm_rest = normalize_address(after_korpus) if after_korpus else ''
        norm = mkr_val + (' ' + norm_rest if norm_rest else '')
    else:
        korpus_m = re.search(r'(\d+(?:/\d+)?)\s+[кк]орп(?:ус)?\s*(\d+)', original_lower)
        if korpus_m:
            house_from_korpus = korpus_m.group(1)
            korpus_val = korpus_m.group(2)
            original_lower = original_lower[:korpus_m.start()] + ' ' + house_from_korpus + ' ' + original_lower[korpus_m.end():]
        else:
            korpus_m2 = re.search(r'(\d+(?:/\d+)?)\s+к(\d+)', original_lower)
            if korpus_m2:
                house_from_korpus = korpus_m2.group(1)
                korpus_val = korpus_m2.group(2)
                original_lower = original_lower[:korpus_m2.start()] + ' ' + house_from_korpus + ' ' + original_lower[korpus_m2.end():]
        norm = normalize_address(original_lower)
    result = {
        'street_name': norm,
        'km_value': None,
        'km_from': None,
        'km_to': None,
        'house_num': None,
        'main_house': None,
        'sub_house': None,
        'korpus': korpus_val,
        'mkr': mkr_val,
        'is_km_address': False,
    }
    km_range_match = re.search(r'(\d+)\s*-\s*(\d+)\s*км', norm)
    km_single_match = re.search(r'(\d+)\s*км', norm)
    has_tract = bool(re.search(r'\b(тр|ш|шоссе)\b', norm))
    if (km_range_match or km_single_match) and has_tract:
        result['is_km_address'] = True
        if km_range_match:
            result['km_from'] = int(km_range_match.group(1))
            result['km_to'] = int(km_range_match.group(2))
            km_str = km_range_match.group(0)
        else:
            result['km_value'] = int(km_single_match.group(1))
            km_str = km_single_match.group(0)
        km_pos = norm.find(km_str)
        after_km = norm[km_pos + len(km_str):].strip()
        before_km = norm[:km_pos].strip()
        result['street_name'] = before_km
        if after_km:
            house_match = re.match(r'^([\d/]+)', after_km)
            if house_match:
                result['house_num'] = house_match.group(1)
                parts = result['house_num'].split('/')
                result['main_house'] = int(parts[0])
                result['sub_house'] = parts[1] if len(parts) > 1 else None
    else:
        if mkr_val:
            rest = norm[len(mkr_val):].strip()
            house_match = re.search(r'^([\d/]+)', rest)
            if house_match:
                result['house_num'] = house_match.group(1)
                parts = result['house_num'].split('/')
                result['main_house'] = int(parts[0])
                result['sub_house'] = parts[1] if len(parts) > 1 else None
        else:
            house_match = re.search(r'(\d+[\w\/-]*)$', norm)
            if house_match:
                result['house_num'] = house_match.group(1).replace(" ", "")
                result['street_name'] = norm[:house_match.start()].strip()
                m = re.match(r'(\d+)(.*)', result['house_num'])
                if m:
                    result['main_house'] = int(m.group(1))
                    result['sub_house'] = m.group(2) or None
    core = re.sub(r'\b(пр-д|б-р|ул|пер|пр|ш|наб|пл|туп|тр|мкр|корп|снт|сот|днт|гсп|км)\b', '', result['street_name']).strip()
    if mkr_val:
        result['core_name'] = mkr_val
    elif core:
        result['core_name'] = core
    elif result['street_name'] and not result['street_name'].isdigit():
        result['core_name'] = result['street_name']
    else:
        result['core_name'] = None
    return result


def extract_street_houses(norm):
    tokens = norm.split()
    if not tokens:
        return '', ''
    house_start = len(tokens)
    for i, tok in enumerate(tokens):
        if re.match(r'^\d+[а-я]?[/–-]', tok):
            house_start = i
            break
        if re.match(r'^\d+[а-я]$', tok):
            if i == len(tokens) - 1 or re.match(r'^[\d/–-]+[а-я]?$', tokens[i + 1]):
                house_start = i
                break
        if re.match(r'^\d+$', tok):
            if i == len(tokens) - 1:
                house_start = i
                break
            next_tok = tokens[i + 1]
            if re.match(r'^[\d/–-]+[а-я]?$', next_tok):
                house_start = i
                break
    street_tokens = tokens[:house_start]
    house_tokens = tokens[house_start:]
    return ' '.join(street_tokens), ' '.join(house_tokens)


def split_schedule_addresses_v1(addr_string):
    norm = normalize_address(addr_string)
    norm = re.sub(r'(\d+)\s*[–-]\s*(?=\d)', r'\1-', norm)
    raw_parts = re.split(r',\s*(?=[А-Яа-яЁё])', addr_string)
    groups = []
    for part in raw_parts:
        part = part.strip().rstrip('.,')
        if not part:
            continue
        part_norm = normalize_address(part)
        part_norm = re.sub(r'(\d+)\s*[–-]\s*(?=\d)', r'\1-', part_norm)
        if not part_norm:
            continue
        street_name, houses = extract_street_houses(part_norm)
        km_range_m = re.search(r'(\d+)\s*[-–]\s*(\d+)\s*км', part_norm)
        km_single_m = re.search(r'(\d+)\s*км', part_norm)
        street_part = street_name
        km_value = None
        km_from = None
        km_to = None
        if km_range_m:
            km_from = int(km_range_m.group(1))
            km_to = int(km_range_m.group(2))
            street_part = street_name
        elif km_single_m:
            km_value = int(km_single_m.group(1))
            street_part = street_name
        houses_part = re.sub(r'\b\d+\s*(?:-\s*\d+)?\s*км\b', '', houses).strip()
        houses_part = re.sub(r'\b(пр-д|б-р|ул|пер|пр|ш|наб|пл|туп|тр|мкр|корп|снт|сот|днт|гсп|км)\b', '', houses_part).strip()
        groups.append({
            'raw_text': part.strip(),
            'street_norm': street_part,
            'km_value': km_value,
            'km_from': km_from,
            'km_to': km_to,
            'houses_part': houses_part,
            'full_norm': part_norm,
            'houses': houses,
        })
    if not groups:
        groups.append({
            'street_norm': norm,
            'km_value': None,
            'km_from': None,
            'km_to': None,
            'houses_part': '',
            'full_norm': norm,
            'houses': '',
        })
    return groups


def match_address_against_schedule_v1(ua, norm_user_district, s, addr_groups):
    if norm_user_district not in normalize_district(s['district']):
        return False
    if ua['core_name'] is None:
        return False
    street_pattern = build_street_pattern(ua['core_name'])
    for grp in addr_groups:
        if not street_pattern.search(grp['street_norm']):
            continue
        if ua['is_km_address']:
            grp_has_km = grp['km_value'] is not None or grp['km_from'] is not None
            if grp_has_km:
                km_match = False
                if grp['km_value'] is not None and ua['km_value'] is not None:
                    if grp['km_value'] == ua['km_value']:
                        km_match = True
                if not km_match and grp['km_from'] is not None and ua['km_value'] is not None:
                    if grp['km_from'] <= ua['km_value'] <= grp['km_to']:
                        km_match = True
                if km_match:
                    if ua['main_house'] is not None:
                        if re.search(r'\b' + re.escape(ua['house_num']) + r'\b', grp['houses']):
                            return True
                        elif not re.search(r'\b\d+\b', grp['houses_part']):
                            return True
                    else:
                        return True
            else:
                if "частич" in grp['full_norm'] or "полн" in grp['full_norm']:
                    return True
        else:
            match_house = ua['main_house']
            match_num = ua['house_num']
            if ua['mkr'] and ua['korpus'] and match_house is None:
                match_house = int(ua['korpus'])
                match_num = ua['korpus']
            if match_house is not None:
                house_direct = re.search(r'\b' + re.escape(match_num) + r'\b(?!/)', grp['houses'])
                if house_direct:
                    if ua['korpus'] is not None and not ua['mkr']:
                        korpus_pattern = re.escape(match_num) + r'\s*корп\s*' + re.escape(ua['korpus'])
                        if re.search(korpus_pattern, grp['houses']):
                            return True
                        elif not re.search(re.escape(match_num) + r'\s*корп', grp['houses']):
                            return True
                    else:
                        return True
                else:
                    range_matches = _HOUSE_RANGE_PATTERN.finditer(grp['houses'])
                    for rm in range_matches:
                        try:
                            lo, hi = int(rm.group(1)), int(rm.group(2))
                            if lo > hi:
                                lo, hi = hi, lo
                            if lo <= match_house <= hi:
                                return True
                        except Exception:
                            pass
                if ua['sub_house'] is None:
                    sub_match = re.search(r'\b' + str(match_house) + r'/\S+', grp['full_norm'])
                    if sub_match:
                        if ua['korpus'] is not None and not ua['mkr']:
                            korpus_after = re.search(r'\b' + str(match_house) + r'/\S+\s*корп\s*' + re.escape(ua['korpus']), grp['full_norm'])
                            if korpus_after:
                                return True
                            elif not re.search(r'\b' + str(match_house) + r'/\S+\s*корп', grp['full_norm']):
                                return True
                        else:
                            return True
                # Если для улицы в графике не указаны конкретные номера домов, уведомляем всех жителей улицы
                if not re.search(r'\d', grp['houses']):
                    return True
            else:
                return True
    return False


# ---------------------------------------------------------------------------
# Единый роутер парсера адресов (V2 по умолчанию, V1 сохранен для обратной совместимости)
# ---------------------------------------------------------------------------
import address_parser_v2 as parser_v2

ADDRESS_PARSER_MODE = os.getenv("ADDRESS_PARSER_MODE", "v2").lower()


def parse_user_address(street):
    if ADDRESS_PARSER_MODE == "v1":
        return parse_user_address_v1(street)
    ua_v2 = parser_v2.parse_user_address(street)
    return ua_v2.to_legacy_dict()


def split_schedule_addresses(addr_string):
    if ADDRESS_PARSER_MODE == "v1":
        return split_schedule_addresses_v1(addr_string)
    return parser_v2.split_schedule_addresses(addr_string)


def match_address_against_schedule(ua, norm_user_district, s, addr_groups):
    if ADDRESS_PARSER_MODE == "v1":
        return match_address_against_schedule_v1(ua, norm_user_district, s, addr_groups)
    matched = parser_v2.match_address_against_schedule(ua, norm_user_district, s, addr_groups)
    if ADDRESS_PARSER_MODE == "shadow":
        legacy_matched = match_address_against_schedule_v1(ua, norm_user_district, s, addr_groups)
        if matched != legacy_matched:
            logging.info(
                f"[PARSER_DIFF] V1={legacy_matched} vs V2={matched} | "
                f"User='{ua.get('street_name')}' in '{s.get('addresses', '')[:50]}...'"
            )
        return legacy_matched
    return matched


def get_matched_address_snippet(ua, norm_user_district, s, addr_groups):
    """
    Возвращает компактную строку только с теми адресами/домами из графика,
    которые непосредственно относятся к пользователю (отсекая посторонние улицы).
    """
    matched_snippets = []

    # Режим V2 (основной)
    if ADDRESS_PARSER_MODE != "v1":
        groups_v2 = addr_groups if (addr_groups and isinstance(addr_groups[0], parser_v2.ScheduleAddressGroup)) else parser_v2.split_schedule_addresses_v2(s.get('addresses', ''))
        dummy = {'district': s.get('district', ''), 'addresses': s.get('addresses', '')}
        for grp in groups_v2:
            res = parser_v2.match_address_detailed(ua, norm_user_district, dummy, [grp])
            if res.matched:
                snippet = getattr(grp, 'raw_text', '') or grp.full_norm or grp.street_norm
                if snippet and snippet not in matched_snippets:
                    matched_snippets.append(snippet.strip().rstrip('.,;'))
        if matched_snippets:
            return ", ".join(matched_snippets)
        if not match_address_against_schedule(ua, norm_user_district, s, addr_groups):
            return None

    # Режим V1
    if match_address_against_schedule(ua, norm_user_district, s, addr_groups):
        if ua.get('core_name'):
            st_pat = build_street_pattern(ua['core_name'])
            for grp in addr_groups:
                if isinstance(grp, dict) and st_pat.search(grp.get('street_norm', '')):
                    snippet = grp.get('raw_text') or grp.get('full_norm') or grp.get('street_norm')
                    if snippet and snippet not in matched_snippets:
                        matched_snippets.append(snippet.strip().rstrip('.,;'))
        if matched_snippets:
            return ", ".join(matched_snippets)
        return s.get('addresses', '')[:150]

    return None


async def safe_send_message(bot, chat_id, text, parse_mode='Markdown'):
    """Отправляет сообщение с безопасным фоллбэком на plain-text при ошибке разметки Telegram."""
    try:
        return await bot.send_message(chat_id=chat_id, text=text, parse_mode=parse_mode)
    except Exception as e:
        err = str(e).lower()
        if "can't parse entities" in err or "entity" in err or "markdown" in err:
            clean_text = text.replace('*', '').replace('_', '').replace('`', '')
            return await bot.send_message(chat_id=chat_id, text=clean_text)
        raise


async def check_updates(application, target_chat_id=None, force_date=None, is_manual=False, schedules=None):
    logging.info(f"Checking updates (force_date={force_date}, is_manual={is_manual})...")
    if schedules is None:
        schedules = await asyncio.to_thread(scraper.get_all_recent_schedules)

    ykt_tz = timezone(timedelta(hours=9))
    now_ykt = datetime.now(ykt_tz)
    today = now_ykt.date()

    # Для фоновых проверок (не ручной запрос): если force_date не задан явно,
    # вычисляем целевую дату: утром — сегодня, вечером — завтра
    if not is_manual and force_date is None:
        force_date = get_scheduled_check_date(now_ykt)

    if target_chat_id:
        all_addresses = [(target_chat_id, aid, dist, street) for aid, dist, street in database.get_user_addresses(target_chat_id)]
    else:
        all_addresses = database.get_all_addresses()

    from collections import defaultdict
    user_addresses = defaultdict(list)
    for chat_id, aid, dist, street in all_addresses:
        user_addresses[chat_id].append((aid, dist, street))

    # Сбор дат расписания и подсчёт записей для отчёта
    matched_dates = set()
    schedules_on_date = 0
    for s in schedules:
        s_date = parse_russian_date(s['date'], ref_date=now_ykt)
        if not s_date:
            continue
        if force_date:
            if s_date == force_date:
                schedules_on_date += 1
                matched_dates.add(s_date)
        else:
            if s_date >= today:
                schedules_on_date += 1
                matched_dates.add(s_date)

    if force_date:
        date_str = force_date.strftime("%d.%m.%Y")
    elif matched_dates:
        sorted_dates = sorted(matched_dates)
        if len(sorted_dates) > 3:
            date_str = f"с {sorted_dates[0].strftime('%d.%m.%Y')} по {sorted_dates[-1].strftime('%d.%m.%Y')} ({len(sorted_dates)} дат)"
        else:
            date_str = ", ".join(d.strftime("%d.%m.%Y") for d in sorted_dates)
    else:
        date_str = today.strftime("%d.%m.%Y")

    total_matches_count = 0
    users_notified_count = 0
    user_matches_count = 0
    site_down = not scraper.is_site_online()

    if target_chat_id and not schedules:
        if site_down:
            msg = (
                "⚠️ *Официальный сайт ПАО «Якутскэнерго» (yakutskenergo.ru) сейчас недоступен.*\n\n"
                "Сервер энергокомпании не отвечает на запросы (технические неполадки на стороне Якутскэнерго). "
                "К сожалению, получить свежие графики отключений на данный момент невозможно.\n\n"
                "Пожалуйста, повторите попытку позже."
            )
        else:
            msg = "ℹ️ В настоящее время опубликованных графиков плановых работ не найдено."
        try:
            await safe_send_message(application.bot, chat_id=target_chat_id, text=msg, parse_mode='Markdown')
        except Exception as e:
            logging.error(f"Error sending no schedules message to {target_chat_id}: {e}")
        return {
            "date_str": date_str,
            "total_schedules": 0,
            "target_date_schedules": 0,
            "total_matches": 0,
            "users_notified": 0,
            "user_matches_found": 0,
        }

    if target_chat_id and not user_addresses:
        try:
            await safe_send_message(
                application.bot,
                chat_id=target_chat_id,
                text="У вас пока нет сохранённых адресов. Нажмите «➕ Добавить адрес»."
            )
        except Exception as e:
            logging.error(f"Error sending empty addresses message to {target_chat_id}: {e}")
        return {
            "date_str": date_str,
            "total_schedules": len(schedules),
            "target_date_schedules": schedules_on_date,
            "total_matches": 0,
            "users_notified": 0,
            "user_matches_found": 0,
        }

    for chat_id, addresses in user_addresses.items():
        if database.is_blocked(chat_id):
            continue
        all_matches = []

        for s in schedules:
            s_date = parse_russian_date(s['date'], ref_date=now_ykt)
            if not s_date:
                continue
            if force_date:
                if s_date != force_date:
                    continue
            else:
                if s_date < today:
                    continue

            addr_groups = split_schedule_addresses(s['addresses'])

            for aid, district, street in addresses:
                try:
                    ua = parse_user_address(street)
                except Exception as e:
                    logging.error(f"Failed to parse address '{street}' (chat_id={chat_id}): {e}")
                    continue
                norm_user_district = normalize_district(district)
                matched_snippet = get_matched_address_snippet(ua, norm_user_district, s, addr_groups)
                if matched_snippet:
                    s_hash = hashlib.md5(f"{s['date']}{s['time']}{s['addresses']}{s['reason']}".encode()).hexdigest()
                    if is_manual:
                        all_matches.append((s, street, aid, s_hash, matched_snippet))
                    elif not database.is_notified(chat_id, aid, s_hash):
                        all_matches.append((s, street, aid, s_hash, matched_snippet))

        if all_matches:
            total_matches_count += len(all_matches)
            if target_chat_id:
                user_matches_count = len(all_matches)

            # Группируем записи по адресу и дедуплицируем
            from collections import defaultdict
            by_address = defaultdict(list)
            for m, street, aid, s_hash, matched_snippet in all_matches:
                by_address[street].append((m, aid, s_hash, matched_snippet))

            seen_hashes = set()
            unique_entries = []
            for street, entries in by_address.items():
                for m, aid, s_hash, matched_snippet in entries:
                    if (aid, s_hash) in seen_hashes:
                        continue
                    seen_hashes.add((aid, s_hash))
                    unique_entries.append((street, m, aid, s_hash, matched_snippet))

            # Сортируем записи хронологически: по дате, времени и названию улицы
            def _entry_sort_key(item):
                st, m, _, _, _ = item
                parsed_dt = parse_russian_date(m.get('date', ''), ref_date=now_ykt) or date.max
                time_str = m.get('time', '')
                return (parsed_dt, time_str, st)

            unique_entries.sort(key=_entry_sort_key)

            # Формируем безопасные чанки до 3600 символов (лимит Telegram 4096)
            chunks = []
            site_banner = "⚠️ *Официальный сайт «Якутскэнерго» временно недоступен.*\nℹ️ _Списки проверены по последней сохранённой копии графиков._\n\n" if site_down else ""
            current_header = f"{site_banner}⚠️ *Внимание! Обнаружены плановые работы:*\n📅 *Проверены списки за:* {date_str}\n\n"
            current_text = current_header
            current_items = []

            for street, m, aid, s_hash, matched_snippet in unique_entries:
                entry_text = f"📅 Дата: {m['date']}\n🕒 Время: {m['time']}\n🛠 Причина: {m['reason']}"
                block = f"📍 *Адрес:* {street}\n{entry_text}\n\n"

                if len(current_text) + len(block) > 3600:
                    if current_items:
                        chunks.append((current_text, current_items))
                    current_text = f"⚠️ *Продолжение списка плановых работ:*\n\n" + block
                    current_items = [(aid, s_hash, entry_text)]
                else:
                    current_text += block
                    current_items.append((aid, s_hash, entry_text))

            if current_items:
                chunks.append((current_text, current_items))

            sent_any = False
            for chunk_text, items in chunks:
                try:
                    await safe_send_message(application.bot, chat_id=chat_id, text=chunk_text, parse_mode='Markdown')
                    sent_any = True
                    if not is_manual:
                        for aid, s_hash, entry_text in items:
                            database.mark_as_notified(chat_id, aid, s_hash, message_text=entry_text)
                except Exception as e:
                    err = str(e).lower()
                    if "blocked" in err or "deactivated" in err:
                        try:
                            database.set_blocked(chat_id)
                        except Exception:
                            pass
                    logging.error(f"Error sending message chunk to {chat_id}: {e}")

            if sent_any:
                users_notified_count += 1

            matched_aids = {aid for _, _, aid, _, _ in all_matches}
            if is_manual:
                for aid, district, street in addresses:
                    database.log_request(chat_id, f"Улица: {street}", aid in matched_aids)
        elif target_chat_id:
            site_notice = (
                "\n\n⚠️ _Обратите внимание: официальный сайт «Якутскэнерго» (yakutskenergo.ru) сейчас недоступен. "
                "Проверка проведена по сохранённой копии графиков._"
                if site_down else ""
            )
            try:
                await safe_send_message(
                    application.bot,
                    chat_id=chat_id,
                    text=f"✅ *Проверка проведена без ошибок.*\n\n"
                         f"📅 Проверены списки за: *{date_str}*\n"
                         f"🔍 Совпадений по вашим адресам не найдено.{site_notice}",
                    parse_mode='Markdown'
                )
            except Exception as e:
                err = str(e).lower()
                if "blocked" in err or "deactivated" in err:
                    try:
                        database.set_blocked(chat_id)
                    except Exception:
                        pass
                logging.error(f"Error sending to {chat_id}: {e}")
            if is_manual:
                for aid, district, street in addresses:
                    database.log_request(chat_id, f"Улица: {street}", False)

    return {
        "date_str": date_str,
        "total_schedules": len(schedules),
        "target_date_schedules": schedules_on_date,
        "total_matches": total_matches_count,
        "users_notified": users_notified_count,
        "user_matches_found": user_matches_count,
    }


async def notify_admin_check_result(application, check_date, stats):
    if not ADMIN_TG_ID:
        return
    try:
        admin_id = int(ADMIN_TG_ID)
        date_str = check_date.strftime("%d.%m.%Y") if isinstance(check_date, (date, datetime)) else str(check_date)

        target_schedules = stats.get("target_date_schedules", 0) if stats else 0
        total_schedules = stats.get("total_schedules", 0) if stats else 0
        total_matches = stats.get("total_matches", 0) if stats else 0
        users_notified = stats.get("users_notified", 0) if stats else 0

        if total_matches > 0:
            matches_text = f"найдено: *{total_matches}* (уведомлено пользователей: *{users_notified}*)"
        else:
            matches_text = "совпадений не найдено"

        text = (
            f"✅ *Плановая проверка Якутскэнерго*\n\n"
            f"Проверка проведена без ошибок.\n"
            f"📅 Проверены списки за: *{date_str}*\n"
            f"📋 Записей в графике на дату: *{target_schedules}* (всего спарсено: {total_schedules})\n"
            f"🔍 Совпадений по адресам: {matches_text}"
        )
        await safe_send_message(application.bot, chat_id=admin_id, text=text, parse_mode='Markdown')
    except Exception as e:
        logging.error(f"Failed to send admin check notification: {e}")


async def notify_admin_check_error(application, check_date, error_exc):
    if not ADMIN_TG_ID:
        return
    try:
        admin_id = int(ADMIN_TG_ID)
        date_str = check_date.strftime("%d.%m.%Y") if isinstance(check_date, (date, datetime)) else str(check_date)
        text = (
            f"❌ *Ошибка при плановой проверке Якутскэнерго*\n\n"
            f"📅 Проверялась дата: *{date_str}*\n"
            f"⚠️ Ошибка: `{str(error_exc)[:300]}`"
        )
        await safe_send_message(application.bot, chat_id=admin_id, text=text, parse_mode='Markdown')
    except Exception as e:
        logging.error(f"Failed to send admin error notification: {e}")


async def global_error_handler(update, context):
    """Logs unhandled errors and network timeouts gracefully."""
    logging.error(f"Global telegram update error: {context.error}", exc_info=context.error)


# Расписание Smart Polling (часы и минуты по времени Якутска, UTC+9):
# 07:00 - 11:00: каждые 30 минут (утреннее окно перед началом работ)
# 11:00 - 15:00: тихий час без проверок (пауза до 15:00)
# 15:00 - 21:00: каждый час (вечернее окно публикаций графиков на завтра)
# 21:00 - 07:00: ночной режим без проверок (пауза до 07:00 следующего дня)
SCHEDULE_SLOTS = [
    (7, 0), (7, 30),
    (8, 0), (8, 30),
    (9, 0), (9, 30),
    (10, 0), (10, 30),
    (11, 0),
    # 11:00 - 15:00: пауза (тихий час)
    (15, 0),
    (16, 0),
    (17, 0),
    (18, 0),
    (19, 0),
    (20, 0),
    (21, 0),
    # 21:00 - 07:00: ночная пауза
]


def get_next_schedule_time(now_ykt: datetime) -> datetime:
    """Вычисляет точное время следующего слота Smart Polling по времени Якутска."""
    today = now_ykt.date()
    for h, m in SCHEDULE_SLOTS:
        slot_dt = now_ykt.replace(hour=h, minute=m, second=0, microsecond=0)
        if slot_dt > now_ykt + timedelta(seconds=2):
            return slot_dt
    tomorrow = today + timedelta(days=1)
    first_h, first_m = SCHEDULE_SLOTS[0]
    return now_ykt.replace(
        year=tomorrow.year, month=tomorrow.month, day=tomorrow.day,
        hour=first_h, minute=first_m, second=0, microsecond=0
    )


def is_in_active_window(now_ykt: datetime) -> bool:
    """Проверяет, попадает ли текущее время в активные окна проверок."""
    t = now_ykt.time()
    t_0700 = time(7, 0)
    t_1100 = time(11, 0)
    t_1500 = time(15, 0)
    t_2100 = time(21, 0)
    return (t_0700 <= t <= t_1100) or (t_1500 <= t <= t_2100)


def get_scheduled_check_date(now_ykt: datetime) -> date:
    """Определяет целевую дату для фоновой проверки по времени Якутска (UTC+9):
    - Утром (до 13:00 YKT, слоты 07:00-11:00): только текущий день (сегодня).
    - Днём и вечером (с 13:00 YKT, слоты 15:00-21:00): завтрашний день (завтра).
    """
    if now_ykt.hour < 13:
        return now_ykt.date()
    return now_ykt.date() + timedelta(days=1)


scheduler_job = None

async def scheduler_task(application):
    ykt_tz = timezone(timedelta(hours=9))
    logging.info("Starting Smart Polling scheduler (07:00-11:00 /30m, 11:00-15:00 pause, 15:00-21:00 /1h)...")

    # Первичная проверка при старте бота, если бот запущен в активное рабочее окно
    now_ykt = datetime.now(ykt_tz)
    if is_in_active_window(now_ykt):
        target_date = get_scheduled_check_date(now_ykt)
        logging.info(f"Startup within active window: checking news feed for target_date={target_date}...")
        try:
            has_new, fresh_schedules = await asyncio.to_thread(scraper.check_for_new_schedules)
            schedules_to_check = fresh_schedules or scraper.get_all_recent_schedules()
            if schedules_to_check:
                logging.info(f"Startup check: running matcher for {target_date} ({len(schedules_to_check)} items in cache/fresh)...")
                stats = await check_updates(application, force_date=target_date, schedules=schedules_to_check)
                if stats and stats.get("users_notified", 0) > 0:
                    await notify_admin_check_result(application, stats.get("date_str", str(target_date)), stats)
            else:
                logging.info("Startup check: no schedules found in cache or on site.")
        except Exception as e:
            logging.error(f"Initial scheduler check failed: {e}", exc_info=True)
            await notify_admin_check_error(application, target_date, e)

    try:
        while True:
            now_ykt = datetime.now(ykt_tz)
            next_run = get_next_schedule_time(now_ykt)
            wait_seconds = max((next_run - now_ykt).total_seconds(), 5.0)

            logging.info(
                f"Smart Polling: next check scheduled at {next_run.strftime('%Y-%m-%d %H:%M')} YKT "
                f"(wait {int(wait_seconds)}s / {wait_seconds / 60:.1f}m)"
            )
            await asyncio.sleep(wait_seconds)

            check_time_ykt = datetime.now(ykt_tz)
            target_date = get_scheduled_check_date(check_time_ykt)
            logging.info(f"Smart Polling check starting at {check_time_ykt.strftime('%H:%M:%S')} YKT for target_date={target_date}...")
            try:
                # 1. Быстрый опрос страницы новостей: есть ли новая публикация?
                has_new, fresh_schedules = await asyncio.to_thread(scraper.check_for_new_schedules)
                schedules_to_check = fresh_schedules or scraper.get_all_recent_schedules()

                # 2. Запускаем сверку по адресам на целевую дату (утро: сегодня, вечер: завтра)
                stats = await check_updates(application, force_date=target_date, schedules=schedules_to_check)
                users_notified = stats.get("users_notified", 0) if stats else 0
                total_matches = stats.get("total_matches", 0) if stats else 0

                logging.info(
                    f"Smart Polling check finished for {target_date}: matches={total_matches}, users_notified={users_notified}, has_new={has_new}"
                )

                # Уведомляем админа только если были реально отправлены уведомления пользователям
                if users_notified > 0:
                    check_date_label = stats.get("date_str") or target_date.strftime("%d.%m.%Y")
                    await notify_admin_check_result(application, check_date_label, stats)
            except Exception as e:
                logging.error(f"Smart Polling check failed: {e}", exc_info=True)
                await notify_admin_check_error(application, target_date, e)

            # Небольшая пауза для гарантированного перехода границы секунды
            await asyncio.sleep(5)
    except asyncio.CancelledError:
        logging.info("Scheduler task cancelled cleanly for shutdown.")
        raise

async def post_init(application):
    try:
        deleted = database.cleanup_old_notifications(days=60)
        if deleted > 0:
            logging.info(f"Cleaned up {deleted} old sent notifications (older than 60 days).")
    except Exception as e:
        logging.warning(f"Could not cleanup old notifications: {e}")

    global scheduler_job
    scheduler_job = asyncio.create_task(scheduler_task(application))
    await application.bot.set_my_commands([
        ("start", "Меню"),
        ("add", "Добавить адрес"),
        ("remove", "Удалить адрес"),
        ("list", "Мои адреса"),
        ("check", "Проверить сейчас"),
        ("ticket", "Написать тикет / поддержка"),
    ])
    try:
        await application.bot.set_my_description(
            "💡 Бот для отслеживания плановых отключений электроэнергии по данным ПАО «Якутскэнерго» в г. Якутске и улусах Якутии.\n\n"
            "📌 Возможности:\n"
            "• Добавление до 5 адресов для мониторинга\n"
            "• Автоматические уведомления накануне и в день отключения\n"
            "• Ручная проверка отключений по кнопке\n\n"
            "Нажмите «Начать» (Start) для запуска!"
        )
        await application.bot.set_my_short_description(
            "Уведомления о плановых отключениях электроэнергии в Якутске и районах Якутии (Якутскэнерго)."
        )
    except Exception as e:
        logging.warning(f"Failed to set bot descriptions: {e}")

async def post_shutdown(application):
    global scheduler_job
    if scheduler_job and not scheduler_job.done():
        logging.info("Cancelling scheduler task on shutdown...")
        scheduler_job.cancel()
        try:
            await scheduler_job
        except asyncio.CancelledError:
            pass
        logging.info("Scheduler task stopped cleanly.")

if __name__ == '__main__':
    database.init_db()
    application = (
        ApplicationBuilder()
        .token(TOKEN)
        .post_init(post_init)
        .post_shutdown(post_shutdown)
        .build()
    )
    application.add_error_handler(global_error_handler)
    conv_handler = ConversationHandler(
        entry_points=[MessageHandler(filters.Regex('➕ Добавить адрес'), start_setup)],
        states={
            SET_STREET: [MessageHandler(filters.TEXT & ~filters.COMMAND, process_street_first)],
            CONFIRM_YAKUTSK: [CallbackQueryHandler(confirm_yakutsk)],
            SET_DISTRICT: [MessageHandler(filters.TEXT & ~filters.COMMAND, process_district_after)],
        },
        fallbacks=[CommandHandler('cancel', cancel)],
    )

    application.add_handler(CommandHandler('start', start))
    application.add_handler(CommandHandler('menu', start))
    application.add_handler(CommandHandler('status', cmd_list_addresses))
    application.add_handler(CommandHandler('list', cmd_list_addresses))
    application.add_handler(CommandHandler('add', start_setup))
    application.add_handler(CommandHandler('remove', cmd_remove_address))
    application.add_handler(CommandHandler('check', check_now))
    application.add_handler(CommandHandler(['ticket', 'support'], cmd_ticket))
    application.add_handler(CallbackQueryHandler(confirm_remove, pattern=r'^remove_'))
    application.add_handler(conv_handler)
    application.add_handler(MessageHandler(
        filters.Chat(int(ADMIN_TG_ID)) & filters.REPLY & filters.TEXT & ~filters.COMMAND,
        admin_reply
    ))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))
    
    application.run_polling()
