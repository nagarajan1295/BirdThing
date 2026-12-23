#!/bin/sh
# usage (as root, from a copy of this folder):
#   ./install.sh server <web-user> "<Label=host,Label=host>"
#   ./install.sh speaker-host <snapserver-host> ["units to pause while playing"]
set -e
ROLE=$1
mkdir -p /opt/party /etc/systemd/system/bluealsa.service.d
install -m 755 party_agent.py client.sh shairport-nocover.sh fill.py /opt/party/
[ -f /opt/party/speakers.json ] || echo '{}' > /opt/party/speakers.json
install -m 644 party-agent.service 'party-client@.service' /etc/systemd/system/
install -m 644 bluealsa-party.conf /etc/systemd/system/bluealsa.service.d/party.conf
mkdir -p /etc/systemd/system/party-agent.service.d
install -m 644 central-role.conf /etc/systemd/system/party-agent.service.d/
if [ "$ROLE" = server ]; then
    install -m 644 party_web.py calib.py page.html /opt/party/
    sed "s/@USER@/$2/" party-web.service > /etc/systemd/system/party-web.service
    printf 'PARTY_SERVER=127.0.0.1\nPARTY_HOSTS="%s"\n' "$3" > /etc/party.env
    [ -f /etc/snapserver.conf.pre-party2 ] || cp /etc/snapserver.conf /etc/snapserver.conf.pre-party2
    # calibration clicks: party_web.py writes, fill.py reads
    mkdir -p /var/lib/party
    [ -p /var/lib/party/calib.fifo ] || mkfifo /var/lib/party/calib.fifo
    chmod 666 /var/lib/party/calib.fifo
    install -m 644 snapserver.conf /etc/snapserver.conf
    systemctl daemon-reload
    systemctl enable party-web; systemctl restart party-web
    systemctl restart snapserver
else
    printf 'PARTY_SERVER=%s\nPARTY_PAUSE="%s"\n' "$2" "$3" > /etc/party.env
    systemctl daemon-reload
fi
if command -v wireplumber >/dev/null && wireplumber --version | grep -q " 0\.5"; then
    # every session's WirePlumber, the login screen's included, must leave Bluetooth alone
    mkdir -p /etc/wireplumber/wireplumber.conf.d
    install -m 644 wireplumber-no-bluez.conf /etc/wireplumber/wireplumber.conf.d/50-party-no-bluez.conf
    pkill -x wireplumber || true
fi
systemctl enable bluealsa party-agent
systemctl restart bluealsa party-agent
