#!/bin/sh
# Baut truma_inet_delay.so für Venus OS auf dem Raspberry Pi (armv7l, glibc, Hard-Float).
# Ohne Sysroot: Die Datei nutzt keine System-Header; Symbole löst der Linker von bluetoothd zur Laufzeit auf.
# Getestet mit Ubuntu clang 18.1.3 und ld.lld.
set -eu
cd "$(dirname "$0")"
clang --target=armv7a-linux-gnueabihf -mfloat-abi=hard -march=armv7-a -O2 -fPIC -ffreestanding \
      -fno-stack-protector -nostdlib -shared -fuse-ld=lld -Wl,-soname,truma_inet_delay.so \
      -Wl,--hash-style=both -o truma_inet_delay.so truma_inet_delay.c
sha256sum truma_inet_delay.so
