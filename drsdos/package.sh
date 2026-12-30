#!/bin/bash
# Without arguments: makes build/doukutsu-rs-dos.zip, the program and the packer without game files.
# With a game folder (see pack.py): makes build/cavestory-dos.zip or build/cavestory-wiiware-dos.zip, ready to play.
set -euo pipefail
game=${1:+$(cd "$1" && pwd)}
cd "$(dirname "$0")"

python3 padmap.py build/PADMAP.DBP
cp .toolchain/cwsdpmi/bin/CWSDPMI.EXE pack.py README.TXT build/
cp ../LICENSE build/LICENSE.TXT
# DOS line endings
perl -pi -e 's/\r?\n/\r\n/' build/README.TXT build/LICENSE.TXT

if [ -n "$game" ]; then
    python3 build/pack.py "$game"
else
    rm -f build/doukutsu-rs-dos.zip
    (cd build && zip -9 -X -q doukutsu-rs-dos.zip CAVE.EXE CWSDPMI.EXE PADMAP.DBP README.TXT LICENSE.TXT pack.py)
    ls -l build/doukutsu-rs-dos.zip
fi
