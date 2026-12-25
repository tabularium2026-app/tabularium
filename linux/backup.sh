#!/usr/bin/env bash
# Backup di Tabularium: dump del database + copia dell'archivio
# v3.2: scrive anche lo stato del computer (disco dei dati, aggiornamenti) per la pagina «Stato del sistema»
set -euo pipefail
cd "$(dirname "$0")"
set -a; . ./.env; set +a

DEST="${BACKUP_DEST:-${DATI_PATH}/backup}"
DATA="$(date +%Y-%m-%d_%H%M)"
trap 'echo "$(date) ERRORE: backup non riuscito (riga $LINENO)"' ERR

# ---- stato del computer (letto da Tabularium nella pagina «Stato del sistema»)
MONTATO=true; DISCO=""
if grep -qE "[[:space:]]${DATI_PATH}[[:space:]]" /etc/fstab 2>/dev/null; then
  if mountpoint -q "${DATI_PATH}"; then DISCO="$(findmnt -no SOURCE "${DATI_PATH}" || true)"; else MONTATO=false; fi
fi
AGG=0; SIC=0
if [ -x /usr/lib/update-notifier/apt-check ]; then
  R="$(/usr/lib/update-notifier/apt-check 2>&1 || true)"
  if [[ "$R" =~ ^([0-9]+)\;([0-9]+) ]]; then AGG="${BASH_REMATCH[1]}"; SIC="${BASH_REMATCH[2]}"; fi
elif command -v apt >/dev/null; then
  AGG="$(apt list --upgradable 2>/dev/null | grep -c upgradable || true)"
elif command -v checkupdates >/dev/null; then   # v3.7: Arch (pacman-contrib)
  AGG="$(checkupdates 2>/dev/null | wc -l || true)"
elif command -v pacman >/dev/null; then
  AGG="$(pacman -Qu 2>/dev/null | wc -l || true)"
fi
RIAVVIO=false; [ -f /var/run/reboot-required ] && RIAVVIO=true
mkdir -p "${DATI_PATH}/backup"
cat > "${DATI_PATH}/backup/stato-host.json" <<JSON
{"quando": "$(date +%Y-%m-%dT%H:%M:%S)", "dati_montato": ${MONTATO}, "disco": "${DISCO}",
 "aggiornamenti": ${AGG:-0}, "sicurezza": ${SIC:-0}, "riavvio": ${RIAVVIO}}
JSON
if [ "$MONTATO" = false ]; then
  echo "$(date) ERRORE: il disco dei dati non e' agganciato a ${DATI_PATH}: backup saltato"
  exit 1
fi

# ---- backup
mkdir -p "${DEST}/db" "${DEST}/archivio"
docker compose exec -T db pg_dump -U tabularium tabularium | gzip > "${DEST}/db/tabularium_${DATA}.sql.gz"
rsync -a "${DATI_PATH}/archivio/" "${DEST}/archivio/"

# conserva gli ultimi 14 dump
ls -1t "${DEST}"/db/tabularium_*.sql.gz | tail -n +15 | xargs -r rm --
echo "$(date) backup ok -> ${DEST}"
