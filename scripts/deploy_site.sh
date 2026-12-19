#!/usr/bin/env bash
# ============================================================================
# Сайт «У Шаха» рядом с CRM на том же VPS.
# Скачивает свежую сборку сайта (ветка static репозитория stal-barbershop,
# её автоматически собирает GitHub Actions при каждом изменении main) и
# атомарно подменяет каталог /opt/site, который раздаёт Caddy.
#
#   sudo bash scripts/deploy_site.sh        # деплой/обновление сайта
#
# Предполагает, что уже выполнен scripts/server_setup_native.sh (Caddy есть).
# Конфиг Caddy для раздачи сайта — в TUTORIAL.md, раздел «Сайт на том же
# сервере»: пути CRM проксируются, остальное отдаётся из /opt/site.
# ============================================================================
set -euo pipefail

DEST=/opt/site
REPO=JONIK00/stal-barbershop

[ "$(id -u)" -eq 0 ] || { echo "Запустите от root: sudo bash scripts/deploy_site.sh"; exit 1; }

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

echo "Скачиваю свежую сборку ($REPO@static)…"
curl -fsSL "https://api.github.com/repos/$REPO/tarball/static" -o "$TMP/site.tgz"
mkdir "$TMP/site"
tar -xzf "$TMP/site.tgz" -C "$TMP/site" --strip-components=1
[ -f "$TMP/site/index.html" ] || { echo "В сборке нет index.html — что-то не так"; exit 1; }

# Подмена каталога через переименование: для читающих файлов разрыва нет.
rm -rf "$DEST.new" "$DEST.old"
mv "$TMP/site" "$DEST.new"
[ -d "$DEST" ] && mv "$DEST" "$DEST.old"
mv "$DEST.new" "$DEST"
rm -rf "$DEST.old"

echo "Готово: $(find "$DEST" -type f | wc -l) файлов в $DEST"

if ! grep -q "$DEST" /etc/caddy/Caddyfile 2>/dev/null; then
  echo "ВНИМАНИЕ: Caddyfile ещё не раздаёт $DEST —"
  echo "добавьте блок из TUTORIAL.md, раздел «Сайт на том же сервере», затем:"
  echo "  systemctl reload caddy"
fi
