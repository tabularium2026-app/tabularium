#!/usr/bin/env bash
# Tabularium - da' alla macchina (VM) un indirizzo fisso nella rete di casa.
# Propone un indirizzo nella rete del router (stesse prime tre cifre, ultima 200), controlla che sia
# libero, permette di sceglierne un altro, scrive /etc/netplan/60-tabularium.yaml e aggiorna PUBLIC_URL nel .env.
# Si lancia dalla cartella tabularium:   sudo bash imposta-ip.sh
set -euo pipefail
SCRIPT="$(readlink -f "$0")"
if [ "$(id -u)" -ne 0 ]; then exec sudo bash "$SCRIPT" "$@"; fi
cd "$(dirname "$SCRIPT")"
if [ -f .env ] && grep -q '^TAB_MODO=notebook' .env; then
  echo "Tabularium è installato come notebook/PC desktop: qui la rete la gestisce il sistema (Wi-Fi)"
  echo "e cambiarla a mano potrebbe toglierti la connessione. Non cambio nulla."
  echo "Per il telefono: riserva a questo PC un indirizzo fisso dal router di casa (DHCP statico),"
  echo "poi scrivi quell'indirizzo in PUBLIC_URL nel file .env e lancia  sudo docker compose up -d"
  exit 1
fi
command -v netplan >/dev/null || { echo "Questo sistema non usa netplan (serve Ubuntu Server). Non cambio nulla."; exit 1; }
if systemctl is-active --quiet NetworkManager; then
  echo "Qui la rete la gestisce NetworkManager (sistema con desktop): non cambio nulla."
  echo "Riserva a questo PC un indirizzo fisso dal router di casa (DHCP statico)."
  exit 1
fi

IFACE="$(ip route show default | awk '{print $5; exit}')"
GW="$(ip route show default | awk '{print $3; exit}')"
[ -n "$IFACE" ] && [ -n "$GW" ] || { echo "Non trovo la connessione verso il router. Non cambio nulla."; exit 1; }
CIDR="$(ip -4 -o addr show dev "$IFACE" | awk '{print $4; exit}')"
ATTUALE="${CIDR%/*}"; PRE="${CIDR#*/}"
if [ "$PRE" != "24" ]; then
  echo "La rete di casa ha una forma insolita (/$PRE). Per sicurezza non cambio nulla:"
  echo "riserva un indirizzo a questa macchina direttamente dal router (DHCP statico)."
  exit 1
fi
RETE="${GW%.*}"
DNS="$(resolvectl dns "$IFACE" 2>/dev/null | sed 's/.*://' | xargs || true)"
[ -n "$DNS" ] || DNS="$GW"

occupato() {
  [ "$1" = "$ATTUALE" ] && return 1
  ping -c1 -W1 "$1" >/dev/null 2>&1 && return 0
  grep -qE 'REACHABLE|STALE|DELAY|PROBE|PERMANENT' <<< "$(ip neigh show "$1")"
}

echo
echo "Connessione:       $IFACE"
echo "Indirizzo attuale: $ATTUALE"
echo "Router:            $GW"
echo
ULTIMA=200
while true; do
  NUOVO="$RETE.$ULTIMA"
  if [ "$NUOVO" = "$GW" ]; then echo "$NUOVO e' l'indirizzo del router."
  elif occupato "$NUOVO"; then echo "$NUOVO sembra gia' usato da un altro apparecchio."
  else echo "Indirizzo proposto: $NUOVO"; break; fi
  read -r -p "Scrivi un'altra ultima cifra (2-254), oppure niente per annullare: " R
  [ -z "$R" ] && { echo "Annullato."; exit 0; }
  if [[ "$R" =~ ^[0-9]{1,3}$ ]] && [ "$R" -ge 2 ] && [ "$R" -le 254 ]; then ULTIMA="$R"; else echo "Numero non valido."; fi
done
echo
echo "IMPORTANTE: nel router controlla che questo indirizzo non rientri tra quelli distribuiti in automatico (DHCP),"
echo "oppure riservalo a questa macchina. Il controllo qui sopra vede solo gli apparecchi accesi in questo momento."
read -r -p "Scrivi SI per usare $NUOVO: " R
[ "$R" = "SI" ] || { echo "Annullato."; exit 0; }

DNSLIST="$(echo "$DNS" | tr ' ' '\n' | grep -E '^[0-9.]+$' | paste -sd, - || true)"
[ -n "$DNSLIST" ] || DNSLIST="$GW"
FILE=/etc/netplan/60-tabularium.yaml
cat > "$FILE" <<NET
# Creato da Tabularium (imposta-ip.sh). Per tornare all'indirizzo automatico: cancella questo file e lancia  sudo netplan apply
network:
  version: 2
  ethernets:
    $IFACE:
      dhcp4: false
      addresses: [$NUOVO/24]
      routes:
        - to: default
          via: $GW
      nameservers:
        addresses: [$DNSLIST]
NET
chmod 600 "$FILE"
if ! netplan generate; then
  rm -f "$FILE"; echo "La configurazione non e' valida: l'ho tolta, non e' cambiato nulla."; exit 1
fi

if [ -f .env ]; then
  if grep -q '^PUBLIC_URL=' .env; then sed -i "s#^PUBLIC_URL=.*#PUBLIC_URL=http://$NUOVO#" .env
  else echo "PUBLIC_URL=http://$NUOVO" >> .env; fi
fi

echo
if [ -n "${SSH_CONNECTION:-}" ]; then
  echo "Sei collegato da remoto: tra un attimo la connessione cadra'. Ricollegati a  $NUOVO"
  echo "e da li' lancia:  cd tabularium && docker compose up -d"
fi
netplan apply
sleep 3
[ -f docker-compose.yml ] && docker compose up -d >/dev/null 2>&1 || true
echo "Fatto. La macchina ora risponde all'indirizzo $NUOVO"
echo "Dal telefono e dal PC: http://$NUOVO"
