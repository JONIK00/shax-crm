"""Конфигурация приложения — читается из переменных окружения / файла .env.

Все ключевые настройки (Telegram, VAPID-ключи, публичный адрес) можно
переопределить в рантайме через страницу админки «Уведомления» —
см. app/settings_store.py (значения из БД приоритетнее переменных окружения).
"""
import os

from dotenv import load_dotenv

load_dotenv()

# Каталог для базы данных SQLite (в Docker — /data, volume)
DATA_DIR = os.getenv("DATA_DIR", "/data")

# Пароль входа в админ-панель /admin
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "")

# Секрет для подписи cookie-сессии администратора
SECRET_KEY = os.getenv("SECRET_KEY", "")

# --- Telegram ---

# Токен бота для уведомлений и Mini App (необязательно)
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")

# ID чата мастера, куда приходят уведомления о записях (@userinfobot)
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")

# Секрет для проверки запросов вебхука Telegram (X-Telegram-Bot-Api-Secret-Token).
# Если не задан — генерируется автоматически при первом запуске и показывается
# в админке на странице «Уведомления».
TELEGRAM_WEBHOOK_SECRET = os.getenv("TELEGRAM_WEBHOOK_SECRET", "")

# 1 = получать апдейты бота long polling'ом (getUpdates), а не вебхуком.
# Нужно, когда до сервера не доходят вебхуки (хостер режет входящие от ДЦ
# Telegram: в getWebhookInfo видно «Connection timed out»).
# См. app/telegram_polling.py.
TELEGRAM_POLLING = os.getenv("TELEGRAM_POLLING", "")

# --- Публичный адрес ---

# Публичный HTTPS-адрес приложения, например https://shah.example.com.
# Нужен для кнопок-ссылок в Telegram-сообщениях (отмена записи, Mini App).
# Если пусто — кнопки в сообщениях не добавляются.
PUBLIC_BASE_URL = os.getenv("PUBLIC_BASE_URL", "")

# --- Web Push (уведомления установленных PWA-приложений) ---

# Приватный VAPID-ключ (PEM). Сгенерировать: python scripts/gen_vapid.py
VAPID_PRIVATE_KEY = os.getenv("VAPID_PRIVATE_KEY", "")

# Публичный VAPID-ключ (base64url, 43 символа)
VAPID_PUBLIC_KEY = os.getenv("VAPID_PUBLIC_KEY", "")

# Контакты отправителя push (mailto: или https:)
VAPID_SUBJECT = os.getenv("VAPID_SUBJECT", "mailto:admin@example.com")

# --- Напоминания ---

# За сколько минут до записи напоминать клиенту и мастеру
REMINDER_LEAD_MIN = int(os.getenv("REMINDER_LEAD_MIN", "120"))
