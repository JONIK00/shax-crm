"""Нагрузочный тест чтения CRM «У Шаха» — безопасен для живого сервера:
только GET-запросы (никаких записей в БД и уведомлений).

Использование:
  python scripts/loadtest_read.py [BASE_URL]     # по умолчанию http://127.0.0.1:8000

Фазы:
  1. Спокойная нагрузка: /healthz, /api/services, /api/slots, /widget —
     конкурентность 10, по 6 секунд на эндпоинт.
  2. Пик: /api/services при конкурентности 50, 5 секунд — как будто
     полсотни клиентов одновременно открыли виджет.
Результат: RPS, p50/p95/p99, ошибки.
"""
import asyncio
import sys
import time
from datetime import date, timedelta

import httpx

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000").rstrip("/")
CONC = 10
BURST_CONC = 50
SECONDS = 6
tomorrow = (date.today() + timedelta(days=1)).isoformat()

ENDPOINTS = [
    "/healthz",
    "/api/services",
    f"/api/slots?date={tomorrow}&service_ids=1",
    "/widget",
]


def pct(values, p):
    if not values:
        return None
    values = sorted(values)
    k = min(int(len(values) * p / 100), len(values) - 1)
    return round(values[k], 1)


async def hammer(client: httpx.AsyncClient, path: str, conc: int, seconds: float):
    lat, errors, count = [], 0, 0
    stop_at = time.monotonic() + seconds
    sem = asyncio.Semaphore(conc)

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

    await asyncio.gather(*[one() for _ in range(conc)])
    ok = len(lat)
    return {
        "path": path,
        "conc": conc,
        "rps": round(ok / seconds, 1),
        "p50_ms": pct(lat, 50), "p95_ms": pct(lat, 95), "p99_ms": pct(lat, 99),
        "errors": errors,
    }


async def main():
    async with httpx.AsyncClient(base_url=BASE, timeout=30) as client:
        for _ in range(20):  # прогрев
            await client.get("/healthz")

        print(f"=== Чтение (конкурентность {CONC}, по {SECONDS} c) — {BASE} ===")
        for path in ENDPOINTS:
            r = await hammer(client, path, CONC, SECONDS)
            print("%-46s conc=%-3d rps=%-7s p50=%-7s p95=%-7s p99=%-7s err=%s" % (
                r["path"], r["conc"], r["rps"], r["p50_ms"], r["p95_ms"], r["p99_ms"], r["errors"]))

        print(f"=== Пик: /api/services, конкурентность {BURST_CONC} ===")
        r = await hammer(client, "/api/services", BURST_CONC, 5)
        print("%-46s conc=%-3d rps=%-7s p50=%-7s p95=%-7s p99=%-7s err=%s" % (
            r["path"], r["conc"], r["rps"], r["p50_ms"], r["p95_ms"], r["p99_ms"], r["errors"]))


if __name__ == "__main__":
    asyncio.run(main())
