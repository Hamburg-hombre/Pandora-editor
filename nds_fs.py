#!/usr/bin/env python3
"""Rebuild a NDS ROM's NitroFS when files/folders are added or removed.

The normal repacker patches files into their original FAT slots and cannot
create new folders.  This module builds a fresh FNT/FAT from the original ROM
plus an extracted work folder.  Existing files keep their file IDs and data
slots; added files get new IDs and are appended to the ROM; removed files keep
their (now unused) FAT entries so no other file ID changes.  The new FNT and
FAT tables are written past the end of the ROM and the header is repointed at
them, so the original tables are never overwritten.
"""
import os
import struct

from nds_unpack import read_nds
from nds_repack import crc16

SKIP_NAMES = {'_backup', '_arm9.bin', '_arm7.bin', 'viewer3d_data'}
SKIP_PREFIXES = ('_arm9.bin.tmp',)


class FsError(Exception):
    pass


def _dir_entry(d, fnt_off, dir_id):
    off = fnt_off + (dir_id & 0xFFF) * 8
    return struct.unpack_from('<IHH', d, off)


def _parse_fnt(d, fnt_off):
    """Return {dir_id: {'parent', 'children': [(name, dir_id or None, fid or None)]}}."""
    dirs = {}
    max_id = 0
    # Directory entries are contiguous from offset 0.  Find how many exist by
    # walking the root list and each directory list afterwards.
    to_visit = [0]
    while to_visit:
        did = to_visit.pop()
        if did in dirs:
            continue
        sub_off, first_file, parent = _dir_entry(d, fnt_off, did)
        p = fnt_off + sub_off
        children = []
        fid = first_file
        while p < len(d) and d[p]:
            t = d[p]
            ln = t & 0x7F
            name = d[p + 1:p + 1 + ln].decode('latin-1')
            p += 1 + ln
            if t & 0x80:
                sub_id = struct.unpack_from('<H', d, p)[0] & 0xFFF
                p += 2
                children.append((name, sub_id, None))
                to_visit.append(sub_id)
                max_id = max(max_id, sub_id)
            else:
                children.append((name, None, fid))
                fid += 1
        dirs[did] = dict(parent=parent, children=children, first_file=first_file)
        max_id = max(max_id, did)
    return dirs, max_id + 1


def _work_tree(root):
    """Return {relative_dir_path: ([subdir names], [file names])}."""
    tree = {}
    for base, ds, fs in os.walk(root):
        ds[:] = sorted(d for d in ds if d not in SKIP_NAMES and
                       not any(d.startswith(p) for p in SKIP_PREFIXES))
        rel = os.path.relpath(base, root)
        rel = '' if rel == '.' else rel.replace('\\', '/')
        tree[rel] = (list(ds), sorted(f for f in fs
                                      if f not in SKIP_NAMES and
                                      not any(f.startswith(p) for p in SKIP_PREFIXES)))
    return tree


def _build_fnt(dirs, dir_count):
    """Serialize directories into a fresh FNT blob; return blob and offsets."""
    # Header keeps dir 0's entry first; assign sub offsets after the dir table.
    n_dirs = max(dir_count, max(dirs) + 1)
    table_size = n_dirs * 8
    blobs = []
    offsets = {}
    pos = table_size
    for did in sorted(dirs):
        children = bytearray()
        for name, sub_id, fid in dirs[did]['children']:
            if sub_id is not None:
                children.append(0x80 | len(name))
                children += name.encode('latin-1')
                children += struct.pack('<H', 0xF000 | sub_id)
            else:
                children.append(len(name))
                children += name.encode('latin-1')
        children.append(0)
        offsets[did] = pos
        blobs.append(bytes(children))
        pos += len(children)
    out = bytearray(table_size)
    for did in sorted(dirs):
        info = dirs[did]
        struct.pack_into('<IHH', out, did * 8, offsets[did],
                         info['first_file'], info['parent'] & 0xFFFF)
    for blob in blobs:
        out += blob
    return bytes(out), offsets


def rebuild(orig, folder, out, log=print, level_order=None):
    """Repack with added/removed files and folders."""
    d, fat, files = read_nds(orig)
    fnt_off, fnt_size, fat_off, fat_size = struct.unpack('<IIII', d[0x40:0x50])
    dirs, dir_count = _parse_fnt(d, fnt_off)

    # Map original relative paths to file IDs.
    path_by_id = {fid: path for path, fid in files.items()}
    work = _work_tree(folder)
    work_files = set()
    for rel, (_ds, fs) in work.items():
        for name in fs:
            work_files.add((rel + '/' + name) if rel else name)

    removed = sorted(set(files) - work_files)
    added = sorted(work_files - set(files))
    if log:
        log('filesystem: %d added, %d removed' % (len(added), len(removed)))

    # Remove deleted files/folders from the FNT tree.
    id_by_path = dict(files)
    for path in removed:
        rel, name = os.path.split(path)
        did = _dir_for_path(dirs, fnt_off, rel)
        if did is None:
            continue
        dirs[did]['children'] = [c for c in dirs[did]['children']
                                 if not (c[2] is not None and c[0] == name)]
    for path in added:
        rel, name = os.path.split(path)
        did = _dir_for_path(dirs, fnt_off, rel, create=True)
        if did is None:
            raise FsError('cannot place %s in the directory tree' % path)
        if any(c[2] is not None and c[0] == name for c in dirs[did]['children']):
            continue
        dirs[did]['children'].append((name, None, None))

    # Allocate new file IDs (kept beyond all original IDs).
    next_id = len(fat)
    for did in sorted(dirs):
        new_children = []
        for name, sub_id, fid in dirs[did]['children']:
            if sub_id is None and fid is None:
                fid = next_id
                next_id += 1
                id_by_path[(dir_path(dirs, fnt_off, did) + '/' + name).lstrip('/')] = fid
            new_children.append((name, sub_id, fid))
        dirs[did]['children'] = new_children
        dirs[did]['first_file'] = min((c[2] for c in new_children if c[2] is not None),
                                      default=dirs[did]['first_file'])

    new_fnt, _offsets = _build_fnt(dirs, dir_count)
    new_fat = bytearray(fat_size)
    for fid, (s, e) in enumerate(fat):
        struct.pack_into('<II', new_fat, fid * 8, s, e)
    while len(new_fat) < next_id * 8:
        new_fat += b'\x00' * 8

    rom = bytearray(d)
    # Patch existing files in place (the shared path from nds_repack).
    from nds_repack import _patch_existing
    _patch_existing(rom, d, fat, files, folder)

    # Append new files and rebuild tables at the end of the ROM.
    def append_raw(blob):
        nonlocal rom
        while len(rom) % 0x200:
            rom += b'\xFF'
        off = len(rom)
        rom += blob
        return off

    for path in added:
        fid = id_by_path[path]
        blob = open(os.path.join(folder, path.replace('/', os.sep)), 'rb').read()
        off = append_raw(blob)
        struct.pack_into('<II', new_fat, fid * 8, off, off + len(blob))

    fnt_off_new = append_raw(new_fnt)
    fat_off_new = append_raw(bytes(new_fat))
    struct.pack_into('<IIII', rom, 0x40, fnt_off_new, len(new_fnt),
                     fat_off_new, len(new_fat))

    total = (len(rom) + 3) & ~3
    rom += b'\xFF' * (total - len(rom))
    used = struct.unpack('<I', d[0x80:0x84])[0]
    struct.pack_into('<I', rom, 0x80, max(used, len(rom)))
    cap = 0
    while (0x20000 << cap) < total:
        cap += 1
    rom[0x14] = max(rom[0x14], cap)
    struct.pack_into('<H', rom, 0x15E, crc16(bytes(rom[:0x15E])))
    open(out, 'wb').write(rom)
    if log:
        log('rebuilt ROM written: %s (%d bytes)' % (out, len(rom)))
    return dict(added=added, removed=removed)


def _dir_for_path(dirs, fnt_off, rel, create=False):
    """Find the directory id for a relative path like 'Levels/Foo'."""
    did = 0
    if not rel:
        return did
    for part in rel.split('/'):
        found = None
        for name, sub_id, _fid in dirs[did]['children']:
            if sub_id is not None and name.lower() == part.lower():
                found = sub_id
                break
        if found is None:
            if not create:
                return None
            found = max(dirs) + 1
            dirs[found] = dict(parent=0xF000 | did, children=[], first_file=0)
            dirs[did]['children'].append((part, found, None))
        did = found
    return did


def dir_path(dirs, fnt_off, did):
    parts = []
    seen = set()
    while did in dirs and did not in seen:
        seen.add(did)
        if did == 0:
            break
        parent = dirs[did]['parent'] & 0xFFF
        name = next((n for n, s, _f in dirs[parent]['children']
                     if s == did), None)
        if name is None:
            break
        parts.append(name)
        did = parent
    return '/'.join(reversed(parts))
