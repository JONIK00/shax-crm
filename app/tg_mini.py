"""Проверка подписи initData из Telegram Mini App.

Алгоритм из документации Telegram:
    data_check_string = все поля (кроме hash), отсортированные по ключу,
                        в формате "ключ=значение", через "\\n"
    secret_key        = HMAC_SHA256(bot_token, key="WebAppData")
    hash              = HMAC_SHA256(data_check_string, key=secret_key)
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import time
from typing import Optional
from urllib.parse import parse_qsl

logger = logging.getLogger("shax.tgmini")

MAX_AGE_SEC = 24 * 60 * 60  # initData живёт сутки


def validate_init_data(init_data: str, bot_token: str) -> Optional[dict]:
    """Возвращает разобранные поля initData (включая user) или None."""
    if not init_data or not bot_token:
        return None
    try:
        pairs = dict(parse_qsl(init_data, keep_blank_values=True))
    except Exception:
        return None
    received_hash = pairs.pop("hash", "")
    if not received_hash:
        return None
    data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
    secret_key = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    calculated = hmac.new(secret_key, data_check_string.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(received_hash, calculated):
        logger.warning("initData: подпись не совпала")
        return None
    try:
        auth_date = int(pairs.get("auth_date", "0"))
    except ValueError:
        return None
    if auth_date <= 0 or time.time() - auth_date > MAX_AGE_SEC:
        logger.warning("initData: устарел (auth_date=%s)", auth_date)
        return None

    result = dict(pairs)
    try:
        result["user"] = json.loads(pairs.get("user", "{}"))
    except ValueError:
        result["user"] = {}
    return result


def mini_app_user(data: dict) -> Optional[dict]:
    """Аккуратно достаёт пользователя из проверенных данных."""
    user = data.get("user") or {}
    if not isinstance(user, dict) or not user.get("id"):
        return None
    return {
        "id": user["id"],
        "first_name": str(user.get("first_name") or ""),
        "last_name": str(user.get("last_name") or ""),
        "username": str(user.get("username") or ""),
    }
