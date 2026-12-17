#!/usr/bin/env bash
# OPZIONALE: formatta un disco vuoto e lo monta in /dati
# Uso:  sudo ./prepara-disco-dati.sh /dev/sdb
set -euo pipefail
DISCO="${1:-}"
[ -z "$DISCO" ] && { echo "Uso: sudo $0 /dev/sdb"; lsblk; exit 1; }
[ "$(id -u)" -ne 0 ] && exec sudo bash "$0" "$@"
[ -b "$DISCO" ] || { echo "$DISCO non esiste"; exit 1; }
if [ -n "$(lsblk -no FSTYPE,MOUNTPOINT "$DISCO" | tr -d ' \n')" ] || [ "$(lsblk -no NAME "$DISCO" | wc -l)" -gt 1 ]; then
  echo "ATTENZIONE: $DISCO contiene gia' partizioni o dati. Mi fermo."; lsblk "$DISCO"; exit 1
fi
echo "Sto per FORMATTARE $DISCO. Scrivi FORMATTA per continuare:"
read -r R; [ "$R" = "FORMATTA" ] || { echo "Annullato"; exit 1; }
mkfs.ext4 -L tabularium-dati "$DISCO"
mkdir -p /dati
UUID="$(blkid -s UUID -o value "$DISCO")"
echo "UUID=$UUID /dati ext4 defaults,nofail 0 2" >> /etc/fstab
mount -a
echo "Fatto: $DISCO montato in /dati"
df -h /dati
