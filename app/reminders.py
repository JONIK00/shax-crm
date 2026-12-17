"""Фоновый планировщик напоминаний.

Каждую минуту:
- записи, начинающиеся меньше чем через REMINDER_LEAD_MIN (по умолчанию 2 часа),
  ещё не напомненные и подтверждённые → напоминание мастеру (Telegram + push)
  и клиенту (Telegram + push, если подписан);
- в 10:00–11:00 МСК — сводка дня мастеру (один раз в день, отметка в БД);
- уборка устаревших клиентских push-подписок.

Раз в день (в 03:00 МСК) — резервная копия базы SQLite в <data>/backups/
(gzip, хранятся последние BACKUP_KEEP штук).
"""
from __future__ import annotations

import asyncio
import gzip
import logging
import os
import shutil
import sqlite3
from datetime import datetime, timedelta

from sqlalchemy import select

from . import push, scheduling as sch, telegram
from .config import REMINDER_LEAD_MIN
from .database import DATA_DIR_RESOLVED, DB_PATH, SessionLocal
from .models import AppSetting, Booking

logger = logging.getLogger("shax.reminders")

SUMMARY_HOUR = 10  # МСК
TICK_SEC = 60
_marker_prefix = "sent:summary:"

BACKUP_HOUR = 3  # МСК
BACKUP_KEEP = 14


def _when_text(delta_min: int) -> str:
    if delta_min <= 75:
        return "Скоро"
    return "Через ~2 часа"


def remind_soon(now: datetime) -> int:
    """Напоминания «скоро запись». Возвращает число отправленных."""
    sent = 0
    with SessionLocal() as db:
        today = now.date()
        candidates = db.execute(
            select(Booking).where(
                Booking.status == Booking.STATUS_CONFIRMED,
                Booking.reminded_at.is_(None),
                Booking.date >= today,
                Booking.date <= today + timedelta(days=1),
            )
        ).scalars().all()

        to_mark: list[Booking] = []
        for b in candidates:
            start_dt = datetime.combine(b.date, datetime.min.time(), tzinfo=sch.MSK) + timedelta(minutes=b.start_min)
            delta_min = (start_dt - now).total_seconds() / 60
            if 0 < delta_min <= REMINDER_LEAD_MIN:
                when = _when_text(int(delta_min))
                telegram.notify_master_soon(b, when)
                push.notify_admins_soon(b, when)
                telegram.notify_client_soon(b, when)
                push.notify_client_soon(b, when)
                to_mark.append(b)
                sent += 1
                logger.info("Напоминание отправлено: %s %s %s", b.client_name, b.date, sch.fmt_time(b.start_min))
        for b in to_mark:
            row = db.get(Booking, b.id)
            if row is not None:
                row.reminded_at = now.replace(tzinfo=None)
        if to_mark:
            db.commit()
    return sent


def send_daily_summary(now: datetime) -> bool:
    """Сводка дня мастеру в 10:00 МСК (один раз). True — отправлена сейчас."""
    if now.hour != SUMMARY_HOUR:
        return False
    key = _marker_prefix + now.date().isoformat()
    with SessionLocal() as db:
        if db.get(AppSetting, key) is not None:
            return False
    day = now.date()
    with SessionLocal() as db:
        bookings = list(
            db.execute(
                select(Booking).where(Booking.date == day, Booking.status != Booking.STATUS_CANCELLED)
                .order_by(Booking.start_min)
            ).scalars().all()
        )
        # отметку ставим всегда, чтобы день без записей не «догонял» весь час
        db.add(AppSetting(key=key, value=str(len(bookings))))
        db.commit()
    if not bookings:
        return False
    telegram.notify_master_summary(day, bookings)
    first = sch.fmt_time(bookings[0].start_min)
    revenue = sum(b.price_total for b in bookings)
    push.notify_admins_summary(day, len(bookings), revenue, first)
    logger.info("Сводка за %s отправлена: %d записей", day, len(bookings))
    return True


def backup_database(now: datetime) -> bool:
    """Ежедневная резервная копия SQLite (03:00 МСК, один раз). True — сделана сейчас.

    Копия создаётся через backup-API SQLite (консистентно даже при активных
    записях в WAL-режиме), сжимается gzip и ложится в <data>/backups/.
    """
    if now.hour != BACKUP_HOUR:
        return False
    key = "backup:" + now.date().isoformat()
    with SessionLocal() as db:
        if db.get(AppSetting, key) is not None:
            return False
        db.add(AppSetting(key=key, value="ok"))
        db.commit()

    backups_dir = os.path.join(DATA_DIR_RESOLVED, "backups")
    os.makedirs(backups_dir, exist_ok=True)
    target = os.path.join(backups_dir, f"barbershop-{now.date().isoformat()}.db.gz")
    tmp = target + ".tmp"

    src = sqlite3.connect(DB_PATH)
    dst = sqlite3.connect(tmp)
    try:
        src.backup(dst)  # консистентный снапшот, включая WAL
    finally:
        src.close()
        dst.close()
    try:
        with open(tmp, "rb") as fin, gzip.open(target, "wb") as fout:
            shutil.copyfileobj(fin, fout)
    finally:
        os.remove(tmp)

    # ротация: оставляем последние BACKUP_KEEP копий
    copies = sorted(
        f for f in os.listdir(backups_dir)
        if f.startswith("barbershop-") and f.endswith(".db.gz")
    )
    for old in copies[:-BACKUP_KEEP]:
        try:
            os.remove(os.path.join(backups_dir, old))
        except OSError:
            logger.warning("Не удалось удалить старую копию %s", old)

    logger.info("Резервная копия базы: %s", target)
    return True


def run_tick() -> None:
    now = sch.now_msk()
    try:
        remind_soon(now)
    except Exception:
        logger.exception("Ошибка в напоминаниях")
    try:
        send_daily_summary(now)
    except Exception:
        logger.exception("Ошибка в сводке дня")
    try:
        backup_database(now)
    except Exception:
        logger.exception("Ошибка резервного копирования")
    try:
        push.cleanup_client_subs()
    except Exception:
        logger.exception("Ошибка уборки push-подписок")


async def loop() -> None:
    """Бесконечный цикл планировщика (запускается в lifespan приложения)."""
    logger.info(
        "Планировщик напоминаний запущен (за %d мин до записи, сводка в %d:00 МСК)",
        REMINDER_LEAD_MIN,
        SUMMARY_HOUR,
    )
    while True:
        try:
            await asyncio.to_thread(run_tick)
        except Exception:
            logger.exception("Тик планировщика упал")
        await asyncio.sleep(TICK_SEC)
