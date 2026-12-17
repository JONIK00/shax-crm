"""Настройки приложения: переменные окружения + переопределение из БД.

Приоритет: значение из таблицы app_settings (задаётся на странице админки
«Уведомления») > переменная окружения. Пустое значение в БД = удалить
переопределение и вернуться к переменной окружения.
"""
from __future__ import annotations

import logging
import secrets

from sqlalchemy import select

from . import config
from .database import SessionLocal
from .models import AppSetting

logger = logging.getLogger("shax.settings")

ENV_VALUES = {
    "TELEGRAM_BOT_TOKEN": config.TELEGRAM_BOT_TOKEN,
    "TELEGRAM_CHAT_ID": config.TELEGRAM_CHAT_ID,
    "TELEGRAM_WEBHOOK_SECRET": config.TELEGRAM_WEBHOOK_SECRET,
    "PUBLIC_BASE_URL": config.PUBLIC_BASE_URL,
    "VAPID_PRIVATE_KEY": config.VAPID_PRIVATE_KEY,
    "VAPID_PUBLIC_KEY": config.VAPID_PUBLIC_KEY,
    "VAPID_SUBJECT": config.VAPID_SUBJECT,
}

# Ключи, которые показываем в админке как «задан/не задан» (не раскрываем целиком)
SECRET_KEYS = {"TELEGRAM_BOT_TOKEN", "VAPID_PRIVATE_KEY"}


def get_setting(key: str) -> str:
    """Полное значение настройки: БД -> переменная окружения."""
    if key not in ENV_VALUES:
        return ""
    try:
        with SessionLocal() as db:
            row = db.get(AppSetting, key)
            if row is not None and row.value.strip():
                return row.value.strip()
    except Exception as exc:  # база ещё не создана — работаем на env
        logger.debug("Не удалось прочитать настройку %s: %s", key, exc)
    return ENV_VALUES[key]


def set_setting(key: str, value: str) -> None:
    """Сохраняет переопределение в БД; пустое значение удаляет переопределение."""
    value = (value or "").strip()
    with SessionLocal() as db:
        row = db.get(AppSetting, key)
        if value:
            if row is None:
                db.add(AppSetting(key=key, value=value))
            else:
                row.value = value
        elif row is not None:
            db.delete(row)
        db.commit()


def is_overridden(key: str) -> bool:
    """Задано ли значение в БД (а не только в окружении)."""
    try:
        with SessionLocal() as db:
            row = db.get(AppSetting, key)
            return row is not None and bool(row.value.strip())
    except Exception:
        return False


def setting_summary() -> dict:
    """Сводка для админки: задано ли значение и откуда."""
    result = {}
    for key in ENV_VALUES:
        value = get_setting(key)
        result[key] = {
            "set": bool(value),
            "source": "db" if is_overridden(key) else ("env" if ENV_VALUES[key] else ""),
            "masked": (value[:6] + "…" + value[-4:]) if key in SECRET_KEYS and value else value,
        }
    return result


def get_telegram_token() -> str:
    return get_setting("TELEGRAM_BOT_TOKEN")


def get_telegram_chat_id() -> str:
    return get_setting("TELEGRAM_CHAT_ID")


def get_public_base_url() -> str:
    return get_setting("PUBLIC_BASE_URL").rstrip("/")


def get_webhook_secret() -> str:
    """Секрет вебхука; при первом обращении генерируется и сохраняется."""
    secret = get_setting("TELEGRAM_WEBHOOK_SECRET")
    if secret:
        return secret
    secret = secrets.token_urlsafe(24)
    try:
        set_setting("TELEGRAM_WEBHOOK_SECRET", secret)
    except Exception as exc:
        logger.warning("Не удалось сохранить секрет вебхука: %s", exc)
    return secret


def get_vapid_pair() -> tuple[str, str]:
    """(публичный ключ base64url, приватный PEM); ('', '') если не настроено."""
    return get_setting("VAPID_PUBLIC_KEY"), get_setting("VAPID_PRIVATE_KEY")


def get_vapid_subject() -> str:
    return get_setting("VAPID_SUBJECT")
