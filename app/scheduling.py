"""Логика расписания: рабочие часы, сетка слотов, проверка занятости.

Правила:
- рабочий день 11:00-20:30 МСК, ежедневно;
- сетка слотов с шагом 30 минут;
- слот T доступен, если T + длительность <= 20:30,
  нет пересечений с подтверждёнными записями и отдыхом мастера,
  а для сегодняшнего дня T >= текущее время (МСК) + 30 минут.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import Booking, TimeOff

# Москва: UTC+3 круглый год (без перехода на летнее время с 2014 года)
MSK = timezone(timedelta(hours=3))

WORK_START_MIN = 11 * 60        # 11:00
WORK_END_MIN = 20 * 60 + 30    # 20:30 — последний клиент должен уложиться до этого времени
STEP_MIN = 30                   # шаг сетки слотов
MIN_LEAD_MIN = 30               # минимальный запас для записи на сегодня
BOOKING_HORIZON_DAYS = 14       # на сколько дней вперёд открыта запись

# Статусы, которые занимают слот: подтверждённая запись и состоявшийся визит
BLOCKING_STATUSES = (Booking.STATUS_CONFIRMED, Booking.STATUS_CAME)


def now_msk() -> datetime:
    return datetime.now(MSK)


def today_msk() -> date:
    return now_msk().date()


def fmt_time(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def parse_hhmm(value: str) -> int:
    """'11:30' -> 690. Бросает ValueError при некорректном формате."""
    try:
        hh, mm = str(value).strip().split(":")
        hours, minutes = int(hh), int(mm)
    except (TypeError, ValueError):
        raise ValueError(f"Некорректное время: {value!r}")
    if not (0 <= hours <= 23 and 0 <= minutes <= 59):
        raise ValueError(f"Некорректное время: {value!r}")
    return hours * 60 + minutes


def grid_slots(duration_min: int) -> list[int]:
    """Стартовые точки сетки, куда помещается услуга заданной длительности."""
    slots: list[int] = []
    t = WORK_START_MIN
    while t + duration_min <= WORK_END_MIN:
        slots.append(t)
        t += STEP_MIN
    return slots


def _overlaps(a_start: int, a_end: int, b_start: int, b_end: int) -> bool:
    return a_start < b_end and b_start < a_end


def day_busy_intervals(db: Session, day: date) -> tuple[list[tuple[int, int]], list[tuple[int, int]]]:
    """Возвращает (занятые записи, интервалы отдыха) для дня."""
    bookings = db.execute(
        select(Booking).where(Booking.date == day, Booking.status.in_(BLOCKING_STATUSES))
    ).scalars().all()
    busy = [(b.start_min, b.end_min) for b in bookings]

    offs = db.execute(select(TimeOff).where(TimeOff.date == day)).scalars().all()
    off_ranges: list[tuple[int, int]] = []
    for off in offs:
        if off.start_min is None or off.end_min is None:
            off_ranges.append((WORK_START_MIN, WORK_END_MIN))  # весь день
        else:
            off_ranges.append((off.start_min, off.end_min))
    return busy, off_ranges


def available_slots(
    db: Session, day: date, duration_min: int, enforce_lead: bool = True
) -> list[int]:
    """Свободные старты слотов (минуты от полуночи) для дня и длительности."""
    if duration_min <= 0:
        return []

    busy, off_ranges = day_busy_intervals(db, day)

    now = now_msk()
    today = now.date()
    now_min = now.hour * 60 + now.minute

    slots: list[int] = []
    for start in grid_slots(duration_min):
        end = start + duration_min
        if any(_overlaps(start, end, b_s, b_e) for b_s, b_e in busy):
            continue
        if any(_overlaps(start, end, o_s, o_e) for o_s, o_e in off_ranges):
            continue
        # Для сегодняшнего дня слот должен быть минимум на 30 минут позже «сейчас»
        if enforce_lead and day == today and start < now_min + MIN_LEAD_MIN:
            continue
        slots.append(start)
    return slots


def slot_is_free(
    db: Session, day: date, start_min: int, duration_min: int, enforce_lead: bool = True
) -> bool:
    """Проверка конкретного слота (используется при сохранении записи)."""
    return start_min in available_slots(db, day, duration_min, enforce_lead=enforce_lead)


def is_bookable_date(day: date) -> bool:
    """Дата в пределах: сегодня .. сегодня + BOOKING_HORIZON_DAYS."""
    today = today_msk()
    return today <= day <= today + timedelta(days=BOOKING_HORIZON_DAYS)
