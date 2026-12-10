#!/usr/bin/env python3
"""Rebuild a .nds from the original ROM + an extracted folder (see nds_unpack.py).
Files that fit their original slot are patched in place; larger files are appended
to the end of the ROM and the FAT is updated. Header CRC and ROM size are fixed up.
usage: nds_repack.py <original.nds> <extracted_dir> <out.nds>"""
import sys, os, struct, shutil
from nds_unpack import read_nds
import level_order as levelmod

def crc16(data, crc=0xFFFF):
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return crc

def _patch_existing(rom, d, fat, files, folder, log=print):
    """Patch changed files into their original slots; return (changed, moved, end)."""
    fat_off = struct.unpack('<I', d[0x48:0x4c])[0]
    starts = sorted(set(s for s, e in fat) | {len(d)})
    end = len(rom)
    changed = moved = 0
    for name, fid in sorted(files.items(), key=lambda kv: kv[1]):
        s, e = fat[fid]
        p = os.path.join(folder, name)
        if not os.path.isfile(p):
            continue                      # removed in a filesystem rebuild
        new = open(p, 'rb').read()
        if new == d[s:e]:
            continue
        changed += 1
        nxt = min([x for x in starts if x > s] or [len(d)])
        if len(new) <= nxt - s:
            rom[s:s + len(new)] = new
            if len(new) < e - s:
                rom[s + len(new):e] = b'\xFF' * (e - s - len(new))
            ns, ne = s, s + len(new)
        else:
            end = (end + 0x1FF) & ~0x1FF
            if len(rom) < end:
                rom += b'\xFF' * (end - len(rom))
            ns, ne = end, end + len(new)
            rom += new
            end = ne; moved += 1
        struct.pack_into('<II', rom, fat_off + fid * 8, ns, ne)
    return changed, moved, end


def repack(orig, folder, out, log=print, level_order=None):
    d, fat, files = read_nds(orig)
    rom = bytearray(d)
    changed, moved, end = _patch_existing(rom, d, fat, files, folder, log=log)
    # Optional level reorder: patch the ARM9 level table in place.
    if level_order:
        levelmod.apply_arm(rom, level_order, log=log)
    # header fix-ups
    total = (len(rom) + 3) & ~3
    rom += b'\xFF' * (total - len(rom))
    used = struct.unpack('<I', d[0x80:0x84])[0]
    if moved:
        struct.pack_into('<I', rom, 0x80, max(used, end))
    cap = 0
    while (0x20000 << cap) < total: cap += 1
    rom[0x14] = max(rom[0x14], cap)
    struct.pack_into('<H', rom, 0x15E, crc16(bytes(rom[:0x15E])))
    open(out, 'wb').write(rom)
    log('%d files changed (%d appended), %d bytes written to %s' % (changed, moved, len(rom), out))

def repack_ex(orig, folder, out, log=print, level_order=None, level_slot_path=None,
              level_append=None):
    """Repack, rebuilding NitroFS if files/folders were added or removed."""
    d, fat, files = read_nds(orig)
    work = set()
    for base, ds, fs in os.walk(folder):
        ds[:] = [x for x in ds if x != '_backup']
        for name in fs:
            if name.startswith('_arm'):
                continue
            rel = os.path.relpath(os.path.join(base, name), folder).replace('\\', '/')
            work.add(rel)
    extra = bool(level_order or level_slot_path or level_append)
    if work == set(files):
        if not extra:
            return repack(orig, folder, out, log=log)
        # No filesystem change, but the ARM9 still needs patching: start from
        # a copy of the original ROM so `out` exists.
        shutil.copyfile(orig, out)
        result = dict(added=[], removed=[])
    else:
        import nds_fs
        result = nds_fs.rebuild(orig, folder, out, log=log)
    if extra:
        rom = bytearray(open(out, 'rb').read())
        if level_order and not level_append:
            try:
                levelmod.apply_arm(rom, level_order, log=log)
            except levelmod.LevelOrderError as e:
                log('in-place reorder failed (%s); using full recompression' % e)
                levelmod.reorder_full(rom, level_order, log=log)
        if level_slot_path:
            slot, name = level_slot_path
            levelmod.set_slot_path(rom, slot, name, log=log)
        if level_append:
            levelmod.write_appended_arm(rom, folder, level_append,
                                        order=level_order, log=log)
        struct.pack_into('<H', rom, 0x15E, crc16(bytes(rom[:0x15E])))
        open(out, 'wb').write(rom)
    return result


if __name__ == '__main__':
    repack(*sys.argv[1:4])
