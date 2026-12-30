#!/bin/bash
# Downloads everything build.sh needs into .toolchain (about 2 GB). Works on macOS and 64-bit Linux.
set -euo pipefail
cd "$(dirname "$0")"

rust=nightly-2026-12-29
elf2djgpp=c927fbf5daed224dfd2d20f59053187c56911aa9
case $(uname) in
    Darwin) djgpp=djgpp-osx-gcc1220.tar.bz2 ;;
    Linux) djgpp=djgpp-linux64-gcc1220.tar.bz2 ;;
    *) echo "Use macOS or Linux (WSL works too)." >&2; exit 1 ;;
esac

mkdir -p .toolchain
tools=$PWD/.toolchain
export RUSTUP_HOME=$tools/rustup CARGO_HOME=$tools/cargo

if [ ! -x "$tools/djgpp/bin/i586-pc-msdosdjgpp-gcc" ]; then
    curl -sSfL "https://github.com/andrewwutw/build-djgpp/releases/download/v3.4/$djgpp" | tar xj -C "$tools"
fi
if [ ! -f "$tools/cwsdpmi/bin/CWSDPMI.EXE" ]; then
    # The author's site, and two mirrors in case it is down.
    for site in https://sandmann.dotster.com/cwsdpmi https://www.delorie.com/pub/djgpp/current/v2misc \
        https://ftp.fu-berlin.de/pc/languages/djgpp/current/v2misc; do
        curl -sSfL --connect-timeout 20 "$site/csdpmi7b.zip" -o "$tools/csdpmi7b.zip" && break
    done
    python3 - "$tools/csdpmi7b.zip" <<'PY'
import hashlib, sys
if hashlib.sha256(open(sys.argv[1], "rb").read()).hexdigest() != \
        "deacda0488e1cdd7c4a9f32fab45662b34c0ed6b2d7d4d13bc07041b62004a8c":
    sys.exit("csdpmi7b.zip is not the expected file")
PY
    unzip -qo "$tools/csdpmi7b.zip" -d "$tools/cwsdpmi"
fi

# A private Rust, because its standard library gets patched.
if [ ! -x "$CARGO_HOME/bin/cargo" ]; then
    curl -sSf https://sh.rustup.rs | sh -s -- -y --no-modify-path --profile minimal --default-toolchain $rust -c rust-src
fi
python3 patch-std.py "$("$CARGO_HOME/bin/rustc" --print sysroot)/lib/rustlib/src/rust/library/std/src/sys"

if [ ! -d "$tools/elf2djgpp" ]; then
    git clone -q https://github.com/Enet4/elf2djgpp "$tools/elf2djgpp"
    git -C "$tools/elf2djgpp" checkout -q $elf2djgpp
    git -C "$tools/elf2djgpp" apply "$PWD/elf2djgpp.patch"
fi
(cd "$tools/elf2djgpp" && "$CARGO_HOME/bin/cargo" build --release)
echo "Ready. Now run ./build.sh"
