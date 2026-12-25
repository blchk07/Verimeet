#!/usr/bin/env bash
set -euo pipefail

# Provisioning script for Raspberry Pi Zero 2 W (Raspberry Pi OS Lite Bookworm)
APP_DIR="/opt/verimeet/iot_client"
ETC_DIR="/etc/verimeet"
DATA_DIR="/var/lib/verimeet/iot_data"

apt-get update
apt-get install -y python3-venv python3-lgpio libportaudio2 avahi-daemon

mkdir -p "$APP_DIR" "$ETC_DIR" "$DATA_DIR"
chown -R "${SUDO_USER:-pi}:${SUDO_USER:-pi}" /opt/verimeet /var/lib/verimeet "$ETC_DIR"

cp -r iot_client/* "$APP_DIR/"
sudo -u "${SUDO_USER:-pi}" python3 -m venv "$APP_DIR/.venv" --system-site-packages
sudo -u "${SUDO_USER:-pi}" "$APP_DIR/.venv/bin/pip" install --upgrade pip
sudo -u "${SUDO_USER:-pi}" "$APP_DIR/.venv/bin/pip" install -r "$APP_DIR/requirements-rpi.txt"

cp deploy/rpi/verimeet-iot.service /etc/systemd/system/verimeet-iot.service
systemctl daemon-reload
systemctl enable verimeet-iot.service
systemctl start verimeet-iot.service

echo "VeriMeet IoT service installed. Configure token with:"
echo "  $APP_DIR/.venv/bin/python -m app.cli --config $ETC_DIR/device_config.json provision --server-url https://YOUR_SERVER --device-token YOUR_TOKEN"
