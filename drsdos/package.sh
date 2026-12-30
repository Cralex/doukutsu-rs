#!/bin/bash
# Makes build/cavestory-dos.zip (freeware) or build/cavestory-wiiware-dos.zip, ready for webRcade or a DOS machine.
# Usage: package.sh <folder with Doukutsu.exe and data/, or with the WiiWare version's base/>
set -euo pipefail
game=$(cd "$1" && pwd)
cd "$(dirname "$0")"

zip=cavestory-dos.zip
[ -d "$game/base" ] && zip=cavestory-wiiware-dos.zip

python3 pack.py "$game" build/CAVE.DAT
python3 padmap.py build/PADMAP.DBP
cp .toolchain/cwsdpmi/bin/CWSDPMI.EXE build/
cat > build/README.TXT <<'TXT'
Cave Story for DOS

Start CAVE.EXE. Needs a Pentium, 16 MB of memory and a VESA 2.0 video card.
A Sound Blaster is optional, and is found through the BLASTER variable.

Arrows: move   Z: jump   X: shoot   A/S: weapon   Q: inventory   W: map

Cave Story is by Studio Pixel (Daisuke Amaya).
The engine is doukutsu-rs: https://github.com/doukutsu-rs/doukutsu-rs
CWSDPMI is by Charles W. Sandmann: http://www.delorie.com/pub/djgpp/current/v2misc/
TXT
rm -f "build/$zip"
(cd build && zip -9 -X -q "$zip" CAVE.EXE CWSDPMI.EXE CAVE.DAT PADMAP.DBP README.TXT)
ls -l "build/$zip"
