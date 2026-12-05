#!/usr/bin/env bash
# Reads the SMART of the external disk for Marianne, which can't from its container: found by its
# partition's UUID (sda, sdb... changes), with smartctl -d sat (a USB-SATA bridge), without waking
# it up if it's at rest. Writes a JSON file readable by all, whole each time (a temporary file,
# then renamed), also when the disk isn't there or smartctl fails: never the old reading.
# Run as root every hour by marianne-smart.timer; settings in /etc/marianne-smart.conf.
set -uo pipefail

uuid=${SMART_UUID:?falta SMART_UUID en /etc/marianne-smart.conf}
out=${SMART_FILE:-/var/lib/marianne-smart/wd.json}
# smartctl's exit status when it leaves a disk at rest alone (-n standby,STATUS): one it doesn't
# give otherwise in practice (bit 0, a wrong command line, with bits 5 and 6).
STANDBY=99

now=$(date -Iseconds)

write() {
  local folder tmp
  folder=$(dirname "$out")
  mkdir -p "$folder" && chmod 755 "$folder"
  tmp=$(mktemp "$out.XXXXXX") || exit 1
  printf '%s\n' "$1" > "$tmp" && chmod 644 "$tmp" && mv -f "$tmp" "$out"
}

fail() {
  write "{\"read_at\": \"$now\", \"ok\": false, \"error\": \"$1\"}"
  echo "$1" >&2
  exit 1
}

disk=$(lsblk -no pkname "/dev/disk/by-uuid/$uuid" 2>/dev/null | head -n 1)
[ -n "$disk" ] || fail "disco no conectado"

json=$(smartctl -j -H -A -d sat -n "standby,$STANDBY" "/dev/$disk")
status=$?
if [ "$status" -eq "$STANDBY" ]; then
  write "{\"read_at\": \"$now\", \"ok\": true, \"standby\": true, \"device\": \"/dev/$disk\"}"
  exit 0
fi
# Bits 0 and 1: smartctl couldn't ask the disk. The others are the disk's own warnings: kept.
if [ $((status & 3)) -ne 0 ] || [ "${json:0:1}" != "{" ]; then
  fail "smartctl falló (código $status)"
fi
write "{\"read_at\": \"$now\", \"ok\": true, \"device\": \"/dev/$disk\", \"exit_status\": $status, \"smartctl\": $json}"
