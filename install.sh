#!/bin/sh
set -eu
cd "$(dirname "$0")"
test "$(id -u)" = 0 || { echo 'Run with sudo sh install.sh'; exit 1; }
command -v arecord >/dev/null
python3 -c 'import sqlite3, sys; assert sys.version_info >= (3, 10)'
app=/opt/record-display
name=record-display
if ! id "$name" >/dev/null 2>&1; then
    useradd --system --user-group --no-create-home --shell /usr/sbin/nologin "$name"
fi
usermod -a -G audio "$name"
install -d -m 750 -o "$name" -g "$name" /var/lib/record-display
install -d "$app" "$app/bin"
install -m 644 app.py album.py services.py listener.py stats.py index.html stats.html thirdparty/signature/LICENSE "$app/"
install -m 755 bin/fingerprint "$app/bin/"
if [ ! -e "$app/.env" ]; then
    install -m 640 -o root -g "$name" .env.example "$app/.env"
fi
install -m 644 record-display.service /etc/systemd/system/
systemctl daemon-reload
echo 'Installed. Configure /opt/record-display/.env and follow the README to test and start.'
