"""Подключение к SQLite: /data/barbershop.db (+ WAL, busy_timeout)."""
import logging
import os

from sqlalchemy import create_engine, event
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from .config import DATA_DIR

logger = logging.getLogger("shax.database")


def _resolve_data_dir() -> str:
    """Проверяет, доступен ли DATA_DIR для записи; иначе использует ./data."""
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        probe = os.path.join(DATA_DIR, ".write_probe")
        with open(probe, "w", encoding="utf-8") as fh:
            fh.write("ok")
        os.remove(probe)
        return DATA_DIR
    except OSError as exc:
        fallback = os.path.abspath(os.path.join(os.getcwd(), "data"))
        os.makedirs(fallback, exist_ok=True)
        logger.warning("Каталог %s недоступен (%s). База будет в %s", DATA_DIR, exc, fallback)
        return fallback


DATA_DIR_RESOLVED = _resolve_data_dir()
DB_PATH = os.path.join(DATA_DIR_RESOLVED, "barbershop.db")

engine = create_engine(
    f"sqlite:///{DB_PATH}",
    connect_args={"check_same_thread": False},
)


@event.listens_for(engine, "connect")
def _sqlite_pragmas(dbapi_connection, _record):
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.execute("PRAGMA busy_timeout=5000")
    cursor.close()


SessionLocal = sessionmaker(
    bind=engine, autoflush=False, autocommit=False, expire_on_commit=False
)


class Base(DeclarativeBase):
    pass


def _ensure_columns() -> None:
    """Мягкая миграция: добавляет колонки, появившиеся в новых версиях,
    в существующую базу SQLite (create_all новые колонки не добавляет)."""
    from sqlalchemy import inspect, text

    from . import models  # noqa: F401

    insp = inspect(engine)
    if "bookings" not in insp.get_table_names():
        return
    existing = {c["name"] for c in insp.get_columns("bookings")}
    migrations = {
        "tg_user_id": "ALTER TABLE bookings ADD COLUMN tg_user_id BIGINT",
        "tg_chat_id": "ALTER TABLE bookings ADD COLUMN tg_chat_id BIGINT",
        "reminded_at": "ALTER TABLE bookings ADD COLUMN reminded_at DATETIME",
    }
    with engine.begin() as conn:
        for column, ddl in migrations.items():
            if column not in existing:
                conn.execute(text(ddl))
                logger.info("Миграция: добавлена колонка bookings.%s", column)


def init_db() -> None:
    """Создаёт таблицы при первом запуске и применяет мягкую миграцию."""
    from . import models  # noqa: F401 — нужны описания таблиц

    Base.metadata.create_all(bind=engine)
    _ensure_columns()
    logger.info("База данных: %s", DB_PATH)


def get_db():
    """Зависимость FastAPI: сессия на время запроса."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
