#!/usr/bin/env bash
# One-shot setup of the OOB collector on a fresh Ubuntu VPS (tested target: Ubuntu 24.04).
# Safe to re-run: after updating oob_collector.py just copy it up again and re-run this.
#
# Usage, on the VPS as root, with oob_collector.py in the SAME folder as this script:
#     bash setup_vps.sh [ANSWER_IP]
# ANSWER_IP = the VPS public IPv4 that every DNS query is answered with. If omitted it is
# auto-detected (DigitalOcean metadata, else the source IP of the default route).
# Ports can be overridden: HTTP_PORT=80 DNS_PORT=53 LDAP_PORT=389 bash setup_vps.sh
#
# Defaults 80/53/389: with a real OOB domain the scanner embeds '<token>.<domain>' with no
# port (tool_config.format_oob_token), so HTTP callbacks land on :80 and JNDI ldap:// on :389.
set -euo pipefail

HTTP_PORT="${HTTP_PORT:-80}"
DNS_PORT="${DNS_PORT:-53}"
LDAP_PORT="${LDAP_PORT:-389}"
INSTALL_DIR=/opt/oob
SERVICE=oob-collector

SRC_DIR="$(cd "$(dirname "$0")" && pwd)"
[ "$(id -u)" = 0 ] || { echo "[!] Run as root (sudo bash $0)"; exit 1; }
[ -f "$SRC_DIR/oob_collector.py" ] || { echo "[!] oob_collector.py must sit next to $0"; exit 1; }
command -v python3 >/dev/null || { echo "[*] Installing python3"; apt-get update -qq && apt-get install -y -qq python3; }

# 1. Public IP the DNS catcher answers with.
ANSWER_IP="${1:-}"
if [ -z "$ANSWER_IP" ]; then
    ANSWER_IP="$(curl -s --max-time 3 http://169.254.169.254/metadata/v1/interfaces/public/0/ipv4/address || true)"
fi
if [ -z "$ANSWER_IP" ]; then
    ANSWER_IP="$(ip -4 route get 1.1.1.1 2>/dev/null | awk '{for(i=1;i<NF;i++) if($i=="src") print $(i+1)}')"
fi
[ -n "$ANSWER_IP" ] || { echo "[!] Could not detect the public IP — pass it: bash $0 <IP>"; exit 1; }
echo "[*] Answer IP: $ANSWER_IP   ports: http=$HTTP_PORT dns=$DNS_PORT/udp ldap=$LDAP_PORT"

# 2. Install the collector.
mkdir -p "$INSTALL_DIR"
if [ "$SRC_DIR" != "$INSTALL_DIR" ]; then
    cp "$SRC_DIR/oob_collector.py" "$INSTALL_DIR/oob_collector.py"
fi

# 3. Free port 53 (Ubuntu's systemd-resolved stub listens on 127.0.0.53:53).
if [ "$DNS_PORT" = 53 ] && systemctl is-active --quiet systemd-resolved; then
    if ! grep -qE '^DNSStubListener=no' /etc/systemd/resolved.conf; then
        echo "[*] Disabling systemd-resolved stub listener (frees port 53)"
        sed -i 's/^#\?DNSStubListener=.*/DNSStubListener=no/' /etc/systemd/resolved.conf
        grep -qE '^DNSStubListener=no' /etc/systemd/resolved.conf || echo 'DNSStubListener=no' >> /etc/systemd/resolved.conf
        ln -sf /run/systemd/resolve/resolv.conf /etc/resolv.conf
        systemctl restart systemd-resolved
    fi
fi

# 4. Firewall (only if ufw is present). SSH is allowed first so enabling never locks you out.
if command -v ufw >/dev/null; then
    ufw allow 22/tcp >/dev/null
    ufw allow "$DNS_PORT"/udp >/dev/null
    ufw allow "$HTTP_PORT"/tcp >/dev/null
    ufw allow "$LDAP_PORT"/tcp >/dev/null
    # 443: nothing listens there — allowing it makes HTTPS callbacks get REFUSED at once
    # instead of DROPPED. Ruby's Gem::RemoteFetcher (s3 -> https) chains only need the DNS
    # lookup; a dropped 443 makes the target hang past the scanner timeout (2026-12-05).
    ufw allow 443/tcp >/dev/null
    ufw --force enable >/dev/null
    echo "[*] ufw: allowed 22/tcp $DNS_PORT/udp $HTTP_PORT/tcp $LDAP_PORT/tcp 443/tcp"
fi

# 5. systemd service: starts on boot, restarts on crash, keeps running after you log out.
cat > /etc/systemd/system/$SERVICE.service <<EOF
[Unit]
Description=EthicalQuoc OOB collector
After=network-online.target
Wants=network-online.target

[Service]
ExecStart=/usr/bin/python3 -u $INSTALL_DIR/oob_collector.py --http-port $HTTP_PORT --dns-port $DNS_PORT --ldap-port $LDAP_PORT --answer-ip $ANSWER_IP
Restart=always
RestartSec=2

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable "$SERVICE" >/dev/null 2>&1
systemctl restart "$SERVICE"
sleep 2

# 6. Self-check.
journalctl -u "$SERVICE" -n 8 --no-pager
if curl -s --max-time 3 "http://127.0.0.1:$HTTP_PORT/_health" | grep -q '"ok"'; then
    echo "[+] Collector is up. From your machine test with:"
    echo "      nslookup test123.oob.<your-domain> 8.8.8.8"
    echo "      curl \"http://$ANSWER_IP:$HTTP_PORT/_hits?token=test123\""
else
    echo "[!] /_health did not answer — check: journalctl -u $SERVICE -n 50"
    exit 1
fi
