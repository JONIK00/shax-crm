#!/usr/bin/env python3
"""Настройка Telegram-бота для CRM «У Шаха»: вебхук + кнопка меню Mini App.

Что делает:
1. getMe — проверяет токен и показывает юзернейм бота;
2. setWebhook — принимает /start с кодом записи (привязка напоминаний клиента);
3. setChatMenuButton — кнопка меню в чате открывает Mini App (виджет записи);
4. setMyCommands — команда «Записаться»;
5. setMyDescription — описание бота в пустом чате.

Использование:
    python scripts/setup_bot.py --token 123456:ABC... --url https://ваш-домен.ru --secret СЕКРЕТ

--secret можно взять в админке: «Уведомления» → «Секрет вебхука».
Если его нет, секрет можно придумать самому и задать в .env
(TELEGRAM_WEBHOOK_SECRET) — главное, чтобы значения совпадали.

Зависимости: pip install httpx
"""
import argparse
import sys

import httpx

API = "https://api.telegram.org"


def call(token: str, method: str, payload: dict | None = None) -> dict:
    resp = httpx.post(f"{API}/bot{token}/{method}", json=payload or {}, timeout=15)
    data = resp.json()
    ok = data.get("ok")
    print(f"  {'ok ' if ok else 'FAIL'} {method}: {str(data.get('result'))[:120]}")
    if not ok:
        print(f"      {data.get('description', 'неизвестная ошибка')}")
    return data


def main() -> int:
    parser = argparse.ArgumentParser(description="Настройка Telegram-бота «У Шаха»")
    parser.add_argument("--token", required=True, help="токен бота от @BotFather")
    parser.add_argument("--url", required=True, help="публичный HTTPS-адрес приложения, например https://shah.example.com")
    parser.add_argument("--secret", default="", help="значение X-Telegram-Bot-Api-Secret-Token (см. админку «Уведомления»)")
    parser.add_argument("--no-menu", action="store_true", help="не ставить кнопку меню Mini App")
    args = parser.parse_args()

    base = args.url.rstrip("/")
    if not base.startswith("https://"):
        print("Адрес должен начинаться с https:// (Telegram требует HTTPS для Mini App и вебхука)")
        return 1

    print(f"Настраиваем бота для {base}\n")

    me = call(args.token, "getMe")
    if not me.get("ok"):
        return 1
    username = me["result"].get("username", "")
    print(f"\nБот: @{username}\n")

    print("1) Вебхук (привязка напоминаний клиента через /start):")
    webhook_payload: dict = {"url": f"{base}/api/telegram/webhook"}
    if args.secret:
        webhook_payload["secret_token"] = args.secret
    wh = call(args.token, "setWebhook", webhook_payload)
    if args.secret and wh.get("ok"):
        print("      Секрет совпадает с сервером? Проверьте страницу «Уведомления» в админке.")

    print("\n2) Кнопка меню в чате открывает запись (Mini App):")
    if not args.no_menu:
        call(args.token, "setChatMenuButton", {
            "menu_button": {"type": "web_app", "text": "Записаться", "web_app": {"url": f"{base}/widget"}},
        })
    else:
        print("      пропущено (--no-menu)")

    print("\n3) Команды бота:")
    call(args.token, "setMyCommands", {
        "commands": [
            {"command": "start", "description": "Включить напоминания о записи"},
            {"command": "stop", "description": "Отключить напоминания"},
        ]
    })

    print("\n4) Описание бота:")
    call(args.token, "setMyDescription", {
        "description": "Барбершоп «У Шаха»: онлайн-запись и напоминания о визите. Нажмите «Записаться» в меню."
    })
    call(args.token, "setMyShortDescription", {
        "short_description": "Онлайн-запись к Шаху + напоминания"
    })

    print(f"""
Готово. Проверьте:
- С телефона мастера откройте чат с @{username} и напишите /start —
  чат автоматически закрепится как мастерской (новые записи, отмены,
  сводка дня, напоминания). ID чата искать не нужно.
- Кнопка меню (слева внизу) → «Записаться» — это Mini App (виджет записи).
- Прямую ссылку на запись можно дать клиентам: https://t.me/{username}

Не забудьте:
- Токен бота — в .env или в админке «Уведомления» (PUBLIC_BASE_URL={base} тоже).
- Первый /start делает чат мастерским — напишите боту раньше клиентов.
""")
    return 0


if __name__ == "__main__":
    sys.exit(main())
