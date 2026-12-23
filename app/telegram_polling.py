"""Long polling для Telegram-бота: апдейты через getUpdates.

Зачем: некоторые хостеры режут входящие соединения от дата-центров Telegram —
вебхук не доходит (в getWebhookInfo видно «Connection timed out»), при этом
исходящий HTTPS к api.telegram.org работает. Long polling забирает апдейты
сам — надёжно в таких условиях.

Включение: TELEGRAM_POLLING=1 в .env (или переменной окружения) и рестарт
сервиса. При включении:
- вебхук снимается (deleteWebhook, накопленные апдейты сохраняются
  и обрабатываются);
- в фоне крутится поток: getUpdates(timeout=25) -> тот же обработчик,
  что и у вебхука (app.main.handle_bot_update).

Выключение: уберите переменную — вернётся доставка вебхуком
(setup_bot.py повесит его заново).
"""
import logging
import threading
import time

import httpx

from . import settings_store
from .config import TELEGRAM_POLLING

logger = logging.getLogger("shax.telegram_polling")

_BASE = "https://api.telegram.org"

_thread: threading.Thread | None = None
_handler = None  # callable(update: dict) -> dict


def polling_enabled() -> bool:
    """Включён ли long polling: флаг в окружении + настроенный токен бота."""
    return TELEGRAM_POLLING.strip() in ("1", "true", "yes", "on") and bool(
        settings_store.get_telegram_token()
    )


def _call(method: str, payload: dict, timeout: float) -> dict:
    token = settings_store.get_telegram_token()
    resp = httpx.post(f"{_BASE}/bot{token}/{method}", json=payload, timeout=timeout)
    return resp.json()


def start_polling(handler) -> None:
    """Запустить фоновый поток доставки апдейтов (идемпотентно).

    handler — функция одного апдейта: app.main.handle_bot_update.
    """
    global _thread, _handler
    if _thread is not None and _thread.is_alive():
        return
    _handler = handler
    _thread = threading.Thread(target=_loop, name="tg-polling", daemon=True)
    _thread.start()


def _loop() -> None:
    logger.info("Long polling: забираем апдейты бота через getUpdates")
    # Вебхук и getUpdates несовместимы: снимаем вебхук, апдейты не теряем.
    try:
        _call("deleteWebhook", {"drop_pending_updates": False}, 15)
    except Exception as exc:
        logger.warning("deleteWebhook не удался: %s", exc)

    offset = 0
    while True:
        try:
            data = _call(
                "getUpdates",
                {"timeout": 25, "offset": offset, "allowed_updates": ["message"]},
                35,
            )
        except Exception as exc:
            logger.warning("getUpdates: сеть (%s); пауза 10 с", exc)
            time.sleep(10)
            continue

        if not data.get("ok"):
            code = data.get("error_code")
            desc = data.get("description", "неизвестная ошибка")
            if code in (401, 404):
                logger.error("getUpdates: %s — токен неверен, long polling остановлен", desc)
                return
            if code == 409:
                # кто-то снова повесил вебхук (например, setup_bot.py) —
                # снимаем: при TELEGRAM_POLLING=1 доставкой владеет polling
                try:
                    _call("deleteWebhook", {"drop_pending_updates": False}, 15)
                except Exception:
                    pass
            logger.warning("getUpdates: %s; пауза 5 с", desc)
            time.sleep(5)
            continue

        for update in data.get("result", []):
            update_id = update.get("update_id", 0)
            offset = max(offset, update_id + 1)
            try:
                if _handler is not None:
                    _handler(update)
            except Exception as exc:
                logger.warning("Ошибка обработки апдейта %s: %s", update_id, exc)
