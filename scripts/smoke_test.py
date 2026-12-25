#!/usr/bin/env python3
"""Смоук-тесты CRM «У Шаха»: запускать при поднятом сервере.

BASE_URL=http://127.0.0.1:8000 ADMIN_PASSWORD=test-pass-123 python scripts/smoke_test.py
"""
import hashlib
import hmac
import json
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import httpx

BASE = os.getenv("BASE_URL", "http://127.0.0.1:8000")
PW = os.getenv("ADMIN_PASSWORD", "test-pass-123")
COOKIE = "shax_admin"
MSK = timezone(timedelta(hours=3))

PASS = 0
FAIL = 0
FAILURES = []


def check(name, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ok  {name}")
    else:
        FAIL += 1
        FAILURES.append(f"{name} {extra}")
        print(f" FAIL {name} {extra}")


def msk_now():
    return datetime.now(MSK)


def dstr(d):
    return d.isoformat()


def parse_mm(s):
    h, m = s.split(":")
    return int(h) * 60 + int(m)


def main():
    c = httpx.Client(base_url=BASE, timeout=20)

    # ---------- 0. Оффлайн-проверки модуля telegram (визуал бота) ----------
    try:
        os.environ.setdefault("PUBLIC_BASE_URL", "https://crm.example")
        sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        from app import telegram as tg

        txt = tg.client_start_text()
        check("старт: короткая визитка (имя и адрес)", "У Шаха" in txt and "ул. Михайлова, 39" in txt)
        check("старт: без блока услуг и длинных абзацев", "Услуги:" not in txt and "напомним" not in txt.lower() and len(txt) < 200)

        # бренд — «У Шаха», не барбершоп (как на сайте)
        check(
            "тексты бота без слова «барбершоп»",
            all("арбершоп" not in s for s in (
                tg.client_start_text(), tg.client_help_text(), tg.master_menu_text(),
                tg.bot_description(), tg.bot_short_description(), tg.address_text(),
                tg.prices_text([{"name": "Мужская стрижка", "price": 1000}]),
                tg.status_text([]),
            )),
        )
        check("описание бота синхронизировано с сайтом", "мужские стрижки" in tg.bot_description() and len(tg.bot_short_description()) <= 120)

        kb = tg._build_keyboard([[{"text": "Записаться", "url": "https://x/widget", "web_app": True}]])
        check("клавиатура: web_app-кнопка", kb == [[{"text": "Записаться", "web_app": {"url": "https://x/widget"}}]])
        check("клавиатура: обычная url-кнопка", tg._build_keyboard([[{"text": "a", "url": "https://b"}]]) == [[{"text": "a", "url": "https://b"}]])
        check("клавиатура: без кнопок -> []", tg._build_keyboard(None) == [])

        rm = tg.reply_markup(tg.client_reply_kb())
        check(
            "reply-клавиатура: кнопки клиента под полем ввода",
            rm
            and rm["resize_keyboard"] is True
            and rm["is_persistent"] is True
            and rm["keyboard"][0][0]["text"] == tg.KB_BOOK
            and rm["keyboard"][1][1]["text"] == tg.KB_ADDRESS,
        )
        check(
            "reply-клавиатура: мастера",
            tg.reply_markup(tg.master_reply_kb())["keyboard"]
            == [[{"text": tg.KB_DAY}, {"text": tg.KB_SUMMARY}]],
        )

        check("команды клиента", [x["command"] for x in tg.CLIENT_COMMANDS] == ["start", "book", "status", "help", "stop"])
        check("команды мастера", [x["command"] for x in tg.MASTER_COMMANDS] == ["day", "start", "link"])
        check("описания команд не пустые", all(x["description"] for x in tg.CLIENT_COMMANDS + tg.MASTER_COMMANDS))

        mm = tg.master_menu_text()
        check("меню мастера: короткое, упомянут /day", "/day" in mm and len(mm) < 250)
        check("прайс: строки вида «услуга — цена ₽»", "Мужская стрижка — 1000 ₽" in tg.prices_text([{"name": "Мужская стрижка", "price": 1000}]))
        check("адрес: адрес, часы, телефон", all(x in tg.address_text() for x in ("ул. Михайлова, 39", "11:00", "+7 925")))
        check("мои записи: пустой список", tg.status_text([]) == "Активных записей нет.")
        dbtns = tg.day_buttons(datetime(2026, 12, 23).date())
        check("кнопки /day: день + вся панель", len(dbtns) == 2 and "2026-12-23" in dbtns[0][0]["url"])

        check("фото из /start убрано: send_photo больше нет", not hasattr(tg, "send_photo") and not hasattr(tg, "master_photo_file"))

        from app import telegram_polling as tgp
        check("long polling: по умолчанию выключен", tgp.polling_enabled() is False)
        check("long polling: поток запускается функцией", callable(tgp.start_polling))
    except Exception as exc:  # noqa: BLE001
        check("модуль telegram импортируется", False, str(exc))

    # ---------- 1. Страницы ----------
    r = c.get("/")
    check("GET / 200", r.status_code == 200)
    check("GET / содержит бренд", "У Шаха" in r.text)
    check("GET / разрешает iframe (CSP)", "frame-ancestors" in r.headers.get("content-security-policy", ""))
    check("GET / без X-Frame-Options", "x-frame-options" not in {k.lower() for k in r.headers})
    r = c.get("/widget?service_id=2")
    check("GET /widget?service_id=2 200", r.status_code == 200)

    r = c.get("/api/services", headers={"Origin": "https://example.com"})
    check("CORS: access-control-allow-origin *", r.headers.get("access-control-allow-origin") == "*")
    r = c.options(
        "/api/bookings",
        headers={"Origin": "https://example.com", "Access-Control-Request-Method": "POST"},
    )
    check("CORS preflight 200", r.status_code == 200)

    # ---------- 2. Услуги (сид) ----------
    r = c.get("/api/services")
    check("/api/services 200", r.status_code == 200)
    data = r.json()
    svc = {s["id"]: s for s in data["services"]}
    check("10 услуг в сиде", len(data["services"]) == 10, f"got {len(data['services'])}")
    expected = {
        1: ("Мужская стрижка", 30, 1000),
        2: ("Стрижка под одну насадку", 15, 500),
        3: ("Моделирование бороды", 30, 800),
        4: ("Опасное бритьё", 30, 900),
        5: ("Бритьё шейвером", 15, 700),
        6: ("Детская стрижка (до 10 лет включительно)", 30, 800),
        7: ("Тонировка бороды (American Crew)", 15, 700),
        8: ("Тонировка головы (American Crew)", 15, 1100),
        9: ("Черная маска (American Crew)", 15, 700),
        10: ("Восковая эпиляция", 5, 400),
    }
    for sid, (name, dur, price) in expected.items():
        s = svc.get(sid)
        check(
            f"услуга #{sid}: {name}",
            bool(s) and s["name"] == name and s["duration_min"] == dur and s["price"] == price,
            f"got {s}",
        )

    # ---------- 3. Слоты: завтра ----------
    tm = dstr(msk_now().date() + timedelta(days=1))
    r = c.get("/api/slots", params={"date": tm, "service_ids": "1"})
    d = r.json()
    check("слоты 30 мин: первый 11:00", d["slots"] and d["slots"][0] == "11:00", str(d["slots"][:2]))
    check("слоты 30 мин: последний 20:00", d["slots"] and d["slots"][-1] == "20:00", str(d["slots"][-2:]))
    check("слоты 30 мин: количество 19", len(d["slots"]) == 19, f"got {len(d['slots'])}")
    check("слоты 30 мин: шаг 30", all(parse_mm(x) % 30 == 0 for x in d["slots"]))

    r = c.get("/api/slots", params={"date": tm, "service_ids": "1,3"})
    d = r.json()
    check("слоты 60 мин: последний 19:30", d["slots"] and d["slots"][-1] == "19:30")
    check("слоты 60 мин: длительность 60", d["duration_min"] == 60)
    check("слоты 60 мин: сумма 1800", d["price_total"] == 1800)

    # ---------- 4. Слоты: сегодня (правило +30 минут) ----------
    now = msk_now()
    today = dstr(now.date())
    now_min = now.hour * 60 + now.minute
    r = c.get("/api/slots", params={"date": today, "service_ids": "1"})
    d = r.json()
    check(
        "сегодня: все слоты не раньше чем сейчас+30",
        all(parse_mm(s) >= now_min + 29 for s in d["slots"]),
        f"now_min={now_min}, slots={d['slots'][:3]}",
    )
    check(
        "сегодня: в рабочем окне",
        all(660 <= parse_mm(s) and parse_mm(s) + 30 <= 1230 for s in d["slots"]),
    )

    # ---------- 5. Создание записи ----------
    payload = {
        "service_ids": [1],
        "date": tm,
        "time": "12:00",
        "name": "Иван Тестов",
        "phone": "+7 (999) 123-45-67",
        "consent": True,
    }
    r = c.post("/api/bookings", json=payload)
    check("создание записи 200", r.status_code == 200, r.text[:200])
    body = r.json()
    token = body.get("token", "")
    b = body.get("booking", {})
    check("токен выдан", bool(token))
    check("время записи 12:00-12:30", b.get("start") == "12:00" and b.get("end") == "12:30")
    check("цена записи 1000", b.get("price_total") == 1000)
    check("услуга в снимке", b.get("services") == ["Мужская стрижка"])

    r = c.get("/api/slots", params={"date": tm, "service_ids": "1"})
    d = r.json()
    check("слот 12:00 занят", "12:00" not in d["slots"])
    check("слот 11:30 свободен (вплотную)", "11:30" in d["slots"])
    check("слот 12:30 свободен", "12:30" in d["slots"])

    check("двойное бронирование 409", c.post("/api/bookings", json=payload).status_code == 409)

    check("без согласия 400", c.post("/api/bookings", json=dict(payload, time="13:00", consent=False)).status_code == 400)
    check("плохой телефон 400", c.post("/api/bookings", json=dict(payload, time="13:00", phone="12345")).status_code == 400)
    check("короткое имя 400", c.post("/api/bookings", json=dict(payload, time="13:00", name="А")).status_code == 400)
    check("прошлая дата 400", c.post("/api/bookings", json=dict(payload, time="13:00", date="2020-01-01")).status_code == 400)
    check("вне сетки 400", c.post("/api/bookings", json=dict(payload, time="13:15")).status_code == 400)

    # параллельные запросы на один слот
    def try_book(_i):
        try:
            rr = httpx.post(f"{BASE}/api/bookings", json=dict(payload, time="14:00"), timeout=20)
            return rr.status_code
        except Exception:
            return 0

    with ThreadPoolExecutor(max_workers=6) as ex:
        codes = list(ex.map(try_book, range(6)))
    check("параллельная запись: ровно одна 200", codes.count(200) == 1, f"codes={codes}")

    # отмена по токену
    r = c.post(f"/api/bookings/{token}/cancel")
    check("отмена 200", r.status_code == 200)
    r = c.post(f"/api/bookings/{token}/cancel")
    check("повторная отмена 200 (idempotent)", r.status_code == 200)
    r = c.get("/api/slots", params={"date": tm, "service_ids": "1"})
    check("слот 12:00 снова свободен", "12:00" in r.json()["slots"])

    r = c.get(f"/booking/{token}")
    check("GET /booking/{token} 200", r.status_code == 200)
    check("страница записи: имя и телефон", "Иван Тестов" in r.text and "999" in r.text)
    check("несуществующий токен 404", c.get("/booking/nosuchtoken123").status_code == 404)

    # ---------- 6. Админка ----------
    r = c.get("/admin")
    check("GET /admin — форма входа", r.status_code == 200 and "Пароль" in r.text)
    check("без логина /admin/day редирект", c.get("/admin/day", follow_redirects=False).status_code == 303)
    check("неверный пароль 401", c.post("/admin/login", data={"password": "wrong"}, follow_redirects=False).status_code == 401)
    r = c.post("/admin/login", data={"password": PW}, follow_redirects=False)
    check("верный пароль 303", r.status_code == 303)

    day2 = dstr(msk_now().date() + timedelta(days=2))
    day3 = dstr(msk_now().date() + timedelta(days=3))
    day4 = dstr(msk_now().date() + timedelta(days=4))

    r = c.get("/admin/day", params={"date": day2})
    check("GET /admin/day 200", r.status_code == 200 and "Расписание" in r.text)

    r = c.post(
        "/admin/bookings/add",
        data={
            "date": day2,
            "time": "15:00",
            "name": "Тестовый Клиент",
            "phone": "+7 (911) 000-11-22",
            "service_ids": ["1", "3"],
        },
        follow_redirects=False,
    )
    check("ручное добавление 303", r.status_code == 303, r.text[:200])
    r = c.get("/admin/day", params={"date": day2})
    check("запись в расписании", "Тестовый Клиент" in r.text)
    check("услуги записи видны", "Моделирование бороды" in r.text)
    m = re.search(r"/admin/bookings/(\d+)/status", r.text)
    check("id записи найден", bool(m))
    bid = int(m.group(1)) if m else 0

    r = c.post(
        "/admin/bookings/add",
        data={"date": day2, "time": "15:00", "name": "Конфликт", "service_ids": ["1"]},
        follow_redirects=False,
    )
    check("конфликт ручного добавления отклонён", r.status_code == 303 and "msg=" in r.headers.get("location", ""))
    r = c.get("/admin/day", params={"date": day2})
    check("конфликтная запись не создана", "Конфликт" not in r.text)

    r = c.post(f"/admin/bookings/{bid}/status", data={"status": "no_show", "date": day2}, follow_redirects=False)
    check("смена статуса 303", r.status_code == 303)
    r = c.get("/admin/day", params={"date": day2})
    check("статус 'Не явился' отображён", "Не явился" in r.text)

    c.post(f"/admin/bookings/{bid}/note", data={"note": "Постоянный клиент", "date": day2})
    r = c.get("/admin/day", params={"date": day2})
    check("заметка сохранена", "Постоянный клиент" in r.text)

    r = c.post("/admin/timeoff/add", data={"date": day3, "whole_day": "1"}, follow_redirects=False)
    check("блокировка целого дня 303", r.status_code == 303)
    d = c.get("/api/slots", params={"date": day3, "service_ids": "1"}).json()
    check("в заблокированный день слотов нет", d["slots"] == [], str(d["slots"][:3]))

    c.post("/admin/timeoff/add", data={"date": day4, "start": "11:00", "end": "15:00"})
    d = c.get("/api/slots", params={"date": day4, "service_ids": "1"}).json()
    expect = [f"{t // 60:02d}:{t % 60:02d}" for t in range(660, 1201, 30) if t >= 900]
    check("блокировка интервала: слоты с 15:00", d["slots"] == expect, f"got {d['slots'][:3]}...")

    r = c.post(
        "/admin/services/add",
        data={"name": "Тест-услуга", "duration_min": "15", "price": "100"},
        follow_redirects=False,
    )
    check("добавление услуги 303", r.status_code == 303)
    d = c.get("/api/services").json()
    ts = [s for s in d["services"] if s["name"] == "Тест-услуга"]
    check("новая услуга в API", len(ts) == 1)
    if ts:
        sid = ts[0]["id"]
        c.post(
            f"/admin/services/{sid}/edit",
            data={"name": "Тест-услуга 2", "duration_min": "20", "price": "150", "active": "1"},
        )
        d = c.get("/api/services").json()
        t2 = [s for s in d["services"] if s["id"] == sid][0]
        check(
            "услуга отредактирована",
            t2["name"] == "Тест-услуга 2" and t2["price"] == 150 and t2["duration_min"] == 20,
        )
        c.post(f"/admin/services/{sid}/edit", data={"name": "Тест-услуга 2", "duration_min": "20", "price": "150"})
        d = c.get("/api/services").json()
        check("неактивная услуга скрыта из API", all(s["id"] != sid for s in d["services"]))

        # удаление: снимок записи переживает удаление услуги
        c.post(f"/admin/services/{sid}/edit", data={"name": "Тест-услуга 2", "duration_min": "20", "price": "150", "active": "1"})
        r = c.post(
            "/api/bookings",
            json={"service_ids": [sid], "date": tm, "time": "13:00", "name": "Пётр Снимков", "phone": "+7 (999) 555-44-33", "consent": True},
        )
        dtok = r.json().get("token", "")
        check("запись с тест-услугой создана", r.status_code == 200 and bool(dtok), r.text[:120])
        r = c.post(f"/admin/services/{sid}/delete", follow_redirects=False)
        check("удаление услуги 303", r.status_code == 303)
        d = c.get("/api/services").json()
        check("удалённая услуга исчезла из API", all(s["id"] != sid for s in d["services"]))
        check("повторное удаление 303 (не найдена)", c.post(f"/admin/services/{sid}/delete", follow_redirects=False).status_code == 303)
        if dtok:
            bdel = c.get(f"/api/bookings/{dtok}").json().get("booking", {})
            check("запись сохранила услугу после удаления (снимок)", bdel.get("services") == ["Тест-услуга 2"])
            c.post(f"/api/bookings/{dtok}/cancel")

    # админка без куки
    anon = httpx.Client(base_url=BASE)
    r = anon.post(
        "/admin/bookings/add",
        data={"date": day2, "time": "16:00", "name": "Кто-то", "service_ids": ["1"]},
        follow_redirects=False,
    )
    check("без куки POST отклонён", r.status_code == 303)
    check("без куки услуги недоступны", anon.get("/admin/services", follow_redirects=False).status_code == 303)
    check("без куки удаление отклонено", anon.post("/admin/services/1/delete", follow_redirects=False).status_code == 303)

    # ---------- 7. PWA: манифесты, service worker, иконки ----------
    r = c.get("/manifest.webmanifest")
    check("манифест 200", r.status_code == 200)
    check("манифест content-type", "manifest+json" in r.headers.get("content-type", ""))
    m = r.json()
    check("манифест: имя и standalone", m.get("name") == "У Шаха — онлайн-запись" and m.get("display") == "standalone")
    check("манифест: 4 иконки", len(m.get("icons", [])) == 4)
    check("манифест: start_url /widget", m.get("start_url") == "/widget")

    r = c.get("/manifest-admin.webmanifest")
    check("админ-манифест 200", r.status_code == 200 and "CRM" in r.json().get("name", ""))
    check("админ-манифест start_url /admin/day", r.json().get("start_url") == "/admin/day")

    r = c.get("/sw.js")
    check("sw.js 200 + JS", r.status_code == 200 and "javascript" in r.headers.get("content-type", ""))
    check("sw.js: обработчик push", 'addEventListener("push"' in r.text or "addEventListener('push'" in r.text)
    check("sw.js: клик по уведомлению", "notificationclick" in r.text)

    r = c.get("/icons/icon-192.png")
    check("иконка 192 200 + PNG", r.status_code == 200 and r.content[:8] == b"\x89PNG\r\n\x1a\n")
    check("иконка maskable 512 200", c.get("/icons/icon-maskable-512.png").status_code == 200)
    check("apple-touch-icon 200", c.get("/apple-touch-icon.png").status_code == 200)
    r = c.get("/icons/nope.png")
    check("несуществующая иконка 404", r.status_code == 404)

    r = c.get("/widget")
    check("виджет: ссылка на манифест", 'href="/manifest.webmanifest"' in r.text)
    check("виджет: apple-мета для iPhone", 'apple-mobile-web-app-capable' in r.text)
    check("виджет: telegram-web-app.js", "telegram-web-app.js" in r.text)
    check("виджет: viewport-fit=cover", "viewport-fit=cover" in r.text)
    r = anon.get("/admin/notifications", follow_redirects=False)
    check("админ-уведомления без входа 303", r.status_code == 303)
    r = c.get("/admin/notifications")
    check("админ-уведомления с входом 200", r.status_code == 200 and "Уведомления" in r.text)

    # ---------- 8. Web Push: конфиг, подписка, тест ----------
    r = c.get("/api/push/config")
    check("push config 200", r.status_code == 200)
    pc = r.json()
    if pc.get("enabled"):
        check("push включен, ключ не пуст", bool(pc.get("public_key")))
        fake_sub = {
            "endpoint": "https://example.com/push/fake-sub-1",
            "keys": {"p256dh": "BNotARealKeyButLongEnoughToPassValidationChecks1234", "auth": "AuthKey123456"},
        }
        r = c.post("/api/push/subscribe", json={"subscription": fake_sub, "kind": "client", "booking_token": "xyz"})
        check("подписка клиента 200", r.status_code == 200, r.text[:150])
        r = anon.post("/api/push/subscribe", json={"subscription": fake_sub, "kind": "admin"})
        check("подписка admin без входа 403", r.status_code == 403)
        r = c.post("/api/push/subscribe", json={"subscription": fake_sub, "kind": "admin"})
        check("подписка admin с входом 200", r.status_code == 200)
        r = c.post("/api/push/subscribe", json={"subscription": {"endpoint": "http://insecure", "keys": {}}, "kind": "client"})
        check("плохая подписка 400", r.status_code == 400)
        r = c.post("/api/push/test")
        check("тест push не падает", r.status_code == 200 and "sent" in r.json())
        r = c.post("/api/push/unsubscribe", json={"endpoint": fake_sub["endpoint"]})
        check("отписка 200", r.status_code == 200)
    else:
        check("push отключен без ключей — подписка 503", c.post(
            "/api/push/subscribe",
            json={"subscription": {"endpoint": "https://x/y", "keys": {"p256dh": "a", "auth": "b"}}, "kind": "client"},
        ).status_code == 503)
        r = c.post("/api/push/test")
        check("тест push без ключей 503", r.status_code == 503)

    # ---------- 9. Telegram: сессия, вебхук, запись с initData ----------
    r = c.post("/api/telegram/session", json={"init_data": "hash=abc&user=%7B%22id%22%3A1%7D"})
    check("сессия: 503 без бота либо 401 с плохим hash", r.status_code in (503, 401), f"got {r.status_code}")

    r = c.post("/api/telegram/webhook", json={"message": {"text": "/start", "chat": {"id": 1}}})
    check("вебхук без секрета 403", r.status_code == 403)
    r = c.post(
        "/api/telegram/webhook",
        headers={"X-Telegram-Bot-Api-Secret-Token": "wrong-secret"},
        json={"message": {"text": "/start", "chat": {"id": 1}}},
    )
    check("вебхук с чужим секретом 403", r.status_code == 403)

    # запись с битовым initData не должна ломать создание
    r = c.post(
        "/api/bookings",
        json=dict(payload, time="17:00", tg_init_data="user%3D%7B%22id%22%3A42%7D&hash=deadbeef&auth_date=9999999999"),
    )
    check("запись с неверным initData всё равно 200", r.status_code == 200, r.text[:150])
    if r.status_code == 200:
        check("запись без привязки TG", r.json()["booking"]["telegram_linked"] is False)

    # ---------- 9b. Вебхук с правильным секретом: /link и привязки ----------
    wh_secret = os.getenv("TELEGRAM_WEBHOOK_SECRET", "")
    if wh_secret:
        H = {"X-Telegram-Bot-Api-Secret-Token": wh_secret}
        MASTER = 555000111

        def master_bound(val):
            return f'placeholder="{val}"' in c.get("/admin/notifications").text

        def gen_link_code():
            rr = c.post("/admin/notifications/linkcode", follow_redirects=False)
            assert rr.status_code == 303, f"linkcode: {rr.status_code}"
            mm = re.search(r'id="tg-link-code"[^>]*>/link (\d{6})<', c.get("/admin/notifications").text)
            assert mm, "код привязки не найден на странице"
            return mm.group(1)

        # /start больше никогда не закрепляет чат мастера
        r = c.post(
            "/api/telegram/webhook",
            headers=H,
            json={"message": {"text": "/start", "chat": {"id": MASTER, "type": "private"}}},
        )
        check("вебхук /start 200", r.status_code == 200 and r.json().get("ok") is True)
        check("/start не привязывает чат мастера", not master_bound(MASTER))

        # /link без кода и с неверным кодом не привязывает
        c.post("/api/telegram/webhook", headers=H,
               json={"message": {"text": "/link", "chat": {"id": MASTER, "type": "private"}}})
        c.post("/api/telegram/webhook", headers=H,
               json={"message": {"text": "/link 000000", "chat": {"id": MASTER, "type": "private"}}})
        check("/link с неверным кодом не привязывает", not master_bound(MASTER))

        # новый код заменяет предыдущий (активен только один)
        code_a = gen_link_code()
        code_b = gen_link_code()
        check("новый код заменяет старый", code_a != code_b)

        # старый код уже недействителен
        c.post("/api/telegram/webhook", headers=H,
               json={"message": {"text": f"/link {code_a}", "chat": {"id": 111222333, "type": "private"}}})
        check("старый код недействителен", not master_bound("111222333"))

        # /link из группы не работает
        c.post("/api/telegram/webhook", headers=H,
               json={"message": {"text": f"/link {code_b}", "chat": {"id": -100999, "type": "group"}}})
        check("групповой /link не привязывает", not master_bound("-100999"))

        # валидный код привязывает чат мастера и гаснет
        r = c.post(
            "/api/telegram/webhook",
            headers=H,
            json={"message": {"text": f"/link {code_b}", "chat": {"id": MASTER, "type": "private"}}},
        )
        check("вебхук /link 200", r.status_code == 200)
        check("/link привязал чат мастера", master_bound(MASTER))
        check("код погашен после привязки", "tg-link-code" not in c.get("/admin/notifications").text)

        # /start от другого человека чат не перехватывает
        c.post("/api/telegram/webhook", headers=H,
               json={"message": {"text": "/start", "chat": {"id": 999888777, "type": "private"}}})
        check("чужой /start не меняет чат мастера", master_bound(MASTER))

        # /help отвечает как меню (мастеру — панель, клиентам — визитку)
        r = c.post(
            "/api/telegram/webhook",
            headers=H,
            json={"message": {"text": "/help", "chat": {"id": 424242, "type": "private"}}},
        )
        check("вебхук /help 200", r.status_code == 200 and r.json().get("ok") is True)

        # /start от самого мастера открывает панель мастера (не визитку)
        r = c.post(
            "/api/telegram/webhook",
            headers=H,
            json={"message": {"text": "/start", "chat": {"id": MASTER, "type": "private"}}},
        )
        check("вебхук /start мастера 200", r.status_code == 200)

        # /day мастеру — с датой сегодня
        r = c.post(
            "/api/telegram/webhook",
            headers=H,
            json={"message": {"text": "/day", "chat": {"id": MASTER, "type": "private"}}},
        )
        check("вебхук /day мастера 200", r.status_code == 200)

        # админка: кнопка принудительного обновления меню бота
        page = c.get("/admin/notifications").text
        check("страница уведомлений: блок меню бота", "Обновить меню бота" in page and "/admin/notifications/botmenu" in page)
        rr = c.post("/admin/notifications/botmenu", follow_redirects=False)
        check("POST /admin/notifications/botmenu 303", rr.status_code == 303)

        # /stop от мастера не отвязывает уведомления о записях
        r = c.post(
            "/api/telegram/webhook",
            headers=H,
            json={"message": {"text": "/stop", "chat": {"id": MASTER, "type": "private"}}},
        )
        check("вебхук /stop мастера 200", r.status_code == 200)
        check("/stop мастера не отвязал чат", master_bound(MASTER))

        # повторная привязка новым кодом меняет чат мастера
        code_c = gen_link_code()
        c.post("/api/telegram/webhook", headers=H,
               json={"message": {"text": f"/link {code_c}", "chat": {"id": 222333444, "type": "private"}}})
        check("перепривязка новым кодом работает", master_bound("222333444"))

        # /start с кодом записи привязывает клиента
        r = c.post("/api/bookings", json=dict(payload, time="18:30", name="Клиент Тг"))
        check("запись для привязки клиента создана", r.status_code == 200, r.text[:150])
        ctok = r.json().get("token", "")
        r = c.post(
            "/api/telegram/webhook",
            headers=H,
            json={"message": {"text": f"/start {ctok}", "chat": {"id": 777, "type": "private"}}},
        )
        check("вебхук /start с кодом 200", r.status_code == 200)
        r = c.get(f"/api/bookings/{ctok}")
        check("клиент привязан по коду записи", r.json().get("booking", {}).get("telegram_linked") is True)

        # /stop от клиента отвязывает его напоминания
        c.post(
            "/api/telegram/webhook",
            headers=H,
            json={"message": {"text": "/stop", "chat": {"id": 777, "type": "private"}}},
        )
        r = c.get(f"/api/bookings/{ctok}")
        check("/stop отвязал клиента", r.json().get("booking", {}).get("telegram_linked") is False)

        # /start с несуществующим кодом не падает
        r = c.post(
            "/api/telegram/webhook",
            headers=H,
            json={"message": {"text": "/start nosuchtoken999", "chat": {"id": 778, "type": "private"}}},
        )
        check("вебхук с чужим кодом 200", r.status_code == 200)
    else:
        print("  ...  вебхук с секретом не проверялся (TELEGRAM_WEBHOOK_SECRET не задан)")

    # ---------- 9c. Вход мастера из Telegram: /admin/mini-auth ----------
    bot_token = os.getenv("TELEGRAM_BOT_TOKEN", "")
    if wh_secret and bot_token:
        # отдельный «мастер панели»: свой код -> /link -> вход по initData
        PANEL_MASTER = 777000999
        code_p = gen_link_code()
        c.post("/api/telegram/webhook", headers=H,
               json={"message": {"text": f"/link {code_p}", "chat": {"id": PANEL_MASTER, "type": "private"}}})
        check("привязка мастера панели", master_bound(PANEL_MASTER))

        def signed_init_data(user_id: int) -> str:
            from urllib.parse import urlencode
            user = json.dumps({"id": user_id, "first_name": "Шах", "username": "shah"})
            params = {
                "auth_date": str(int(time.time())),
                "query_id": "AAFtest",
                "user": user,
            }
            dcs = "\n".join(f"{k}={v}" for k, v in sorted(params.items()))
            secret = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
            h = hmac.new(secret, dcs.encode(), hashlib.sha256).hexdigest()
            return urlencode(params) + "&hash=" + h

        # страница-заглушка открывается без пароля
        r = c.get("/admin/mini")
        check("мини-вход: страница доступна", r.status_code == 200 and "Панель мастера" in r.text)

        # /day: мастеру кнопка, чужому — отказ
        r = c.post(
            "/api/telegram/webhook",
            headers=H,
            json={"message": {"text": "/day", "chat": {"id": MASTER, "type": "private"}}},
        )
        check("/day мастеру 200", r.status_code == 200)
        r = c.post(
            "/api/telegram/webhook",
            headers=H,
            json={"message": {"text": "/day", "chat": {"id": 777, "type": "private"}}},
        )
        check("/day чужому 200 (отказ в тексте)", r.status_code == 200)

        # валидная подпись мастера -> cookie админки
        c2 = httpx.Client(base_url=BASE, timeout=15)
        r = c2.post("/admin/mini-auth", json={"init_data": signed_init_data(PANEL_MASTER)})
        check("mini-auth: мастер вошёл", r.status_code == 200, r.text[:150])
        check("mini-auth: cookie выдана", COOKIE in r.cookies)
        r = c2.get("/admin/day", follow_redirects=False)
        check("mini-auth: расписание открылось", r.status_code == 200 and "Расписание" in r.text)

        # подпись валидна, но это не мастер
        r = c2.post("/admin/mini-auth", json={"init_data": signed_init_data(PANEL_MASTER + 7)})
        check("mini-auth: чужой не пущен", r.status_code == 403)

        # кривая подпись
        bad = signed_init_data(PANEL_MASTER)[:-4] + "beef"
        r = c2.post("/admin/mini-auth", json={"init_data": bad})
        check("mini-auth: кривая подпись отклонена", r.status_code == 403)
        c2.close()
    else:
        print("  ...  mini-auth не проверялся (нужны TELEGRAM_WEBHOOK_SECRET и TELEGRAM_BOT_TOKEN)")

    # /api/services отдаёт мета (push/бот)
    r = c.get("/api/services")
    meta = r.json().get("meta", {})
    check("мета услуг: push присутствует", "enabled" in meta.get("push", {}))

    print()
    print(f"Итого: PASS={PASS} FAIL={FAIL}")
    if FAILURES:
        print("Проваленные проверки:")
        for f in FAILURES:
            print(" -", f)
        sys.exit(1)


if __name__ == "__main__":
    main()
