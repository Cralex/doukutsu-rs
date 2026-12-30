# doukutsu-rs for MS-DOS

Plays Cave Story on DOS, made with [webRcade](https://www.webrcade.com)'s DOSBox
player in mind. It needs a Pentium, 16 MB of memory and a video card with VESA 2.0. Sound Blaster cards are supported.

| Game files | Status |
| --- | --- |
| Freeware | Works |
| WiiWare | Works |
| [NXEngine-evo](https://github.com/nxengine/nxengine-evo/releases) | Works, in English and without its mods |
| CSE2 Enhanced ([archive](https://github.com/ewancg/CSE2EX)) | Works, with `game_english` or `game_japanese` |
| Cave Story+ for PC (2011), WiiWare demo | Should work; only tested with stand-ins |
| Cave Story+ for Switch | Experimental; only tested with a stand-in, and always 4:3 |

Stand-ins are other versions' files, arranged the same way. If you own one of these, please report how it goes.
`.ogg` music isn't supported. The 2026 PC update of Cave Story+ isn't supported by doukutsu-rs itself.

## Playing

You don't need to build anything. You need Python 3.8 or newer, and your own copy of the game files.

1. Download `doukutsu-rs-dos.zip` from the [releases](https://github.com/Cralex/doukutsu-rs/releases) and unpack it.
2. Get the game files, in one of these ways:
   - **Freeware:** download the
     [English version](https://www.cavestory.one/download/cave-story.php) and unpack it. You need the folder that
     contains `Doukutsu.exe` and `data`.
   - **WiiWare:** unpack your WAD with [WiiPy](https://github.com/NinjaCheetah/WiiPy/releases):
     `wiipy wad unpack "Cave Story.wad" wiiware`. You need the folder this makes, with the `.app` files.
   - **NXEngine-evo, CSE2 Enhanced, Cave Story+ for PC:** you need the folder that contains `data`.
   - **Cave Story+ for Switch:** dump its RomFS, update included, as the [main README](../README.md) describes. You need
     the folder that contains `data`.
3. In a terminal, in the folder from step 1, run the packer with the folder from step 2:

   ```sh
   python3 pack.py path/to/CaveStory
   ```

   On Windows, use `py` instead of `python3`.

This makes two things:

- `cavestory-dos.zip`, or for example `cavestory-wiiware-dos.zip`, for [webRcade](#webrcade) or DOSBox Pure.
- `CAVE.DAT`. To play in DOSBox or on a real computer, copy it to one folder with `CAVE.EXE` and `CWSDPMI.EXE`, and
  start `CAVE.EXE`.

In DOSBox, set `cputype=pentium` and about `cycles=fixed 77000`. If the game doesn't start or sounds wrong, look in
`DRS.LOG` next to the program.

The game files are copyrighted, so please don't share the zip or `CAVE.DAT`.

### About Cave Story+

The DOS version uses the original-size art, because the screen is 320x240 and the double-size art takes three times as
long to draw. Where an extra mode changed the double-size art only, `pack.py` shrinks the changed parts. The music is
Organya. Extra modes, such as Curly Story, are under "Challenges" on the title screen.

## Building

This works on macOS and should work on 64-bit Linux, or Windows through WSL. You need `python3`, `curl`, `git`, `zip`,
`unzip`, `perl` and a C compiler (Xcode's command line tools, or `build-essential`), and about 2 GB of space.

```sh
git clone -b dos-port https://github.com/Cralex/doukutsu-rs
cd doukutsu-rs/drsdos
./setup.sh                      # once: downloads the compilers into .toolchain
./build.sh                      # makes build/CAVE.EXE, takes a few minutes the first time
./package.sh ~/Games/CaveStory  # adds the game files and makes the zip to play
```

`package.sh` takes the same folders as `pack.py`. Without a folder it makes `build/doukutsu-rs-dos.zip`, the download
without game files. `setup.sh` leaves your own Rust alone: everything stays in `.toolchain`, and deleting that folder
removes it.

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
only make the browser work harder. Keep the `uid` the same between versions, because saves belong to it. Give
each edition its own `uid`.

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
