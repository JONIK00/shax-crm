"""Web Push (VAPID) для установленных PWA-приложений.

Админские подписки (kind='admin') получают всё: новые записи, отмены,
сводку дня и напоминания «скоро запись». Клиентские (kind='client')
привязаны к конкретной записи и получают только события по ней.

Если pywebpush не установлен или VAPID-ключи не заданы — модуль отключается,
приложение продолжает работать (уведомления только в Telegram).
"""
from __future__ import annotations

import json
import logging

from sqlalchemy import select

from . import scheduling as sch
from .database import SessionLocal
from .models import Booking, PushSubscription
from .settings_store import get_vapid_pair, get_vapid_subject

logger = logging.getLogger("shax.push")

try:  # pywebpush — необязательная зависимость
    from pywebpush import WebPushException, webpush

    WEBPUSH_AVAILABLE = True
except ImportError:  # pragma: no cover
    WEBPUSH_AVAILABLE = False
    logger.warning("pywebpush не установлен — Web Push отключён")


def generate_vapid_pair() -> tuple[str, str]:
    """Генерирует пару VAPID-ключей: (публичный base64url, приватный PEM)."""
    import base64

    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    key = ec.generate_private_key(ec.SECP256R1())
    private_pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    public_point = key.public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )
    public_b64 = base64.urlsafe_b64encode(public_point).rstrip(b"=").decode()
    return public_b64, private_pem


def _normalize_private_key(value: str) -> str:
    """PEM целиком или в формате pem64:… (из scripts/gen_vapid.py)."""
    if value.startswith("pem64:"):
        import base64

        try:
            return base64.standard_b64decode(value[len("pem64:"):]).decode()
        except Exception:
            return ""
    return value


def push_enabled() -> bool:
    if not WEBPUSH_AVAILABLE:
        return False
    public, private = get_vapid_pair()
    return bool(public and private and _normalize_private_key(private))


def _send(sub: PushSubscription, payload: dict, ttl: int = 3600) -> bool:
    """Отправка одной подписке. False — подписка умерла, её нужно удалить."""
    if not push_enabled():
        return False
    public, private = get_vapid_pair()
    private = _normalize_private_key(private)
    try:
        webpush(
            subscription_info={
                "endpoint": sub.endpoint,
                "keys": {"p256dh": sub.p256dh, "auth": sub.auth},
            },
            data=json.dumps(payload, ensure_ascii=False),
            ttl=ttl,
            vapid_private_key=private,
            vapid_claims={"sub": get_vapid_subject() or "mailto:admin@example.com"},
        )
        return True
    except WebPushException as exc:
        status = getattr(getattr(exc, "response", None), "status_code", None)
        detail = str(exc)[:200]
        if status in (404, 410):
            logger.info("Push-подписка удалена браузером (endpoint %s…): %s", sub.endpoint[:40], status)
            return False
        logger.warning("Push не доставлен (%s…): %s", sub.endpoint[:40], detail)
        return False
    except Exception as exc:  # сеть и прочее не должны ломать вызывающий код
        logger.warning("Push-ошибка (%s…): %s", sub.endpoint[:40], exc)
        return False


def _broadcast(subs: list[PushSubscription], payload: dict) -> tuple[int, int]:
    sent = failed = 0
    dead: list[PushSubscription] = []
    with SessionLocal() as db:
        for sub in subs:
            ok = _send(sub, payload)
            if ok:
                sent += 1
            else:
                failed += 1
                dead.append(sub)
        for sub in dead:
            row = db.get(PushSubscription, sub.id)
            if row is not None:
                db.delete(row)
        if dead:
            db.commit()
    return sent, failed


# ----------------------------------------------------------------------------
# Админские уведомления (на все устройства мастера)
# ----------------------------------------------------------------------------

def _admin_subs() -> list[PushSubscription]:
    with SessionLocal() as db:
        return list(
            db.execute(
                select(PushSubscription).where(PushSubscription.kind == "admin")
            ).scalars().all()
        )


def _booking_brief(b: Booking) -> str:
    return (
        f"{b.client_name} · {b.date:%d.%m} {sch.fmt_time(b.start_min)}–{sch.fmt_time(b.end_min)}"
        f" · {b.price_total} ₽"
    )


def notify_admins_new_booking(b: Booking) -> None:
    if not push_enabled():
        return
    phone = f" · +{b.phone}" if b.phone else ""
    _broadcast(
        _admin_subs(),
        {
            "title": "Новая запись",
            "body": _booking_brief(b) + phone,
            "url": f"/admin/day?date={b.date.isoformat()}",
            "tag": f"new-{b.id}",
        },
    )


def notify_admins_cancelled(b: Booking, by_admin: bool) -> None:
    if not push_enabled():
        return
    who = "мастером" if by_admin else "клиентом"
    _broadcast(
        _admin_subs(),
        {
            "title": "Запись отменена",
            "body": f"{who}: {_booking_brief(b)}",
            "url": f"/admin/day?date={b.date.isoformat()}",
            "tag": f"cancel-{b.id}",
        },
    )


def notify_admins_summary(day, count: int, revenue: int, first: str) -> None:
    if not push_enabled():
        return
    body = f"Записей: {count} · {revenue:,} ₽".replace(",", " ")
    if first:
        body += f" · первая в {first}"
    _broadcast(_admin_subs(), {"title": f"Расписание на {day:%d.%m}", "body": body, "url": "/admin/day", "tag": "summary"})


def notify_admins_soon(b: Booking, when_text: str) -> None:
    if not push_enabled():
        return
    _broadcast(
        _admin_subs(),
        {
            "title": f"{when_text}: запись",
            "body": _booking_brief(b) + (f" · +{b.phone}" if b.phone else ""),
            "url": "/admin/day",
            "tag": f"soon-{b.id}",
        },
    )


# ----------------------------------------------------------------------------
# Клиентские уведомления (по конкретной записи)
# ----------------------------------------------------------------------------

def _client_subs(token: str) -> list[PushSubscription]:
    with SessionLocal() as db:
        return list(
            db.execute(
                select(PushSubscription).where(
                    PushSubscription.kind == "client",
                    PushSubscription.booking_token == token,
                )
            ).scalars().all()
        )


def _client_text(b: Booking, title: str, body: str) -> dict:
    return {"title": title, "body": body, "url": f"/booking/{b.token}", "tag": f"booking-{b.id}"}


def notify_client_created(b: Booking) -> None:
    if not push_enabled():
        return
    payload = _client_text(
        b,
        "Вы записаны к Шаху",
        f"{b.date:%d.%m} в {sch.fmt_time(b.start_min)} · {b.duration_min} мин · {b.price_total} ₽",
    )
    _broadcast(_client_subs(b.token), payload)


def notify_client_cancelled(b: Booking) -> None:
    if not push_enabled():
        return
    _broadcast(
        _client_subs(b.token),
        _client_text(b, "Запись отменена", f"{b.date:%d.%m} в {sch.fmt_time(b.start_min)} — запись отменена"),
    )


def notify_client_soon(b: Booking, when_text: str) -> None:
    if not push_enabled():
        return
    _broadcast(
        _client_subs(b.token),
        _client_text(b, "Напоминаем о записи", f"{when_text} — {b.date:%d.%m} в {sch.fmt_time(b.start_min)}, У Шаха"),
    )


def send_test_admin() -> tuple[int, int]:
    return _broadcast(_admin_subs(), {"title": "Тестовое уведомление", "body": "Push работает! Это сообщение увидит только мастер.", "url": "/admin/notifications", "tag": "test"})


# ----------------------------------------------------------------------------
# Уборка
# ----------------------------------------------------------------------------

def cleanup_client_subs() -> None:
    """Удаляет клиентские подписки, чьи записи прошли или отменены."""
    with SessionLocal() as db:
        subs = db.execute(
            select(PushSubscription).where(PushSubscription.kind == "client")
        ).scalars().all()
        today = sch.today_msk()
        dead = []
        for sub in subs:
            booking = (
                db.execute(select(Booking).where(Booking.token == sub.booking_token)).scalar_one_or_none()
                if sub.booking_token
                else None
            )
            if booking is None or booking.status != Booking.STATUS_CONFIRMED or booking.date < today:
                dead.append(sub)
        for sub in dead:
            db.delete(sub)
        if dead:
            db.commit()
            logger.info("Удалено устаревших push-подписок: %d", len(dead))
