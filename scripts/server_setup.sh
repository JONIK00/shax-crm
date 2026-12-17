#!/usr/bin/env bash
# ============================================================================
# CRM «У Шаха» — автоматический запуск на чистом VPS (Ubuntu 22.04/24.04,
# Debian 12). Запускать ИЗ КОРНЯ репозитория (рядом docker-compose.yml):
#
#   bash scripts/server_setup.sh                     # всё автоматически
#   bash scripts/server_setup.sh 'МойПароль123'      # свой пароль админки
#   bash scripts/server_setup.sh '' shah.domain.ru   # свой домен вместо sslip.io
#   bash scripts/server_setup.sh --dry-run           # только создать файлы
#
# Что делает:
#   1. Ставит Docker (если нет) и включает его при загрузке сервера.
#   2. Добавляет 1 ГБ swap (страховка для сборки на 1 ГБ RAM).
#   3. Создаёт .env: генерирует SECRET_KEY и пароль админки, вписывает адрес.
#   4. Создаёт docker-compose.override.yml: база SQLite в ./data (вечной)
#      + контейнер Caddy с бесплатным HTTPS (Let's Encrypt, авто-продление).
#   5. Собирает и запускает всё, ждёт ответа /healthz.
#
# Адрес без своего домена: IP сервера через дефисы + .sslip.io
# (например 185-12-34-56.sslip.io) — обычный публичный DNS-сервис,
# Caddy выпустит на него настоящий сертификат. Свой домен подключается
# позже: bash scripts/server_setup.sh '' shah.вашдомен.ru
#
# Скрипт можно запускать повторно: существующие .env и
# docker-compose.override.yml не перезаписываются.
# ============================================================================
set -euo pipefail

ADMIN_PASSWORD_ARG=""
DOMAIN_ARG=""
DRY_RUN=0
for arg in "$@"; do
  case "$arg" in
    --dry-run) DRY_RUN=1 ;;
    *)
      if [ -z "$ADMIN_PASSWORD_ARG" ]; then ADMIN_PASSWORD_ARG="$arg"
      elif [ -z "$DOMAIN_ARG" ]; then DOMAIN_ARG="$arg"
      fi
      ;;
  esac
done

say()  { printf '\n\033[1;36m==>\033[0m %s\n' "$*"; }
die()  { printf '\n\033[1;31mОШИБКА:\033[0m %s\n' "$*" >&2; exit 1; }

# --- Проверки окружения -----------------------------------------------------
[ -f docker-compose.yml ] || die "Запустите из корня репозитория shax-crm (рядом должен лежать docker-compose.yml)"
if [ "$DRY_RUN" -eq 0 ]; then
  [ "$(id -u)" -eq 0 ] || die "Запустите от root: sudo bash scripts/server_setup.sh"
fi

# --- Хелперы ----------------------------------------------------------------
# Записать KEY=VALUE в .env (заменить существующую строку или добавить)
set_env() {
  key="$1"; val="$2"
  if grep -q "^${key}=" .env 2>/dev/null; then
    sed -i "s|^${key}=.*|${key}=${val}|" .env
  else
    printf '%s=%s\n' "$key" "$val" >> .env
  fi
}
get_env() {
  grep "^$1=" .env 2>/dev/null | head -1 | cut -d= -f2- || true
}
rand_hex() {
  openssl rand -hex "$1" 2>/dev/null || python3 -c "import secrets; print(secrets.token_hex($1))"
}

# --- 1. Docker ---------------------------------------------------------------
if [ "$DRY_RUN" -eq 0 ]; then
  if ! command -v docker >/dev/null 2>&1; then
    say "Устанавливаю Docker (1-2 минуты)…"
    if ! curl -fsSL https://get.docker.com | sh; then
      say "Официальный установщик не сработал, пробую docker.io из репозитория системы…"
      apt-get update -qq && apt-get install -y docker.io docker-compose-v2
    fi
  fi
  systemctl enable --now docker 2>/dev/null || true
  docker compose version >/dev/null 2>&1 || die "docker compose недоступен — установите плагин Docker Compose v2"
fi

# --- 2. Swap (страховка на 1 ГБ RAM) -----------------------------------------
if [ "$DRY_RUN" -eq 0 ]; then
  if [ "$(swapon --show 2>/dev/null | wc -l)" -eq 0 ] && [ ! -f /swapfile ]; then
    say "Добавляю 1 ГБ swap…"
    fallocate -l 1G /swapfile 2>/dev/null || dd if=/dev/zero of=/swapfile bs=1M count=1024 status=none
    chmod 600 /swapfile && mkswap -q /swapfile && swapon /swapfile
    grep -q '^/swapfile' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
  fi
  timedatectl set-timezone Europe/Moscow 2>/dev/null || true
fi

# --- 3. Публичный IP и домен ---------------------------------------------------
if [ -n "$DOMAIN_ARG" ]; then
  DOMAIN="$DOMAIN_ARG"
else
  say "Определяю публичный IP…"
  PUB_IP="$(curl -fsS -4 --max-time 10 https://api.ipify.org 2>/dev/null \
         || curl -fsS -4 --max-time 10 https://ifconfig.me 2>/dev/null \
         || hostname -I | awk '{print $1}')"
  echo "$PUB_IP" | grep -Eq '^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$' || die "Не удалось определить публичный IP ($PUB_IP). Укажите домен вручную: bash scripts/server_setup.sh '' ваш-домен"
  DOMAIN="$(echo "$PUB_IP" | tr . -).sslip.io"
fi

# --- 4. .env -------------------------------------------------------------------
if [ ! -f .env ]; then
  [ -f .env.example ] || die "В репозитории нет .env.example"
  cp .env.example .env
fi

say "Настраиваю .env (домен: $DOMAIN)…"

if [ -z "$(get_env SECRET_KEY)" ] || [ "$(get_env SECRET_KEY)" = "change-me" ]; then
  set_env SECRET_KEY "$(rand_hex 32)"
fi

PRINT_PW=""
if [ -n "$ADMIN_PASSWORD_ARG" ]; then
  case "$ADMIN_PASSWORD_ARG" in
    *'|'*) die "Пароль не должен содержать символ |" ;;
  esac
  set_env ADMIN_PASSWORD "$ADMIN_PASSWORD_ARG"
  PRINT_PW="$ADMIN_PASSWORD_ARG"
else
  EXISTING_PW="$(get_env ADMIN_PASSWORD)"
  if [ -z "$EXISTING_PW" ] || [ "$EXISTING_PW" = "change-me" ]; then
    GENERATED_PW="shax-$(rand_hex 5)"
    set_env ADMIN_PASSWORD "$GENERATED_PW"
    PRINT_PW="$GENERATED_PW"
  fi
fi

set_env DOMAIN "$DOMAIN"
set_env PUBLIC_BASE_URL "https://$DOMAIN"

# --- 5. docker-compose.override.yml ---------------------------------------------
if [ ! -f docker-compose.override.yml ]; then
  say "Создаю docker-compose.override.yml (база в ./data + Caddy с HTTPS)…"
  cat > docker-compose.override.yml <<'EOF'
# Локальный override для сервера (в git не попадает, см. .gitignore).
# 1) база SQLite — в ./data на сервере: данные переживают пересборки;
# 2) Caddy — HTTPS-прокси с авто-сертификатами Let's Encrypt.
services:
  web:
    volumes:
      - ./data:/data
  caddy:
    image: caddy:2-alpine
    restart: unless-stopped
    ports:
      - "80:80"
      - "443:443"
    environment:
      DOMAIN: ${DOMAIN}
    volumes:
      - ./Caddyfile:/etc/caddy/Caddyfile:ro
      - caddy_data:/data
      - caddy_config:/config
    depends_on:
      - web

volumes:
  caddy_data:
  caddy_config:
EOF
else
  say "docker-compose.override.yml уже есть — не трогаю."
fi

# --- 6. Caddyfile ----------------------------------------------------------------
if [ ! -f Caddyfile ]; then
  say "Создаю Caddyfile…"
  cat > Caddyfile <<'EOF'
# Caddy: бесплатный HTTPS (Let's Encrypt, продление автоматически)
# и реверс-прокси на CRM.
{$DOMAIN} {
        encode zstd gzip
        reverse_proxy web:8000
}
EOF
else
  say "Caddyfile уже есть — не трогаю."
fi

# --- 7. Запуск --------------------------------------------------------------------
if [ "$DRY_RUN" -eq 1 ]; then
  say "Пробный запуск (dry-run): файлы созданы, контейнеры не поднимал."
else
  say "Собираю и запускаю контейнеры (2-4 минуты на 1 vCPU)…"
  docker compose up -d --build

  say "Жду ответа CRM (до 3 минут)…"
  OK=""
  for _ in $(seq 1 60); do
    if curl -fsS --max-time 3 http://127.0.0.1:8000/healthz >/dev/null 2>&1; then OK=1; break; fi
    sleep 3
  done
  if [ -z "$OK" ]; then
    docker compose logs --tail 50 web || true
    die "CRM не ответила на /healthz. Логи выше; после правки: docker compose up -d --build"
  fi
fi

# --- 8. Итог ------------------------------------------------------------------------
printf '\n\033[1;32m============================================\033[0m\n'
printf '\033[1;32m  Готово! CRM «У Шаха» запущена\033[0m\n'
printf '\033[1;32m============================================\033[0m\n\n'
printf '  CRM и виджет:   https://%s\n'  "$DOMAIN"
printf '  Админка:        https://%s/admin\n' "$DOMAIN"
printf '  Виджет для сайта: https://%s/widget\n' "$DOMAIN"
if [ -n "$PRINT_PW" ]; then
  printf '  Пароль админки: \033[1;33m%s\033[0m  (сохраните! он в .env)\n' "$PRINT_PW"
fi
printf '\n'
printf '  База и бэкапы:  ./data и ./data/backups (каждый день 03:00 МСК)\n'
printf '  Обновление:     git pull && docker compose up -d --build\n'
printf '  Логи:           docker compose logs -f web\n'
printf '\n'
printf '  Первый заход по https может занять ~1 минуту (выпуск сертификата).\n'
printf '  Дальше: /admin -> «Уведомления»: Telegram-бот и push-ключи.\n'
printf '\n'
