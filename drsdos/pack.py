#!/usr/bin/env python3
"""Packs Cave Story for the DOS version. Needs Python 3.8 or newer, and nothing else.

Usage: pack.py <game folder> [output file]

Writes CAVE.DAT next to this script. If CAVE.EXE is there too, it also makes a zip for webRcade.
With an output file, only that file is written.

The game folder is only read. It holds one of these:
- the freeware game: Doukutsu.exe and the data folder
- the contents of the WiiWare version's WAD: a number of .app files
- the WiiWare version, unpacked further: base, and optionally Curly/mod, boss/mod and TimeTrial/mod

Freeware: resources that live inside Doukutsu.exe (music, a few pictures and the stage table) are extracted in memory.
WiiWare: only the original-size art and the Organya music are packed, because DOS has no use for the rest.
"""
import pathlib
import struct
import sys
import zipfile

STAGE_COUNT = 95
STAGE_ENTRY = 0xC8
PROGRAM = ("CAVE.EXE", "CWSDPMI.EXE", "PADMAP.DBP", "README.TXT", "LICENSE.TXT")


def exe_sections(exe):
    pe = struct.unpack_from("<I", exe, 0x3C)[0]
    if exe[pe:pe + 4] != b"PE\0\0":
        sys.exit("Doukutsu.exe is not a Windows program")
    count, optional = struct.unpack_from("<H", exe, pe + 6)[0], struct.unpack_from("<H", exe, pe + 20)[0]
    table = pe + 24 + optional
    for i in range(count):
        name, vsize, vaddr, rsize, raddr = struct.unpack_from("<8sIIII", exe, table + 40 * i)
        yield name.rstrip(b"\0").decode("latin-1"), vaddr, vsize, raddr, rsize


def resources(exe, kind):
    """Yields (name, data) for every named resource of the given type (a name or a numeric id)."""
    _, vaddr, _, raw, _ = next(s for s in exe_sections(exe) if s[0] == ".rsrc")

    def entries(offset):
        named, ids = struct.unpack_from("<HH", exe, raw + offset + 12)
        for i in range(named + ids):
            ident, child = struct.unpack_from("<II", exe, raw + offset + 16 + 8 * i)
            if ident & 0x80000000:
                at = raw + (ident & 0x7FFFFFFF)
                length = struct.unpack_from("<H", exe, at)[0]
                ident = exe[at + 2:at + 2 + 2 * length].decode("utf-16-le")
            yield ident, child & 0x7FFFFFFF

    for type_id, names in entries(0):
        if type_id != kind:
            continue
        for name, languages in entries(names):
            leaf = next(entries(languages))[1]
            address, size = struct.unpack_from("<II", exe, raw + leaf)
            start = address - vaddr + raw
            yield str(name), exe[start:start + size]


def bitmap_file(dib):
    header, bits, used = struct.unpack_from("<I", dib)[0], struct.unpack_from("<H", dib, 14)[0], struct.unpack_from("<I", dib, 32)[0]
    colors = (used or 1 << bits) if bits <= 8 else 0
    return struct.pack("<2sIHHI", b"BM", 14 + len(dib), 0, 0, 14 + header + 4 * colors) + dib


def stage_table(exe):
    """Finds the table through the code that indexes it, the same way the engine does."""
    code = bytes.fromhex("83c408 8b4508 69c0c8000000 05")
    at = exe.find(code)
    if at < 0:
        sys.exit("The stage table was not found, is this the original Doukutsu.exe?")
    base = struct.unpack_from("<I", exe, struct.unpack_from("<I", exe, 0x3C)[0] + 24 + 28)[0]
    address = struct.unpack_from("<I", exe, at + len(code))[0] - base
    for _, vaddr, vsize, raw, rsize in exe_sections(exe):
        if vaddr <= address < vaddr + max(vsize, rsize):
            start = address - vaddr + raw
            return exe[start:start + STAGE_COUNT * STAGE_ENTRY]
    sys.exit("The stage table points outside the program")


def freeware(game):
    exe_path, data = game / "Doukutsu.exe", game / "data"
    exe = exe_path.read_bytes()
    files = {}
    for path in sorted(data.rglob("*")):
        if path.is_file() and not path.name.startswith("."):
            files["/" + path.relative_to(data).as_posix().lower()] = path.read_bytes()

    for name, content in resources(exe, "ORG"):
        files[f"/org/{name.lower()}.org"] = content
    for name, content in resources(exe, 2):  # RT_BITMAP
        files[f"/{name.lower()}.pbm"] = bitmap_file(content)
    files["/stage.sect"] = stage_table(exe)
    return files


class Picture:
    """An uncompressed BMP as rows of (blue, green, red) tuples."""

    def __init__(self, bmp):
        start, header = struct.unpack_from("<II", bmp, 10)
        self.width, self.height, _, bits, compression = struct.unpack_from("<iiHHI", bmp, 18)
        if bits not in (1, 4, 8) or compression or self.height < 0:
            raise ValueError("unsupported kind of bitmap")
        colors = [tuple(bmp[at:at + 3]) for at in range(14 + header, start - 3, 4)]
        stride = (self.width * bits + 31) // 32 * 4
        self.rows = []
        for y in reversed(range(self.height)):
            line = bmp[start + y * stride:start + (y + 1) * stride]
            self.rows.append([colors[line[x * bits // 8] >> (8 - bits - x * bits % 8) & (1 << bits) - 1]
                              for x in range(self.width)])

    def half(self):
        self.rows = [row[::2] for row in self.rows[::2]]
        self.width, self.height = len(self.rows[0]), len(self.rows)
        return self

    def cell(self, x, y, size):
        return [row[x:x + size] for row in self.rows[y:y + size]]

    def bmp(self):
        pad = bytes(-self.width * 3 % 4)
        bits = b"".join(b"".join(map(bytes, row)) + pad for row in reversed(self.rows))
        return struct.pack("<2sIIIIiiHHIIiiII", b"BM", 54 + len(bits), 0, 54, 40, self.width, self.height, 1, 24, 0,
                           len(bits), 0, 0, 0, 0) + bits


CELL = 16
# Pictures the engine wants at half size, but that have no original-size version.
SHRINK = {"title", "ui", "credit01a", "credit02a", "credit03a"}
# Never shown by the engine. It recognizes the WiiWare version by strap_a_en.bmp, so that one stays as an empty file.
UNUSED = {"strap_a_en", "strap_a_fr", "strap_a_sp", "strap_b_en", "strap_b_fr", "strap_b_sp", "cs_esrb"}
MODS = {"curly": "Curly", "boss": "boss", "timetrial": "TimeTrial"}
MOD_TITLES = {"curly": b"Curly Story", "boss": b"Boss Attack", "timetrial": b"Sanctuary"}


def merge(changed, base, original):
    """The original-size sheet, with shrunk art in the cells where a mod changed the double-size sheet."""
    changed, base = Picture(changed).half(), Picture(base).half()
    original = Picture(original)
    result = Picture.__new__(Picture)
    result.width, result.height = changed.width, changed.height
    result.rows = [row[:] for row in changed.rows]
    for y in range(0, changed.height, CELL):
        for x in range(0, changed.width, CELL):
            cell = changed.cell(x, y, CELL)
            old = original.cell(x, y, CELL)
            if cell == base.cell(x, y, CELL) and len(old) == len(cell) and len(old[0]) == len(cell[0]):
                for i, row in enumerate(old):
                    result.rows[y + i][x:x + CELL] = row
    return result.bmp()


def swap_characters(sheet):
    """Swaps Quote, who is first on the original character sheet, and Curly, who is last.

    The costumes in between only exist for Quote. The engine uses them around holidays, so Curly takes those too.
    """
    picture = Picture(sheet)
    quote, curly = picture.rows[:64], picture.rows[-64:]
    picture.rows = [row for _ in range(picture.height // 64 - 1) for row in curly] + quote
    return picture.bmp()


def lz11(data):
    """Undoes the compression of every file in the WiiWare version."""
    size, at = int.from_bytes(data[1:4], "little"), 4
    out = bytearray()
    while len(out) < size:
        flags, at = data[at], at + 1
        for bit in range(7, -1, -1):
            if len(out) >= size:
                break
            if not flags >> bit & 1:
                out.append(data[at])
                at += 1
                continue
            kind = data[at] >> 4
            if kind == 0:
                length, at = (data[at] << 4 | data[at + 1] >> 4) + 0x11, at + 1
            elif kind == 1:
                length, at = ((data[at] & 15) << 12 | data[at + 1] << 4 | data[at + 2] >> 4) + 0x111, at + 2
            else:
                length = kind + 1
            back, at = ((data[at] & 15) << 8 | data[at + 1]) + 1, at + 2
            if back > len(out):
                sys.exit("A WiiWare file is damaged")
            piece = out[-back:]
            out += (piece * (length // back + 1))[:length]
    return bytes(out)


def u8_archive(data):
    """Returns {lowercase path: content} for a Wii U8 archive."""
    root = struct.unpack_from(">I", data, 4)[0]
    count = struct.unpack_from(">I", data, root + 8)[0]
    names = root + 12 * count
    files, folders = {}, [(count, "")]
    for i in range(1, count):
        kind, start, size = struct.unpack_from(">III", data, root + 12 * i)
        name = names + (kind & 0xFFFFFF)
        while i >= folders[-1][0]:
            folders.pop()
        path = folders[-1][1] + data[name:data.index(b"\0", name)].decode("latin-1").lower()
        if kind >> 24:
            folders.append((size, path + "/"))
        elif not path.rpartition("/")[2].startswith("."):
            files[path] = data[start:start + size]
    return files


def wiiware_files(game):
    """Returns the files of each part of the WiiWare version: "base" and the keys of MODS."""
    def below(files, folder):
        return {name[len(folder):]: data for name, data in files.items() if name.startswith(folder)}

    parts = {}
    archives = [data for data in (path.read_bytes() for path in sorted(game.glob("*.app"))) if data[:4] == b"U\xaa8-"]
    if archives:
        for archive in map(u8_archive, archives):
            if "data/base/strap_a_en.bmp" in archive:
                parts["base"] = below(archive, "data/base/")
            elif "mod/mod.txt" in archive:
                mod = below(archive, "mod/")
                title = mod["mod.txt"]
                title = lz11(title) if title[:1] == b"\x11" else title
                key = next((k for k, word in MOD_TITLES.items() if word in title), None)
                if key:
                    parts[key] = mod
    else:
        for key, folder in {"base": game / "base", **{k: game / v / "mod" for k, v in MODS.items()}}.items():
            if folder.is_dir():
                parts[key] = {path.relative_to(folder).as_posix().lower(): path.read_bytes()
                              for path in sorted(folder.rglob("*")) if path.is_file() and path.name[0] != "."}
    for key, files in parts.items():
        if any(data[:1] == b"\x11" for name, data in files.items() if name.endswith((".bmp", ".pbm"))):
            parts[key] = {name: lz11(data) if data[:1] == b"\x11" and not name.startswith("ogg/") else data
                          for name, data in files.items()}
    return parts


def wiiware(parts):
    def size(bmp):
        return struct.unpack_from("<ii", bmp, 18)

    base = parts["base"]
    files = {}
    for name, content in base.items():
        stem, _, kind = name.rpartition(".")
        if name.startswith(("ogph/", "ogg/", "midi/")) or kind in ("xm", "db") or name == "banner.bin":
            continue
        if kind == "pbm" and stem + ".bmp" in base:
            continue
        if stem in UNUSED:
            if stem != "strap_a_en":
                continue
            content = b""
        elif kind == "bmp" and stem in SHRINK:
            content = Picture(content).half().bmp()
        elif kind == "bmp":
            content = base.get("ogph/" + name, content)
        files["/base/" + name] = content

    mods = []
    for key, folder in MODS.items():
        mod = parts.get(key, {})
        if "mod.txt" not in mod:
            continue
        mods.append(f"{key} R+ P{len(mods) + 1} /{folder}/mod/")
        for name, content in mod.items():
            stem, _, kind = name.rpartition(".")
            # The game prefers .bmp, and most .pbm files are copies of the original art.
            if kind == "pbm" and (stem + ".bmp" in mod or stem + ".bmp" in base):
                continue
            if kind == "bmp":
                small, original = mod.get(stem + ".pbm"), base.get("ogph/" + name)
                half = tuple(n // 2 for n in size(content))
                if key == "curly" and name == "mychar.bmp":
                    content = swap_characters(original)
                elif small and size(small) == half and small not in (original, base.get(stem + ".pbm")):
                    content = small
                elif original and size(base[name]) == size(content):
                    content = merge(content, base[name], original)
                else:
                    content = Picture(content).half().bmp()
            files[f"/{folder.lower()}/mod/{name}"] = content
    if mods:
        files["/mods.txt"] = "\n".join(["=MOD LIST START=", *mods, ""]).encode()
    return files


def main():
    if len(sys.argv) not in (2, 3):
        sys.exit(__doc__)
    game, here = pathlib.Path(sys.argv[1]), pathlib.Path(__file__).resolve().parent
    output = pathlib.Path(sys.argv[2]) if len(sys.argv) == 3 else here / "CAVE.DAT"
    if (game / "Doukutsu.exe").is_file() and (game / "data").is_dir():
        files, zip_name = freeware(game), "cavestory-dos.zip"
    else:
        parts = wiiware_files(game)
        if "strap_a_en.bmp" not in parts.get("base", {}):
            sys.exit(f"No Cave Story was found in {game}. It needs to contain Doukutsu.exe and the data folder, or the "
                     ".app files of the WiiWare version.")
        files, zip_name = wiiware(parts), "cavestory-wiiware-dos.zip"

    songs = sum(name.endswith(".org") for name in files)
    names = sorted(files)
    encoded = [n.encode() for n in names]
    table_size = sum(10 + len(n) for n in encoded)
    offset, table, body = 16 + table_size, bytearray(), bytearray()
    for name, raw_name in zip(names, encoded):
        table += struct.pack("<IIH", offset + len(body), len(files[name]), len(raw_name)) + raw_name
        body += files[name]
    output.write_bytes(b"DRSPACK1" + struct.pack("<II", len(names), table_size) + table + body)
    print(f"{output}: {len(names)} files, {songs} songs, {output.stat().st_size // 1024} KB")

    if len(sys.argv) == 2 and all((here / name).is_file() for name in PROGRAM):
        with zipfile.ZipFile(here / zip_name, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
            for name in (*PROGRAM, "CAVE.DAT"):
                archive.write(here / name, name)
        print(f"{here / zip_name}: ready for webRcade")


if __name__ == "__main__":
    main()
