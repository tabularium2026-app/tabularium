#!/usr/bin/env bash
# Tabularium - ricrea il file .env perso, SENZA toccare documenti e database.
# Si lancia dalla cartella tabularium:   bash ripara-env.sh
set -euo pipefail
SCRIPT="$(readlink -f "$0")"
if [ "$(id -u)" -ne 0 ]; then exec sudo bash "$SCRIPT" "$@"; fi
cd "$(dirname "$SCRIPT")"
UTENTE="${SUDO_USER:-root}"
DATI=/dati
MODO=server
# v3.7: sui notebook i dati sono nella home dell'utente
HU="$(getent passwd "$UTENTE" | cut -d: -f6)"
if [ ! -f "$DATI/db/PG_VERSION" ] && [ -n "$HU" ] && [ -f "$HU/Tabularium-dati/db/PG_VERSION" ]; then
  DATI="$HU/Tabularium-dati"; MODO=notebook
fi

[ -f docker-compose.yml ] || { echo "ERRORE: lancia questo file dalla cartella tabularium."; exit 1; }
if [ -f .env ]; then echo "Il file .env esiste gia': non faccio nulla."; exit 1; fi
[ -f "$DATI/db/PG_VERSION" ] || { echo "ERRORE: non trovo il database in $DATI/db. Mi fermo, non ho toccato nulla."; exit 1; }
[ -d "$DATI/archivio" ] || { echo "ERRORE: non trovo i documenti in $DATI/archivio. Mi fermo, non ho toccato nulla."; exit 1; }
echo "==> Trovati database e documenti in $DATI: non verranno toccati."

PASS="$(openssl rand -base64 12 | tr -d '/+=' | cut -c1-12)"
DBP="$(openssl rand -hex 24)"
cat > .env <<ENV
TAB_MODO=$MODO
DATI_PATH=$DATI
SERVER_NAME=tabularium.lan
TAB_USER=admin
TAB_PASSWORD=$PASS
TAB_SECRET=$(openssl rand -hex 32)
DB_PASSWORD=$DBP
PUBLIC_URL=http://$(ip -4 route get 1.1.1.1 2>/dev/null | awk '{for (i=1;i<=NF;i++) if ($i=="src") {print $(i+1); exit}}')
ENV
chmod 600 .env
chown "$UTENTE":"$UTENTE" .env
echo "==> Creato un nuovo .env."
echo "==> Fermo eventuali contenitori in riavvio..."
docker compose down >/dev/null 2>&1 || true

echo "==> Allineo la password del database (i dati restano intatti)..."
docker rm -f tabularium-tmpdb >/dev/null 2>&1 || true
docker run -d --name tabularium-tmpdb -v "$DATI/db:/var/lib/postgresql/data" postgres:17 >/dev/null
for i in $(seq 1 90); do
  docker exec tabularium-tmpdb pg_isready -U tabularium >/dev/null 2>&1 && break
  sleep 1
done
sleep 2
docker exec tabularium-tmpdb psql -U tabularium -d tabularium -v ON_ERROR_STOP=1 -c "ALTER USER tabularium PASSWORD '$DBP'" >/dev/null
docker stop tabularium-tmpdb >/dev/null
docker rm tabularium-tmpdb >/dev/null
rmdir /db 2>/dev/null || true   # cartella vuota creata per errore dal tentativo fallito

echo "==> Avvio Tabularium..."
docker compose up -d --build

IP="$(hostname -I | awk '{print $1}')"
echo
echo "=============================================="
echo " Fatto. Apri:  http://${IP}"
echo " Entra con il TUO utente e la TUA password di sempre."
echo " (L'amministratore esiste gia': la password del .env serve solo alla prima installazione.)"
echo " Una cosa da rifare: in 'Posta in uscita' reinserisci la password dell'e-mail."
echo "=============================================="
