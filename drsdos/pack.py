#!/usr/bin/env python3
"""Packs freeware Cave Story into CAVE.DAT for the DOS version.

Usage: pack.py <folder with Doukutsu.exe and data/> <output file>

The game folder is only read. Resources that live inside Doukutsu.exe (music, a few pictures and the stage table)
are extracted in memory.
"""
import pathlib
import struct
import sys

STAGE_COUNT = 95
STAGE_ENTRY = 0xC8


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


def main():
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    game, output = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
    exe_path, data = game / "Doukutsu.exe", game / "data"
    if not exe_path.is_file() or not data.is_dir():
        sys.exit(f"{game} needs to contain Doukutsu.exe and a data folder")
    exe = exe_path.read_bytes()

    files = {}
    for path in sorted(data.rglob("*")):
        if path.is_file() and not path.name.startswith("."):
            files["/" + path.relative_to(data).as_posix().lower()] = path.read_bytes()

    songs = 0
    for name, content in resources(exe, "ORG"):
        files[f"/org/{name.lower()}.org"] = content
        songs += 1
    for name, content in resources(exe, 2):  # RT_BITMAP
        files[f"/{name.lower()}.pbm"] = bitmap_file(content)
    files["/stage.sect"] = stage_table(exe)

    names = sorted(files)
    encoded = [n.encode() for n in names]
    table_size = sum(10 + len(n) for n in encoded)
    offset, table, body = 16 + table_size, bytearray(), bytearray()
    for name, raw_name in zip(names, encoded):
        table += struct.pack("<IIH", offset + len(body), len(files[name]), len(raw_name)) + raw_name
        body += files[name]
    output.write_bytes(b"DRSPACK1" + struct.pack("<II", len(names), table_size) + table + body)
    print(f"{output}: {len(names)} files, {songs} songs, {output.stat().st_size // 1024} KB")


if __name__ == "__main__":
    main()
