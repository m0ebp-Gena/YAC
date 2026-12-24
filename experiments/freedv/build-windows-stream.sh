#!/usr/bin/env bash
# Run in WSL after building rade_c with its MinGW x64 toolchain.
set -eu
YAC_RADE_PLATFORM=mingw exec bash "$(dirname "$0")/build-stream.sh" "$@"
