#!/bin/sh
set -eu
test "$(id -u)" = 0
systemctl disable --now record-display-client.service
rm -f /etc/systemd/system/record-display-client.service
systemctl daemon-reload
rm -f /opt/record-display-client/capture.py /opt/record-display-client/uninstall.sh
echo 'Removed sender. Preserved /opt/record-display-client/client.env.'
