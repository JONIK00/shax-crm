"""Нагрузочный тест CRM «У Шаха» (запускать против уже поднятого сервера).

Использование:
  BASE_URL=http://127.0.0.1:8020 python loadtest.py

Фазы:
  1. Чтение: /healthz, /api/services, /widget — по 8 секунд, конкурентность 10.
  2. Запись: POST /api/bookings уникальными слотами (даты 1..13 вперёд),
     до 200 успешных записей — замеряет полный путь: валидация -> замок ->
     available_slots -> INSERT -> уведомления.
Результат: RPS, p50/p95/p99, ошибки; в конце — RSS процесса uvicorn.
"""
import asyncio
import json
import statistics
import subprocess
import sys
import time
from datetime import date, timedelta

import httpx

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8020").rstrip("/")
CONC = 10
READ_SECONDS = 8
WRITE_TARGET = 200

READ_ENDPOINTS = ["/healthz", "/api/services", "/widget"]


def pct(values, p):
    if not values:
        return None
    values = sorted(values)
    k = min(int(len(values) * p / 100), len(values) - 1)
    return round(values[k], 1)


async def phase_read(client: httpx.AsyncClient, path: str):
    lat, errors, count = [], 0, 0
    stop_at = time.monotonic() + READ_SECONDS
    sem = asyncio.Semaphore(CONC)

    async def one():
        nonlocal errors, count
        async with sem:
            while time.monotonic() < stop_at:
                t0 = time.perf_counter()
                try:
                    r = await client.get(path)
                    dt = (time.perf_counter() - t0) * 1000
                    if r.status_code == 200:
                        lat.append(dt)
                        count += 1
                    else:
                        errors += 1
                except Exception:
                    errors += 1

    await asyncio.gather(*[one() for _ in range(CONC)])
    ok = len(lat)
    rps = ok / READ_SECONDS
    return {
        "path": path,
        "rps": round(rps, 1),
        "p50_ms": pct(lat, 50), "p95_ms": pct(lat, 95), "p99_ms": pct(lat, 99),
        "errors": errors,
    }


async def phase_write(client: httpx.AsyncClient, service_id: int):
    combos = []
    today = date.today()
    for d in range(1, 14):  # завтра .. +13 дней (горизонт 14)
        day = (today + timedelta(days=d)).isoformat()
        for h in range(11, 20):
            for m in (0, 30):
                combos.append((day, f"{h:02d}:{m:02d}"))
    # перемешаем детерминированно, чтобы слоты не шли подряд по одному дню
    combos = [combos[i] for i in range(0, len(combos), 7)] + \
             [c for i, c in enumerate(combos) if i % 7 != 0]

    lat, conflict, errors, ok = [], 0, 0, 0
    idx = 0
    stop_at = time.monotonic() + 60  # страховочный таймаут фазы
    sem = asyncio.Semaphore(5)

    async def one(combo):
        nonlocal idx, conflict, errors, ok
        day, hhmm = combo
        payload = {
            "service_ids": [service_id],
            "date": day, "time": hhmm,
            "name": "Нагрузочный Тест", "phone": "+7 999 123-45-67",
            "consent": True,
        }
        t0 = time.perf_counter()
        try:
            r = await client.post("/api/bookings", json=payload)
            dt = (time.perf_counter() - t0) * 1000
            if r.status_code == 200:
                lat.append(dt); ok += 1
            elif r.status_code == 409:
                conflict += 1
            else:
                errors += 1; print("  !", r.status_code, r.text[:120])
        except Exception as exc:
            errors += 1; print("  !", exc)

    tasks = []
    for combo in combos:
        if ok + conflict + errors >= WRITE_TARGET or time.monotonic() > stop_at:
            break
        tasks.append(asyncio.create_task(one(combo)))
        await asyncio.sleep(0.01)  # мягкий старт
        while len([t for t in tasks if not t.done()]) >= 5:
            await asyncio.sleep(0.02)
    await asyncio.gather(*tasks)
    elapsed = 60 if time.monotonic() > stop_at else None
    dur = READ_SECONDS  # не используется
    return {
        "path": "POST /api/bookings",
        "ok": ok, "conflict_409": conflict, "errors": errors,
        "p50_ms": pct(lat, 50), "p95_ms": pct(lat, 95), "p99_ms": pct(lat, 99),
        "max_ms": round(max(lat), 1) if lat else None,
    }


def uvicorn_rss_mb() -> float | None:
    try:
        out = subprocess.run(
            ["ps", "-eo", "rss=,args="], capture_output=True, text=True
        ).stdout
        for line in out.splitlines():
            if "uvicorn" in line and "app.main" in line and "loadtest" not in line:
                return round(int(line.split()[0]) / 1024, 1)
    except Exception:
        pass
    return None


async def main():
    async with httpx.AsyncClient(base_url=BASE, timeout=30) as client:
        # warmup
        for _ in range(20):
            await client.get("/healthz")

        results = []
        print("=== Фаза 1: чтение (конкурентность %d, %d c на эндпоинт) ===" % (CONC, READ_SECONDS))
        for path in READ_ENDPOINTS:
            r = await phase_read(client, path)
            results.append(r)
            print("%-16s rps=%-7s p50=%-7s p95=%-7s p99=%-7s err=%s" % (
                r["path"], r["rps"], r["p50_ms"], r["p95_ms"], r["p99_ms"], r["errors"]))

        print("=== Фаза 2: запись (POST /api/bookings, уникальные слоты) ===")
        svc = (await client.get("/api/services")).json()["services"]
        shortest = min(svc, key=lambda s: s["duration_min"])
        r = await phase_write(client, shortest["id"])
        results.append(r)
        print("ok=%(ok)s 409=%(conflict_409)s err=%(errors)s p50=%(p50_ms)s p95=%(p95_ms)s p99=%(p99_ms)s max=%(max_ms)s" % r)

        summary = {
            "base_url": BASE,
            "uvicorn_rss_mb": uvicorn_rss_mb(),
            "results": results,
        }
        print("\nJSON:", json.dumps(summary, ensure_ascii=False))


if __name__ == "__main__":
    asyncio.run(main())
