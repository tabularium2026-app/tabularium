#!/usr/bin/env bash
# Tabularium 3.3 - condivide in rete la cartella dei documenti in arrivo (Samba), per salvarci file
# dagli altri PC di casa o dallo scanner («scansione su cartella»). Accesso solo con il tuo utente Linux.
# Uso:  sudo bash condividi-in-arrivo.sh
set -euo pipefail
cd "$(dirname "$0")"
[ "$(id -u)" -ne 0 ] && exec sudo bash "$0" "$@"
UTENTE="${SUDO_USER:-}"
if [ -z "$UTENTE" ] || [ "$UTENTE" = root ]; then
  echo "Lancia lo script dal tuo utente con sudo (non da root):  sudo bash condividi-in-arrivo.sh"; exit 1
fi
DATI="/dati"
if [ -f .env ]; then DATI="$(grep -E '^DATI_PATH=' .env | cut -d= -f2- || true)"; DATI="${DATI:-/dati}"; fi
CARTELLA="${DATI}/in-arrivo"
mkdir -p "$CARTELLA"
chown "$UTENTE" "$CARTELLA"
chmod 775 "$CARTELLA"

if ! command -v apt-get >/dev/null; then
  echo "Questo script sa installare Samba solo su Debian/Ubuntu. Su questo sistema la cartella è:"
  echo "  $CARTELLA"
  echo "e puoi condividerla con lo strumento del tuo desktop (tasto destro sulla cartella → Condivisione)."
  exit 1
fi
echo "==> Installo Samba (condivisione file di Windows)..."
apt-get update -y >/dev/null
apt-get install -y samba >/dev/null

CONF=/etc/samba/smb.conf
if ! grep -q '^\[tabularium\]' "$CONF"; then
  cp "$CONF" "${CONF}.prima-di-tabularium"
  cat >> "$CONF" <<SMB

[tabularium]
   comment = Tabularium - documenti in arrivo
   path = ${CARTELLA}
   valid users = ${UTENTE}
   read only = no
   browseable = yes
   create mask = 0664
   directory mask = 0775
SMB
fi
echo
echo "==> Scegli la password per entrare nella cartella da Windows (utente: ${UTENTE})."
echo "    Puo' essere la stessa del tuo utente Linux."
smbpasswd -a "$UTENTE"
systemctl restart smbd
if command -v ufw >/dev/null && grep -q "Status: active" <<<"$(ufw status)"; then ufw allow samba >/dev/null; fi
IP="$(hostname -I | awk '{print $1}')"
echo
echo "Fatto. Da Windows, in Esplora file, scrivi nella barra dell'indirizzo:"
printf '    \\\\%s\\tabularium\n' "$IP"
echo "e accedi con utente ${UTENTE} e la password appena scelta."
echo "I file salvati li' entrano in Tabularium entro un minuto."
