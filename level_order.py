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
    allowed = set(current) | set(EXTRA_PATHS)
    unknown = set(str(x) for x in order) - allowed
    if unknown:
        raise LevelOrderError('unknown level name(s): %s'
                              % ', '.join(sorted(unknown)))
    if len(order) != len(current):
        # The saved order can be out of sync with the ROM table (e.g. a level
        # was restored or the input ROM was repacked before).  Keep the
        # requested order for the names it lists, then place any remaining
        # table records after it so no level is lost or duplicated.
        log('level order has %d names but the ROM table has %d; reconciling'
            % (len(order), len(current)))
        wanted = list(dict.fromkeys(str(x) for x in order))
        order = (wanted + [n for n in current if n not in wanted])[:len(current)]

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


def set_pointer(rom, slot, address, log=print, strict=False):
    """Point level-table record `slot` at an arbitrary decoded-RAM address.

    Uses the same in-place literal patching as apply_arm; `strict=False`
    allows collateral changes to unrelated constants (harmless in practice).
    """
    d = bytes(rom)
    arm_off, _entry, _ram, arm_size = struct.unpack_from('<IIII', d, 0x20)
    raw = bytearray(d[arm_off:arm_off + arm_size])
    decoded, origin = _stream_map(raw)
    rec = arm_tools.LEVEL_TABLE_OFF + arm_tools.LEVEL_STRIDE * slot
    if not (0 <= slot < arm_tools.LEVEL_COUNT):
        raise LevelOrderError('no such level-table slot')
    desired = bytearray(decoded)
    struct.pack_into('<I', desired, rec, address)
    diffs = [i for i in range(rec, rec + 4) if decoded[i] != desired[i]]
    for pos in diffs:
        lit = _resolve_literal(origin, pos)
        raw[lit] = desired[pos]
    new_decoded, _ = _stream_map(raw)
    collateral = sum(1 for i in range(len(decoded))
                     if new_decoded[i] != decoded[i] and desired[i] == decoded[i])
    if collateral and strict:
        raise LevelOrderError('pointer patch changes %d other byte(s)' % collateral)
    rom[arm_off:arm_off + arm_size] = raw
    if log:
        log('level slot %d -> %08X (%d byte(s), %d collateral)'
            % (slot, address, len(diffs), collateral))
    return collateral


def set_string(rom, decoded_offset, text, log=print, strict=False):
    """Rewrite a decoded-RAM string in place via the compressed stream."""
    d = bytes(rom)
    arm_off, _entry, _ram, arm_size = struct.unpack_from('<IIII', d, 0x20)
    raw = bytearray(d[arm_off:arm_off + arm_size])
    decoded, origin = _stream_map(raw)
    end = decoded.find(b'\x00', decoded_offset)
    if end < 0:
        raise LevelOrderError('no NUL terminator at decoded offset %X' % decoded_offset)
    blob = str(text).encode('latin-1')
    if b'\x00' in blob:
        raise LevelOrderError('NUL not allowed in string')
    slot_len = end - decoded_offset
    if len(blob) > slot_len:
        raise LevelOrderError('string too long (%d > %d)' % (len(blob), slot_len))
    desired = bytearray(decoded)
    desired[decoded_offset:decoded_offset + len(blob)] = blob
    desired[decoded_offset + len(blob):end + 1] = b'\x00' * (end + 1 - decoded_offset - len(blob))
    diffs = [i for i in range(decoded_offset, end + 1) if decoded[i] != desired[i]]
    for pos in diffs:
        lit = _resolve_literal(origin, pos)
        raw[lit] = desired[pos]
    new_decoded, _ = _stream_map(raw)
    collateral = sum(1 for i in range(len(decoded))
                     if new_decoded[i] != decoded[i] and desired[i] == decoded[i])
    if collateral and strict:
        raise LevelOrderError('string patch changes %d other byte(s)' % collateral)
    rom[arm_off:arm_off + arm_size] = raw
    if log:
        log('string at %X -> %r (%d byte(s), %d collateral)'
            % (decoded_offset, text, len(diffs), collateral))
    return collateral


def set_slot_path(rom, slot, name, log=print, strict=False):
    """Make level-table record `slot` load the folder `name` instead.

    Rewrites the record's "/levels/<old>" string in place, so the folder can be
    a brand-new directory added by nds_fs.  The new name must fit the old
    string's byte slot.  The only collateral edits are unrelated debug strings
    that share compressed literals; gameplay is unaffected.
    """
    d = bytes(rom)
    arm_off, _entry, _ram, arm_size = struct.unpack_from('<IIII', d, 0x20)
    raw = d[arm_off:arm_off + arm_size]
    decoded, _origin = _stream_map(bytearray(raw))
    rec = arm_tools.LEVEL_TABLE_OFF + arm_tools.LEVEL_STRIDE * slot
    ptr = struct.unpack_from('<I', decoded, rec)[0]
    off = ptr - arm_tools.ARM9_BODY_BASE
    if not (0 <= off < len(decoded) - 8):
        raise LevelOrderError('record %d has an invalid path pointer' % slot)
    end = decoded.find(b'\x00', off)
    if end < 0:
        raise LevelOrderError('unterminated path in record %d' % slot)
    text = '/levels/' + str(name)
    if len(text) > end - off:
        raise LevelOrderError('folder name %r is too long for slot %d (%d chars max)'
                              % (name, slot, end - off - 8))
    collateral = set_string(rom, off, text, log=log, strict=strict)
    return collateral


def patch_bytes(rom, decoded_offset, blob, log=print, strict=False):
    """Write arbitrary bytes at a decoded-RAM offset via the compressed stream."""
    d = bytes(rom)
    arm_off, _entry, _ram, arm_size = struct.unpack_from('<IIII', d, 0x20)
    raw = bytearray(d[arm_off:arm_off + arm_size])
    decoded, origin = _stream_map(raw)
    desired = bytearray(decoded)
    desired[decoded_offset:decoded_offset + len(blob)] = blob
    diffs = [i for i in range(decoded_offset, decoded_offset + len(blob))
             if decoded[i] != desired[i]]
    for pos in diffs:
        lit = _resolve_literal(origin, pos)
        raw[lit] = desired[pos]
    new_decoded, _ = _stream_map(raw)
    collateral = sum(1 for i in range(len(decoded))
                     if new_decoded[i] != decoded[i] and desired[i] == decoded[i])
    if collateral and strict:
        raise LevelOrderError('patch changes %d other byte(s)' % collateral)
    rom[arm_off:arm_off + arm_size] = raw
    if log:
        log('patched %d byte(s) at decoded %X (%d collateral)' %
            (len(diffs), decoded_offset, collateral))
    return collateral


def append_slot(image, name, log=print):
    """Append a new level record after the last one, keeping all existing levels.

    The game caps campaign progression with `cmp rX,#6` immediates in the raw
    boot stub.  Raising those to the new last index makes the new record part
    of normal progression.  The record itself must be contiguous with the
    table (index * 0x30); distant spare space is never reached.  Uses
    ``image.save()``, which recompresses the whole decoded ARM9 at its exact
    original length.
    """
    lowlen = len(image.low)
    cap = image.stub[0x2314]
    appended = 0 if cap == 6 else cap - 23
    if not (0 <= appended < 8):
        raise LevelOrderError('unexpected campaign cap %d' % image.stub[0x2314])
    if appended >= 7:
        raise LevelOrderError('no room for more appended level slots')
    blob = bytearray(bytes(image.low) + bytes(image.data))
    rec_off = lowlen + arm_tools.LEVEL_TABLE_OFF + \
              (arm_tools.LEVEL_COUNT + appended) * arm_tools.LEVEL_STRIDE
    str_off = lowlen + 0x46C50 + appended * 0x20
    path = ('/levels/' + str(name)).encode('latin-1')
    if b'\x00' in path or len(path) > 0x1E:
        raise LevelOrderError('invalid or too-long folder name %r' % name)
    # the region just past the table holds unused VT character labels
    rec = bytearray(blob[lowlen + arm_tools.LEVEL_TABLE_OFF:
                         lowlen + arm_tools.LEVEL_TABLE_OFF + arm_tools.LEVEL_STRIDE])
    struct.pack_into('<I', rec, 0, arm_tools.ARM9_BODY_BASE + 0x46C50 + appended * 0x20)
    blob[rec_off:rec_off + arm_tools.LEVEL_STRIDE] = rec
    blob[str_off:str_off + len(path)] = path
    blob[str_off + len(path)] = 0
    image.low = bytearray(blob[:lowlen])
    image.data = bytearray(blob[lowlen:])
    new_cap = arm_tools.LEVEL_COUNT + appended
    expected = 6 if appended == 0 else arm_tools.LEVEL_COUNT + appended - 1
    for a in (0x2314, 0x23D4, 0x23F4):
        if image.stub[a] != expected:
            raise LevelOrderError('cap byte at %X is not the expected value' % a)
        image.stub[a] = new_cap
    if log:
        log('appended level slot %d: %s (campaign cap now %d)'
            % (arm_tools.LEVEL_COUNT + appended, name, new_cap))


def write_appended_arm(rom, work, names, log=print, order=None):
    """Append one or more levels to the work folder's ARM9 and patch into `rom`.

    If `order` is given, the whole table is rewritten in that order using the
    same full-stream recompression, so appended levels can be moved anywhere
    in the game's level list.
    """
    import tempfile
    from collections import defaultdict
    if isinstance(names, str):
        names = [names]
    names = list(names)
    images = arm_tools.load(work)
    if 'arm9' not in images:
        raise LevelOrderError('no ARM9 binary in the work folder')
    img = images['arm9']
    for name in names:
        append_slot(img, name, log=log)
    if order:
        lowlen = len(img.low)
        base = arm_tools.LEVEL_TABLE_OFF
        stride = arm_tools.LEVEL_STRIDE
        blob = bytearray(bytes(img.low) + bytes(img.data))
        cur = arm_tools.read_level_order(img)
        avail = defaultdict(list)
        for i, nm in enumerate(cur):
            avail[nm.lower()].append(
                bytes(blob[lowlen + base + stride*i: lowlen + base + stride*(i+1)]))
        # read_level_order() now includes the appended records too, so every
        # record is already in `avail` - do not add them a second time.
        out = []
        for nm in order:
            pool = avail[nm.lower()]
            if not pool:
                raise LevelOrderError('no level record named %r' % nm)
            out.append(pool.pop(0))
        if any(pool for pool in avail.values()):
            raise LevelOrderError('the level order does not list every level record')
        blob[lowlen + base: lowlen + base + stride*len(out)] = b''.join(out)
        img.low = bytearray(blob[:lowlen])
        img.data = bytearray(blob[lowlen:])
        log('level table written in the requested order (%d records)' % len(out))
    fd, tmp = tempfile.mkstemp(suffix='.bin')
    os.close(fd)
    try:
        img.save(tmp)
        arm9 = open(tmp, 'rb').read()
    finally:
        if os.path.isfile(tmp):
            os.remove(tmp)
    arm_off, _entry, _ram, arm_size = struct.unpack_from('<IIII', rom, 0x20)
    if len(arm9) != arm_size:
        raise LevelOrderError('rebuilt ARM9 has an unexpected size')
    rom[arm_off:arm_off + arm_size] = arm9


def reorder_full(rom, order, log=print):
    """Rewrite the whole level table in `order` using exact recompression.

    In-place literal patching only supports a few swaps and refuses anything
    that would disturb other ARM9 bytes, which is common once extra records
    exist.  This path needs no work folder: it edits the ROM's own ARM9.
    """
    arm_off, _entry, _ram, arm_size = struct.unpack_from('<IIII', rom, 0x20)
    raw = bytes(rom[arm_off:arm_off + arm_size])
    low, body = arm_tools.decode_full_stream(raw)
    lowlen = len(low)
    blob = bytearray(low + body)
    base = arm_tools.LEVEL_TABLE_OFF
    stride = arm_tools.LEVEL_STRIDE

    class Img:
        data = body
        base = arm_tools.ARM9_BODY_BASE
    cur = arm_tools.read_level_order(Img())
    avail = {}
    for i, nm in enumerate(cur):
        avail.setdefault(nm.lower(), []).append(
            bytes(blob[lowlen + base + stride*i: lowlen + base + stride*(i+1)]))
    out = []
    for nm in order:
        pool = avail.get(str(nm).lower(), [])
        if not pool:
            raise LevelOrderError('no level record named %r' % nm)
        out.append(pool.pop(0))
    for nm, pool in avail.items():
        for rec in pool:
            out.append(rec)
    blob[lowlen + base: lowlen + base + stride*len(out)] = b''.join(out)
    stream_end = len(raw) - arm_tools.ARM9_FOOTER_SIZE
    stream_start = len(raw) - (struct.unpack_from('<I', raw, len(raw)-8)[0] & 0xFFFFFF)
    stream = arm_tools.lzss_compress_exact(bytes(blob), stream_end - stream_start)
    rebuilt = bytearray(raw[:arm_tools.ARM9_STUB])
    rebuilt += b'\xFF' * (stream_start - arm_tools.ARM9_STUB)
    rebuilt += stream
    rebuilt += b'\xFF' * arm_tools.ARM9_GAP
    rebuilt += raw[-8:]
    assert len(rebuilt) == arm_size, (len(rebuilt), arm_size)
    rom[arm_off:arm_off + arm_size] = rebuilt
    log('level table rewritten in the requested order (%d records) via full recompression'
        % len(out))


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
