# doukutsu-rs for MS-DOS

Plays freeware Cave Story on DOS, made with [webRcade](https://www.webrcade.com)'s DOSBox player in mind. It needs a
Pentium, 16 MB of memory and a video card with VESA 2.0. Sound Blaster cards are supported.

Cave Story+ data and `.ogg` music don't work yet.

## Building

On macOS or Linux, with `python3`, `curl`, `git`, `zip` and `unzip`:

```sh
./setup.sh                      # once: downloads the compilers into .toolchain
./build.sh                      # makes build/CAVE.EXE
./package.sh ~/Games/CaveStory  # adds the game data and makes build/cavestory-dos.zip
```

`package.sh` takes the folder that contains `Doukutsu.exe` and `data`. The game data is copyrighted, so neither it nor
the zip belongs in this repository.

## webRcade

Upload the zip somewhere webRcade can read it, and add an item like this to a feed:

```json
{
  "title": "Cave Story",
  "type": "dos",
  "props": {
    "uid": "cave-story-dos",
    "archive": "https://example.com/cavestory-dos.zip",
    "autoStartPath": "CAVE.EXE",
    "cpuSpeed": 8
  }
}
```

`cpuSpeed` 8 is "Pentium, 100 MHz". The game holds 50 frames per second there with some room to spare. Higher settings
only make the browser work harder. Keep the `uid` the same between versions, because saves belong to it.

| Gamepad | Key | Action |
| --- | --- | --- |
| Stick, D-pad | Arrows | Move |
| A | Z | Jump, confirm |
| B, X | X | Shoot, back |
| Y | Q | Inventory |
| LB, RB | A, S | Change weapon |
| Back | W | Map |
| Start | Esc | Pause menu |

`padmap.py` holds this mapping. It is for DOSBox Pure only; real DOS machines can use a joystick.

## How it works

- `src/dos.c` talks to the hardware, `../src/framework/backend_dos.rs` connects it to the engine, and
  `../src/framework/render/soft_impl.rs` draws in software at 320x240 with 65536 colors.
- rustc has no DOS target. `patch-std.py` teaches a private copy of the standard library the few things it needs from
  DJGPP's C library, and [elf2djgpp](https://github.com/Enet4/elf2djgpp) converts the objects for DJGPP's linker.
  `elf2djgpp.patch` fixes addresses that pointed at the wrong data.
- `CAVE.DAT` holds all game files, because their names don't fit DOS's 8.3 limit. Saves and settings are normal files
  next to the program.
- Errors are written to `DRS.LOG`.

## Testing

`test.sh <output folder> <script> [cycles]` plays scripted input in a headless DOSBox-X, and saves screenshots and speed
measurements. The script format is described in `src/dos.c`. `PROFILE=1 ./build.sh` adds a cycle count for each part of
a frame.
