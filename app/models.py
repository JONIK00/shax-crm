"""Модели SQLAlchemy: услуги, записи, время отдыха мастера."""
from datetime import date as DateType
from datetime import datetime

from sqlalchemy import Boolean, Date, DateTime, Integer, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from .database import Base


class Service(Base):
    """Услуга парикмахерской."""

    __tablename__ = "services"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    duration_min: Mapped[int] = mapped_column(Integer)  # длительность, минут
    price: Mapped[int] = mapped_column(Integer)         # цена, рублей
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    sort: Mapped[int] = mapped_column(Integer, default=0)

    def as_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "duration_min": self.duration_min,
            "price": self.price,
        }


class Booking(Base):
    """Запись клиента (снимок услуг хранится в services_snapshot)."""

    __tablename__ = "bookings"

    STATUS_CONFIRMED = "confirmed"  # подтверждена
    STATUS_CAME = "came"            # пришел
    STATUS_CANCELLED = "cancelled"  # отмена
    STATUS_NO_SHOW = "no_show"     # не явился

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    token: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    client_name: Mapped[str] = mapped_column(String(120))
    phone: Mapped[str] = mapped_column(String(20), default="")
    date: Mapped[DateType] = mapped_column(Date, index=True)
    start_min: Mapped[int] = mapped_column(Integer)   # минуты от полуночи
    end_min: Mapped[int] = mapped_column(Integer)
    duration_min: Mapped[int] = mapped_column(Integer)
    price_total: Mapped[int] = mapped_column(Integer)
    services_snapshot: Mapped[str] = mapped_column(Text, default="[]")  # JSON
    status: Mapped[str] = mapped_column(String(20), default=STATUS_CONFIRMED, index=True)
    admin_note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class TimeOff(Base):
    """Отдых мастера: весь день или интервал (start_min None => весь день)."""

    __tablename__ = "time_off"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    date: Mapped[DateType] = mapped_column(Date, index=True)
    start_min: Mapped[int | None] = mapped_column(Integer, nullable=True)
    end_min: Mapped[int | None] = mapped_column(Integer, nullable=True)
    note: Mapped[str] = mapped_column(String(200), default="")
