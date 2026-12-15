#!/bin/bash
set -eu
src=$(dirname "$(readlink -f "$0")")
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
xml="$src/protocols/wlr-virtual-pointer-unstable-v1.xml"
wayland-scanner client-header "$xml" "$tmp/virtual-pointer.h"
wayland-scanner private-code "$xml" "$tmp/virtual-pointer.c"
cc -Wall -O2 -I"$tmp" "$src/wayland_pointer.c" "$tmp/virtual-pointer.c" -lwayland-client -o "$1"
