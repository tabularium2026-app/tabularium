#!/usr/bin/env bash
# Backup di Tabularium: dump del database + copia dell'archivio
set -euo pipefail
cd "$(dirname "$0")"
set -a; . ./.env; set +a

DEST="${BACKUP_DEST:-${DATI_PATH}/backup}"
DATA="$(date +%Y-%m-%d_%H%M)"
mkdir -p "${DEST}/db" "${DEST}/archivio"

docker compose exec -T db pg_dump -U tabularium tabularium | gzip > "${DEST}/db/tabularium_${DATA}.sql.gz"
rsync -a "${DATI_PATH}/archivio/" "${DEST}/archivio/"

# conserva gli ultimi 14 dump
ls -1t "${DEST}"/db/tabularium_*.sql.gz | tail -n +15 | xargs -r rm --
echo "$(date) backup ok -> ${DEST}"
