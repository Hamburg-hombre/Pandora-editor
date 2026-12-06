#!/usr/bin/env python3
"""Change the game's level order by patching ARM9 in place.

The game does NOT use the NitroFS directory order for its campaign.  It keeps
24 fixed 48-byte records in the ARM9 image (decoded offset 0x4E2D0); each
record starts with a pointer to a "/levels/<folder>" path, and record 0 is
the level a new game starts on.

Recompressing ARM9 with our own compressor produces a ROM the game rejects.
Instead this module patches the *compressed stream in place*: it traces each
decoded byte back to the literal token that produced it and rewrites only
those literals.  The compressed stream keeps its exact size and layout, so
the ROM boots.  Every edit is verified by decoding the patched stream and
comparing it byte-for-byte with the intended result.
"""
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import arm_tools

class LevelOrderError(Exception):
    pass


# --------------------------------------------------- compressed-stream patching
def _stream_map(raw):
    """Decode an ARM9 binary; return (decoded bytes, origin per output byte).

    origin[i] is ('lit', stream_offset) for a literal token, or
    ('ref', decoded_offset) for a back-reference's source byte.
    """
    packed, out_size = struct.unpack_from('<II', raw, len(raw) - 8)
    start = len(raw) - (packed & 0xFFFFFF)
    p = len(raw) - 11
    w = out_size
    out = bytearray(out_size)
    origin = [None] * out_size
    flags = bits = 0
    while p > start and w > 0:
        if bits <= 0:
            flags = raw[p - 1]
            p -= 1
            bits = 8
        bits -= 1
        if flags & 0x80:
            b1 = raw[p - 1]; p -= 1
            b2 = raw[p - 1]; p -= 1
            off = (((b1 << 8) | b2) & 0x0FFF) + 3
            count = (b1 >> 4) + 3
            for _ in range(count):
                if w <= 0:
                    break
                w -= 1
                src = w + off
                out[w] = out[src] if src < len(out) else 0
                origin[w] = ('ref', src)
        else:
            w -= 1
            out[w] = raw[p - 1]
            origin[w] = ('lit', p - 1)
            p -= 1
        flags = (flags << 1) & 0xFF
    return bytes(out), origin


def _resolve_literal(origin, pos):
    """Follow back-references until the literal token feeding `pos`."""
    seen = set()
    while True:
        kind, value = origin[pos]
        if kind == 'lit':
            return value
        if value in seen:
            raise LevelOrderError('cyclic back-reference in ARM9 stream')
        seen.add(value)
        pos = value


class _Image:
    def __init__(self, data, base):
        self.data = bytearray(data)
        self.base = base


# Path strings that exist in ARM9 but are not used by any level-table record.
# A new folder whose name matches one of these can be added without recompressing
# ARM9: a record is simply repointed at the existing string.
EXTRA_PATHS = {
    'Geist': 0x4DA63,          # "/Levels/Geist"
    'SPAWN_Virtual': 0x4B31F,  # "/LEVELS/SPAWN_Virtual"
}


def apply_arm(rom, order, log=print):
    """Patch the ARM9 level-table pointers in a bytearray ROM, in place."""
    d = bytes(rom)
    arm_off, _entry, _ram, arm_size = struct.unpack_from('<IIII', d, 0x20)
    raw = bytearray(d[arm_off:arm_off + arm_size])
    decoded, origin = _stream_map(raw)
    img = _Image(decoded, arm_tools.ARM9_BODY_BASE)
    current = arm_tools.read_level_order(img)
    if len(order) != len(current):
        raise LevelOrderError('the new order must have exactly %d entries' % len(current))
    allowed = set(current) | set(EXTRA_PATHS)
    if set(str(x) for x in order) - allowed:
        raise LevelOrderError('unknown level name(s): %s'
                              % ', '.join(sorted(set(str(x) for x in order) - allowed)))

    recs = [arm_tools.LEVEL_TABLE_OFF + arm_tools.LEVEL_STRIDE * i
            for i in range(len(current))]
    pointers = {name: decoded[off:off + 4] for name, off in zip(current, recs)}
    for name, off in EXTRA_PATHS.items():
        target = arm_tools.ARM9_BODY_BASE + off
        pointers.setdefault(name, struct.pack('<I', target))
    desired = bytearray(decoded)
    for i, name in enumerate(order):
        desired[recs[i]:recs[i] + 4] = pointers[str(name)]

    diffs = [i for i in range(len(decoded)) if decoded[i] != desired[i]]
    for pos in diffs:
        lit = _resolve_literal(origin, pos)
        raw[lit] = desired[pos]

    new_decoded, _new_origin = _stream_map(raw)
    if new_decoded != desired:
        raise LevelOrderError('in-place patch would corrupt other ARM9 bytes')
    rom[arm_off:arm_off + arm_size] = raw
    if log:
        log('level order patched in ARM9 (%d byte(s)): %s'
            % (len(diffs), ', '.join(str(x) for x in order)))
    return rom


def replace_path(rom, slot, new_name, log=print, strict=True):
    """Point level-table record `slot` at a different folder, in place.

    The record's pointer is left alone; the "/levels/<name>" string it points
    at is rewritten instead.  The new name must fit the existing string's byte
    capacity.  This is the only way to make a newly added folder loadable: the
    table is fixed at 24 records and ARM9 cannot be recompressed safely.
    """
    d = bytes(rom)
    arm_off, _entry, _ram, arm_size = struct.unpack_from('<IIII', d, 0x20)
    raw = bytearray(d[arm_off:arm_off + arm_size])
    decoded, origin = _stream_map(raw)
    rec_off = arm_tools.LEVEL_TABLE_OFF + arm_tools.LEVEL_STRIDE * slot
    if not (0 <= slot < arm_tools.LEVEL_COUNT):
        raise LevelOrderError('no such level-table slot')
    ptr = struct.unpack_from('<I', decoded, rec_off)[0]
    path_off = ptr - arm_tools.ARM9_BODY_BASE
    if not (0 <= path_off < len(decoded) - 8):
        raise LevelOrderError('record %d has an invalid path pointer' % slot)
    name_off = path_off + 8                     # skip "/levels/"
    old_end = decoded.find(b'\x00', name_off)
    if old_end < 0:
        raise LevelOrderError('unterminated path in record %d' % slot)
    capacity = old_end - name_off
    blob = str(new_name).encode('latin-1')
    if not blob or b'\x00' in blob or any(b < 0x20 or b == 0x7f for b in blob):
        raise LevelOrderError('invalid folder name')
    if len(blob) > capacity:
        raise LevelOrderError('name %r does not fit slot %d (%d bytes max)'
                              % (new_name, slot, capacity))

    desired = bytearray(decoded)
    desired[name_off:name_off + len(blob)] = blob
    if len(blob) < capacity:
        desired[name_off + len(blob)] = 0
    diffs = [i for i in range(len(decoded)) if decoded[i] != desired[i]]
    for pos in diffs:
        lit = _resolve_literal(origin, pos)
        raw[lit] = desired[pos]
    new_decoded, _new_origin = _stream_map(raw)
    extra = [i for i in range(len(decoded)) if decoded[i] != new_decoded[i]
             and desired[i] == decoded[i]]
    if extra and strict:
        raise LevelOrderError(
            'in-place path patch would also change %d other ARM9 byte(s)' % len(extra))
    rom[arm_off:arm_off + arm_size] = raw
    old_name = decoded[name_off:old_end].decode('latin-1')
    if log:
        log('level slot %d path: %s -> %s (%d byte(s) patched, %d collateral)'
            % (slot, old_name, new_name, len(diffs), len(extra)))
    return old_name


def path_capacity(rom, slot):
    """Maximum folder-name length that fits in a record's path string."""
    d = bytes(rom)
    arm_off, _entry, _ram, arm_size = struct.unpack_from('<IIII', d, 0x20)
    raw = d[arm_off:arm_off + arm_size]
    decoded, _origin = _stream_map(raw)
    rec_off = arm_tools.LEVEL_TABLE_OFF + arm_tools.LEVEL_STRIDE * slot
    ptr = struct.unpack_from('<I', decoded, rec_off)[0]
    name_off = ptr - arm_tools.ARM9_BODY_BASE + 8
    end = decoded.find(b'\x00', name_off)
    return max(0, end - name_off)


# --------------------------------------------------- NitroFS directory order
# Kept as a helper for reading the ROM's own directory order (a fallback in
# the GUI).  The game does not use this order for its campaign.
def _fnt(d):
    return struct.unpack('<I', d[0x40:0x44])[0]


def _dir_entry(d, fnt_off, dir_id):
    off = fnt_off + (dir_id & 0xFFF) * 8
    return struct.unpack('<IHH', d[off:off + 8])


def _children(d, fnt_off, dir_id):
    sub_off, _first, _parent = _dir_entry(d, fnt_off, dir_id)
    p = fnt_off + sub_off
    start = p
    out = []
    while p < len(d):
        t = d[p]
        if t == 0:
            break
        rec = p
        ln = t & 0x7F
        name = d[p + 1:p + 1 + ln].decode('latin-1')
        p += 1 + ln
        sub_id = None
        if t & 0x80:
            sub_id = struct.unpack_from('<H', d, p)[0]
            p += 2
        out.append((name, bytes(d[rec:p]), sub_id))
    return start, out


def _levels_start(d):
    fnt_off = _fnt(d)
    _start, root = _children(d, fnt_off, 0xF000)
    for name, _raw, sub_id in root:
        if sub_id is not None and name.lower() == 'levels':
            return _children(d, fnt_off, sub_id)
    raise LevelOrderError('no Levels folder in the ROM directory table')


def read(rom):
    """Level folder names in the ROM's NitroFS directory order."""
    d = open(rom, 'rb').read() if isinstance(rom, (str, bytes)) and not isinstance(rom, bytearray) else bytes(rom)
    _start, kids = _levels_start(d)
    return [name for name, _raw, sid in kids if sid is not None]
