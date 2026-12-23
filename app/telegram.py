"""Уведомления через Telegram Bot API (httpx).

Три адресата:
- мастер  (TELEGRAM_CHAT_ID / настройка в админке) — новые записи, отмены,
  сводка дня, напоминания «скоро запись»;
- клиент  (привязка через Mini App или /start боту с кодом записи) —
  подтверждение, напоминание, отмена;
- вебхук  (ответы на /start) — см. main.py: обработчик вебхука.

Токен бота и ID чата берутся из настроек (env или БД — см. settings_store).
"""
import json
import logging
import time
from pathlib import Path

import httpx

from . import scheduling as sch
from . import settings_store
from .models import Booking

logger = logging.getLogger("shax.telegram")

_BASE = "https://api.telegram.org"
_bot_username_cache: dict[str, tuple[str, float]] = {}  # token -> (username, ts)

# Карточка барбершопа для приветствия бота (синхронизирована с сайтом)
SHOP = {
    "name": "У Шаха",
    "tagline": "Стрижки с характером.",
    "city": "Москва",
    "address": "ул. Михайлова, 39",
    "hours": "11:00–20:30",
    "phone": "+7 925 038-75-74",
    "map_url": "https://yandex.ru/maps/?text=%D0%9C%D0%BE%D1%81%D0%BA%D0%B2%D0%B0%2C%20%D1%83%D0%BB%D0%B8%D1%86%D0%B0%20%D0%9C%D0%B8%D1%85%D0%B0%D0%B9%D0%BB%D0%BE%D0%B2%D0%B0%2C%2039",
    "photo_path": "/static/img/master-shah.jpg",
}


def _token() -> str:
    return settings_store.get_telegram_token()


def _build_keyboard(buttons: list[list[dict]] | None) -> list[list[dict]]:
    """Inline-клавиатура из наших кнопок. Кнопка Mini App — флаг web_app:
    {"text": "Открыть", "url": "https://...", "web_app": True}
    (web_app-кнопки работают только в личных чатах)."""
    kb: list[list[dict]] = []
    for row in buttons or []:
        kb_row = []
        for b in row:
            btn = dict(b)
            if btn.pop("web_app", False):
                kb_row.append({"text": btn["text"], "web_app": {"url": btn["url"]}})
            else:
                kb_row.append(btn)
        kb.append(kb_row)
    return kb


def reply_markup(rows: list[list[dict]] | None) -> dict | None:
    """Reply-клавиатура (кнопки под полем ввода) из наших строк кнопок."""
    if not rows:
        return None
    return {
        "keyboard": rows,
        "resize_keyboard": True,
        "is_persistent": True,
        "input_field_placeholder": "Выберите действие",
    }


def _markup(buttons: list[list[dict]] | None, reply_kb: list[list[dict]] | None) -> dict | None:
    """Итоговый reply_markup: reply-клавиатура приоритетнее inline-кнопок."""
    if reply_kb:
        return reply_markup(reply_kb)
    kb = _build_keyboard(buttons)
    return {"inline_keyboard": kb} if kb else None


def _api_call(method: str, payload: dict) -> bool:
    """POST в Bot API; True при 200. Ошибки логируются, не бросаются."""
    token = _token()
    if not token:
        return False
    try:
        resp = httpx.post(f"{_BASE}/bot{token}/{method}", json=payload, timeout=15)
        if resp.status_code != 200:
            logger.warning("%s ответил %s: %s", method, resp.status_code, resp.text[:200])
            return False
        return True
    except Exception as exc:
        logger.warning("%s не удался: %s", method, exc)
        return False


def send_message(
    chat_id: str | int,
    text: str,
    buttons: list[dict] | None = None,
    reply_kb: list[list[dict]] | None = None,
) -> bool:
    """Отправка сообщения в произвольный чат. buttons — inline-клавиатура
    (формат см. _build_keyboard), reply_kb — постоянные кнопки под полем
    ввода (reply-клавиатура); если заданы оба, приоритет у reply_kb."""
    token = _token()
    if not token or not chat_id:
        return False
    payload: dict = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    markup = _markup(buttons, reply_kb)
    if markup:
        payload["reply_markup"] = markup
    try:
        resp = httpx.post(f"{_BASE}/bot{token}/sendMessage", json=payload, timeout=10)
        if resp.status_code != 200:
            logger.warning("sendMessage(%s) ответил %s: %s", chat_id, resp.status_code, resp.text[:200])
            return False
        return True
    except Exception as exc:  # сеть/таймаут не должны ломать запись
        logger.warning("Не удалось отправить Telegram-сообщение: %s", exc)
        return False


def send_photo(
    chat_id: str | int,
    photo_url: str,
    caption: str,
    buttons: list[dict] | None = None,
    reply_kb: list[list[dict]] | None = None,
) -> bool:
    """Фото по HTTPS-ссылке: Telegram сам скачивает её со своего ДЦ.
    Не работает, когда ДЦ Telegram не достукиваются до нашего сервера
    (как с вебхуками) — тогда используйте send_photo_file."""
    token = _token()
    if not token or not chat_id:
        return False
    payload: dict = {
        "chat_id": chat_id,
        "photo": photo_url,
        "caption": caption[:1024],
        "parse_mode": "HTML",
    }
    markup = _markup(buttons, reply_kb)
    if markup:
        payload["reply_markup"] = markup
    return _api_call("sendPhoto", payload)


def send_photo_file(
    chat_id: str | int,
    file_path,
    caption: str,
    buttons: list[dict] | None = None,
    reply_kb: list[list[dict]] | None = None,
) -> bool:
    """Фото-файлом (multipart): работает всегда, где исходящий HTTPS до
    api.telegram.org жив — Telegram'у не нужно тянуть картинку с нас.
    file_path — путь к JPEG на диске."""
    token = _token()
    if not token or not chat_id:
        return False
    data = {"chat_id": str(chat_id), "caption": caption[:1024], "parse_mode": "HTML"}
    markup = _markup(buttons, reply_kb)
    if markup:
        data["reply_markup"] = json.dumps(markup)
    try:
        with open(file_path, "rb") as fh:
            files = {"photo": ("master.jpg", fh, "image/jpeg")}
            resp = httpx.post(f"{_BASE}/bot{token}/sendPhoto", data=data, files=files, timeout=30)
        if resp.status_code != 200:
            logger.warning("sendPhoto(файл) ответил %s: %s", resp.status_code, resp.text[:200])
            return False
        return True
    except Exception as exc:
        logger.warning("Не удалось отправить фото файлом: %s", exc)
        return False


def get_bot_username() -> str:
    """Юзернейм бота (без @) с кэшем на 10 минут; '' если не настроен."""
    token = _token()
    if not token:
        return ""
    cached = _bot_username_cache.get(token)
    if cached and time.time() - cached[1] < 600:
        return cached[0]
    try:
        resp = httpx.get(f"{_BASE}/bot{token}/getMe", timeout=10)
        data = resp.json()
        username = (data.get("result") or {}).get("username") or ""
        if username:
            _bot_username_cache[token] = (username, time.time())
        return username
    except Exception as exc:
        logger.warning("getMe не удался: %s", exc)
        return ""


def check_token(token: str) -> dict:
    """Проверка токена бота (для админки). Возвращает {ok, username, error}."""
    try:
        resp = httpx.get(f"{_BASE}/bot{token}/getMe", timeout=10)
        data = resp.json()
        if resp.status_code == 200 and data.get("ok"):
            return {"ok": True, "username": (data.get("result") or {}).get("username", ""), "error": ""}
        return {"ok": False, "username": "", "error": (data.get("description") or "неверный токен")[:200]}
    except Exception as exc:
        return {"ok": False, "username": "", "error": str(exc)[:200]}


# ----------------------------------------------------------------------------
# Встроенные команды и кнопка меню (setMyCommands / setChatMenuButton)
# ----------------------------------------------------------------------------

CLIENT_COMMANDS = [
    {"command": "start", "description": "меню бота"},
    {"command": "book", "description": "записаться"},
    {"command": "status", "description": "мои записи"},
    {"command": "help", "description": "что умеет бот"},
    {"command": "stop", "description": "отключить напоминания"},
]

MASTER_COMMANDS = [
    {"command": "day", "description": "расписание (Mini App)"},
    {"command": "start", "description": "меню бота"},
    {"command": "link", "description": "привязка чата кодом из CRM"},
]


def set_bot_ui() -> dict:
    """Зарегистрировать встроенные команды и кнопку меню бота.

    - всем: команды /start /help /stop + кнопка меню «Записаться» (Mini App);
    - чату мастера: команды /day /start /link + кнопка меню «Расписание».

    Идемпотентно: вызывается при старте, после сохранения настроек и после
    /link. Возвращает {метод: ok} для показа результата в админке.
    """
    result: dict = {}
    if not _token():
        return result
    base = settings_store.get_public_base_url()

    result["команды"] = _api_call("setMyCommands", {"commands": CLIENT_COMMANDS})
    result["описание бота"] = _api_call(
        "setMyDescription",
        {"description": (
            f"Барбершоп «{SHOP['name']}» — {SHOP['city']}, {SHOP['address']}. "
            "Онлайн-запись и напоминания о визите. Нажмите «Записаться» в меню."
        )},
    )
    result["краткое описание"] = _api_call(
        "setMyShortDescription",
        {"short_description": f"Онлайн-запись в барбершоп «{SHOP['name']}» и напоминания"},
    )
    if base:
        result["кнопка «Записаться»"] = _api_call(
            "setChatMenuButton",
            {"menu_button": {"type": "web_app", "text": "Записаться", "web_app": {"url": f"{base}/widget"}}},
        )

    master_chat = settings_store.get_telegram_chat_id()
    if master_chat:
        result["команды мастера"] = _api_call(
            "setMyCommands",
            {"commands": MASTER_COMMANDS, "scope": {"type": "chat", "chat_id": master_chat}},
        )
        if base and str(master_chat).lstrip("-").isdigit() and int(master_chat) > 0:
            result["кнопка «Расписание»"] = _api_call(
                "setChatMenuButton",
                {
                    "chat_id": master_chat,
                    "menu_button": {
                        "type": "web_app",
                        "text": "Расписание",
                        "web_app": {"url": f"{base}/admin/mini"},
                    },
                },
            )
    ok = all(result.values()) if result else False
    logger.info("Меню бота обновлено: %s", result)
    return {"ok": ok, "parts": result}


# ----------------------------------------------------------------------------
# Постоянная клавиатура (кнопки под полем ввода) и короткие тексты бота
# ----------------------------------------------------------------------------

KB_BOOK = "📅 Записаться"
KB_STATUS = "📋 Мои записи"
KB_PRICES = "💈 Прайс"
KB_ADDRESS = "📍 Адрес"
KB_DAY = "📅 Расписание"
KB_SUMMARY = "📋 Сводка дня"


def client_reply_kb() -> list[list[dict]]:
    """Кнопки клиента: запись, мои записи, прайс, адрес."""
    return [
        [{"text": KB_BOOK}, {"text": KB_STATUS}],
        [{"text": KB_PRICES}, {"text": KB_ADDRESS}],
    ]


def master_reply_kb() -> list[list[dict]]:
    """Кнопки мастера: расписание и сводка дня."""
    return [[{"text": KB_DAY}, {"text": KB_SUMMARY}]]


def client_start_caption() -> str:
    """Короткая подпись к фото в /start (вся информация — по кнопкам)."""
    return (
        f"<b>Барбершоп «{SHOP['name']}»</b> ✂️\n"
        f"{SHOP['address']} · ежедневно {SHOP['hours']}\n\n"
        "Запишитесь — кнопка ниже 👇"
    )


def book_buttons() -> list[list[dict]]:
    """Inline-кнопка записи (Mini App)."""
    base = settings_store.get_public_base_url()
    if not base:
        return []
    return [[{"text": "✂️ Выбрать день и время", "url": f"{base}/widget", "web_app": True}]]


def prices_text(services: list[dict], limit: int = 10) -> str:
    """Короткий прайс-лист."""
    lines = [f"{s['name']} — {s['price']} ₽" for s in services[:limit]]
    if len(services) > limit:
        lines.append("…остальное — при записи")
    return "<b>Прайс</b>\n" + "\n".join(lines)


def address_text() -> str:
    return f"{SHOP['address']}\nЕжедневно {SHOP['hours']}\n{SHOP['phone']}"


def address_buttons() -> list[list[dict]]:
    return [[{"text": "🗺 Как добраться", "url": SHOP["map_url"]}]]


def client_help_text() -> str:
    return (
        "Команды:\n"
        "/book — записаться\n"
        "/status — мои записи\n"
        "/stop — отключить напоминания"
    )


def status_text(bookings: list[Booking]) -> str:
    """Короткий список ближайших записей клиента."""
    if not bookings:
        return "Активных записей нет."
    lines = [
        f"• {b.date:%d.%m}, {sch.fmt_time(b.start_min)} — {_booking_text_names(b)}"
        for b in bookings
    ]
    return "<b>Ваши записи</b>\n" + "\n".join(lines)


def master_photo_url() -> str:
    """Публичный URL фото мастера (или '' если базовый адрес не задан)."""
    base = settings_store.get_public_base_url()
    return f"{base}{SHOP['photo_path']}" if base else ""


def master_photo_file():
    """Локальный файл фото мастера — для отправки файлом (надёжнее URL:
    Telegram'у не нужно качать картинку с нашего сервера)."""
    p = Path(__file__).resolve().parent / SHOP["photo_path"].lstrip("/")
    return p if p.is_file() else None


def master_menu_text() -> str:
    """Короткое меню мастера для /start."""
    return (
        f"🛠 <b>Чат мастера «{SHOP['name']}»</b>\n\n"
        "Новые записи, отмены и сводка дня приходят сюда.\n"
        "Расписание — кнопка ниже или /day."
    )


def day_buttons(day=None) -> list[list[dict]]:
    """Кнопки /day: конкретный день (Mini App) и вся панель."""
    base = settings_store.get_public_base_url()
    if not base:
        return []
    rows = []
    if day is not None:
        rows.append([{
            "text": "📅 Расписание на этот день",
            "url": f"{base}/admin/mini?date={day.isoformat()}",
            "web_app": True,
        }])
    rows.append([{"text": "🗓 Вся панель", "url": f"{base}/admin/mini", "web_app": True}])
    return rows


# ----------------------------------------------------------------------------
# Форматирование
# ----------------------------------------------------------------------------

def _booking_text(b: Booking) -> str:
    try:
        names = ", ".join(s["name"] for s in json.loads(b.services_snapshot or "[]"))
    except (ValueError, TypeError, KeyError):
        names = "-"
    phone = f"\nТелефон: +{b.phone}" if b.phone else ""
    return (
        f"Клиент: {b.client_name}"
        f"{phone}\n"
        f"Дата: {b.date:%d.%m.%Y}\n"
        f"Время: {sch.fmt_time(b.start_min)}-{sch.fmt_time(b.end_min)}\n"
        f"Услуги: {names}\n"
        f"Итого: {b.price_total} руб."
    )


def _booking_buttons(b: Booking) -> list[list[dict]]:
    base = settings_store.get_public_base_url()
    if not base:
        return []
    return [[
        {"text": "Отменить запись", "url": f"{base}/booking/{b.token}"},
        {"text": "Записаться", "url": f"{base}/widget"},
    ]]


# ----------------------------------------------------------------------------
# Мастеру
# ----------------------------------------------------------------------------

def _send_master(text: str, day=None) -> None:
    """Сообщение мастеру. day (datetime.date) добавляет кнопку «Открыть этот
    день» — расписание открывается как Mini App без пароля."""
    chat_id = settings_store.get_telegram_chat_id()
    if not chat_id:
        logger.info("TELEGRAM_CHAT_ID не задан — уведомление мастеру пропущено")
        return
    buttons = None
    base = settings_store.get_public_base_url()
    if base and day is not None:
        buttons = [[
            {"text": "Открыть этот день", "url": f"{base}/admin/mini?date={day.isoformat()}", "web_app": True}
        ]]
    send_message(chat_id, text, buttons=buttons)


def notify_booking_created(b: Booking, source: str = "online") -> None:
    title = "Новая запись" if source == "online" else "Новая запись (добавлена администратором)"
    _send_master(f"{title}\n\n{_booking_text(b)}", day=b.date)


def notify_booking_cancelled(b: Booking, by_admin: bool = False) -> None:
    who = "администратором" if by_admin else "клиентом"
    _send_master(f"Запись отменена ({who})\n\n{_booking_text(b)}")


def notify_master_summary(day, bookings: list[Booking]) -> None:
    count = len(bookings)
    revenue = sum(b.price_total for b in bookings)
    lines = [f"<b>Расписание на {day:%d.%m.%Y}</b>", f"Записей: {count} · выручка: {revenue:,} руб.".replace(",", " ")]
    for b in bookings:
        mark = "" if b.status == Booking.STATUS_CONFIRMED else f" ({'отменена' if b.status == Booking.STATUS_CANCELLED else b.status})"
        try:
            names = ", ".join(s["name"] for s in json.loads(b.services_snapshot or "[]"))
        except (ValueError, TypeError, KeyError):
            names = "-"
        lines.append(f"{sch.fmt_time(b.start_min)} — {b.client_name} · {names}{mark}")
    _send_master("\n".join(lines))


def notify_master_soon(b: Booking, when_text: str) -> None:
    phone = f"\nТелефон: +{b.phone}" if b.phone else ""
    _send_master(
        f"{when_text}: запись\n\n{b.client_name}, {b.date:%d.%m} в {sch.fmt_time(b.start_min)}"
        f"–{sch.fmt_time(b.end_min)}{phone}"
    )


# ----------------------------------------------------------------------------
# Клиенту
# ----------------------------------------------------------------------------

def notify_client_created(b: Booking) -> None:
    if not b.tg_chat_id:
        return
    wd = ("пн", "вт", "ср", "чт", "пт", "сб", "вс")[b.date.weekday()]
    send_message(
        b.tg_chat_id,
        f"<b>Вы записаны в «{SHOP['name']}»</b>\n"
        f"{b.date:%d.%m} ({wd}), {sch.fmt_time(b.start_min)}–{sch.fmt_time(b.end_min)} · "
        f"{_booking_text_names(b)} — {b.price_total} ₽\n\n"
        "Напомним о визите заранее. Отменить — кнопка ниже.",
        buttons=_booking_buttons(b),
    )


def _booking_text_names(b: Booking) -> str:
    try:
        return ", ".join(s["name"] for s in json.loads(b.services_snapshot or "[]"))
    except (ValueError, TypeError, KeyError):
        return "-"


def notify_client_cancelled(b: Booking) -> None:
    if not b.tg_chat_id:
        return
    send_message(
        b.tg_chat_id,
        f"Запись на {b.date:%d.%m.%Y} в {sch.fmt_time(b.start_min)} отменена.\n"
        f"Будем рады видеть вас снова!",
        buttons=_booking_buttons(b) or None,
    )


def notify_client_soon(b: Booking, when_text: str) -> None:
    if not b.tg_chat_id:
        return
    send_message(
        b.tg_chat_id,
        f"Напоминаем: {when_text} — ваша запись к Шаху.\n"
        f"{b.date:%d.%m} в {sch.fmt_time(b.start_min)}–{sch.fmt_time(b.end_min)} · {_booking_text_names(b)}",
        buttons=_booking_buttons(b),
    )
