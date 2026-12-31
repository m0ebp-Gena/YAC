#!/bin/sh
# Run after the Pi source installer or on an existing YAC image.
set -eu
cd "$(dirname "$0")/.."
python="$HOME/.local/yac/.venv/bin/python"
[ "$(id -u)" != 0 ] || { echo 'Run this as the YAC login user, without sudo.'; exit 1; }
[ -x "$python" ] || { echo 'Install YAC before setting up Pi audio.'; exit 1; }
if ! dpkg-query -W -f='${Status}' libportaudio2 2>/dev/null | grep -qx 'install ok installed'; then
    sudo apt-get update
    sudo apt-get install -y --no-install-recommends libportaudio2
fi
"$python" -m pip install --only-binary=:all: -r requirements-decoders.txt
"$python" -c 'import sounddevice as sd; print("PortAudio ready:", sd.get_portaudio_version()[1])'
