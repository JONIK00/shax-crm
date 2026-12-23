"""Точка входа: FastAPI-приложение CRM и виджета онлайн-записи «У Шаха»."""
import asyncio
import hmac as hmac_mod
import json
import logging
import os
import re
import secrets
import threading
import time
from contextlib import asynccontextmanager
from datetime import date as Date, datetime, timedelta
from pathlib import Path
from typing import Optional
from urllib.parse import quote

from fastapi import BackgroundTasks, Depends, FastAPI, Form, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from starlette.middleware.base import BaseHTTPMiddleware

from . import push as push_mod
from . import reminders as reminders_mod
from . import scheduling as sch
from . import settings_store
from .admin_auth import COOKIE_NAME, is_admin, password_ok, session_value
from .config import ADMIN_PASSWORD
from .database import SessionLocal, get_db, init_db
from .models import AppSetting, Booking, PushSubscription, Service, TimeOff
from .seed import seed_services
from .telegram import (
    KB_ADDRESS,
    KB_BOOK,
    KB_DAY,
    KB_PRICES,
    KB_STATUS,
    KB_SUMMARY,
    SHOP,
    address_buttons,
    address_text,
    book_buttons,
    check_token,
    client_help_text,
    client_reply_kb,
    client_start_caption,
    day_buttons,
    get_bot_username,
    master_menu_text,
    master_photo_file,
    master_photo_url,
    master_reply_kb,
    notify_booking_cancelled,
    notify_booking_created,
    notify_client_cancelled,
    notify_client_created,
    notify_master_summary,
    prices_text,
    send_message,
    send_photo,
    send_photo_file,
    set_bot_ui,
    status_text,
)
from .tg_mini import mini_app_user, validate_init_data

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("shax")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = Path(os.path.join(BASE_DIR, "static"))
templates = Jinja2Templates(directory=os.path.join(BASE_DIR, "templates"))

ICON_FILES = {
    "icon-192.png", "icon-512.png", "icon-maskable-192.png",
    "icon-maskable-512.png", "apple-touch-icon.png",
}

STATUS_LABELS = {
    Booking.STATUS_CONFIRMED: "Подтверждена",
    Booking.STATUS_CAME: "Пришел",
    Booking.STATUS_CANCELLED: "Отмена",
    Booking.STATUS_NO_SHOW: "Не явился",
}
ALLOWED_STATUSES = set(STATUS_LABELS)

WEEKDAY_FULL_RU = (
    "понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье",
)
MONTHS_GEN_RU = (
    "января", "февраля", "марта", "апреля", "мая", "июня",
    "июля", "августа", "сентября", "октября", "ноября", "декабря",
)


# ----------------------------------------------------------------------------
# Jinja-фильтры
# ----------------------------------------------------------------------------

def fmt_phone(digits: str) -> str:
    d = re.sub(r"\D", "", digits or "")
    if len(d) == 11 and d.startswith("7"):
        return f"+7 ({d[1:4]}) {d[4:7]}-{d[7:9]}-{d[9:11]}"
    return digits or ""


def filter_hhmm(minutes: int) -> str:
    return sch.fmt_time(minutes)


def filter_rub(amount: int) -> str:
    return f"{amount:,}".replace(",", " ") + " ₽"


def filter_dur(minutes: int) -> str:
    hours, rest = divmod(int(minutes), 60)
    if hours and rest:
        return f"{hours} ч {rest} мин"
    if hours:
        return f"{hours} ч"
    return f"{minutes} мин"


def filter_ru_date(d) -> str:
    return f"{d.day} {MONTHS_GEN_RU[d.month - 1]} {d.year}"


def filter_ru_weekday(d) -> str:
    return WEEKDAY_FULL_RU[d.weekday()]


def filter_dstr(d) -> str:
    return d.isoformat()


def filter_status(status: str) -> str:
    return STATUS_LABELS.get(status, status)


templates.env.filters["hhmm"] = filter_hhmm
templates.env.filters["rub"] = filter_rub
templates.env.filters["dur"] = filter_dur
templates.env.filters["ru_date"] = filter_ru_date
templates.env.filters["ru_weekday"] = filter_ru_weekday
templates.env.filters["dstr"] = filter_dstr
templates.env.filters["status"] = filter_status
templates.env.filters["phone_fmt"] = fmt_phone

PHONE_RE = re.compile(r"^7\d{10}$")


def normalize_phone(raw: str) -> str:
    digits = re.sub(r"\D", "", raw or "")
    if digits.startswith("8") and len(digits) == 11:
        digits = "7" + digits[1:]
    return digits


# ----------------------------------------------------------------------------
# Приложение
# ----------------------------------------------------------------------------

@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    with SessionLocal() as db:
        created = seed_services(db)
        if created:
            logger.info("Загружено услуг по умолчанию: %d", created)
    if not ADMIN_PASSWORD:
        logger.warning("ADMIN_PASSWORD не задан — вход в админ-панель недоступен")
    # встроенные команды и кнопка меню бота (идемпотентно, в фоне —
    # не блокируем запуск, пока Telegram отвечает)
    def _bg_set_bot_ui() -> None:
        try:
            set_bot_ui()
        except Exception as exc:
            logger.warning("Не удалось обновить меню бота при старте: %s", exc)

    threading.Thread(target=_bg_set_bot_ui, daemon=True).start()

    # long polling апдейтов бота (TELEGRAM_POLLING=1) — когда вебхуки
    # до сервера не доходят (хостер режет входящие от ДЦ Telegram)
    try:
        from . import telegram_polling

        if telegram_polling.polling_enabled():
            telegram_polling.start_polling(handle_bot_update)
    except Exception as exc:
        logger.warning("Не удалось запустить long polling: %s", exc)

    reminder_task = asyncio.create_task(reminders_mod.loop())
    yield
    reminder_task.cancel()
    try:
        await reminder_task
    except asyncio.CancelledError:
        pass


app = FastAPI(
    title="У Шаха — CRM и онлайн-запись",
    description="CRM и виджет онлайн-записи мужской парикмахерской «У Шаха» (Москва, МСК)",
    version="1.0.0",
    lifespan=lifespan,
)

# CORS: API можно вызывать с любых сайтов
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


class FrameAllowMiddleware(BaseHTTPMiddleware):
    """Разрешает встраивание виджета в iframe на любых сайтах."""

    async def dispatch(self, request, call_next):
        response = await call_next(request)
        if "X-Frame-Options" in response.headers:
            del response.headers["X-Frame-Options"]
        response.headers.setdefault("Content-Security-Policy", "frame-ancestors *")
        return response


app.add_middleware(FrameAllowMiddleware)


@app.get("/healthz", include_in_schema=False)
def healthz():
    """Проверка живости для внешнего мониторинга: приложение + БД отвечают."""
    from sqlalchemy import text
    with SessionLocal() as db:
        db.execute(text("SELECT 1"))
    return {"ok": True}

# Статика PWA: service worker и манифесты обязаны отдаваться из корня,
# общие скрипты — с префикса /static
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/sw.js", include_in_schema=False)
def sw_file():
    return FileResponse(
        STATIC_DIR / "sw.js", media_type="application/javascript",
        headers={"Cache-Control": "no-cache"},
    )


@app.get("/manifest.webmanifest", include_in_schema=False)
def manifest_file():
    return FileResponse(
        STATIC_DIR / "manifest.webmanifest", media_type="application/manifest+json",
        headers={"Cache-Control": "no-cache"},
    )


@app.get("/manifest-admin.webmanifest", include_in_schema=False)
def manifest_admin_file():
    return FileResponse(
        STATIC_DIR / "manifest-admin.webmanifest", media_type="application/manifest+json",
        headers={"Cache-Control": "no-cache"},
    )


@app.get("/offline.html", include_in_schema=False)
def offline_file():
    return FileResponse(STATIC_DIR / "offline.html", media_type="text/html")


@app.get("/icons/{filename}", include_in_schema=False)
def icon_file(filename: str):
    if filename not in ICON_FILES:
        raise HTTPException(status_code=404)
    return FileResponse(STATIC_DIR / "icons" / filename, media_type="image/png")


@app.get("/apple-touch-icon.png", include_in_schema=False)
def apple_touch_icon():
    return FileResponse(STATIC_DIR / "icons" / "apple-touch-icon.png", media_type="image/png")


@app.get("/logo.svg", include_in_schema=False)
def logo_file():
    return FileResponse(
        STATIC_DIR / "logo.svg",
        media_type="image/svg+xml",
        headers={"Cache-Control": "public, max-age=86400"},
    )


# Замок + повторная проверка доступности внутри одной транзакции —
# защита от двойного бронирования одного слота.
BOOKING_LOCK = threading.Lock()


# ----------------------------------------------------------------------------
# Вспомогательные функции
# ----------------------------------------------------------------------------

def booking_public(b: Booking) -> dict:
    try:
        services = json.loads(b.services_snapshot or "[]")
    except (ValueError, TypeError):
        services = []
    return {
        "token": b.token,
        "status": b.status,
        "status_label": STATUS_LABELS.get(b.status, b.status),
        "date": b.date.isoformat(),
        "date_ru": f"{b.date.day} {MONTHS_GEN_RU[b.date.month - 1]} {b.date.year}",
        "weekday": WEEKDAY_FULL_RU[b.date.weekday()],
        "start": sch.fmt_time(b.start_min),
        "end": sch.fmt_time(b.end_min),
        "duration_min": b.duration_min,
        "price_total": b.price_total,
        "services": [s.get("name", "") for s in services],
        "client_name": b.client_name,
        "phone_fmt": fmt_phone(b.phone),
        "telegram_linked": bool(b.tg_chat_id or b.tg_user_id),
    }


def snapshot_names(b: Booking) -> list[str]:
    try:
        return [s["name"] for s in json.loads(b.services_snapshot or "[]")]
    except (ValueError, TypeError, KeyError):
        return []


def parse_date_or_none(value: Optional[str]) -> Optional[Date]:
    if not value:
        return None
    try:
        return Date.fromisoformat(value)
    except ValueError:
        return None


# ----------------------------------------------------------------------------
# API: услуги, слоты, записи
# ----------------------------------------------------------------------------

class BookingCreate(BaseModel):
    service_ids: list[int] = Field(min_length=1)
    date: str        # YYYY-MM-DD
    time: str        # HH:MM
    name: str
    phone: str
    consent: bool
    # Подписанные initData Telegram Mini App (если запись идёт из Telegram)
    tg_init_data: Optional[str] = None


def client_meta() -> dict:
    """Мета для фронтенда виджета: доступность push и бота."""
    public_key = settings_store.get_vapid_pair()[0] if push_mod.push_enabled() else ""
    return {
        "push": {"enabled": bool(public_key), "public_key": public_key},
        "bot_username": get_bot_username(),
        "base_url": settings_store.get_public_base_url(),
    }


@app.get("/api/services")
def api_services(db: Session = Depends(get_db)):
    services = db.execute(
        select(Service).where(Service.active.is_(True)).order_by(Service.sort, Service.id)
    ).scalars().all()
    return {
        "today": sch.today_msk().isoformat(),
        "horizon_days": sch.BOOKING_HORIZON_DAYS,
        "services": [s.as_dict() for s in services],
        "meta": client_meta(),
    }


@app.get("/api/slots")
def api_slots(
    date: str = Query(...),
    service_ids: str = Query(...),
    db: Session = Depends(get_db),
):
    day = parse_date_or_none(date)
    if day is None:
        raise HTTPException(status_code=400, detail="Некорректная дата (ожидается YYYY-MM-DD)")
    try:
        ids = [int(x) for x in service_ids.split(",") if x.strip()]
    except ValueError:
        raise HTTPException(status_code=400, detail="Некорректный список услуг")
    if not ids:
        raise HTTPException(status_code=400, detail="Не выбраны услуги")
    services = db.execute(
        select(Service).where(Service.id.in_(ids), Service.active.is_(True))
        .order_by(Service.sort, Service.id)
    ).scalars().all()
    if len(services) != len(set(ids)):
        raise HTTPException(status_code=400, detail="Одна из услуг недоступна")

    duration = sum(s.duration_min for s in services)
    price = sum(s.price for s in services)
    if not sch.is_bookable_date(day):
        return {"date": day.isoformat(), "duration_min": duration, "price_total": price, "slots": []}
    slots = sch.available_slots(db, day, duration)
    return {
        "date": day.isoformat(),
        "duration_min": duration,
        "price_total": price,
        "slots": [sch.fmt_time(t) for t in slots],
    }


@app.post("/api/bookings")
def api_create_booking(
    payload: BookingCreate, background: BackgroundTasks, db: Session = Depends(get_db)
):
    if not payload.consent:
        raise HTTPException(status_code=400, detail="Требуется согласие на обработку персональных данных")
    name = payload.name.strip()
    if not 2 <= len(name) <= 120:
        raise HTTPException(status_code=400, detail="Укажите имя (от 2 до 120 символов)")
    phone = normalize_phone(payload.phone)
    if not PHONE_RE.match(phone):
        raise HTTPException(status_code=400, detail="Телефон должен быть в формате +7 XXX XXX-XX-XX")
    day = parse_date_or_none(payload.date)
    if day is None:
        raise HTTPException(status_code=400, detail="Некорректная дата")
    if not sch.is_bookable_date(day):
        raise HTTPException(status_code=400, detail="Дата вне доступного диапазона записи")
    try:
        start_min = sch.parse_hhmm(payload.time)
    except ValueError:
        raise HTTPException(status_code=400, detail="Некорректное время")
    if start_min % sch.STEP_MIN != 0:
        raise HTTPException(status_code=400, detail="Время должно быть кратно 30 минутам")

    # Привязка Telegram-аккаунта клиента (запись через Mini App).
    # Ошибка проверки initData не должна ломать саму запись.
    tg_user = None
    if payload.tg_init_data:
        token = settings_store.get_telegram_token()
        if token:
            data = validate_init_data(payload.tg_init_data, token)
            if data:
                tg_user = mini_app_user(data)
            else:
                logger.warning("tg_init_data не прошла проверку — запись без привязки Telegram")

    with BOOKING_LOCK:
        services = db.execute(
            select(Service)
            .where(Service.id.in_(payload.service_ids), Service.active.is_(True))
            .order_by(Service.sort, Service.id)
        ).scalars().all()
        if len(services) != len(set(payload.service_ids)):
            raise HTTPException(status_code=400, detail="Одна из услуг недоступна")
        duration = sum(s.duration_min for s in services)
        price = sum(s.price for s in services)
        if start_min not in sch.available_slots(db, day, duration):
            raise HTTPException(
                status_code=409,
                detail="Это время уже занято или недоступно. Выберите другой слот.",
            )
        booking = Booking(
            token=secrets.token_urlsafe(16),
            client_name=name,
            phone=phone,
            date=day,
            start_min=start_min,
            end_min=start_min + duration,
            duration_min=duration,
            price_total=price,
            services_snapshot=json.dumps([s.as_dict() for s in services], ensure_ascii=False),
            tg_user_id=tg_user["id"] if tg_user else None,
            tg_chat_id=tg_user["id"] if tg_user else None,
        )
        # Авто-привязка Telegram по телефону (повторный клиент): если этот номер
        # уже включал напоминания в TG (через Mini App или /start), новая запись
        # привязывается к тому же чату автоматически — клиенту не нужно тапать
        # кнопку заново на каждом визите.
        if tg_user is None:
            prev = db.execute(
                select(Booking)
                .where(Booking.phone == phone, Booking.tg_chat_id.isnot(None))
                .order_by(Booking.created_at.desc())
                .limit(1)
            ).scalars().first()
            if prev is not None:
                booking.tg_user_id = prev.tg_user_id
                booking.tg_chat_id = prev.tg_chat_id
        db.add(booking)
        db.commit()

    # Уведомления — в фоне, ПОСЛЕ ответа клиенту: до 4 сетевых вызовов
    # (Telegram/push, timeout=10 c каждый) не должны задерживать браузер клиента.
    background.add_task(notify_booking_created, booking, source="online")
    background.add_task(push_mod.notify_admins_new_booking, booking)
    background.add_task(notify_client_created, booking)
    background.add_task(push_mod.notify_client_created, booking)
    return {"ok": True, "token": booking.token, "booking": booking_public(booking)}


@app.get("/api/bookings/{token}")
def api_get_booking(token: str, db: Session = Depends(get_db)):
    booking = db.execute(select(Booking).where(Booking.token == token)).scalar_one_or_none()
    if booking is None:
        raise HTTPException(status_code=404, detail="Запись не найдена")
    return {"ok": True, "booking": booking_public(booking)}


@app.post("/api/bookings/{token}/cancel")
def api_cancel_booking(token: str, background: BackgroundTasks, db: Session = Depends(get_db)):
    booking = db.execute(select(Booking).where(Booking.token == token)).scalar_one_or_none()
    if booking is None:
        raise HTTPException(status_code=404, detail="Запись не найдена")
    if booking.status == Booking.STATUS_CANCELLED:
        return {"ok": True, "status": "cancelled", "already": True, "booking": booking_public(booking)}
    if booking.status != Booking.STATUS_CONFIRMED:
        raise HTTPException(status_code=409, detail="Эту запись нельзя отменить самостоятельно")
    booking.status = Booking.STATUS_CANCELLED
    db.commit()
    # Уведомления — в фоне, после ответа (как при создании записи)
    background.add_task(notify_booking_cancelled, booking, by_admin=False)
    background.add_task(push_mod.notify_admins_cancelled, booking, by_admin=False)
    background.add_task(notify_client_cancelled, booking)
    background.add_task(push_mod.notify_client_cancelled, booking)
    return {"ok": True, "status": "cancelled", "booking": booking_public(booking)}


# ----------------------------------------------------------------------------
# Telegram: сессия Mini App и вебхук бота
# ----------------------------------------------------------------------------

MASTER_LINK_TTL_SEC = 15 * 60  # код привязки мастерского чата живёт 15 минут
MASTER_LINK_KEY = "tg:link_code"


def _new_master_link_code(db: Session) -> str:
    """Создаёт одноразовый код привязки (активен только последний)."""
    code = str(400000 + secrets.randbelow(600000))
    value = json.dumps({"code": code, "expires_at": time.time() + MASTER_LINK_TTL_SEC})
    row = db.get(AppSetting, MASTER_LINK_KEY)
    if row is None:
        db.add(AppSetting(key=MASTER_LINK_KEY, value=value))
    else:
        row.value = value
    db.commit()
    return code


def _active_master_link_code(db: Session) -> tuple[str, int]:
    """(код, осталось минут) или ('', 0), если кода нет / он истёк."""
    row = db.get(AppSetting, MASTER_LINK_KEY)
    if row is None:
        return "", 0
    try:
        data = json.loads(row.value)
        code = str(data.get("code", ""))
        expires_at = float(data.get("expires_at", 0))
    except (ValueError, TypeError):
        return "", 0
    if code and expires_at > time.time():
        return code, max(1, round((expires_at - time.time()) / 60))
    return "", 0


class TgSessionIn(BaseModel):
    init_data: str


@app.post("/api/telegram/session")
def api_telegram_session(payload: TgSessionIn, db: Session = Depends(get_db)):
    """Проверка initData и активные записи пользователя Mini App."""
    token = settings_store.get_telegram_token()
    if not token:
        raise HTTPException(status_code=503, detail="Telegram-бот не настроен")
    data = validate_init_data(payload.init_data, token)
    if not data:
        raise HTTPException(status_code=401, detail="Данные Telegram не прошли проверку")
    user = mini_app_user(data)
    if not user:
        raise HTTPException(status_code=400, detail="В initData нет данных пользователя")
    bookings = (
        db.execute(
            select(Booking)
            .where(
                Booking.tg_user_id == user["id"],
                Booking.status == Booking.STATUS_CONFIRMED,
                Booking.date >= sch.today_msk(),
            )
            .order_by(Booking.date, Booking.start_min)
        ).scalars().all()
    )
    return {"ok": True, "user": user, "bookings": [booking_public(b) for b in bookings]}


@app.post("/api/telegram/webhook")
async def api_telegram_webhook(request: Request):
    """Вебхук Telegram (доставка вебхуками должна быть возможна до сервера;
    если хостер режет входящие от Telegram — включите long polling:
    TELEGRAM_POLLING=1 в .env, см. app/telegram_polling.py):
    /start            — меню (клиенту — визитка с фото и кнопками,
                        мастеру — панель);
    /start <код>      — привязать чат клиента к записи (напоминания);
    /book             — кнопка онлайн-записи (Mini App);
    /status           — мои записи клиента;
    /link <код>       — закрепить этот чат как мастерской
                        (код выдаёт админка: «Уведомления»);
    /day              — мастеру: кнопка открытия расписания (Mini App);
    /stop             — отвязать клиентские напоминания.
    Кнопки под полем ввода (reply-клавиатура) шлются тем же текстом
    и обрабатываются здесь же: «📅 Записаться», «📋 Мои записи»,
    «💈 Прайс», «📍 Адрес» (у мастера — «📅 Расписание», «📋 Сводка дня»)."""
    secret = settings_store.get_webhook_secret()
    if not secret or request.headers.get("X-Telegram-Bot-Api-Secret-Token") != secret:
        raise HTTPException(status_code=403, detail="Запрещено")

    try:
        update = await request.json()
    except Exception:
        return {"ok": True}
    await asyncio.to_thread(handle_bot_update, update)
    return {"ok": True}


def handle_bot_update(update: dict) -> dict:
    """Обработка одного апдейта бота — общая для вебхука и long polling."""
    message = update.get("message") or update.get("channel_post") or {}
    text = (message.get("text") or "").strip()
    chat_id = message.get("chat", {}).get("id")
    if not text or not chat_id:
        return {"ok": True}
    with SessionLocal() as db:
        return _dispatch_command(db, message, text, chat_id)


def _dispatch_command(db: Session, message: dict, text: str, chat_id) -> dict:
    """Команды бота и кнопки reply-клавиатуры:
    /start /help /book /status /link /day /stop + кнопки под полем ввода."""
    parts = text.split(maxsplit=1)
    command = parts[0].split("@")[0].lower() if text.startswith("/") else ""
    payload = parts[1].strip() if len(parts) > 1 else ""
    chat_type = (message.get("chat") or {}).get("type", "")
    master_chat = settings_store.get_telegram_chat_id()
    is_master = bool(master_chat and str(chat_id) == str(master_chat))
    reply_kb = master_reply_kb() if is_master else client_reply_kb()

    if command == "/link":
        if not payload:
            send_message(
                chat_id,
                "Напишите так: /link КОД (код — в админке, «Уведомления»).",
                reply_kb=reply_kb,
            )
            return {"ok": True}
        if chat_type != "private":
            send_message(chat_id, "Привязать мастерской чат можно только в личной переписке с ботом.")
            return {"ok": True}
        row = db.get(AppSetting, MASTER_LINK_KEY)
        data: dict = {}
        if row is not None:
            try:
                data = json.loads(row.value)
            except (ValueError, TypeError):
                data = {}
        if (
            str(data.get("code", "")) != payload.strip()
            or float(data.get("expires_at", 0)) <= time.time()
        ):
            send_message(chat_id, "Код неверный или истёк — сгенерируйте новый в админке («Уведомления»).")
            return {"ok": True}
        settings_store.set_setting("TELEGRAM_CHAT_ID", str(chat_id))
        db.delete(row)
        db.commit()
        logger.info("Мастерской чат привязан кодом: %s", chat_id)
        send_message(
            chat_id,
            "Готово — это чат мастера.\n\n"
            "Сюда приходят новые записи, отмены и сводка дня. Расписание — /day.",
            reply_kb=master_reply_kb(),
        )
        # обновить встроенные команды и кнопку меню для этого чата (в фоне)
        threading.Thread(target=set_bot_ui, daemon=True).start()
        return {"ok": True}

    if command == "/start" and payload:
        # /start <код записи> — привязка напоминаний клиента
        booking = (
            db.execute(select(Booking).where(Booking.token == payload)).scalar_one_or_none()
        )
        if booking is None:
            send_message(chat_id, "Не нашли такую запись. Проверьте ссылку или запишитесь заново.")
            return {"ok": True}
        booking.tg_user_id = booking.tg_user_id or chat_id
        booking.tg_chat_id = chat_id
        db.commit()
        send_message(
            chat_id,
            f"Готово! Напомним о записи {booking.date:%d.%m} в {sch.fmt_time(booking.start_min)}.\n"
            f"Отменить напоминания — /stop.",
        )
        return {"ok": True}

    if command in ("/start", "/help"):
        if is_master:
            if command == "/start":
                send_message(chat_id, master_menu_text(), reply_kb=reply_kb)
            else:
                send_message(
                    chat_id,
                    "Команды:\n/day — расписание на сегодня\n/link КОД — перепривязать этот чат",
                    reply_kb=reply_kb,
                )
            return {"ok": True}
        if command == "/start":
            caption = client_start_caption()
            # фото уходит файлом (надёжно даже если Telegram не может скачать
            # картинку с нашего сервера), затем по ссылке, затем просто текст;
            # вместе с фото приходит и постоянная клавиатура с кнопками
            sent = False
            photo_file = master_photo_file()
            if photo_file is not None:
                sent = send_photo_file(chat_id, photo_file, caption, reply_kb=client_reply_kb())
            if not sent:
                photo_url = master_photo_url()
                if photo_url:
                    sent = send_photo(chat_id, photo_url, caption, reply_kb=client_reply_kb())
            if not sent:
                send_message(chat_id, caption, reply_kb=client_reply_kb())
        else:
            send_message(chat_id, client_help_text(), reply_kb=reply_kb)
        return {"ok": True}

    if command == "/book" or text == KB_BOOK:
        if settings_store.get_public_base_url():
            send_message(chat_id, "Выберите услугу, день и время 👇", buttons=book_buttons())
        else:
            send_message(chat_id, f"Онлайн-запись скоро заработает — позвоните: {SHOP['phone']}")
        return {"ok": True}

    if command == "/status" or text == KB_STATUS:
        today = sch.today_msk()
        bookings = db.execute(
            select(Booking)
            .where(
                Booking.tg_chat_id == chat_id,
                Booking.date >= today,
                Booking.status != Booking.STATUS_CANCELLED,
            )
            .order_by(Booking.date, Booking.start_min)
        ).scalars().all()
        if bookings:
            send_message(chat_id, status_text(bookings))
        else:
            send_message(chat_id, "Активных записей нет.", buttons=book_buttons() or None)
        return {"ok": True}

    if text == KB_PRICES:
        services = [
            s.as_dict()
            for s in db.execute(
                select(Service).where(Service.active.is_(True)).order_by(Service.sort, Service.id)
            ).scalars().all()
        ]
        send_message(chat_id, prices_text(services))
        return {"ok": True}

    if text == KB_ADDRESS:
        send_message(chat_id, address_text(), buttons=address_buttons())
        return {"ok": True}

    if command == "/day" or text == KB_DAY:
        if not is_master:
            send_message(chat_id, "Это команда мастера барбершопа.")
            return {"ok": True}
        base = settings_store.get_public_base_url()
        if not base:
            send_message(chat_id, "Публичный адрес CRM ещё не задан (админка → «Уведомления»).")
            return {"ok": True}
        today = sch.today_msk()
        send_message(
            chat_id,
            f"📅 <b>Расписание на {today:%d.%m.%Y}</b>",
            buttons=day_buttons(today),
        )
        return {"ok": True}

    if text == KB_SUMMARY:
        if not is_master:
            send_message(chat_id, "Это кнопка мастера барбершопа.")
            return {"ok": True}
        today = sch.today_msk()
        bookings = db.execute(
            select(Booking)
            .where(Booking.date == today, Booking.status != Booking.STATUS_CANCELLED)
            .order_by(Booking.start_min)
        ).scalars().all()
        notify_master_summary(today, bookings)
        return {"ok": True}

    if command == "/stop":
        # Чат мастера /stop не отвязывает: иначе одно сообщение могло
        # отключить все уведомления о записях.
        if is_master:
            send_message(
                chat_id,
                "Это чат мастера — уведомления о записях отключаются только в админке (Уведомления).",
            )
            return {"ok": True}
        found = db.execute(
            select(Booking).where(Booking.tg_chat_id == chat_id)
        ).scalars().all()
        for b in found:
            b.tg_chat_id = None
            b.tg_user_id = None
        if found:
            db.commit()
        send_message(chat_id, "Напоминания в Telegram отключены. Будем рады видеть вас снова!")
        return {"ok": True}

    # любой другой текст — короткая подсказка (только в личке, чтобы не спамить в группах)
    if chat_type == "private":
        send_message(
            chat_id,
            "Такой команды нет. Кнопки — ниже, список команд — /help.",
            reply_kb=reply_kb,
        )
    return {"ok": True}


# ----------------------------------------------------------------------------
# Web Push: конфиг, подписка, тест
# ----------------------------------------------------------------------------

@app.get("/api/push/config")
def api_push_config():
    public_key = settings_store.get_vapid_pair()[0] if push_mod.push_enabled() else ""
    return {"enabled": bool(public_key), "public_key": public_key}


class PushSubscribeIn(BaseModel):
    subscription: dict
    kind: str = "client"          # admin | client
    booking_token: Optional[str] = None


@app.post("/api/push/subscribe")
def api_push_subscribe(payload: PushSubscribeIn, request: Request, db: Session = Depends(get_db)):
    if not push_mod.push_enabled():
        raise HTTPException(status_code=503, detail="Push не настроен: сгенерируйте VAPID-ключи в админке")
    if payload.kind == "admin" and not is_admin(request):
        raise HTTPException(status_code=403, detail="Требуется вход в админ-панель")
    if payload.kind not in ("admin", "client"):
        raise HTTPException(status_code=400, detail="Некорректный kind")

    sub = payload.subscription or {}
    endpoint = str(sub.get("endpoint") or "")
    keys = sub.get("keys") or {}
    p256dh = str(keys.get("p256dh") or "")
    auth = str(keys.get("auth") or "")
    if not endpoint.startswith("https://") or not p256dh or not auth:
        raise HTTPException(status_code=400, detail="Некорректная подписка")

    existing = (
        db.execute(select(PushSubscription).where(PushSubscription.endpoint == endpoint))
        .scalar_one_or_none()
    )
    if existing is None:
        existing = PushSubscription(endpoint=endpoint)
        db.add(existing)
    existing.p256dh = p256dh
    existing.auth = auth
    existing.kind = payload.kind
    existing.booking_token = payload.booking_token if payload.kind == "client" else None
    existing.last_error = ""
    db.commit()
    return {"ok": True}


class PushUnsubscribeIn(BaseModel):
    endpoint: str


@app.post("/api/push/unsubscribe")
def api_push_unsubscribe(payload: PushUnsubscribeIn, db: Session = Depends(get_db)):
    sub = (
        db.execute(select(PushSubscription).where(PushSubscription.endpoint == payload.endpoint))
        .scalar_one_or_none()
    )
    if sub is not None:
        db.delete(sub)
        db.commit()
    return {"ok": True}


@app.post("/api/push/test")
def api_push_test(request: Request):
    if not is_admin(request):
        raise HTTPException(status_code=403, detail="Требуется вход в админ-панель")
    if not push_mod.push_enabled():
        raise HTTPException(status_code=503, detail="Push не настроен: сгенерируйте VAPID-ключи")
    sent, failed = push_mod.send_test_admin()
    return {"ok": True, "sent": sent, "failed": failed}


# ----------------------------------------------------------------------------
# Страницы: виджет и запись
# ----------------------------------------------------------------------------

@app.get("/", response_class=HTMLResponse)
@app.get("/widget", response_class=HTMLResponse)
def widget_page(request: Request, service_id: Optional[int] = None):
    return templates.TemplateResponse(
        request, "widget.html", {"preselect": service_id}
    )


@app.get("/booking/{token}", response_class=HTMLResponse)
def booking_page(request: Request, token: str, db: Session = Depends(get_db)):
    booking = db.execute(select(Booking).where(Booking.token == token)).scalar_one_or_none()
    if booking is None:
        return templates.TemplateResponse(
            request, "booking_not_found.html", {}, status_code=404
        )
    # Ссылка «Напоминать в Telegram» — только если бот настроен и запись ещё не привязана
    show_tg_link = bool(get_bot_username()) and not (booking.tg_chat_id or booking.tg_user_id)
    return templates.TemplateResponse(
        request, "booking.html", {"b": booking_public(booking), "show_tg_link": show_tg_link, "bot_username": get_bot_username()}
    )


# ----------------------------------------------------------------------------
# Админ-панель: вход/выход
# ----------------------------------------------------------------------------

@app.get("/admin", response_class=HTMLResponse)
def admin_root(request: Request):
    if is_admin(request):
        return RedirectResponse("/admin/day", status_code=303)
    return templates.TemplateResponse(
        request, "admin_login.html", {"error": None, "configured": bool(ADMIN_PASSWORD)}
    )


@app.post("/admin/login")
def admin_login(request: Request, password: str = Form(...)):
    if not password_ok(password):
        return templates.TemplateResponse(
            request,
            "admin_login.html",
            {"error": "Неверный пароль", "configured": True},
            status_code=401,
        )
    response = RedirectResponse("/admin/day", status_code=303)
    response.set_cookie(
        COOKIE_NAME, session_value(), httponly=True, samesite="lax", max_age=60 * 60 * 24 * 30
    )
    return response


@app.post("/admin/logout")
def admin_logout():
    response = RedirectResponse("/admin", status_code=303)
    response.delete_cookie(COOKIE_NAME)
    return response


# ----------------------------------------------------------------------------
# Админ-панель: расписание дня
# ----------------------------------------------------------------------------

@app.get("/admin/day", response_class=HTMLResponse)
def admin_day(
    request: Request,
    date: Optional[str] = Query(None),
    msg: str = Query(""),
    db: Session = Depends(get_db),
):
    if not is_admin(request):
        return RedirectResponse("/admin", status_code=303)

    day = parse_date_or_none(date) or sch.today_msk()
    bookings = db.execute(
        select(Booking).where(Booking.date == day).order_by(Booking.start_min)
    ).scalars().all()

    items = []
    for b in bookings:
        items.append({
            "id": b.id,
            "token": b.token,
            "start_hhmm": sch.fmt_time(b.start_min),
            "end_hhmm": sch.fmt_time(b.end_min),
            "client_name": b.client_name,
            "phone": b.phone,
            "phone_fmt": fmt_phone(b.phone),
            "services_ru": ", ".join(snapshot_names(b)),
            "duration_min": b.duration_min,
            "price_total": b.price_total,
            "status": b.status,
            "status_label": STATUS_LABELS.get(b.status, b.status),
            "admin_note": b.admin_note,
        })

    offs = db.execute(select(TimeOff).where(TimeOff.date == day)).scalars().all()
    off_items = []
    for off in offs:
        if off.start_min is None:
            rng = "Весь день"
        else:
            rng = f"{sch.fmt_time(off.start_min)}–{sch.fmt_time(off.end_min)}"
        off_items.append({"id": off.id, "range": rng, "note": off.note})

    revenue = sum(b.price_total for b in bookings if b.status != Booking.STATUS_CANCELLED)
    stats = {
        "total": len(items),
        "confirmed": sum(1 for b in bookings if b.status == Booking.STATUS_CONFIRMED),
        "revenue": revenue,
    }

    services = db.execute(
        select(Service).where(Service.active.is_(True)).order_by(Service.sort, Service.id)
    ).scalars().all()
    times = [sch.fmt_time(t) for t in sch.grid_slots(sch.STEP_MIN)]
    times_end = [
        sch.fmt_time(t)
        for t in range(sch.WORK_START_MIN + sch.STEP_MIN, sch.WORK_END_MIN + 1, sch.STEP_MIN)
    ]

    return templates.TemplateResponse(
        request,
        "admin_day.html",
        {
            "day": day,
            "today": sch.today_msk(),
            "prev_day": day - timedelta(days=1),
            "next_day": day + timedelta(days=1),
            "bookings": items,
            "offs": off_items,
            "stats": stats,
            "msg": msg,
            "services": services,
            "times": times,
            "times_end": times_end,
        },
    )


def _day_redirect(day: Date, msg: str) -> RedirectResponse:
    return RedirectResponse(f"/admin/day?date={day.isoformat()}&msg={quote(msg)}", status_code=303)


@app.post("/admin/bookings/add")
def admin_add_booking(
    request: Request,
    date: str = Form(...),
    time: str = Form(...),
    service_ids: Optional[list[int]] = Form(None),
    name: str = Form(...),
    phone: str = Form(""),
    db: Session = Depends(get_db),
):
    if not is_admin(request):
        return RedirectResponse("/admin", status_code=303)

    day = parse_date_or_none(date)
    if day is None:
        return _day_redirect(sch.today_msk(), "Некорректная дата")
    client_name = name.strip()
    if not 2 <= len(client_name) <= 120:
        return _day_redirect(day, "Укажите имя клиента")
    if not service_ids:
        return _day_redirect(day, "Выберите хотя бы одну услугу")
    try:
        start_min = sch.parse_hhmm(time)
    except ValueError:
        return _day_redirect(day, "Некорректное время")

    raw_phone = phone.strip()
    phone_digits = normalize_phone(raw_phone) if raw_phone else ""
    if raw_phone and not PHONE_RE.match(phone_digits):
        return _day_redirect(day, "Телефон должен быть в формате +7 XXX XXX-XX-XX")

    with BOOKING_LOCK:
        services = db.execute(
            select(Service).where(Service.id.in_(service_ids), Service.active.is_(True))
            .order_by(Service.sort, Service.id)
        ).scalars().all()
        if len(services) != len(set(service_ids)):
            return _day_redirect(day, "Одна из услуг недоступна")
        duration = sum(s.duration_min for s in services)
        price = sum(s.price for s in services)
        # Для ручных записей правило "+30 минут от текущего времени" не применяется
        if start_min not in sch.available_slots(db, day, duration, enforce_lead=False):
            return _day_redirect(day, f"Время {time} занято или недоступно")
        booking = Booking(
            token=secrets.token_urlsafe(16),
            client_name=client_name,
            phone=phone_digits,
            date=day,
            start_min=start_min,
            end_min=start_min + duration,
            duration_min=duration,
            price_total=price,
            services_snapshot=json.dumps([s.as_dict() for s in services], ensure_ascii=False),
        )
        db.add(booking)
        db.commit()

    notify_booking_created(booking, source="admin")
    return _day_redirect(day, "Запись добавлена")


@app.post("/admin/bookings/{booking_id}/status")
def admin_set_status(
    request: Request,
    booking_id: int,
    status: str = Form(...),
    date: str = Form(...),
    db: Session = Depends(get_db),
):
    if not is_admin(request):
        return RedirectResponse("/admin", status_code=303)
    day = parse_date_or_none(date) or sch.today_msk()
    if status not in ALLOWED_STATUSES:
        return _day_redirect(day, "Неизвестный статус")
    booking = db.get(Booking, booking_id)
    if booking is None:
        return _day_redirect(day, "Запись не найдена")
    was = booking.status
    booking.status = status
    db.commit()
    if status == Booking.STATUS_CANCELLED and was != Booking.STATUS_CANCELLED:
        notify_booking_cancelled(booking, by_admin=True)
        push_mod.notify_admins_cancelled(booking, by_admin=True)
        notify_client_cancelled(booking)
        push_mod.notify_client_cancelled(booking)
    return _day_redirect(day, "Статус обновлён")


@app.post("/admin/bookings/{booking_id}/note")
def admin_save_note(
    request: Request,
    booking_id: int,
    note: str = Form(""),
    date: str = Form(...),
    db: Session = Depends(get_db),
):
    if not is_admin(request):
        return RedirectResponse("/admin", status_code=303)
    day = parse_date_or_none(date) or sch.today_msk()
    booking = db.get(Booking, booking_id)
    if booking is None:
        return _day_redirect(day, "Запись не найдена")
    booking.admin_note = note.strip()[:500]
    db.commit()
    return _day_redirect(day, "Заметка сохранена")


@app.post("/admin/timeoff/add")
def admin_timeoff_add(
    request: Request,
    date: str = Form(...),
    whole_day: Optional[str] = Form(None),
    start: str = Form(""),
    end: str = Form(""),
    note: str = Form(""),
    db: Session = Depends(get_db),
):
    if not is_admin(request):
        return RedirectResponse("/admin", status_code=303)
    day = parse_date_or_none(date)
    if day is None:
        return _day_redirect(sch.today_msk(), "Некорректная дата")

    if whole_day:
        off = TimeOff(date=day, start_min=None, end_min=None, note=note.strip()[:200])
    else:
        try:
            start_min = sch.parse_hhmm(start)
            end_min = sch.parse_hhmm(end)
        except ValueError:
            return _day_redirect(day, "Укажите время начала и конца отдыха")
        if start_min >= end_min:
            return _day_redirect(day, "Начало отдыха должно быть раньше конца")
        off = TimeOff(date=day, start_min=start_min, end_min=end_min, note=note.strip()[:200])
    db.add(off)
    db.commit()
    return _day_redirect(day, "Время заблокировано")


@app.post("/admin/timeoff/{off_id}/delete")
def admin_timeoff_delete(
    request: Request, off_id: int, date: str = Form(...), db: Session = Depends(get_db)
):
    if not is_admin(request):
        return RedirectResponse("/admin", status_code=303)
    day = parse_date_or_none(date) or sch.today_msk()
    off = db.get(TimeOff, off_id)
    if off is not None:
        db.delete(off)
        db.commit()
    return _day_redirect(day, "Блокировка снята")


# ----------------------------------------------------------------------------
# Админ-панель: услуги
# ----------------------------------------------------------------------------

@app.get("/admin/services", response_class=HTMLResponse)
def admin_services_page(request: Request, msg: str = Query(""), db: Session = Depends(get_db)):
    if not is_admin(request):
        return RedirectResponse("/admin", status_code=303)
    services = db.execute(select(Service).order_by(Service.sort, Service.id)).scalars().all()
    return templates.TemplateResponse(
        request, "admin_services.html", {"services": services, "msg": msg}
    )


def _svc_redirect(msg: str) -> RedirectResponse:
    return RedirectResponse(f"/admin/services?msg={quote(msg)}", status_code=303)


def _validate_service(name: str, duration_min: int, price: int) -> Optional[str]:
    if not 3 <= len(name) <= 200:
        return "Название услуги: от 3 до 200 символов"
    if not 5 <= duration_min <= 240:
        return "Длительность: от 5 до 240 минут"
    if not 0 <= price <= 1_000_000:
        return "Цена: от 0 до 1 000 000"
    return None


@app.post("/admin/services/add")
def admin_service_add(
    request: Request,
    name: str = Form(...),
    duration_min: int = Form(...),
    price: int = Form(...),
    db: Session = Depends(get_db),
):
    if not is_admin(request):
        return RedirectResponse("/admin", status_code=303)
    error = _validate_service(name.strip(), duration_min, price)
    if error:
        return _svc_redirect(error)
    max_sort = db.execute(select(func.max(Service.sort))).scalar_one() or 0
    db.add(Service(name=name.strip(), duration_min=duration_min, price=price, active=True, sort=max_sort + 1))
    db.commit()
    return _svc_redirect("Услуга добавлена")


@app.post("/admin/services/{service_id}/edit")
def admin_service_edit(
    request: Request,
    service_id: int,
    name: str = Form(...),
    duration_min: int = Form(...),
    price: int = Form(...),
    active: Optional[str] = Form(None),
    db: Session = Depends(get_db),
):
    if not is_admin(request):
        return RedirectResponse("/admin", status_code=303)
    service = db.get(Service, service_id)
    if service is None:
        return _svc_redirect("Услуга не найдена")
    error = _validate_service(name.strip(), duration_min, price)
    if error:
        return _svc_redirect(error)
    service.name = name.strip()
    service.duration_min = duration_min
    service.price = price
    service.active = active is not None
    db.commit()
    return _svc_redirect("Услуга сохранена")


# ----------------------------------------------------------------------------
# Админ-панель: уведомления (Telegram + Web Push)
# ----------------------------------------------------------------------------

def _notif_redirect(msg: str) -> RedirectResponse:
    return RedirectResponse(f"/admin/notifications?msg={quote(msg)}", status_code=303)


@app.get("/admin/notifications", response_class=HTMLResponse)
def admin_notifications_page(
    request: Request,
    msg: str = Query(""),
    db: Session = Depends(get_db),
):
    if not is_admin(request):
        return RedirectResponse("/admin", status_code=303)
    summary = settings_store.setting_summary()
    admin_subs = db.execute(
        select(func.count(PushSubscription.id)).where(PushSubscription.kind == "admin")
    ).scalar_one()
    client_subs = db.execute(
        select(func.count(PushSubscription.id)).where(PushSubscription.kind == "client")
    ).scalar_one()
    bot_username = get_bot_username()
    base_url = settings_store.get_public_base_url()
    link_code, link_minutes = _active_master_link_code(db)
    return templates.TemplateResponse(
        request,
        "admin_notifications.html",
        {
            "msg": msg,
            "settings": summary,
            "bot_username": bot_username,
            "base_url": base_url,
            "link_code": link_code,
            "link_minutes": link_minutes,
            "webhook_secret": settings_store.get_webhook_secret(),
            "push_enabled": push_mod.push_enabled(),
            "admin_subs": admin_subs,
            "client_subs": client_subs,
        },
    )


@app.post("/admin/notifications/save")
def admin_notifications_save(
    request: Request,
    bot_token: str = Form(""),
    chat_id: str = Form(""),
    base_url: str = Form(""),
):
    if not is_admin(request):
        return RedirectResponse("/admin", status_code=303)

    bot_token = bot_token.strip()
    if bot_token:
        check = check_token(bot_token)
        if not check["ok"]:
            return _notif_redirect(f"Токен бота не принят: {check['error']}")
        settings_store.set_setting("TELEGRAM_BOT_TOKEN", bot_token)
        # сменился бот — сбросим кэш юзернейма
        from .telegram import _bot_username_cache
        _bot_username_cache.pop(bot_token, None)
    elif settings_store.is_overridden("TELEGRAM_BOT_TOKEN"):
        # пустое поле = вернуться к значению из окружения
        settings_store.set_setting("TELEGRAM_BOT_TOKEN", "")

    if chat_id.strip():
        if not re.fullmatch(r"-?\d{4,}", chat_id.strip()):
            return _notif_redirect("ID чата должен быть числом (узнать: @userinfobot)")
        settings_store.set_setting("TELEGRAM_CHAT_ID", chat_id.strip())
    elif settings_store.is_overridden("TELEGRAM_CHAT_ID"):
        settings_store.set_setting("TELEGRAM_CHAT_ID", "")

    if base_url.strip():
        url = base_url.strip()
        if not url.startswith("https://"):
            return _notif_redirect("Публичный адрес должен начинаться с https://")
        settings_store.set_setting("PUBLIC_BASE_URL", url)
    elif settings_store.is_overridden("PUBLIC_BASE_URL"):
        settings_store.set_setting("PUBLIC_BASE_URL", "")

    return _notif_redirect("Настройки сохранены")


@app.post("/admin/notifications/linkcode")
def admin_notifications_linkcode(request: Request, db: Session = Depends(get_db)):
    """Новый одноразовый код привязки мастерского чата (/link КОД)."""
    if not is_admin(request):
        return RedirectResponse("/admin", status_code=303)
    code = _new_master_link_code(db)
    return _notif_redirect(f"Код {code}: напишите боту /link {code} в течение 15 минут")


@app.post("/admin/notifications/botmenu")
def admin_notifications_botmenu(request: Request):
    """Перерегистрировать встроенные команды и кнопку меню бота."""
    if not is_admin(request):
        return RedirectResponse("/admin", status_code=303)
    result = set_bot_ui()
    parts = result.get("parts") or {}
    if not parts:
        return _notif_redirect("Сначала задайте токен бота в форме выше")
    failed = [k for k, v in parts.items() if not v]
    if failed:
        return _notif_redirect("Не обновилось: " + ", ".join(failed))
    return _notif_redirect("Меню бота обновлено: " + ", ".join(parts))


@app.post("/admin/notifications/vapid")
def admin_notifications_vapid(request: Request):
    if not is_admin(request):
        return RedirectResponse("/admin", status_code=303)
    try:
        public, private = push_mod.generate_vapid_pair()
    except Exception as exc:
        return _notif_redirect(f"Не удалось сгенерировать ключи: {exc}")
    settings_store.set_setting("VAPID_PUBLIC_KEY", public)
    settings_store.set_setting("VAPID_PRIVATE_KEY", private)
    return _notif_redirect("VAPID-ключи сгенерированы — Web Push включён. Старые подписки устареют, включите уведомления заново.")


# ----------------------------------------------------------------------------
# Вход мастера в админку из Telegram (Mini App, без пароля)
# ----------------------------------------------------------------------------

@app.get("/admin/mini", response_class=HTMLResponse)
def admin_mini(request: Request):
    """Заглушка-вход для Mini App: авторизует мастера по initData (подпись
    Telegram) и отправляет в расписание. Открывается кнопкой из бота (/day)."""
    return templates.TemplateResponse(request, "admin_mini.html", {})


class MiniAuthIn(BaseModel):
    init_data: str


@app.post("/admin/mini-auth")
def admin_mini_auth(payload: MiniAuthIn, request: Request):
    """Пускает в админку без пароля, если initData подписан ботом и
    пользователь — привязанный мастер (TELEGRAM_CHAT_ID)."""
    token = settings_store.get_telegram_token()
    if not token:
        raise HTTPException(status_code=403, detail="Бот ещё не настроен (админка → «Уведомления»).")
    data = validate_init_data(payload.init_data, token)
    user = mini_app_user(data or {})
    master = settings_store.get_telegram_chat_id()
    logger.info("mini-auth: user=%r master=%r", (user or {}).get("id"), master)
    if not user or not master or str(user["id"]) != str(master):
        raise HTTPException(status_code=403, detail="Это панель мастера барбершопа.")
    response = JSONResponse({"ok": True})
    response.set_cookie(
        COOKIE_NAME, session_value(), httponly=True, samesite="lax", max_age=60 * 60 * 24 * 30
    )
    return response
