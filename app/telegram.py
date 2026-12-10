"""Уведомления в Telegram Bot API (httpx) при создании и отмене записи."""
import json
import logging

import httpx

from . import scheduling as sch
from .config import TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID
from .models import Booking

logger = logging.getLogger("shax.telegram")


def _send(text: str) -> None:
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        logger.info("Telegram не настроен — уведомление пропущено")
        return
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    try:
        resp = httpx.post(
            url,
            data={"chat_id": TELEGRAM_CHAT_ID, "text": text, "parse_mode": "HTML"},
            timeout=10,
        )
        if resp.status_code != 200:
            logger.warning("Telegram ответил %s: %s", resp.status_code, resp.text[:200])
    except Exception as exc:  # сеть/таймаут не должны ломать запись
        logger.warning("Не удалось отправить Telegram-уведомление: %s", exc)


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


def notify_booking_created(b: Booking, source: str = "online") -> None:
    title = "Новая запись" if source == "online" else "Новая запись (добавлена администратором)"
    _send(f"{title}\n\n{_booking_text(b)}")


def notify_booking_cancelled(b: Booking, by_admin: bool = False) -> None:
    who = "администратором" if by_admin else "клиентом"
    _send(f"Запись отменена ({who})\n\n{_booking_text(b)}")
