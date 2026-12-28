#!/bin/sh
set -eu
cd "$(dirname "$0")"
test "$(id -u)" = 0 || { echo 'Use sudo sh install.sh'; exit 1; }
command -v arecord
/usr/bin/python3 -V
dir=/opt/record-display-client
install -d "$dir"
install -m 644 capture.py "$dir/"
if [ ! -e "$dir/client.env" ]; then
    install -m 600 client.env.example "$dir/client.env"
fi
install -m 755 uninstall.sh "$dir/"
install -m 644 record-display-client.service /etc/systemd/system/
systemctl daemon-reload
echo 'Set /opt/record-display-client/client.env, then enable and restart record-display-client.'
