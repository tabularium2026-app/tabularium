#!/usr/bin/env bash
# Tabularium - installazione su Linux.
# v3.7: un solo installatore per
#   - server Linux sempre acceso (Ubuntu Server / Debian, anche in macchina virtuale)
#   - notebook o PC desktop con Linux derivato da Debian/Ubuntu (Mint, Pop!_OS, Zorin…) o da Arch (EndeavourOS, Manjaro…)
# Riconosce da solo il sistema; fa una sola domanda (server o notebook) e alla fine mostra un riepilogo.
# Uso:  ./installa.sh              (chiede)
#       ./installa.sh --server     oppure   ./installa.sh --notebook   (senza domande)
# Rilanciato su un'installazione esistente non cambia la modalità né la cartella dei dati.
set -euo pipefail
SCRIPT="$(readlink -f "$0")"
if [ "$(id -u)" -ne 0 ]; then
  exec sudo bash "$SCRIPT" "$@"
fi
cd "$(dirname "$SCRIPT")"
QUI="$(pwd)"
UTENTE="${SUDO_USER:-root}"
[ "$UTENTE" = "root" ] || HOME_UTENTE="$(getent passwd "$UTENTE" | cut -d: -f6)"
HOME_UTENTE="${HOME_UTENTE:-/root}"

SCELTA=""
for a in "$@"; do
  case "$a" in
    --server) SCELTA=server ;;
    --notebook|--desktop) SCELTA=notebook ;;
  esac
done

# ------------------------------------------------------------------ 1. che sistema è
. "${TAB_OS_RELEASE:-/etc/os-release}" 2>/dev/null || true
NOME_OS="${PRETTY_NAME:-${NAME:-Linux}}"
TUTTI=" ${ID:-} ${ID_LIKE:-} "
FAMIGLIA=""
case "$TUTTI" in
  *" arch "*|*" archlinux "*) FAMIGLIA=arch ;;
  *" ubuntu "*|*" debian "*|*" linuxmint "*|*" pop "*|*" raspbian "*) FAMIGLIA=debian ;;
esac
if [ -z "$FAMIGLIA" ]; then
  command -v pacman >/dev/null && FAMIGLIA=arch
  command -v apt-get >/dev/null && FAMIGLIA=debian
fi
if [ -z "$FAMIGLIA" ]; then
  cat <<TXT
Questo sistema ($NOME_OS) non è tra quelli che so installare da solo
(derivati di Debian/Ubuntu o di Arch). Puoi installare a mano:
  1. installa Docker e il plugin «docker compose» (vedi la documentazione del tuo sistema)
  2. crea il file .env come spiegato nel manuale (capitolo «Installazione a mano»)
  3. dalla cartella tabularium:  sudo docker compose up -d --build
Non ho cambiato nulla.
TXT
  exit 1
fi

DESKTOP=no
if [ "$(systemctl get-default 2>/dev/null || true)" = "graphical.target" ] \
   || ls /usr/share/xsessions/*.desktop /usr/share/wayland-sessions/*.desktop >/dev/null 2>&1; then
  DESKTOP=si
fi

# ------------------------------------------------------------------ 2. server o notebook
if [ -f .env ] && grep -q '^TAB_MODO=' .env; then
  MODO="$(grep '^TAB_MODO=' .env | cut -d= -f2-)"
elif [ -f .env ]; then
  MODO=server   # installazioni fatte prima della 3.7: erano tutte server
else
  PROPOSTA=server; [ "$DESKTOP" = si ] && PROPOSTA=notebook
  MODO="${SCELTA:-}"
  if [ -z "$MODO" ]; then
    echo
    echo "Ho trovato: ${NOME_OS}$( [ "$DESKTOP" = si ] && echo ' con desktop' || echo ' senza desktop (server)')."
    echo "Questo computer resta sempre acceso come un server, oppure lo usi e lo spegni come un notebook?"
    echo "  1) server sempre acceso      2) notebook o PC che spengo"
    DEF=1; [ "$PROPOSTA" = notebook ] && DEF=2
    R=""
    if [ -t 0 ]; then
      read -r -p "Scegli 1 o 2 [Invio = $DEF]: " R || R=""
    elif { : < /dev/tty; } 2>/dev/null; then
      read -r -p "Scegli 1 o 2 [Invio = $DEF]: " R < /dev/tty || R=""
    else
      echo "(nessuna tastiera: uso la risposta proposta)"
    fi
    R="${R:-$DEF}"
    case "$R" in 1|s|S|server) MODO=server ;; *) MODO=notebook ;; esac
  fi
fi
echo "==> Modalità: $MODO"

# ------------------------------------------------------------------ 3. Docker
compose_ok() { docker compose version >/dev/null 2>&1; }

repo_docker_ufficiale() {
  # Debian/Ubuntu senza il plugin «docker compose» nei pacchetti del sistema: repository ufficiale di Docker
  echo "==> Il sistema non ha il plugin «docker compose»: uso il repository ufficiale di Docker..."
  apt-get install -y ca-certificates curl gnupg
  install -m 0755 -d /etc/apt/keyrings
  local base="debian" cod="${VERSION_CODENAME:-}"
  case "$TUTTI" in *" ubuntu "*) base=ubuntu; cod="${UBUNTU_CODENAME:-$cod}" ;; esac
  [ -n "$cod" ] || { echo "Non riesco a capire la versione del sistema. Installa Docker a mano."; exit 1; }
  curl -fsSL "https://download.docker.com/linux/${base}/gpg" -o /etc/apt/keyrings/docker.asc
  chmod a+r /etc/apt/keyrings/docker.asc
  echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/${base} ${cod} stable" \
    > /etc/apt/sources.list.d/docker.list
  apt-get update -y
  apt-get remove -y docker.io docker-compose >/dev/null 2>&1 || true
  apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
}

echo "==> Installo i programmi necessari (Docker, rsync)..."
if [ "$FAMIGLIA" = debian ]; then
  apt-get update -y
  apt-get install -y rsync openssl curl iproute2
  if ! compose_ok; then
    apt-get install -y docker.io docker-compose-v2 2>/dev/null \
      || apt-get install -y docker.io docker-compose-plugin 2>/dev/null \
      || apt-get install -y docker.io docker-compose 2>/dev/null || true
  fi
  systemctl enable --now docker 2>/dev/null || true
  compose_ok || repo_docker_ufficiale
else
  if ! pacman -S --needed --noconfirm docker docker-compose rsync openssl curl iproute2; then
    echo "Non riesco a installare i pacchetti. Di solito basta aggiornare prima il sistema:"
    echo "  sudo pacman -Syu     e poi rilancia  ./installa.sh"
    exit 1
  fi
fi
systemctl enable --now docker
compose_ok || { echo "ERRORE: «docker compose» non funziona. Non ho avviato nulla."; exit 1; }

# ------------------------------------------------------------------ 4. indirizzo e porta
IP="$(ip -4 route get 1.1.1.1 2>/dev/null | awk '{for (i=1;i<=NF;i++) if ($i=="src") {print $(i+1); exit}}')"
IP="${IP:-$(hostname -I 2>/dev/null | awk '{print $1}')}"
IP="${IP:-127.0.0.1}"

porta_libera() {
  # libera, oppure già usata da Tabularium stesso (aggiornamento)
  ! ss -ltnH "( sport = :$1 )" 2>/dev/null | grep -q . && return 0
  docker compose ps --format '{{.Ports}}' 2>/dev/null | grep -q ":$1->" && return 0
  return 1
}

# ------------------------------------------------------------------ 5. configurazione (.env)
if [ ! -f .env ]; then
  echo "==> Creo la configurazione (.env)..."
  if [ "$MODO" = notebook ]; then DATI="$HOME_UTENTE/Tabularium-dati"; else DATI=/dati; fi
  P80=80; porta_libera 80 || P80=8080
  P443=443; porta_libera 443 || P443=8443
  PASS="$(openssl rand -base64 12 | tr -d '/+=' | cut -c1-12)"
  SUFF=""; [ "$P80" = 80 ] || SUFF=":$P80"
  cat > .env <<ENV
TAB_MODO=${MODO}
DATI_PATH=${DATI}
SERVER_NAME=tabularium.lan
TAB_USER=admin
TAB_PASSWORD=${PASS}
TAB_SECRET=$(openssl rand -hex 32)
DB_PASSWORD=$(openssl rand -hex 24)
PORTA_HTTP=${P80}
PORTA_HTTPS=${P443}
PUBLIC_URL=http://${IP}${SUFF}
ENV
  chmod 600 .env
  NUOVA_PASSWORD="$PASS"
else
  grep -q '^TAB_MODO=' .env || echo "TAB_MODO=${MODO}" >> .env
  grep -q '^PUBLIC_URL=' .env || echo "PUBLIC_URL=http://${IP}" >> .env
fi

# shellcheck disable=SC1091
set -a; . ./.env; set +a
PORTA_HTTP="${PORTA_HTTP:-80}"

echo "==> Preparo le cartelle in ${DATI_PATH}..."
mkdir -p "${DATI_PATH}"/{db,archivio,cache,caddy,backup,in-arrivo}
if [ "$MODO" = notebook ] && [ "$UTENTE" != root ]; then
  # la cartella dei dati è tua; «in-arrivo» è quella dove metti i documenti
  chown "$UTENTE": "${DATI_PATH}" "${DATI_PATH}/in-arrivo" "${DATI_PATH}/backup"
fi

echo "==> Avvio Tabularium (la prima volta ci vuole qualche minuto)..."
docker compose up -d --build

# ------------------------------------------------------------------ 6. backup automatico (timer di systemd)
# Persistent=true: se all'ora prevista il computer era spento, il backup parte appena si riaccende.
ORA="02:30"; [ "$MODO" = notebook ] && ORA="12:30"
echo "==> Programmo il backup automatico (ogni giorno alle ${ORA}, recuperato all'accensione se saltato)..."
chmod +x backup.sh
cat > /etc/systemd/system/tabularium-backup.service <<UNIT
[Unit]
Description=Tabularium - copia di sicurezza
After=docker.service
Requires=docker.service

[Service]
Type=oneshot
WorkingDirectory=${QUI}
ExecStart=/bin/bash -c './backup.sh >> "${DATI_PATH}/backup/backup.log" 2>&1'
UNIT
cat > /etc/systemd/system/tabularium-backup.timer <<UNIT
[Unit]
Description=Tabularium - copia di sicurezza ogni giorno

[Timer]
OnCalendar=*-*-* ${ORA}:00
Persistent=true
RandomizedDelaySec=5min

[Install]
WantedBy=timers.target
UNIT
rm -f /etc/cron.d/tabularium   # prima della 3.7 il backup era nel cron
systemctl daemon-reload
systemctl enable --now tabularium-backup.timer >/dev/null

# ------------------------------------------------------------------ 7. firewall (per il telefono)
FW="nessuno attivo"
if command -v ufw >/dev/null && ufw status 2>/dev/null | grep -qi "status: active\|stato: attivo"; then
  ufw allow "${PORTA_HTTP}/tcp" >/dev/null && FW="ufw: aperta la porta ${PORTA_HTTP}"
elif command -v firewall-cmd >/dev/null && systemctl is-active --quiet firewalld; then
  firewall-cmd --permanent --add-port="${PORTA_HTTP}/tcp" >/dev/null && firewall-cmd --reload >/dev/null \
    && FW="firewalld: aperta la porta ${PORTA_HTTP}"
fi

# ------------------------------------------------------------------ 8. notebook: icone per l'utente
SUFF=""; [ "$PORTA_HTTP" = 80 ] || SUFF=":${PORTA_HTTP}"
if [ "$MODO" = notebook ] && [ "$UTENTE" != root ]; then
  APPS="$HOME_UTENTE/.local/share/applications"
  sudo -u "$UTENTE" mkdir -p "$APPS"
  cp app/static/icon-192.png "$APPS/tabularium.png" 2>/dev/null || true
  cat > "$APPS/tabularium.desktop" <<DESK
[Desktop Entry]
Type=Application
Name=Tabularium
Comment=L'archivio dei documenti di casa
Exec=xdg-open http://localhost${SUFF}
Icon=$APPS/tabularium.png
Categories=Office;
DESK
  chown "$UTENTE": "$APPS/tabularium.desktop" "$APPS/tabularium.png" 2>/dev/null || true
  SCRIV="$(sudo -u "$UTENTE" xdg-user-dir DESKTOP 2>/dev/null || true)"
  [ -n "$SCRIV" ] && [ "$SCRIV" != "$HOME_UTENTE" ] && [ -d "$SCRIV" ] || SCRIV=""
  if [ -n "$SCRIV" ]; then
    ln -sfn "${DATI_PATH}/in-arrivo" "$SCRIV/Tabularium - metti qui i documenti"
    chown -h "$UTENTE": "$SCRIV/Tabularium - metti qui i documenti"
  fi
fi

# ------------------------------------------------------------------ 9. riepilogo
echo
echo "=============================================="
echo " Tabularium è pronto."
echo " Sistema:     ${NOME_OS} (${MODO})"
if [ "$MODO" = notebook ]; then
  echo " Su questo PC:  http://localhost${SUFF}   (anche dal menu delle applicazioni: «Tabularium»)"
fi
echo " Dal telefono:  http://${IP}${SUFF}"
echo " Utente:      ${TAB_USER}"
if [ -n "${NUOVA_PASSWORD:-}" ]; then
  echo " Password:    ${NUOVA_PASSWORD}   (annotala!)"
else
  echo " Password:    quella nel file .env"
fi
echo " Archivio:    ${DATI_PATH}"
[ -n "${SCRIV:-}" ] && echo " Sul desktop: «Tabularium - metti qui i documenti»"
echo " Backup:      ogni giorno alle ${ORA} in ${DATI_PATH}/backup"
echo " Firewall:    ${FW}"
if [ "$MODO" = server ]; then
  echo " Consiglio:   dai alla macchina un indirizzo fisso con  sudo bash imposta-ip.sh"
else
  echo " Consiglio:   per il telefono, riserva a questo PC un indirizzo fisso dal router di casa."
  echo "              Fuori casa (altre reti) Tabularium funziona su questo PC, il telefono non lo vede."
fi
echo "=============================================="
