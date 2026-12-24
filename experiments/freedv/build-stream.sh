#!/usr/bin/env bash
# Build YAC's streaming wrapper after building the pinned rade_c library.
# YAC_FREEDV_BACKEND names a checkout of https://github.com/freedv/freedv-backend
# with both pinned revisions fetched. Main provides V1; radev2-dev provides V2.
set -eu
pic=()

root=$(cd "$(dirname "$0")/../.." && pwd)
case "${YAC_RADE_PLATFORM:-$(uname -s)}" in
    mingw)
        work="${YAC_RADE_WORK:-$root/builds/.work/rade-windows}"
        build="$work/build-x64"
        cc=x86_64-w64-mingw32-gcc
        cxx=x86_64-w64-mingw32-g++
        output_name=yac_rade.dll
        test_name=test-rade-callsigns.exe
        shared=(-shared)
        linker=(-static-libstdc++ -static-libgcc)
        platform_libraries=(-lm -lssp)
        rade_link="$build/src/librade.dll.a"
        ;;
    Darwin)
        work="${YAC_RADE_WORK:?Set YAC_RADE_WORK to the Mac RADE build directory}"
        build="$work/build-arm64"
        cc=clang
        cxx=clang++
        output_name=yac_rade.dylib
        test_name=test-rade-callsigns
        shared=(-dynamiclib -Wl,-install_name,@rpath/yac_rade.dylib)
        linker=(-Wl,-rpath,@loader_path)
        platform_libraries=(-lm)
        rade_link=
        ;;
    Linux)
        work="${YAC_RADE_WORK:?Set YAC_RADE_WORK to the Linux RADE build directory}"
        build="$work/build-linux"
        cc=gcc
        cxx=g++
        output_name=yac_rade.so
        test_name=test-rade-callsigns
        pic=(-fPIC)
        shared=(-shared)
        linker=('-Wl,-rpath,$ORIGIN')
        platform_libraries=(-lm)
        rade_link="$build/src/librade.so.0.1"
        ;;
    *) printf '%s\n' 'This wrapper build supports MinGW, macOS and Linux.' >&2; exit 2 ;;
esac
opus="$build/build_opus-prefix/src/build_opus"
output="${1:-$root/freedv}"
backend="${YAC_FREEDV_BACKEND:-$root/builds/.work/freedv-backend-upstream}"
v1=31f8227f6c2f34bcd88e850ae29e1f52b4024409
v2=95af3aa11f12cf84f1c44817588e28ecd783dd12
temp=$(mktemp -d)
trap 'rm -rf -- "$temp"' EXIT
mkdir -p "$output"
if [ "$output_name" = yac_rade.dylib ]; then
    rade_link="$output/librade.0.1.dylib"
    cp -L "$build/src/librade.0.1.dylib" "$rade_link"
    install_name_tool -id '@rpath/librade.0.1.dylib' "$rade_link"
    codesign --force --sign - "$rade_link"
fi
for version in 1 2; do
    source="$temp/v$version"
    mkdir "$source"
    if [ "$version" = 1 ]; then
        revision=$v1
        names=(-Drade_text_create=yac_rade_v1_text_create
               -Drade_text_destroy=yac_rade_v1_text_destroy
               -Drade_text_set_rx_callback=yac_rade_v1_text_set_rx_callback
               -Drade_text_generate_tx_string=yac_rade_v1_text_generate_tx_string
               -Drade_text_enable_stats_output=yac_rade_v1_text_enable_stats_output
               -Dldpc_decode=yac_rade_v1_ldpc_decode -Dldpc_encode=yac_rade_v1_ldpc_encode)
    else
        revision=$v2
        names=()
    fi
    git -c safe.directory="$backend" -C "$backend" archive "$revision" src/pipeline src/util | tar -xf - -C "$source"
    for file in rade_text ldpc_decode ldpc_encode; do
        "$cxx" -std=c++20 -O3 "${pic[@]+"${pic[@]}"}" -I "$work/rade_c/src" \
            -I "$opus/dnn" -I "$opus/celt" -I "$opus/include" -I "$opus" ${names[@]+"${names[@]}"} \
            -c "$source/src/pipeline/$file.cpp" -o "$temp/${version}_$file.o"
    done
done
"$cc" -O3 -Wall -Wextra "${pic[@]+"${pic[@]}"}" -c -o "$temp/rade_stream.o" \
    -I "$work/rade_c/src" -I "$opus/dnn" -I "$opus/celt" -I "$opus/include" -I "$opus" \
    "$root/experiments/freedv/rade_stream.c"
"$cxx" "${shared[@]}" "${linker[@]}" -o "$output/$output_name" \
    "$temp/"*.o "$rade_link" "$opus/.libs/libopus.a" "${platform_libraries[@]}"
if [ "${YAC_TEST_RADE:-0}" = 1 ]; then
    "$cc" -O3 -I "$work/rade_c/src" \
        -I "$opus/dnn" -I "$opus/celt" -I "$opus/include" -I "$opus" \
        -c "$root/experiments/freedv/test-rade-callsigns.c" -o "$temp/test.o"
    "$cxx" "${linker[@]}" -o "$output/$test_name" \
        "$temp/"*.o "$rade_link" "$opus/.libs/libopus.a" "${platform_libraries[@]}"
fi
{
    printf 'FreeDV backend reliable-text source\nhttps://github.com/freedv/freedv-backend\nV1: %s\nV2: %s\n\n' "$v1" "$v2"
    for version in 1 2; do
        for file in rade_text.cpp ldpc_encode.cpp ldpc_decode.cpp ldpc_code.h HRA_56_56.h ../util/audio_spin_mutex.h; do
            [ -f "$temp/v$version/src/pipeline/$file" ] || continue
            printf '\nV%s %s\n' "$version" "$file"
            sed -n '1,/^#include/p' "$temp/v$version/src/pipeline/$file"
        done
    done
} > "$output/FreeDV-backend-notices.txt"
if [ "$output_name" = yac_rade.dll ]; then
    cp "$build/src/librade.dll" "$output/"
    cp "$("$cc" -print-file-name=libssp-0.dll)" "$output/"
else
    cmake --build "$build" --target rade_tx_wav rade_rx_wav --parallel 4
    if [ "$output_name" = yac_rade.so ]; then
        cp -L "$rade_link" "$output/"
    fi
    for tool in rade_tx_wav rade_rx_wav; do
        cp "$build/src/$tool" "$output/$tool"
        if [ "$output_name" = yac_rade.dylib ]; then
            install_name_tool -rpath "$build/src" @loader_path "$output/$tool"
            codesign --force --sign - "$output/$tool"
        fi
    done
fi
