#!/bin/sh
# Save a timed FreeDV reception and decode it without playing audio.
set -eu

recordings=${YAC_FREEDV_RECORDINGS:-"$HOME/.local/yac/freedv-recordings"}
if [ "${1:-}" = play ] && [ "$#" -eq 1 ]; then
    speech=$recordings/latest/speech.wav
    if [ ! -s "$speech" ] || [ "$(wc -c < "$speech")" -le 44 ]; then
        printf '%s\n' 'No decoded speech in the latest recording.'
        exit 0
    fi
    if [ -n "${YAC_FREEDV_LISTEN_DEVICE:-}" ]; then
        exec aplay -q -D "$YAC_FREEDV_LISTEN_DEVICE" "$speech"
    fi
    exec aplay -q "$speech"
fi

if [ "$#" -lt 1 ] || [ "$#" -gt 3 ]; then
    printf '%s\n' 'Usage: record-receive.sh ALSA_DEVICE [SECONDS] [RADE_VERSION]' >&2
    printf '%s\n' 'Use arecord -l to list input devices.' >&2
    exit 2
fi

device=$1
seconds=${2:-120}
version=${3:-1}
case "$seconds" in
    ''|*[!0-9]*) printf '%s\n' 'Enter a duration in whole seconds.' >&2; exit 2 ;;
esac
if [ "$seconds" -lt 1 ] || [ "$seconds" -gt 86400 ]; then
    printf '%s\n' 'Enter a duration from 1 to 86400 seconds.' >&2
    exit 2
fi
case "$version" in
    1|2) ;;
    *) printf '%s\n' 'Choose RADE version 1 or 2.' >&2; exit 2 ;;
esac

decoder=${YAC_RADE_DECODER:-}
if [ -z "$decoder" ]; then
    trial=${YAC_FREEDV_TEST:-}
    if [ -n "$trial" ] && [ -x "$trial/build/rade/rade_rx_wav" ]; then
        decoder=$trial/build/rade/rade_rx_wav
    else
        for candidate in "$HOME"/.local/src/*/build/rade/rade_rx_wav \
                         "$HOME"/.local/src/*/build/src/rade_rx_wav; do
            [ -x "$candidate" ] || continue
            if [ -n "$decoder" ]; then
                printf '%s\n' 'Multiple RADE decoders found. Set YAC_RADE_DECODER to the one to use.' >&2
                exit 2
            fi
            decoder=$candidate
        done
    fi
fi
if [ ! -x "$decoder" ]; then
    printf '%s\n' 'RADE decoder unavailable. Set YAC_RADE_DECODER to rade_rx_wav.' >&2
    exit 2
fi

umask 077
mkdir -p "$recordings"
take=$(mktemp -d "$recordings/$(date -u +%Y-%m-%dT%H%M%SZ)-rade-v$version-XXXXXX")
ln -s "${take##*/}" "$take/latest"
mv -Tf -- "$take/latest" "$recordings/latest"
radio=$take/radio.wav
speech=$take/speech.wav
printf 'Recording RADE V%s for %s seconds.\n' "$version" "$seconds"
if ! arecord -q -D "$device" -t wav -f S16_LE -r 8000 -c 1 -d "$seconds" "$radio"; then
    printf 'Capture failed. Check %s for any partial recording.\n' "$take" >&2
    exit 1
fi
printf 'Radio audio saved to %s\n' "$radio"
set --
if [ "$version" = 2 ]; then
    set -- --v2
fi
if ! "$decoder" -v 0 "$@" "$radio" "$speech" >"$take/decoder.log" 2>&1; then
    printf 'Decode failed. See %s\n' "$take/decoder.log" >&2
    exit 1
fi
if [ "$(wc -c < "$speech")" -le 44 ]; then
    printf 'No speech decoded. Radio audio and log are saved in %s\n' "$take"
else
    printf 'Decoded speech saved to %s\n' "$speech"
fi
