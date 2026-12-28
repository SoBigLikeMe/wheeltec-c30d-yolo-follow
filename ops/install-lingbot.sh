#!/usr/bin/env bash
# Run in the controller's Linux/WSL session, with an existing CUDA PyTorch interpreter.
set -euo pipefail
umask 077
repo=$(cd "$(dirname "$0")/.." && pwd)
dest="$HOME/.local/share/wheeltec-lingbot"
units="$HOME/.config/systemd/user"
commit=238d9d73725a60b38de36b305494a8464f73dbb6
sha=ee665103348e07e6b826d529b8e61de8f413d5432a4f2e84970d6c8fd2e1cd72
mkdir -p "$units" "$dest"/{models,templates,inputs,results}
cd "$dest"
if [[ ! -e upstream ]]; then
    git clone --filter=blob:none --no-checkout https://github.com/robbyant/lingbot-map.git upstream
    git -C upstream sparse-checkout init --cone
    git -C upstream sparse-checkout set lingbot_map
    git -C upstream checkout --detach "$commit"
fi
[[ $(git -C upstream rev-parse HEAD) == "$commit" ]] && git -C upstream diff --quiet HEAD -- lingbot_map || {
    echo "Unexpected LingBot-Map version. Expected clean $commit." >&2
    exit 1
}
if [[ ! -e models/lingbot-map.pt ]]; then
    curl -fL --retry 3 -C - https://huggingface.co/robbyant/lingbot-map/resolve/main/lingbot-map.pt \
        -o models/lingbot-map.pt.part
    printf '%s  %s\n' "$sha" models/lingbot-map.pt.part | sha256sum -c -
    mv models/lingbot-map.pt.part models/lingbot-map.pt
else
    printf '%s  %s\n' "$sha" models/lingbot-map.pt | sha256sum -c -
fi
if [[ ! -x venv/bin/python ]]; then
    python3 -m venv --system-site-packages venv
fi
export PYTHONPATH="$dest/upstream"
if ! venv/bin/python -B -c 'import cv2, einops, flask, PIL, scipy, safetensors, huggingface_hub, tqdm'; then
    if command -v uv >/dev/null; then
        uv pip install --python venv/bin/python -r "$repo/requirements/lingbot.txt"
    else
        venv/bin/python -m pip --require-virtualenv install -r "$repo/requirements/lingbot.txt"
    fi
fi
venv/bin/python -B - <<'PY'
import torch
from lingbot_map.models.gct_stream import GCTStream
assert torch.cuda.is_available() and torch.cuda.is_bf16_supported(), "CUDA BF16 required"
print(torch.__version__, torch.cuda.get_device_name())
PY
install -m 600 "$repo/src/"{lingbot_mapping,lingbot_viewer,teleop_recording,runtime_paths,lab_exploration,room_grid}.py .
install -m 600 "$repo/config/calibration.json" .
install -m 600 "$repo/web/templates/"{console,lingbot}.html templates/
venv/bin/python -B - <<'PY'
from lingbot_viewer import create_app
from lab_exploration import decode_grid, scan_overlay
client = create_app().test_client()
assert client.get('/', base_url='http://127.0.0.1:8772').status_code == 200
PY
cat > "$units/wheeltec-lingbot.service" <<'UNIT'
[Unit]
Description=Wheeltec LingBot-Map local 3D viewer

[Service]
WorkingDirectory=%h/.local/share/wheeltec-lingbot
ExecStart=%h/.local/share/wheeltec-lingbot/venv/bin/python -Bu lingbot_viewer.py
Environment=PYTHONPATH=%h/.local/share/wheeltec-lingbot/upstream
Environment=PYTORCH_ALLOC_CONF=expandable_segments:True
Environment=OPENBLAS_NUM_THREADS=1
UMask=0077
Restart=on-failure
RestartSec=6

[Install]
WantedBy=default.target
UNIT
systemctl --user daemon-reload
systemctl --user enable wheeltec-lingbot.service
systemctl --user restart wheeltec-lingbot.service
curl --retry 10 --retry-connrefused --retry-delay 1 -fsS http://127.0.0.1:8772/state
