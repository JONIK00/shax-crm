"""Автозаполнение услуг при первом старте (если таблица services пуста)."""
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .models import Service

DEFAULT_SERVICES: list[tuple[str, int, int]] = [
    ("Мужская стрижка", 30, 1000),
    ("Стрижка под одну насадку", 15, 500),
    ("Моделирование бороды", 30, 800),
    ("Опасное бритьё", 30, 900),
    ("Бритьё шейвером", 15, 700),
    ("Детская стрижка (до 10 лет включительно)", 30, 800),
    ("Тонировка бороды (American Crew)", 15, 700),
    ("Тонировка головы (American Crew)", 15, 1100),
    ("Черная маска (American Crew)", 15, 700),
    ("Восковая эпиляция", 5, 400),
]


def seed_services(db: Session) -> int:
    """Добавляет услуги по умолчанию, если services пуста. Возвращает число добавленных."""
    count = db.execute(select(func.count()).select_from(Service)).scalar_one()
    if count:
        return 0
    for idx, (name, duration_min, price) in enumerate(DEFAULT_SERVICES, start=1):
        db.add(Service(name=name, duration_min=duration_min, price=price, active=True, sort=idx))
    db.commit()
    return len(DEFAULT_SERVICES)
