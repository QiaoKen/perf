#!/bin/bash
set -euo pipefail

IFACE="wlan0"
while true; do
    #nmcli device disconnect "$IFACE"
    modprobe -r rtw89_8852be
    sleep 30
    #nmcli device connect "$IFACE"
    modprobe rtw89_8852be
    sleep 3600
done
