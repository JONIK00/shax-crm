"""Точка входа: FastAPI-приложение CRM и виджета онлайн-записи «У Шаха»."""
import hmac as hmac_mod
import json
import logging
import os
import re
import secrets
import threading
from contextlib import asynccontextmanager
from datetime import date as Date, timedelta
from typing import Optional
from urllib.parse import quote

from fastapi import Depends, FastAPI, Form, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from starlette.middleware.base import BaseHTTPMiddleware

from . import scheduling as sch
from .admin_auth import COOKIE_NAME, is_admin, password_ok, session_value
from .config import ADMIN_PASSWORD
from .database import SessionLocal, get_db, init_db
from .models import Booking, Service, TimeOff
from .seed import seed_services
from .telegram import notify_booking_cancelled, notify_booking_created

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("shax")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
templates = Jinja2Templates(directory=os.path.join(BASE_DIR, "templates"))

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
    yield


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


@app.get("/api/services")
def api_services(db: Session = Depends(get_db)):
    services = db.execute(
        select(Service).where(Service.active.is_(True)).order_by(Service.sort, Service.id)
    ).scalars().all()
    return {
        "today": sch.today_msk().isoformat(),
        "horizon_days": sch.BOOKING_HORIZON_DAYS,
        "services": [s.as_dict() for s in services],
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
def api_create_booking(payload: BookingCreate, db: Session = Depends(get_db)):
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
        )
        db.add(booking)
        db.commit()

    notify_booking_created(booking, source="online")
    return {"ok": True, "token": booking.token, "booking": booking_public(booking)}


@app.get("/api/bookings/{token}")
def api_get_booking(token: str, db: Session = Depends(get_db)):
    booking = db.execute(select(Booking).where(Booking.token == token)).scalar_one_or_none()
    if booking is None:
        raise HTTPException(status_code=404, detail="Запись не найдена")
    return {"ok": True, "booking": booking_public(booking)}


@app.post("/api/bookings/{token}/cancel")
def api_cancel_booking(token: str, db: Session = Depends(get_db)):
    booking = db.execute(select(Booking).where(Booking.token == token)).scalar_one_or_none()
    if booking is None:
        raise HTTPException(status_code=404, detail="Запись не найдена")
    if booking.status == Booking.STATUS_CANCELLED:
        return {"ok": True, "status": "cancelled", "already": True, "booking": booking_public(booking)}
    if booking.status != Booking.STATUS_CONFIRMED:
        raise HTTPException(status_code=409, detail="Эту запись нельзя отменить самостоятельно")
    booking.status = Booking.STATUS_CANCELLED
    db.commit()
    notify_booking_cancelled(booking, by_admin=False)
    return {"ok": True, "status": "cancelled", "booking": booking_public(booking)}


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
    return templates.TemplateResponse(request, "booking.html", {"b": booking_public(booking)})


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
