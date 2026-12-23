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

import httpx

from . import scheduling as sch
from . import settings_store
from .models import Booking

logger = logging.getLogger("shax.telegram")

_BASE = "https://api.telegram.org"
_bot_username_cache: dict[str, tuple[str, float]] = {}  # token -> (username, ts)


def _token() -> str:
    return settings_store.get_telegram_token()


def send_message(chat_id: str | int, text: str, buttons: list[dict] | None = None) -> bool:
    """Отправка сообщения в произвольный чат. buttons — inline-клавиатура:
    [[{"text": "...", "url": "..."}], ...]. Кнопка Mini App — флаг web_app:
    {"text": "Открыть", "url": "https://...", "web_app": True}
    (web_app-кнопки работают только в личных чатах)."""
    token = _token()
    if not token or not chat_id:
        return False
    payload: dict = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    if buttons:
        kb = []
        for row in buttons:
            kb_row = []
            for b in row:
                btn = dict(b)
                if btn.pop("web_app", False):
                    kb_row.append({"text": btn["text"], "web_app": {"url": btn["url"]}})
                else:
                    kb_row.append(btn)
            kb.append(kb_row)
        payload["reply_markup"] = {"inline_keyboard": kb}
    try:
        resp = httpx.post(f"{_BASE}/bot{token}/sendMessage", json=payload, timeout=10)
        if resp.status_code != 200:
            logger.warning("sendMessage(%s) ответил %s: %s", chat_id, resp.status_code, resp.text[:200])
            return False
        return True
    except Exception as exc:  # сеть/таймаут не должны ломать запись
        logger.warning("Не удалось отправить Telegram-сообщение: %s", exc)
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
    send_message(
        b.tg_chat_id,
        f"<b>Вы записаны к Шаху</b>\n\n"
        f"Дата: {b.date:%d.%m.%Y} ({['понедельник','вторник','среда','четверг','пятница','суббота','воскресенье'][b.date.weekday()]})\n"
        f"Время: {sch.fmt_time(b.start_min)}–{sch.fmt_time(b.end_min)}\n"
        f"Услуги: {_booking_text_names(b)}\n"
        f"Итого: {b.price_total} руб.\n\n"
        f"Напоминаем об этом за пару часов. Если планы изменятся — отмените по кнопке ниже.",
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
