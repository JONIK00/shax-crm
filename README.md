# У Шаха — CRM и виджет онлайн-записи

CRM-система и виджет онлайн-записи для мужской парикмахерской «У Шаха» (Москва, один мастер — Шах).

## Возможности

- Онлайн-запись в 3 шага: услуги (можно несколько) → дата и свободное время → имя, телефон, согласие на обработку персональных данных
- Автоматический расчёт суммарной длительности и стоимости выбранных услуг
- Сетка слотов 30 минут, рабочий день 11:00–20:30 МСК, ежедневно
- Защита от двойного бронирования: замок + повторная проверка доступности в одной транзакции
- Отмена записи клиентом по уникальной ссылке (token)
- **Telegram Mini App**: тот же виджет открывается внутри Telegram (кнопка меню бота), клиент видит «Мои записи», подтверждение и напоминания приходят ему в чат
- **Приложение на iPhone/Android (PWA)**: и виджет, и админка ставятся на экран «Домой» как настоящие приложения
- **Уведомления на 100%**:
  - мастеру — в Telegram (новые записи, отмены, сводка дня в 10:00, напоминание за 2 часа) и push в установленное приложение-админку;
  - клиентам — в Telegram (подтверждение, напоминание за 2 часа, отмена) и push в установленное приложение;
- Админ-панель: расписание по дням, ручное добавление записей, статусы (Пришел / Отмена / Не явился), заметки о клиентах, редактирование услуг и цен, блокировка целых дней и отдельных интервалов (отдых)
- Страница «Уведомления» в админке: настройка Telegram-бота без правки .env, генерация VAPID-ключей в один клик, включение push на устройстве мастера, тестовая отправка
- Виджет можно встраивать в любые сайты через iframe (CORS разрешён, `X-Frame-Options` не ставится)

## Стек

Python 3.11 · FastAPI · SQLAlchemy + SQLite · Jinja2 · Tailwind CSS (CDN) · Alpine.js · httpx (Telegram Bot API) · pywebpush (Web Push) · Docker

## Быстрый старт (локально)

```bash
python3.11 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env        # задайте ADMIN_PASSWORD и SECRET_KEY
DATA_DIR=./data uvicorn app.main:app --reload --port 8000
```

- Виджет: http://localhost:8000 (или http://localhost:8000/widget)
- С предвыбранной услугой: http://localhost:8000/widget?service_id=1
- Админка: http://localhost:8000/admin (вход по `ADMIN_PASSWORD`)

При первом запуске создаются таблицы и 10 услуг по умолчанию. Существующая база
мигрируется автоматически (новые колонки добавляются через `ALTER TABLE`).

## Docker

```bash
docker build -t shax-crm .

docker run -d --name shax-crm -p 8000:8000 \
  -v shax_data:/data \
  -e ADMIN_PASSWORD=секрет \
  -e SECRET_KEY=длинная-случайная-строка \
  -e TELEGRAM_BOT_TOKEN=123456:ABC... \
  -e TELEGRAM_CHAT_ID=123456789 \
  shax-crm
```

База данных хранится в `/data/barbershop.db` — монтируйте volume (`-v shax_data:/data`), чтобы записи сохранялись между перезапусками контейнера. Приложение слушает порт 8000.

### Docker Compose (локально и на сервере)

```bash
cp .env.example .env    # задайте ADMIN_PASSWORD и SECRET_KEY
docker compose up -d --build
```

Чтобы база хранилась в папке `./data` на хосте (рекомендуется на сервере),
создайте рядом файл `docker-compose.override.yml` (он в .gitignore):

```yaml
services:
  web:
    volumes:
      - ./data:/data
```

## Деплой в облако

- **Облачный сервер (VPS) — рекомендуемый способ**: данные хранятся вечно,
  инструкция целиком — в [TUTORIAL.md](TUTORIAL.md), раздел
  «Продакшен: VPS + HTTPS за 15 минут».
- **Timeweb App Platform и прочие PaaS**: репозиторий совместим с пресетом
  «Docker Compose» (в корне лежит `docker-compose.yml` без запрещённых
  платформой директив). Учтите: на App Platform файловая система контейнера
  пересоздаётся при каждом деплое — SQLite-база при обновлении кода
  стирается. Подходит для демонстрации, для реальной работы берите VPS.

## Переменные окружения

| Переменная | По умолчанию | Описание |
| --- | --- | --- |
| `ADMIN_PASSWORD` | — | Пароль входа в `/admin` (обязательно) |
| `SECRET_KEY` | — | Секрет для подписи cookie-сессии администратора |
| `DATA_DIR` | `/data` | Каталог для SQLite-базы `barbershop.db` |
| `TELEGRAM_BOT_TOKEN` | — | Токен бота (уведомления + Mini App); можно задать в админке |
| `TELEGRAM_CHAT_ID` | — | ID чата мастера для уведомлений |
| `TELEGRAM_WEBHOOK_SECRET` | автогенерация | Секрет вебхука (страница «Уведомления» показывает его) |
| `PUBLIC_BASE_URL` | — | Публичный https-адрес — для кнопок в Telegram-сообщениях |
| `VAPID_PUBLIC_KEY` / `VAPID_PRIVATE_KEY` | — | Ключи Web Push (`python scripts/gen_vapid.py` или кнопка в админке) |
| `VAPID_SUBJECT` | `mailto:…` | Отправитель push |
| `REMINDER_LEAD_MIN` | `120` | За сколько минут до записи напоминать |

Приоритет настроек: значения из админки («Уведомления») → переменные окружения.
Если Telegram или VAPID не настроены — приложение работает как обычно, уведомления просто пропускаются.

## API

| Метод | Путь | Описание |
| --- | --- | --- |
| GET | `/api/services` | Список активных услуг + мета (push, бот) |
| GET | `/api/slots?date=YYYY-MM-DD&service_ids=1,3` | Свободные слоты с учётом суммарной длительности |
| POST | `/api/bookings` | Создать запись: `{service_ids, date, time, name, phone, consent, tg_init_data?}` |
| GET | `/api/bookings/{token}` | Данные записи по токену |
| POST | `/api/bookings/{token}/cancel` | Отменить запись по токену |
| POST | `/api/telegram/session` | Проверка initData Mini App + «Мои записи» |
| POST | `/api/telegram/webhook` | Вебхук бота: `/start <token>` — привязка напоминаний, `/stop` — отключение |
| GET | `/api/push/config` | Публичный VAPID-ключ (если push включён) |
| POST | `/api/push/subscribe` | Подписка на push: `{subscription, kind: admin\|client, booking_token?}` |
| POST | `/api/push/unsubscribe` | Отписка |
| POST | `/api/push/test` | Тестовое push-уведомление мастер-устройствам (только админ) |

PWA-файлы: `/manifest.webmanifest` (клиент), `/manifest-admin.webmanifest` (админка),
`/sw.js`, `/icons/*`, `/apple-touch-icon.png`, `/offline.html`.

## Встраивание виджета

```html
<iframe src="https://ваш-домен/widget"
        style="width:100%;height:900px;border:0"
        title="Онлайн-запись в барбершоп У Шаха"></iframe>
```

Виджет открывается на весь контейнер; ссылка с предвыбранной услугой: `/widget?service_id=1`.
Push-уведомления изнутри iframe не включить — для этого есть прямая ссылка и Mini App.

## Правила расписания

- Рабочий день: 11:00–20:30 МСК, ежедневно
- Слот `T` доступен, если:
  - `T` на сетке 30 минут и `T + суммарная длительность ≤ 20:30`;
  - нет пересечений с подтверждёнными записями и временем отдыха мастера;
  - для сегодняшнего дня: `T ≥ текущее время (МСК) + 30 минут`
- Времена хранения и показа — московские (UTC+3)

## Структура проекта

```
app/
  main.py           — маршруты API, виджет, админ-панель, push/telegram-эндпоинты
  scheduling.py     — сетка слотов и проверка занятости
  models.py         — SQLAlchemy-модели (services, bookings, time_off, push_subscriptions, app_settings)
  database.py       — подключение к SQLite (WAL, busy_timeout, мягкая миграция)
  seed.py           — автозаполнение 10 услуг при первом старте
  telegram.py       — уведомления мастеру и клиенту через Bot API
  tg_mini.py        — проверка подписи initData Telegram Mini App
  push.py           — Web Push (VAPID): подписки, рассылки, генерация ключей
  reminders.py      — фоновый планировщик: «скоро запись» и сводка дня
  settings_store.py — настройки поверх .env (редактируются в админке)
  admin_auth.py     — cookie-сессия администратора (HMAC)
  templates/        — Jinja2-шаблоны (виджет, админка, страница уведомлений)
  static/           — sw.js, push.js, манифесты, иконки PWA, offline-страница
scripts/
  smoke_test.py     — смоук-тесты (106 проверок)
  setup_bot.py      — настройка бота: вебхук + кнопка меню Mini App
  gen_vapid.py      — генерация VAPID-ключей для .env
  gen_icons.py      — перегенерация PWA-иконок из logo.svg (нужен cairosvg)
Dockerfile, requirements.txt, .env.example
```

## Тесты

```bash
# поднять сервер в одном терминале
DATA_DIR=./data_test ADMIN_PASSWORD=test-pass-123 uvicorn app.main:app --port 8000

# во втором — запустить смоук-тесты
python scripts/smoke_test.py
```

## Замечания для продакшена

- Tailwind подключён через CDN — для прода можно собрать статику локально, но для виджета этого достаточно
- Запускайте один воркер uvicorn: SQLite не рассчитан на конкурентную запись из нескольких процессов
- Обязательно смените `ADMIN_PASSWORD` и задайте длинный `SECRET_KEY`
- Для Mini App, PWA и push нужен публичный HTTPS-адрес (см. TUTORIAL.md — раздел о продакшене)
