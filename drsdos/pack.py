#!/usr/bin/env python3
"""Packs Cave Story for the DOS version. Needs Python 3.8 or newer, and nothing else.

Usage: pack.py <game folder> [output file]

Writes CAVE.DAT next to this script. If CAVE.EXE is there too, it also makes a zip for webRcade.
With an output file, only that file is written.

The game folder is only read. It holds one of these:
- the freeware game: Doukutsu.exe and the data folder
- NXEngine-evo or CSE2 Enhanced, with their data folder
- Cave Story+ for PC (2011) or Switch: the data folder, with base and mods.txt
- the contents of the WAD of the WiiWare version or its demo: a number of .app files

Freeware: resources that live inside Doukutsu.exe (music, a few pictures and the stage table) are extracted in memory.
Cave Story+: only the original-size art and the Organya music are packed, because DOS has no use for the rest.
"""
import pathlib
import struct
import sys
import zipfile
import zlib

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
    header, bits = struct.unpack_from("<I", dib)[0], struct.unpack_from("<H", dib, 14)[0]
    used = struct.unpack_from("<I", dib, 32)[0]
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
    """A BMP or PNG as rows of (red, green, blue, alpha) tuples."""

    def __init__(self, data):
        self.alpha = False
        if data[:4] == b"\x89PNG":
            self.read_png(data)
        else:
            self.read_bmp(data)

    def read_bmp(self, bmp):
        start, header = struct.unpack_from("<II", bmp, 10)
        self.width, height, _, bits, compression = struct.unpack_from("<iiHHI", bmp, 18)
        self.height = abs(height)
        if bits not in (1, 4, 8, 24, 32) or compression not in (0, 3):
            raise ValueError("unsupported kind of bitmap")
        # One of Nicalis's files has more colors than its type allows, so read only what can be used.
        used = min((start - 14 - header) // 4, 1 << bits) if bits <= 8 else 0
        colors = [(bmp[at + 2], bmp[at + 1], bmp[at], 255) for at in range(14 + header, 14 + header + 4 * used, 4)]
        colors += [(0, 0, 0, 255)] * ((1 << bits) - used if bits <= 8 else 0)
        stride = (self.width * bits + 31) // 32 * 4
        lines = [bmp[start + y * stride:start + (y + 1) * stride] for y in range(self.height)]
        if height > 0:
            lines.reverse()
        if bits <= 8:
            self.rows = [[colors[line[x * bits // 8] >> (8 - bits - x * bits % 8) & (1 << bits) - 1]
                          for x in range(self.width)] for line in lines]
        else:
            step = bits // 8
            self.rows = [[(line[x + 2], line[x + 1], line[x], 255) for x in range(0, self.width * step, step)]
                         for line in lines]

    def read_png(self, png):
        at, packed, colors, clear = 8, b"", [], b""
        while at < len(png):
            size, kind = struct.unpack_from(">I4s", png, at)
            chunk = png[at + 8:at + 8 + size]
            at += 12 + size
            if kind == b"IHDR":
                self.width, self.height, bits, color, _, _, interlaced = struct.unpack(">IIBBBBB", chunk)
            elif kind == b"PLTE":
                colors = [tuple(chunk[i:i + 3]) for i in range(0, len(chunk), 3)]
            elif kind == b"tRNS":
                clear = chunk
            elif kind == b"IDAT":
                packed += chunk
        channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[color]
        if interlaced or bits == 16 or (bits < 8 and channels > 1) or (clear and color != 3):
            raise ValueError("unsupported kind of PNG")
        self.alpha = color in (4, 6) or bool(clear)
        raw, step = zlib.decompress(packed), max(1, bits * channels // 8)
        stride = (self.width * bits * channels + 7) // 8
        above, self.rows = bytearray(stride), []
        for y in range(self.height):
            method, line = raw[y * (stride + 1)], bytearray(raw[y * (stride + 1) + 1:(y + 1) * (stride + 1)])
            for i in range(stride):
                left, up = line[i - step] if i >= step else 0, above[i]
                corner = above[i - step] if i >= step else 0
                if method == 1:
                    line[i] = line[i] + left & 255
                elif method == 2:
                    line[i] = line[i] + up & 255
                elif method == 3:
                    line[i] = line[i] + (left + up) // 2 & 255
                elif method == 4:
                    guess = left + up - corner
                    line[i] = line[i] + min((left, up, corner), key=lambda value: abs(guess - value)) & 255
            above = line
            if bits < 8:
                line = [line[x * bits // 8] >> (8 - bits - x * bits % 8) & (1 << bits) - 1 for x in range(self.width)]
            if color == 3:
                row = [(*colors[i], clear[i] if i < len(clear) else 255) for i in line]
            elif color in (0, 4):
                scale = 255 // ((1 << bits) - 1)
                row = [(*[line[i] * scale] * 3, line[i + 1] if color == 4 else 255)
                       for i in range(0, len(line), channels)]
            else:
                row = [(*line[i:i + 3], line[i + 3] if color == 6 else 255) for i in range(0, len(line), channels)]
            self.rows.append(row)

    def half(self):
        self.rows = [row[::2] for row in self.rows[::2]]
        self.width, self.height = len(self.rows[0]), len(self.rows)
        return self

    def black_to_clear(self):
        """Gives a picture without real transparency what the engine would give it."""
        if not self.alpha:
            self.rows = [[(0, 0, 0, 0) if pixel[:3] == (0, 0, 0) else pixel for pixel in row] for row in self.rows]
            self.alpha = True

    def cell(self, x, y, size):
        return [row[x:x + size] for row in self.rows[y:y + size]]

    def save(self):
        """A PNG if there is real transparency, or else a BMP, where the engine makes black transparent."""
        if self.alpha:
            raw = b"".join(b"\0" + b"".join(map(bytes, row)) for row in self.rows)
            chunks = ((b"IHDR", struct.pack(">IIBBBBB", self.width, self.height, 8, 6, 0, 0, 0)),
                      (b"IDAT", zlib.compress(raw)), (b"IEND", b""))
            return b"\x89PNG\r\n\x1a\n" + b"".join(
                struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
                for kind, data in chunks)
        pad = bytes(-self.width * 3 % 4)
        bits = b"".join(b"".join(bytes(pixel[2::-1]) for pixel in row) + pad for row in reversed(self.rows))
        return struct.pack("<2sIIIIiiHHIIiiII", b"BM", 54 + len(bits), 0, 54, 40, self.width, self.height, 1, 24, 0,
                           len(bits), 0, 0, 0, 0) + bits


def picture_size(data):
    if data[:4] == b"\x89PNG":
        return struct.unpack_from(">II", data, 16)
    return tuple(map(abs, struct.unpack_from("<ii", data, 18))) if data[:2] == b"BM" else (0, 0)


CELL = 16
PICTURES = ("png", "bmp", "pbm")  # in the order the engine looks for them
# Original widths of pictures that have no usable original-size version.
SHRINK = {"title": 320, "ui": 128, "credit01a": 160, "credit02a": 160, "credit03a": 160}
# Never shown by the engine. It recognizes the WiiWare version by strap_a_en.bmp, so that one stays as an empty file.
UNUSED = {"cs_esrb", *(f"strap_{part}_{language}" for part in "ab" for language in ("en", "fr", "sp", "du", "gr", "it"))}
# What the WiiWare version has instead of a mods.txt.
MODS = {"Curly/mod": b"Curly Story", "boss/mod": b"Boss Attack", "TimeTrial/mod": b"Sanctuary"}


def merge(changed, base, original):
    """The original-size sheet, with shrunk art in the cells where a mod changed the double-size sheet."""
    result, base, original = Picture(changed).half(), Picture(base).half(), Picture(original)
    if result.alpha != original.alpha:
        result.black_to_clear()
        base.black_to_clear()
        original.black_to_clear()
    for y in range(0, result.height, CELL):
        for x in range(0, result.width, CELL):
            cell, old = result.cell(x, y, CELL), original.cell(x, y, CELL)
            if cell == base.cell(x, y, CELL) and len(old) == len(cell) and len(old[0]) == len(cell[0]):
                for i, row in enumerate(old):
                    result.rows[y + i][x:x + CELL] = row
    return result.save()


def swap_characters(sheet):
    """Swaps Quote, who is first on the original character sheet, and Curly, who is last.

    The costumes in between only exist for Quote. The engine uses them around holidays, so Curly takes those too.
    """
    picture = Picture(sheet)
    quote, curly = picture.rows[:64], picture.rows[-64:]
    picture.rows = [row for _ in range(picture.height // 64 - 1) for row in curly] + quote
    return picture.save()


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


def read_folder(folder):
    """Returns {lowercase path: content}."""
    return {path.relative_to(folder).as_posix().lower(): path.read_bytes()
            for path in sorted(folder.rglob("*")) if path.is_file() and not path.name.startswith(".")}


def below(files, folder):
    return {name[len(folder):]: data for name, data in files.items() if name.startswith(folder)}


def wii_archives(game):
    """Returns {folder: files} for the .app files of a WAD."""
    parts = {}
    for path in sorted(game.glob("*.app")):
        data = path.read_bytes()
        if data[:4] != b"U\xaa8-":
            continue
        archive = u8_archive(data)
        if below(archive, "data/base/"):
            parts["base"] = below(archive, "data/base/")
        elif "mod/mod.txt" in archive:
            title = archive["mod/mod.txt"]
            title = lz11(title) if title[:1] == b"\x11" else title
            folder = next((folder for folder, word in MODS.items() if word in title), None)
            if folder:
                parts[folder] = below(archive, "mod/")
    return {folder: parts[folder] for folder in ("base", *MODS) if folder in parts}


def mod_folders(mods_txt):
    """The folders in a mods.txt, whose lines look like "id R+ P1 /Curly/mod/"."""
    lines = mods_txt.decode("latin-1").replace("\r", "").split("\n")
    lines = lines[lines.index("=MOD LIST START=") + 1:] if "=MOD LIST START=" in lines else []
    return [line[line.index("/"):].strip().strip("/") for line in lines if "/" in line]


def plus_parts(data):
    """Returns {folder: files} for a data folder with base, and its mods.txt."""
    everything = {path.relative_to(data).as_posix().lower(): path for path in data.rglob("*") if path.is_dir()}
    mods_txt = data / "mods.txt"
    mods_txt = mods_txt.read_bytes() if mods_txt.is_file() else None
    folders = ["base", *(mod_folders(mods_txt) if mods_txt else MODS)]
    return {name: read_folder(everything[name.lower()]) for name in folders if name.lower() in everything}, mods_txt


def decompress(files):
    """The files of the WiiWare version are compressed. No others begin like that, but only pictures can prove it."""
    if any(data[:1] == b"\x11" for name, data in files.items() if name.endswith((".bmp", ".pbm"))):
        return {name: lz11(data) if data[:1] == b"\x11" and not name.startswith("ogg/") else data
                for name, data in files.items()}
    return files


def split_name(name):
    stem, _, kind = name.rpartition(".")
    return stem, kind


def original_art(files):
    """Replaces files with their versions from ogph, the folder with the original art and sometimes maps.

    Returns the files, and the names of the ones that were replaced.
    """
    result = {}
    for name, data in files.items():
        stem, kind = split_name(name)
        if name.startswith(("ogph/", "midi/")) or kind in ("ogg", "xm", "mid", "db") or name == "banner.bin":
            continue
        if kind in PICTURES and any(f"{stem}.{better}" in files for better in PICTURES[:PICTURES.index(kind)]):
            continue
        result[name] = data

    replaced = set()
    for name, data in below(files, "ogph/").items():
        stem, kind = split_name(name)
        if kind in PICTURES:
            others = [other for other in (f"{stem}.{k}" for k in PICTURES) if other in result]
            if stem == "title" and others:  # the engine never uses the original one
                continue
            for other in others:
                del result[other]
            if kind == "bmp" and data[28] <= 8 and struct.unpack_from("<I", data, 46)[0] > 1 << data[28]:
                data = Picture(data).save()  # more colors than possible
        result[name] = data
        replaced.add(name)
    return result, replaced


def plus(parts, mods_txt):
    parts = {folder: decompress(files) for folder, files in parts.items()}
    base = parts.pop("base")
    originals, _ = original_art(base)

    files = {}
    for name, data in originals.items():
        stem, kind = split_name(name)
        if stem in UNUSED:
            if stem != "strap_a_en":
                continue
            data = b""
        elif kind in PICTURES and picture_size(data)[0] == 2 * SHRINK.get(stem, 0):
            data = Picture(data).half().save()
        files["/base/" + name] = data
    if "ogph/sellscreen.bmp" in base:  # how the engine recognizes the demo
        files["/base/ogph/sellscreen.bmp"] = base["ogph/sellscreen.bmp"]

    base_doubles = {split_name(name)[0]: data for name, data in base.items()
                    if name.endswith((".bmp", ".png")) and not name.startswith("ogph/")}
    base_originals = {split_name(name)[0]: data for name, data in below(base, "ogph/").items()
                      if split_name(name)[1] in PICTURES}
    for folder, mod in parts.items():
        packed, replaced = original_art(mod)
        for name, data in packed.items():
            stem, kind = split_name(name)
            # On WiiWare, most .pbm files are copies of the original art, and the game prefers the .bmp files in base.
            if kind == "pbm" and stem in base_doubles and name not in replaced:
                continue
            if kind in ("bmp", "png") and name not in replaced:
                double, original, small = base_doubles.get(stem), base_originals.get(stem), mod.get(stem + ".pbm")
                size = picture_size(data)
                half = tuple(n // 2 for n in size)
                if folder.lower() == "curly/mod" and stem == "mychar" and original and picture_size(original) == half:
                    data = swap_characters(original)
                elif small and picture_size(small) == half and small not in (original, base.get(stem + ".pbm")):
                    data = small
                elif original and double and picture_size(double) == size and picture_size(original)[0] == half[0]:
                    data = merge(data, double, original)
                # The engine shrinks anything else that is too large.
            files[f"/{folder.lower()}/{name}"] = data

    if not mods_txt:
        lines = [f"{folder.partition('/')[0].lower()} R+ P{i + 1} /{folder}/" for i, folder in enumerate(parts)]
        mods_txt = "\n".join(["=MOD LIST START=", *lines, ""]).encode() if lines else b""
    if mods_txt:
        files["/mods.txt"] = mods_txt
    return files


def plus_edition(files):
    if "/base/lighting.tbl" in files:
        return "switch"
    if "/base/ogph/sellscreen.bmp" in files:
        return "wiiware-demo"
    return "wiiware" if "/base/strap_a_en.bmp" in files else "plus"


def plain(data):
    """NXEngine-evo, CSE2 Enhanced, or a freeware data folder that doukutsu-rs has already extracted."""
    def wanted(name):
        return not (name.startswith(("lang/", "stagemeta/", "font_", "font/")) or split_name(name)[0].endswith("480fix")
                    or name.endswith((".ogg", ".json", ".sif", ".exe", ".dll")))

    return {"/" + name: content for name, content in read_folder(data).items() if wanted(name)}


def rename_songs(files, edition):
    """Gives the songs the names that the engine looks for."""
    names = {"breakdown": "bdown", "lastbtl3": "lastbt3", "ikachan": "ika"}  # Cave Story+ and CSE2 Enhanced
    if edition == "nxengine":
        names = {"fanfale2": "fanfale3", "fanfale3": "fanfale2"}
    result = {}
    for name, data in files.items():
        folder, _, song = name.rpartition("/")
        renamed = f"{folder}/{names.get(song[:-4], song[:-4])}.org" if song.endswith(".org") else name
        if edition != "nxengine" and renamed in files:
            renamed = name
        result[renamed] = data
    return result


def load(game):
    """Returns the files to pack, and the name of the edition."""
    if (game / "Doukutsu.exe").is_file() and (game / "data").is_dir():
        return freeware(game), ""
    parts = wii_archives(game)
    if "base" in parts:
        files = plus(parts, None)
        return files, plus_edition(files)
    for data in (game, game / "data"):
        if (data / "base").is_dir():
            files = plus(*plus_parts(data))
            return files, plus_edition(files)
        for marker, edition in {"mrmap.bin": "cse2e", "stage.dat": "nxengine", "stage.sect": ""}.items():
            if (data / marker).is_file():
                return plain(data), edition
    sys.exit(f"No Cave Story was found in {game}. See the top of this script for what it can contain.")


def main():
    if len(sys.argv) not in (2, 3):
        sys.exit(__doc__)
    game, here = pathlib.Path(sys.argv[1]), pathlib.Path(__file__).resolve().parent
    output = pathlib.Path(sys.argv[2]) if len(sys.argv) == 3 else here / "CAVE.DAT"
    files, edition = load(game)
    files = rename_songs(files, edition)
    zip_name = f"cavestory-{edition}-dos.zip" if edition else "cavestory-dos.zip"

    songs = sum(name.endswith(".org") for name in files)
    if not songs:
        print("Warning: there is no Organya music (.org files) here, so the game will be silent.")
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
