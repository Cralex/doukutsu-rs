#!/bin/bash
# Runs build/cavetest.exe headless in DOSBox-X.
# Usage: test.sh <output folder> <script> [cycles] [extra files...]
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
mkdir -p "$1"; out=$(cd "$1" && pwd); script=$2; cycles=${3:-100000}
cp "${EXE:-$here/build/cavetest.exe}" "$out/CAVETEST.EXE"
cp "$here/build/CWSDPMI.EXE" "$here/build/CAVE.DAT" "$out/"
cp "$script" "$out/DRS.TST"
for f in "${@:4}"; do cp "$f" "$out/"; done
cat > "$out/dosbox.conf" <<CONF
[dosbox]
memsize=32
machine=svga_s3
quit warning=false
[cpu]
core=normal
cputype=pentium
cycles=fixed $cycles
[autoexec]
mount c "$out"
c:
CAVETEST.EXE > OUT.TXT
exit
CONF
rm -f "$out/STATS.TXT"
SDL_VIDEODRIVER=dummy SDL_AUDIODRIVER=${AUDIO:-dummy} dosbox-x -conf "$out/dosbox.conf" -nomenu -fastlaunch -time-limit "${LIMIT:-55}" > "$out/dosbox.log" 2>&1 || true
cat "$out/OUT.TXT" "$out/DRS.LOG" "$out/STATS.TXT" 2>/dev/null || true
