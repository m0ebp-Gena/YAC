#!/bin/sh
set -eu
[ "$(id -u)" = 0 ] || { echo 'Run this Pi support installer with sudo.'; exit 1; }
account=${1:-${SUDO_USER:-}}
[ -n "$account" ] || { echo 'Specify the YAC login account.'; exit 1; }
uid=$(id -u "$account")
gid=$(id -g "$account")
[ "$uid" -ne 0 ] || { echo 'Specify a normal YAC login account.'; exit 1; }
test -x /usr/bin/usbreset || { echo 'Install usbutils before adding braille recovery.'; exit 1; }
cd "$(dirname "$0")"
install -d -m 755 /usr/local/libexec /etc/systemd/system/yac-braille-recovery.socket.d
install -m 755 braille-recovery.py /usr/local/libexec/yac-braille-recovery
install -m 644 yac-braille-recovery.socket yac-braille-recovery.service /etc/systemd/system/
printf '[Socket]\nSocketGroup=%s\n' "$gid" >/etc/systemd/system/yac-braille-recovery.socket.d/account.conf
printf 'YAC_BRAILLE_UID=%s\n' "$uid" >/etc/yac-braille-recovery.conf
systemctl daemon-reload
systemctl enable yac-braille-recovery.socket yac-braille-recovery.service
systemctl stop yac-braille-recovery.service
systemctl restart yac-braille-recovery.socket
systemctl start yac-braille-recovery.service
systemctl is-active --quiet yac-braille-recovery.service
echo 'Braille Recovery is ready. In YAC press s k, then k to toggle.'
