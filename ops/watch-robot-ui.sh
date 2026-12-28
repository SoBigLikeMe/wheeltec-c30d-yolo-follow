#!/bin/bash
set -u

svc="$HOME/.local/share/wheeltec-follow"
socket="$svc/ssh-robot-ui"
btf_socket="$svc/ssh-robot-btf"
ui_forward=127.0.0.1:8769:127.0.0.1:18769
btf_forward=127.0.0.1:12345:127.0.0.1:12345
identity="$svc/robot-tunnel-ed25519"
last_address="$svc/last-robot-ip"
robot_ip=192.168.1.242
page=http://127.0.0.1:8769
if [[ -e "$svc/use-console-gateway" ]]; then
    # The local gateway owns 8769 even while the direct driver pauses the viewer.
    socket="$svc/ssh-robot-viewer"
    ui_forward=127.0.0.1:18769:127.0.0.1:18769
    page=http://127.0.0.1:18769
fi
announced_boot=
failures=0
launch_file=
launch_token=${2-}
powershell=/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe

[[ -r "$identity" ]] || exit 1
if [[ -n "$launch_token" ]]; then
    launch_file=$(wslpath -u "$1") || exit 1
fi
exec 9>"$svc/watch.lock"
flock -w 30 9 || exit 1

connect() {
    local target=$1 control=$2 forward=$3
    local -a transport=()
    if [[ "$target" =~ ^(fe80:[0-9a-fA-F:]+)%([1-9][0-9]*)$ ]]; then
        # The Windows zone index does not identify the same adapter inside WSL.
        transport=(-o "ProxyCommand=$powershell -NoProfile -NonInteractive -File ./ops/relay-robot-ssh.ps1 ${BASH_REMATCH[1]} ${BASH_REMATCH[2]}")
        target=$robot_ip
    elif [[ ! "$target" =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
        return 1
    fi
    ssh -n -fNT -M -S "$control" "${transport[@]}" -o BatchMode=yes -o ConnectTimeout=4 \
        -o ExitOnForwardFailure=yes -o StrictHostKeyChecking=yes \
        -o "HostKeyAlias=$robot_ip" -o UserKnownHostsFile=/mnt/c/Users/lenovo/.ssh/known_hosts \
        -o IdentitiesOnly=yes -i "$identity" -o ServerAliveInterval=5 -o ServerAliveCountMax=2 \
        -o IPQoS=none \
        -L "$forward" "wheeltec@$target" 9>&- >/dev/null 2>&1
}

candidate_addresses() {
    {
        if [[ -r "$last_address" ]]; then cat -- "$last_address"; fi
        # Resolve through Windows so both Wi-Fi and Ethernet addresses are available in WSL NAT mode.
        timeout 6 "$powershell" -NoProfile -NonInteractive -Command \
            "[System.Net.Dns]::GetHostAddresses('wheeltec.local') | Select-Object -ExpandProperty IPAddressToString" 2>/dev/null
        printf '%s\n' "$robot_ip"
    } | tr -d '\r' | awk '(/^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$/ || /^fe80:[0-9a-fA-F:]+%[1-9][0-9]*$/) && !seen[$0]++ { print; fflush() }'
}

ensure_forward() {
    local control=$1 forward=$2 address
    if ssh -S "$control" -O check "wheeltec@$robot_ip" >/dev/null 2>&1; then return 0; fi
    if [[ -S "$control" ]]; then rm -f -- "$control"; fi
    while IFS= read -r address; do
        if connect "$address" "$control" "$forward"; then
            printf '%s\n' "$address" > "$last_address"
            return 0
        fi
    done < <(candidate_addresses)
    return 1
}

bluetooth_has_control() {
    # During a Bluetooth lease, only a read-only health endpoint remains on 18769.
    curl --noproxy '*' -fsS --max-time 2 "$page/healthz" 2>/dev/null |
        python3 -c '
import json, sys
health = json.load(sys.stdin)
sys.exit(not (health.get("bf_shim") is True and health.get("view_only") is True))
' 2>/dev/null
}

ready_boot() {
    # An unavailable status means the tunnel may be stale. A valid but unready status means wait.
    curl --noproxy '*' -fsS --max-time 2 "$page/status" 2>/dev/null |
        python3 -c '
import json, sys

try:
    status = json.load(sys.stdin)
    sensors = status["sensors"]
    boot = status["start_status"][0]
    if status["backend"] != "robot" or status["view_only"] or not boot:
        sys.exit(2)
    ready = status["video"] and status["enabled"] and status["control_ready"]
    if not (ready and sensors["aligned"] and sensors["lidar"]):
        sys.exit(1)
except (ValueError, KeyError, IndexError, TypeError):
    sys.exit(2)
print(boot)
' 2>/dev/null
}

record_failure() {
    ((failures += 1))
    if ((failures >= 3)); then
        announced_boot=
        ssh -S "$socket" -O exit "wheeltec@$robot_ip" >/dev/null 2>&1 || true
    fi
}

while true; do
    # Task Scheduler can stop PowerShell without stopping its WSL process.
    # A new launcher changes the token before waiting for the old watcher to exit.
    if [[ -n "$launch_file" && $(tr -d '\r\n' < "$launch_file") != "$launch_token" ]]; then
        exit 0
    fi
    if ! ensure_forward "$socket" "$ui_forward"; then
        record_failure
    elif boot=$(ready_boot); then
        failures=0
        if [[ "$boot" != "$announced_boot" ]]; then
            printf 'WHEELTEC_READY\n'
            announced_boot=$boot
        fi
    elif [[ $? == 1 ]] || bluetooth_has_control; then
        failures=0
    else
        record_failure
    fi
    # Separate SSH masters keep the Bluetooth controls reachable if the viewer
    # restarts, and let 8769 work even when 12345 is already in use.
    if [[ -e "$svc/use-btf-ui" || -e "$svc/use-console-gateway" ]]; then
        ensure_forward "$btf_socket" "$btf_forward" || true
    fi
    sleep 4
done
