#!/bin/bash
# Builds build/CAVE.EXE. Run ./setup.sh once before the first build.
set -euo pipefail
cd "$(dirname "$0")"

tools=$PWD/.toolchain
target=i586-pc-msdosdjgpp
export RUSTUP_HOME=$tools/rustup CARGO_HOME=$tools/cargo
# Lets crates use std on a target rustc doesn't know.
export RUSTC_BOOTSTRAP_SYNTHETIC_TARGET=1
# Keeps the names of local folders out of the program. The last match counts.
repo=$(cd .. && pwd)
export RUSTFLAGS="--remap-path-prefix=$repo=doukutsu-rs --remap-path-prefix=$tools=toolchain"

# PROFILE=1 adds a cycle count per part of a frame to the test program's report.
"$CARGO_HOME/bin/cargo" build --release ${PROFILE:+--features profile} -Zbuild-std=std,panic_abort -Zjson-target-spec --target $target.json

# rustc writes ELF objects, DJGPP links COFF.
objects=$PWD/target/$target/objects
mkdir -p build "$objects"
find "$objects" -name '*.o' -delete
(
    cd "$objects"
    "$tools/djgpp/bin/$target-ar" x ../release/libdrsdos.a
    find . -name '*.o' -print0 | xargs -0 -P 8 -n 8 sh -c '
        for f in "$@"; do "$0" -q "$f" "$f.coff" && mv "$f.coff" "$f" || exit 255; done
    ' "$tools/elf2djgpp/target/release/elf2djgpp"
    rm -f ../libdrsdos.a
    find . -name '*.o' -print0 | xargs -0 "$tools/djgpp/bin/$target-ar" cr ../libdrsdos.a
)

"$tools/djgpp/bin/$target-gcc" -O2 -march=pentium -Wall -o build/cave-debug.exe src/dos.c "target/$target/libdrsdos.a" -lm
"$tools/djgpp/bin/$target-gcc" -O2 -march=pentium -Wall -DDRS_TEST ${PROFILE:+-DDRS_PROFILE} -o build/cavetest.exe src/dos.c "target/$target/libdrsdos.a" -lm
"$tools/djgpp/bin/$target-strip" -o build/CAVE.EXE build/cave-debug.exe
ls -l build/CAVE.EXE
