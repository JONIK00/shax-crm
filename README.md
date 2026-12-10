# У Шаха — CRM и виджет онлайн-записи

CRM-система и виджет онлайн-записи для мужской парикмахерской «У Шаха» (Москва, один мастер — Шах).

## Возможности

- Онлайн-запись в 3 шага: услуги (можно несколько) → дата и свободное время → имя, телефон, согласие на обработку персональных данных
- Автоматический расчёт суммарной длительности и стоимости выбранных услуг
- Сетка слотов 30 минут, рабочий день 11:00–20:30 МСК, ежедневно
- Защита от двойного бронирования: замок + повторная проверка доступности в одной транзакции
- Отмена записи клиентом по уникальной ссылке (token)
- Уведомления в Telegram при создании и отмене записи
- Админ-панель: расписание по дням, ручное добавление записей, статусы (Пришел / Отмена / Не явился), заметки о клиентах, редактирование услуг и цен, блокировка целых дней и отдельных интервалов (отдых)
- Виджет можно встраивать в любые сайты через iframe (CORS разрешён, `X-Frame-Options` не ставится)

## Стек

Python 3.11 · FastAPI · SQLAlchemy + SQLite · Jinja2 · Tailwind CSS (CDN) · Alpine.js · httpx (Telegram Bot API) · Docker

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

При первом запуске создаются таблицы и 10 услуг по умолчанию.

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

## Переменные окружения

| Переменная | По умолчанию | Описание |
| --- | --- | --- |
| `ADMIN_PASSWORD` | — | Пароль входа в `/admin` (обязательно) |
| `SECRET_KEY` | — | Секрет для подписи cookie-сессии администратора |
| `DATA_DIR` | `/data` | Каталог для SQLite-базы `barbershop.db` |
| `TELEGRAM_BOT_TOKEN` | — | Токен бота для уведомлений (необязательно) |
| `TELEGRAM_CHAT_ID` | — | ID чата для уведомлений (необязательно) |

Если Telegram не настроен, приложение работает как обычно — уведомления просто пропускаются.

## API

| Метод | Путь | Описание |
| --- | --- | --- |
| GET | `/api/services` | Список активных услуг |
| GET | `/api/slots?date=YYYY-MM-DD&service_ids=1,3` | Свободные слоты с учётом суммарной длительности |
| POST | `/api/bookings` | Создать запись: `{service_ids, date, time, name, phone, consent}` |
| GET | `/api/bookings/{token}` | Данные записи по токену |
| POST | `/api/bookings/{token}/cancel` | Отменить запись по токену |

## Встраивание виджета

```html
<iframe src="https://ваш-домен/widget"
        style="width:100%;height:900px;border:0"
        title="Онлайн-запись в барбершоп У Шаха"></iframe>
```

Виджет открывается на весь контейнер; ссылка с предвыбранной услугой: `/widget?service_id=1`.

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
  main.py        — маршруты API, виджет, админ-панель
  scheduling.py  — сетка слотов и проверка занятости
  models.py      — SQLAlchemy-модели (services, bookings, time_off)
  database.py    — подключение к SQLite (WAL, busy_timeout)
  seed.py        — автозаполнение 10 услуг при первом старте
  telegram.py    — уведомления через Telegram Bot API
  admin_auth.py  — cookie-сессия администратора (HMAC)
  templates/     — Jinja2-шаблоны (виджет, админка)
scripts/
  smoke_test.py  — смоук-тесты API и админки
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
