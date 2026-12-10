"""Конфигурация приложения — читается из переменных окружения / файла .env."""
import os

from dotenv import load_dotenv

load_dotenv()

# Каталог для базы данных SQLite (в Docker — /data, volume)
DATA_DIR = os.getenv("DATA_DIR", "/data")

# Пароль входа в админ-панель /admin
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "")

# Секрет для подписи cookie-сессии администратора
SECRET_KEY = os.getenv("SECRET_KEY", "")

# Telegram-уведомления (необязательно)
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")
