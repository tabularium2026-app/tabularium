#!/usr/bin/env bash
# Tabularium - installazione su Ubuntu Server
set -euo pipefail
cd "$(dirname "$0")"

if [ "$(id -u)" -ne 0 ]; then
  exec sudo bash "$0" "$@"
fi

if ! grep -qiE "ubuntu|debian" /etc/os-release 2>/dev/null; then
  echo "ATTENZIONE: questo script e' pensato per Ubuntu Server (o Debian). Su altri sistemi installa Docker a mano"
  echo "e poi lancia:  docker compose up -d --build"
  exit 1
fi

echo "==> Installo i programmi necessari (Docker, rsync)..."
apt-get update -y
apt-get install -y docker.io docker-compose-v2 rsync openssl curl
systemctl enable --now docker

if [ ! -f .env ]; then
  echo "==> Creo la configurazione (.env)..."
  PASS="$(openssl rand -base64 12 | tr -d '/+=' | cut -c1-12)"
  cat > .env <<ENV
DATI_PATH=/dati
SERVER_NAME=tabularium.lan
TAB_USER=admin
TAB_PASSWORD=${PASS}
TAB_SECRET=$(openssl rand -hex 32)
DB_PASSWORD=$(openssl rand -hex 24)
ENV
  chmod 600 .env
  NUOVA_PASSWORD="$PASS"
fi

# Indirizzo da usare dal telefono (pagina «Collega il telefono» e link negli avvisi)
IP="$(hostname -I | awk '{print $1}')"
if ! grep -q '^PUBLIC_URL=' .env; then
  echo "PUBLIC_URL=http://${IP}" >> .env
fi

# shellcheck disable=SC1091
set -a; . ./.env; set +a

echo "==> Preparo le cartelle in ${DATI_PATH}..."
mkdir -p "${DATI_PATH}"/{db,archivio,cache,caddy,backup,in-arrivo}

echo "==> Avvio Tabularium (la prima volta ci vuole qualche minuto)..."
docker compose up -d --build

echo "==> Programmo il backup notturno (02:30)..."
chmod +x backup.sh
cat > /etc/cron.d/tabularium <<CRON
30 2 * * * root cd $(pwd) && ./backup.sh >> ${DATI_PATH}/backup/backup.log 2>&1
CRON

echo
echo "=============================================="
echo " Tabularium e' pronto."
echo " Indirizzo:  http://${IP}"
echo " Utente:     ${TAB_USER}"
if [ -n "${NUOVA_PASSWORD:-}" ]; then
  echo " Password:   ${NUOVA_PASSWORD}   (annotala!)"
else
  echo " Password:   quella nel file .env"
fi
echo " Archivio:   ${DATI_PATH}"
echo " Consiglio:  dai alla macchina un indirizzo fisso con  sudo bash imposta-ip.sh"
echo "=============================================="
