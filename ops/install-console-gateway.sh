#!/usr/bin/env bash
# Run in Ubuntu-F with the Windows console launcher stopped, outside a drive session.
set -euo pipefail
repo=$(cd "$(dirname "$0")/.." && pwd)
dest="$HOME/.local/share/wheeltec-console"
tunnels="$HOME/.local/share/wheeltec-follow"
units="$HOME/.config/systemd/user"
unit=wheeltec-console.service
[[ -f "$tunnels/use-robot-ui" && -r "$tunnels/robot-tunnel-ed25519" ]] || {
    echo "Configure the existing robot viewer tunnel first." >&2
    exit 1
}
mkdir -p "$dest/templates" "$units"
python3 -m venv "$dest/venv"
"$dest/venv/bin/python" -m pip install -r "$repo/requirements/console.txt"
install -m 644 "$repo/src/"{console_gateway,drive_session}.py "$dest/"
install -m 644 "$repo/web/templates/"{console.html,direct.html,direct.js} "$dest/templates/"
(cd "$dest" && "$dest/venv/bin/python" -B -c 'from console_gateway import make_app; make_app()')
cat > "$units/$unit" <<'UNIT'
[Unit]
Description=Wheeltec local console and direct drive

[Service]
WorkingDirectory=%h/.local/share/wheeltec-console
ExecStart=%h/.local/share/wheeltec-console/venv/bin/python -Bu console_gateway.py
Restart=on-failure
RestartSec=2
UMask=0077

[Install]
WantedBy=default.target
UNIT
systemctl --user daemon-reload
# The old detached master can outlive the launcher. Keep the 12345 master intact.
if [[ -S "$tunnels/ssh-robot-ui" ]]; then
    ssh -S "$tunnels/ssh-robot-ui" -O exit wheeltec@192.168.1.242 || true
fi
touch "$tunnels/use-console-gateway"
systemctl --user enable "$unit"
systemctl --user restart "$unit"
for attempt in {1..25}; do
    if curl --noproxy '*' -fs --max-time 1 http://127.0.0.1:8769/direct > /dev/null; then
        echo "Console ready. Start the Windows launcher to maintain both SSH forwards."
        exit 0
    fi
    sleep .2
done
echo "Console gateway failed to start. Check journalctl --user -u $unit." >&2
exit 1
