#!/usr/bin/env bash
# ============================================================================
# CRM «У Шаха» — НАТИВНЫЙ запуск на слабом VPS (без Docker).
# Для серверов с 0,5-0,6 ГБ RAM: Sprintbox «Студент» (1 ядро / 0,6 ГБ RAM /
# 7 ГБ NVMe), RuVDS «Старт» (0,5 ГБ RAM / HDD) и подобных.
# Бережёт диск (хватит и 7 ГБ): пакеты без recommends, pip без кэша,
# apt-кэш и списки пакетов удаляются, журнал systemd ограничен 100 МБ.
# Запускать ИЗ КОРНЯ репозитория:
#
#   sudo bash scripts/server_setup_native.sh                  # всё автоматически
#   sudo bash scripts/server_setup_native.sh 'МойПароль123'   # свой пароль админки
#   sudo bash scripts/server_setup_native.sh '' shah.domen.ru # свой домен
#   bash scripts/server_setup_native.sh --dry-run             # только показать план
#
# Что делает:
#   1. Ставит python3-venv, создаёт виртуальное окружение ./venv и зависимости.
#   2. Добавляет 1 ГБ swap (страховка на 0,5 ГБ RAM).
#   3. Создаёт .env (генерирует SECRET_KEY и пароль админки).
#   4. Регистрирует systemd-сервис shax-crm (автозапуск и рестарт при сбое).
#   5. Ставит Caddy и настраивает HTTPS (Let's Encrypt, авто-продление).
#
# Приложение занимает ~100-150 МБ памяти. Обновление версии:
#   git pull && sudo bash scripts/server_setup_native.sh
#   (или просто: sudo systemctl restart shax-crm)
# ============================================================================
set -euo pipefail

ADMIN_PASSWORD_ARG=""
DOMAIN_ARG=""
DRY_RUN=0
# Позиционные аргументы: [пароль_админки] [домен].
# Пустая строка тоже занимает позицию (bash-спец: -z не отличает «ещё не задан»
# от «задан пустым»), поэтому считаем позиции флагом, а не -z.
ARG_POS=0
for arg in "$@"; do
  case "$arg" in
    --dry-run) DRY_RUN=1 ;;
    *)
      ARG_POS=$((ARG_POS + 1))
      case "$ARG_POS" in
        1) ADMIN_PASSWORD_ARG="$arg" ;;
        2) DOMAIN_ARG="$arg" ;;
      esac
      ;;
  esac
done

say()  { printf '\n\033[1;36m==>\033[0m %s\n' "$*"; }
die()  { printf '\n\033[1;31mОШИБКА:\033[0m %s\n' "$*" >&2; exit 1; }

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

[ -f app/main.py ] || die "Запустите из репозитория shax-crm (нужен app/main.py)"
if [ "$DRY_RUN" -eq 0 ]; then
  [ "$(id -u)" -eq 0 ] || die "Запустите от root: sudo bash scripts/server_setup_native.sh"
fi

set_env() {
  key="$1"; val="$2"
  if grep -q "^${key}=" .env 2>/dev/null; then
    sed -i "s|^${key}=.*|${key}=${val}|" .env
  else
    printf '%s=%s\n' "$key" "$val" >> .env
  fi
}
get_env() { grep "^$1=" .env 2>/dev/null | head -1 | cut -d= -f2- || true; }
rand_hex() { openssl rand -hex "$1" 2>/dev/null || python3 -c "import secrets; print(secrets.token_hex($1))"; }

# --- 1. Публичный IP и домен -------------------------------------------------
if [ -n "$DOMAIN_ARG" ]; then
  DOMAIN="$DOMAIN_ARG"
else
  say "Определяю публичный IP…"
  PUB_IP="$(curl -fsS -4 --max-time 10 https://api.ipify.org 2>/dev/null \
         || curl -fsS -4 --max-time 10 https://ifconfig.me 2>/dev/null \
         || hostname -I | awk '{print $1}')"
  echo "$PUB_IP" | grep -Eq '^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$' || die "Не удалось определить публичный IP. Укажите домен: bash scripts/server_setup_native.sh '' ваш-домен"
  DOMAIN="$(echo "$PUB_IP" | tr . -).sslip.io"
fi

# --- 2. .env -------------------------------------------------------------------
if [ ! -f .env ]; then
  [ -f .env.example ] || die "Нет .env.example"
  cp .env.example .env
fi

say "Настраиваю .env (домен: $DOMAIN)…"
if [ -z "$(get_env SECRET_KEY)" ] || [ "$(get_env SECRET_KEY)" = "change-me" ]; then
  set_env SECRET_KEY "$(rand_hex 32)"
fi
PRINT_PW=""
if [ -n "$ADMIN_PASSWORD_ARG" ]; then
  case "$ADMIN_PASSWORD_ARG" in *'|'*) die "Пароль не должен содержать символ |" ;; esac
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
# Нативно база лежит в ./data рядом с приложением (Docker по умолчанию ждёт /data)
set_env DATA_DIR "$ROOT/data"
set_env DOMAIN "$DOMAIN"
set_env PUBLIC_BASE_URL "https://$DOMAIN"

# --- 3. Зависимости системы и venv ----------------------------------------------
VENV="$ROOT/venv"
if [ "$DRY_RUN" -eq 0 ]; then
  # Журнал systemd не должен съесть диск: ограничиваем 100 МБ раз и навсегда.
  if [ ! -f /etc/systemd/journald.conf.d/99-shax-size.conf ]; then
    say "Ограничиваю журнал systemd 100 МБ…"
    mkdir -p /etc/systemd/journald.conf.d
    printf '[Journal]\nSystemMaxUse=100M\n' > /etc/systemd/journald.conf.d/99-shax-size.conf
    systemctl restart systemd-journald 2>/dev/null || true
  fi
  journalctl --vacuum-size=100M >/dev/null 2>&1 || true

  if [ "$(swapon --show 2>/dev/null | wc -l)" -eq 0 ] && [ ! -f /swapfile ]; then
    say "Добавляю 1 ГБ swap…"
    fallocate -l 1G /swapfile 2>/dev/null || dd if=/dev/zero of=/swapfile bs=1M count=1024 status=none
    chmod 600 /swapfile && mkswap -q /swapfile && swapon /swapfile
    grep -q '^/swapfile' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
  fi
  timedatectl set-timezone Europe/Moscow 2>/dev/null || true

  FREE_MB="$(df -Pm / | awk 'NR==2 {print $4}')"
  if [ "${FREE_MB:-0}" -lt 1500 ]; then
    die "Мало места на диске: свободно ${FREE_MB:-?} МБ, нужно от 1,5 ГБ"
  fi

  say "Ставлю системные пакеты (python3-venv, без лишних рекомендаций)…"
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -qq
  # python3-pip не нужен: у venv свой pip; --no-install-recommends экономит сотни МБ
  apt-get install -y -qq --no-install-recommends python3-venv python3 curl ca-certificates >/dev/null
  # Чистим за apt: кэш .deb и списки пакетов.
  apt-get clean
  rm -rf /var/lib/apt/lists/*

  say "Создаю виртуальное окружение и ставлю зависимости (2-5 минут на HDD)…"
  python3 -m venv "$VENV"
  "$VENV/bin/pip" install -q --no-cache-dir --upgrade pip
  "$VENV/bin/pip" install -q --no-cache-dir -r requirements.txt
fi

# --- 4. systemd-сервис shax-crm ---------------------------------------------------
# Сервис работает от выделенного системного пользователя shax (не root):
# даже если в приложении найдут уязвимость, последствия ограничены правами этого пользователя.
UNIT="[Unit]
Description=Shax CRM (FastAPI + uvicorn)
After=network.target

[Service]
Type=simple
User=shax
Group=shax
WorkingDirectory=$ROOT
ExecStart=$VENV/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000
Restart=always
RestartSec=5
# .env приложение читает само (python-dotenv) из WorkingDirectory
NoNewPrivileges=true
PrivateTmp=true

[Install]
WantedBy=multi-user.target"
if [ "$DRY_RUN" -eq 1 ]; then
  say "Пробный запуск: вот файлы, которые были бы созданы:"
  printf '\n--- /etc/systemd/system/shax-crm.service ---\n%s\n' "$UNIT"
else
  say "Создаю системного пользователя shax и права на файлы…"
  if ! id -u shax >/dev/null 2>&1; then
    useradd --system --home-dir "$ROOT" --shell /usr/sbin/nologin shax
  fi
  chown -R shax:shax "$ROOT"
  say "Регистрирую systemd-сервис shax-crm…"
  printf '%s\n' "$UNIT" > /etc/systemd/system/shax-crm.service
  systemctl daemon-reload
  systemctl enable --now shax-crm
  systemctl restart shax-crm
fi

# --- 5. Caddy с HTTPS ---------------------------------------------------------------
# Сертификат Let's Encrypt выпустится сам при первом обращении и продлевается автоматически.
CADDYFILE="{$DOMAIN {
        encode zstd gzip
        reverse_proxy 127.0.0.1:8000
}"

if [ "$DRY_RUN" -eq 1 ]; then
  printf '\n--- /etc/caddy/Caddyfile ---\n%s\n' "$CADDYFILE"
else
  say "Ставлю Caddy (HTTPS с авто-сертификатами)…"
  export DEBIAN_FRONTEND=noninteractive
  install_caddy_apt() {
    apt-get install -y -qq --no-install-recommends debian-keyring debian-archive-keyring apt-transport-https curl gnupg >/dev/null 2>&1
    curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' | gpg --batch --yes --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg 2>/dev/null
    curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' > /etc/apt/sources.list.d/caddy-stable.list
    apt-get update -qq && apt-get install -y -qq --no-install-recommends caddy >/dev/null
  }
  install_caddy_static() {
    say "Репозиторий недоступен — ставлю статический бинарник Caddy…"
    local arch; arch="$(dpkg --print-architecture 2>/dev/null || echo amd64)"
    curl -fsSL -o /tmp/caddy.tar.gz "https://caddyserver.com/api/download?os=linux&arch=${arch}" || return 1
    tar -xzf /tmp/caddy.tar.gz -C /usr/local/bin caddy && chmod +x /usr/local/bin/caddy
    mkdir -p /etc/caddy
    printf '[Unit]\nDescription=Caddy\nAfter=network.target network-online.target\n\n[Service]\nExecStart=/usr/local/bin/caddy run --config /etc/caddy/Caddyfile --adapter caddyfile\nExecReload=/usr/local/bin/caddy reload --config /etc/caddy/Caddyfile\nRestart=always\n\n[Install]\nWantedBy=multi-user.target\n' > /etc/systemd/system/caddy.service
    systemctl daemon-reload
  }
  if ! install_caddy_apt; then
    install_caddy_static || die "Не удалось установить Caddy. Поставьте вручную по caddyserver.com/docs/install"
  fi
  apt-get clean
  rm -rf /var/lib/apt/lists/*
  apt-get autoremove -y -qq >/dev/null 2>&1 || true
  mkdir -p /etc/caddy
  printf '%s\n' "$CADDYFILE" > /etc/caddy/Caddyfile
  systemctl enable --now caddy 2>/dev/null || true
  systemctl restart caddy 2>/dev/null || true
fi

# --- 6. Проверка живости -----------------------------------------------------------
if [ "$DRY_RUN" -eq 0 ]; then
  say "Жду ответа CRM (до 2 минут)…"
  OK=""
  for _ in $(seq 1 40); do
    if curl -fsS --max-time 3 http://127.0.0.1:8000/healthz >/dev/null 2>&1; then OK=1; break; fi
    sleep 3
  done
  if [ -z "$OK" ]; then
    journalctl -u shax-crm -n 30 --no-pager || true
    die "CRM не ответила на /healthz. Логи выше (journalctl -u shax-crm)."
  fi
fi

# --- 7. Итог ---------------------------------------------------------------------------
printf '\n\033[1;32m============================================\033[0m\n'
printf '\033[1;32m  Готово! CRM «У Шаха» запущена (нативно)\033[0m\n'
printf '\033[1;32m============================================\033[0m\n\n'
printf '  CRM и виджет:     https://%s\n'  "$DOMAIN"
printf '  Админка:          https://%s/admin\n' "$DOMAIN"
printf '  Виджет для сайта: https://%s/widget\n' "$DOMAIN"
if [ -n "$PRINT_PW" ]; then
  printf '  Пароль админки:   \033[1;33m%s\033[0m  (сохраните! он в .env)\n' "$PRINT_PW"
fi
printf '  Диск:             %s\n' "$(df -Ph / | awk 'NR==2 {print "занято "$3" из "$2", свободно "$4" ("$5")"}')"
printf '\n'
printf '  База и бэкапы:    ./data и ./data/backups (ежедневно в 03:00 МСК)\n'
printf '  Статус:           systemctl status shax-crm\n'
printf '  Логи:             journalctl -u shax-crm -f\n'
printf '  Обновление:       git pull && sudo bash scripts/server_setup_native.sh\n'
printf '\n'
printf '  Первый заход по https — ~1 минута (выпуск сертификата).\n'
printf '  Дальше: /admin -> «Уведомления»: Telegram-бот и push-ключи.\n'
printf '\n'
