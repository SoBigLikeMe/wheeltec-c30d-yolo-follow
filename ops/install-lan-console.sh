#!/usr/bin/env bash
# Run as wheeltec on the vehicle. Reuse the private HTTPS gateway and the existing key.
set -euo pipefail
umask 077
repo=$(cd "$(dirname "$0")/.." && pwd)
lan="$HOME/.wheeltec-lan"
unit=wheeltec-lan.service
drop="$HOME/.config/systemd/user/$unit.d"
config="$drop/50-unified.conf"
ip=${1:?Provide the current vehicle WLAN IPv4 address}
cd "$lan"
systemctl --user is-active --quiet "$unit"
python3 -B - "$ip" <<'PY'
import ipaddress, sys
import gateway
current, _, trusted = gateway.address()
if str(ipaddress.IPv4Address(sys.argv[1])) != current:
    raise SystemExit('Address must be assigned to wlan0')
if gateway.PORT != 8769 or not trusted:
    raise SystemExit('Unrecognized WLAN or gateway port')
if not {'/', '/teleop', '/lab', '/room'} <= gateway.PAGES:
    raise SystemExit('The installed HTTPS gateway does not support the console pages')
PY

mkdir -p "$drop" "$lan/versions"
version=$(mktemp -d "$lan/versions/console-XXXXXXXX")
mkdir "$version/templates"
install -m 600 "$repo/src/"{drive_session,lan_console}.py "$version/"
install -m 600 "$repo/web/templates/"{console.html,direct.html,direct.js} "$version/templates/"
PYTHONPATH="$version" python3 -B - "$version" <<'PY'
from pathlib import Path
import sys
import gateway, lan_console
lan_console.install_routes(gateway, Path(sys.argv[1]) / 'templates')
if '/direct' not in gateway.PAGES or '/direct/api/estop' not in gateway.POSTS:
    raise SystemExit('Incomplete direct-drive routes')
if {'/shutdown', '/direct/api/unlimited'} & gateway.POSTS:
    raise SystemExit('Unexpected control routes exposed to the LAN')
PY

cp -p lan.crt "$version/previous.crt"
if [[ -f "$config" ]]; then cp -p "$config" "$version/previous.conf"; fi
if openssl x509 -in lan.crt -checkip "$ip" -noout | grep -q 'does match' &&
   openssl x509 -in lan.crt -checkend 86400 -noout; then
    cp lan.crt "$version/lan.crt"
else
    openssl req -x509 -sha256 -key lan.key -days 365 -subj /CN=wheeltec.local \
        -addext "subjectAltName=DNS:wheeltec.local,IP:$ip" \
        -addext 'basicConstraints=critical,CA:FALSE' -addext 'keyUsage=critical,digitalSignature' \
        -addext 'extendedKeyUsage=serverAuth' -out "$version/lan.crt"
fi
cat > "$version/50-unified.conf" <<UNIT
[Service]
Environment=PYTHONPATH=%h/.wheeltec-lan
ExecStart=
ExecStart=/usr/bin/python3 -Bu $version/lan_console.py
UNIT

# Only restart the web entry point, and only while no controller is driving.
python3 -B - <<'PY'
import json
from urllib.request import build_opener, ProxyHandler
opener = build_opener(ProxyHandler({}))
def read(path):
    with opener.open('http://127.0.0.1:' + path, timeout=4) as response:
        return json.load(response)
drive = read('12345/api/state')
health = read('18769/healthz')
status = read('18769/status')
if (drive['motion']['mode'] != 'idle' or drive['motion']['lease_held'] is not False
        or drive['actuator']['active'] is not False or health.get('session_id') or health['view_only']
        or status['teleop']['active'] or status['lab_mission']['active'] or status['lab_mission']['busy']):
    raise SystemExit('Stop and release the vehicle before restarting the LAN gateway')
PY

restore_previous_gateway() {
    trap - ERR
    cp -p "$version/previous.crt" lan.crt
    if [[ -f "$version/previous.conf" ]]; then
        cp -p "$version/previous.conf" "$config"
    else
        rm -f -- "$config"
    fi
    systemctl --user daemon-reload
    systemctl --user restart "$unit"
    echo "Restored previous LAN gateway" >&2
    exit 1
}
trap restore_previous_gateway ERR
install -m 600 "$version/lan.crt" lan.crt
install -m 600 "$version/50-unified.conf" "$config"
systemctl --user daemon-reload
systemctl --user restart "$unit"
curl --noproxy '*' --cacert lan.crt --retry-connrefused --retry 4 --max-time 6 \
    -fs "https://$ip:8769/direct" | grep 'href="/direct" aria-current="page"' > /dev/null
trap - ERR
echo "Installed https://$ip:8769/ from $version"
openssl x509 -in lan.crt -noout -fingerprint -sha256 -ext subjectAltName
