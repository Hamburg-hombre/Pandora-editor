#!/usr/bin/env python3
"""ARM9 / ARM7 binaries: decompress, disassemble, patch and write back.

The retail ROM has no overlays.  ARM9 is stored at ROM 0x4000 (load address
0x02000000): a boot stub, then a backward-LZSS compressed body ending in an
8-byte footer.  The footer at file offset 0x6F264 is::

    u32 (high byte 0x0B = 11-byte gap, low 24 bits = compressed length incl. gap)
    u32 decompressed length (0x0004FFAC)

The boot stub (0x02000914) reads the footer, sets the source start to
``footerEnd - compressedLength`` and the destination end to
``footerEnd + decompressedLength``, then decodes downwards.  ARM7 is raw code.

This module exposes:
    load(work)              -> ArmImage objects for both CPUs
    disassemble(image)      -> labelled ARM text listing
    patch / save            -> edit the readable image and rebuild the .bin
    repack_with_arm(...)    -> write a new .nds with edited ARM binaries

CLI:
    python arm_tools.py info   <work folder>
    python arm_tools.py dis    <work folder> [arm9|arm7] [out.txt]
    python arm_tools.py test   <work folder>          # verify LZSS round-trip
"""
import os
import re
import struct
import sys

try:
    import capstone
except ImportError:                       # disassembly is optional; patching is not
    capstone = None

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

ARM9_STUB = 0x4000                 # bytes at the start of _arm9.bin, loaded at 0x02000000
ARM9_FOOTER_SIZE = 11              # bytes between stream end and footer end
ARM9_GAP = 3                       # padding between stream and 8-byte footer
FOOTER_LEN = 8
ARM9_BASE = 0x02000000
ARM9_BODY_BASE = 0x0206F26C
ARM7_BASE = 0x02380000


class ArmError(Exception):
    pass


# ------------------------------------------------------------------ LZSS codec
def lzss_decompress(comp, start, footer_end, out_size):
    """Decode the backward-LZSS stream.  Returns (bytes, bytes_left, final_ptr)."""
    p = footer_end - ARM9_FOOTER_SIZE
    w = out_size
    out = bytearray(out_size)
    flags, bits = 0, 0
    while p > start and w > 0:
        if bits <= 0:
            flags = comp[p - 1]
            p -= 1
            bits = 8
        bits -= 1
        if flags & 0x80:                       # back-reference
            b1 = comp[p - 1]; p -= 1
            b2 = comp[p - 1]; p -= 1
            off = (((b1 << 8) | b2) & ~0xF000) + 3
            ip = b1 + 0x30
            while ip >= 0x10 and w > 0:
                w -= 1
                out[w] = out[w + off] if w + off < len(out) else 0
                ip -= 0x10
        else:                                  # literal
            w -= 1
            out[w] = comp[p - 1]
            p -= 1
        flags = (flags << 1) & 0xFF
    return bytes(out), w, p


def lzss_compress(data, chain_depth=256, lazy=True):
    """Encode `data` for the backward decoder; returns the stream bytes."""
    n = len(data)
    head, chain = {}, [-1] * n
    tokens = []
    w = n - 1

    def find(pos):
        key = data[pos:pos + 1]
        best_len, best_off = 0, 0
        cand = head.get(key, -1)
        seen = 0
        while cand != -1 and seen < chain_depth:
            seen += 1
            off = cand - pos
            if off < 3:
                cand = chain[cand]
                seen += 1
                continue
            if off > 4098:
                break
            ln = 0
            # decoder copies with decreasing indices: output pos-ln comes
            # from (pos-ln)+off = cand-ln.
            while (ln < 18 and pos - ln >= 0 and cand - ln >= 0
                   and data[cand - ln] == data[pos - ln]):
                ln += 1
            if ln > best_len:
                best_len, best_off = ln, off
                if ln == 18:
                    break
            cand = chain[cand]
        return best_len, best_off

    while w >= 0:
        best_len, best_off = find(w)
        if lazy and best_len < 18 and w > 0:
            nxt_len, nxt_off = find(w - 1)
            if nxt_len > best_len:
                tokens.append(('L', data[w]))
                key = data[w:w + 1]
                if len(key) == 1:
                    chain[w] = head.get(key, -1)
                    head[key] = w
                w -= 1
                continue
        if best_len >= 3:
            val = ((best_len - 3) << 4) | (((best_off - 3) >> 8) & 0x0F)
            b2 = (best_off - 3) & 0xFF
            tokens.append(('R', val, b2))
            for q in range(w, w - best_len, -1):
                k = data[q:q + 1]
                if len(k) == 1:
                    chain[q] = head.get(k, -1)
                    head[k] = q
            w -= best_len
        else:
            tokens.append(('L', data[w]))
            key = data[w:w + 1]
            if len(key) == 1:
                chain[w] = head.get(key, -1)
                head[key] = w
            w -= 1

    cap = len(tokens) * 2 + len(tokens) // 8 + 16
    buf = bytearray(cap)
    pos = cap - 1
    for gi in range(0, len(tokens), 8):
        group = tokens[gi:gi + 8]
        fb = 0
        for i, t in enumerate(group):
            if t[0] == 'R':                    # bit 1 = back-reference
                fb |= 1 << (7 - i)
        buf[pos] = fb; pos -= 1
        for t in group:
            if t[0] == 'L':
                buf[pos] = t[1]; pos -= 1
            else:
                buf[pos] = t[1]; pos -= 1      # b1 at the higher address
                buf[pos] = t[2]; pos -= 1      # b2 below it
    stream = bytes(buf[pos + 1:])
    # The grouping above can emit more tokens than needed; the decoder stops
    # as soon as n bytes have been written.  Drop the unused low-address
    # prefix so the stream is exactly the part the decoder consumes.
    p = len(stream)
    w = n
    flags = bits = 0
    while p > 0 and w > 0:
        if bits <= 0:
            flags = stream[p - 1]; p -= 1; bits = 8
        bits -= 1
        if flags & 0x80:
            b1 = stream[p - 1]; p -= 1
            b2 = stream[p - 1]; p -= 1
            off = (((b1 << 8) | b2) & 0x0FFF) + 3
            cnt = (b1 >> 4) + 3
            for _ in range(cnt):
                w -= 1
                if w <= 0:
                    break
        else:
            p -= 1
            w -= 1
        flags = (flags << 1) & 0xFF
    return stream[p:]


def _lzss_entries(data, chain_depth=256, lazy=True):
    """Tokenise `data` for the backward decoder.

    Returns [(token, covered_bytes)] in decode order (highest output address
    first).  A token is ('L', byte) or ('R', b1, b2, length).  Keeping the
    covered bytes lets us re-tokenise a stream without changing what it
    decodes to, which is needed to hit an exact compressed length.
    """
    n = len(data)
    head, chain = {}, [-1] * n
    tokens = []
    w = n - 1

    def find(pos):
        key = data[pos:pos + 1]
        best_len = best_off = 0
        cand = head.get(key, -1); seen = 0
        while cand != -1 and seen < chain_depth:
            seen += 1
            off = cand - pos
            if off < 3:
                cand = chain[cand]; seen += 1; continue
            if off > 4098:
                break
            ln = 0
            while (ln < 18 and pos - ln >= 0 and cand - ln >= 0
                   and data[cand - ln] == data[pos - ln]):
                ln += 1
            if ln > best_len:
                best_len, best_off = ln, off
                if ln == 18:
                    break
            cand = chain[cand]
        return best_len, best_off

    while w >= 0:
        best_len, best_off = find(w)
        if lazy and best_len < 18 and w > 0:
            nl, no = find(w - 1)
            if nl > best_len:
                tokens.append(('L', data[w]))
                k = data[w:w + 1]
                chain[w] = head.get(k, -1); head[k] = w
                w -= 1; continue
        if best_len >= 3:
            val = ((best_len - 3) << 4) | (((best_off - 3) >> 8) & 0x0F)
            tokens.append(('R', val, (best_off - 3) & 0xFF, best_len))
            for q in range(w, w - best_len, -1):
                k = data[q:q + 1]
                chain[q] = head.get(k, -1); head[k] = q
            w -= best_len
        else:
            tokens.append(('L', data[w]))
            k = data[w:w + 1]
            chain[w] = head.get(k, -1); head[k] = w
            w -= 1

    entries = []; p = 0
    for t in tokens:
        if t[0] == 'L':
            b = data[n - 1 - p]; p += 1
            entries.append((t, bytes((b,))))
        else:
            L = t[3]
            b = bytes(data[n - 1 - p - k] for k in range(L)); p += L
            entries.append((t, b))
    assert p == n
    return entries


def _entries_len(entries):
    n = len(entries)
    refs = sum(1 for e in entries if e[0][0] == 'R')
    return n + (n + 7) // 8 + refs


def _entries_stream(entries):
    toks = [e[0] for e in entries]
    buf = bytearray(_entries_len(entries) + 16); pos = len(buf) - 1
    for gi in range(0, len(toks), 8):
        group = toks[gi:gi + 8]
        fb = 0
        for i, t in enumerate(group):
            if t[0] == 'R':
                fb |= 1 << (7 - i)
        buf[pos] = fb; pos -= 1
        for t in group:
            if t[0] == 'L':
                buf[pos] = t[1]; pos -= 1
            else:
                buf[pos] = t[1]; pos -= 1
                buf[pos] = t[2]; pos -= 1
    return bytes(buf[pos + 1:])


def lzss_compress_exact(data, target, chain_depth=256):
    """Compress `data` to exactly `target` bytes, decoding back to `data`.

    The boot stub's decompressor keeps reading until its *source* pointer
    reaches the footer's start, so an ARM9 stream must occupy its slot
    exactly: a shorter stream with padding makes later bytes decode into the
    stack.  When our usual compressor is a little too small, back-references
    are expanded into literal tokens (same decoded bytes, more stream bytes)
    until the length matches.
    """
    entries = _lzss_entries(data, chain_depth)
    cur = _entries_len(entries)
    if cur > target:
        raise ArmError('stream %d bytes exceeds slot %d' % (cur, target))
    n = len(entries); refs = sum(1 for e in entries if e[0][0] == 'R')
    remaining = target - cur
    i = 0
    while remaining > 0 and i < len(entries):
        t, bs = entries[i]
        if t[0] == 'R':
            L = t[3]
            if L >= 4:
                # emit one literal, then a shorter ref for the remaining bytes
                off = (((t[1] & 0x0F) << 8) | t[2]) + 3
                nl = L - 1
                val = ((nl - 3) << 4) | (((off - 3) >> 8) & 0x0F)
                b2 = (off - 3) & 0xFF
                new = [(('L', bs[0]), bytes((bs[0],))),
                       (('R', val, b2, nl), bs[1:])]
                dn, dr = 1, 0
            else:
                new = [(('L', b), bytes((b,))) for b in bs]
                dn, dr = L - 1, -1
            delta = dn + dr + ((n + dn + 7) // 8 - (n + 7) // 8)
            if 0 < delta <= remaining:
                entries[i:i + 1] = new
                n += dn; refs += dr; remaining -= delta
                i += len(new)
                continue
        i += 1
    if remaining:
        raise ArmError('cannot inflate stream to %d bytes (%d short)' %
                       (target, remaining))
    stream = _entries_stream(entries)
    if len(stream) != target:
        raise ArmError('exact compressor produced %d instead of %d' %
                       (len(stream), target))
    return stream


def decode_full_stream(raw):
    """Decode the *whole* ARM9 stream into (low_code, body).

    The boot stub decompresses one continuous stream: the upper part lands at
    0x02004000..0x0206F26C (low code) and the rest at 0x0206F26C.. (the body
    already exposed as ArmImage.data).  Replacing only the body and leaving a
    padding gap breaks the decoder's flag alignment at the join.
    """
    packed, out_size = struct.unpack_from('<II', raw, len(raw) - 8)
    src_start = len(raw) - (packed & 0xFFFFFF)
    dst_top = len(raw) + out_size
    out = bytearray(dst_top + 0x4000)
    p, w, flags, bits = len(raw) - ARM9_FOOTER_SIZE, dst_top, 0, 0
    while p > src_start and w > 0:
        if bits <= 0:
            flags = raw[p - 1]; p -= 1; bits = 8
        bits -= 1
        if flags & 0x80:
            b1 = raw[p - 1]; p -= 1
            b2 = raw[p - 1]; p -= 1
            off = (((b1 << 8) | b2) & 0x0FFF) + 3
            count = (b1 >> 4) + 3
            for _ in range(count):
                w -= 1
                if w <= 0:
                    break
                out[w] = out[w + off]
        else:
            w -= 1
            if w <= 0:
                break
            out[w] = raw[p - 1]; p -= 1
        flags = (flags << 1) & 0xFF
    if w != src_start:
        raise ArmError('full ARM9 decode ended at %X, expected %X' %
                       (w, src_start))
    low_end = ARM9_BODY_BASE - ARM9_BASE
    return bytes(out[src_start:low_end]), bytes(out[low_end:dst_top])


# ------------------------------------------------------------------ images
class ArmImage:
    """Readable/editable representation of one ARM binary.

    For ARM9, ``data`` is the decompressed body (base 0x0206F26C) and ``stub``
    is the first 0x4000 bytes.  For ARM7, ``data`` is the whole raw binary.
    """

    def __init__(self, name, path, stub, data, base, footer=None, low=b''):
        self.name = name
        self.path = path
        self.stub = bytearray(stub)
        self.low = bytearray(low)              # decoded low RAM code (ARM9)
        self.data = bytearray(data)            # editable bytes
        self.original = bytes(data)
        self.base = base
        self.footer = footer                   # ARM9 only: dict with packed/raw sizes
        self.entry = None

    def dirty(self):
        return bytes(self.data) != self.original

    def read_u8(self, off):
        return self.data[off]

    def write_u8(self, off, value):
        self.data[off] = value & 0xFF

    def write_bytes(self, off, values):
        for i, b in enumerate(values):
            self.data[off + i] = b & 0xFF
        return len(values)

    def save(self, path=None):
        path = path or self.path
        if self.name == 'arm7':
            open(path, 'wb').write(bytes(self.data))
            return len(self.data)
        if self.name != 'arm9':
            raise ArmError('unknown image %s' % self.name)
        # The boot stub decodes ONE continuous stream into low RAM code and
        # then the body.  Recompressing only the body leaves a padding gap that
        # shifts the decoder's flag alignment at the join, and shortening the
        # stream makes later tokens decode into the stack.  The safe method is
        # to recompress the whole decoded image at the exact original length,
        # with the footer untouched.
        orig_stream_end = self.footer['footer_end'] - ARM9_FOOTER_SIZE
        slot = orig_stream_end - self.footer['stream_start']
        if self.footer['stream_start'] < ARM9_STUB:
            raise ArmError('this ARM9 binary has an unexpected layout; refusing to rewrite it')
        if not self.low:
            raise ArmError('no decoded low RAM code; load() must use decode_full_stream()')
        blob = bytes(self.low) + bytes(self.data)
        stream = lzss_compress_exact(blob, slot)
        out = bytearray(self.stub)
        out += b'\xFF' * (self.footer['stream_start'] - ARM9_STUB)
        out += stream
        out += b'\xFF' * ARM9_GAP
        out += struct.pack('<II', self.footer['packed'], len(self.data))
        assert len(out) == self.footer['file_size'], (len(out), self.footer['file_size'])
        open(path, 'wb').write(bytes(out))
        return len(out)


def load(work):
    """Read both ARM binaries from an unpacked work folder."""
    images = {}
    p9 = os.path.join(work, '_arm9.bin')
    if os.path.isfile(p9):
        raw = open(p9, 'rb').read()
        if len(raw) < ARM9_STUB + FOOTER_LEN + ARM9_FOOTER_SIZE:
            raise ArmError('_arm9.bin is too small')
        footer_end = len(raw)
        packed, out_size = struct.unpack_from('<II', raw, footer_end - FOOTER_LEN)
        comp_size = packed & 0x00FFFFFF
        stream_start = footer_end - comp_size
        low, body = decode_full_stream(raw)
        info = dict(footer_end=footer_end, stream_start=stream_start,
                    file_size=len(raw), packed=packed, out_size=out_size,
                    decoded_end_ptr=stream_start, comp_start=stream_start,
                    passthrough=raw[ARM9_STUB:stream_start])
        img = ArmImage('arm9', p9, raw[:ARM9_STUB], body, ARM9_BODY_BASE, info, low)
        img.entry = ARM9_BODY_BASE
        images['arm9'] = img
    p7 = os.path.join(work, '_arm7.bin')
    if os.path.isfile(p7):
        raw = open(p7, 'rb').read()
        img = ArmImage('arm7', p7, b'', raw, ARM7_BASE)
        img.entry = ARM7_BASE
        images['arm7'] = img
    return images


# ------------------------------------------------------------------ disassembly
def _labels(image):
    """Collect branch targets and literal-pool addresses as labels."""
    data = bytes(image.data)
    base = image.base
    labels = {base + image.entry: 'entry'} if image.entry is not None else {}
    if capstone is None:
        return labels
    md = capstone.Cs(capstone.CS_ARCH_ARM, capstone.CS_MODE_ARM)
    md.skipdata = True
    for ins in md.disasm(data, base):
        if ins.mnemonic.startswith('b') and ins.op_str.startswith('#'):
            try:
                addr = int(ins.op_str[1:], 16)
                if base <= addr < base + len(data):
                    labels.setdefault(addr, 'loc_%X' % addr)
            except ValueError:
                pass
    return labels


def disassemble(image, max_lines=None):
    """A labelled ARM listing.  Data pools are shown as .word rows."""
    if capstone is None:
        raise ArmError('capstone is required for disassembly (pip install capstone)')
    md = capstone.Cs(capstone.CS_ARCH_ARM, capstone.CS_MODE_ARM)
    md.skipdata = True
    md.detail = True
    labels = _labels(image)
    data = bytes(image.data)
    base = image.base
    lines = ['; %s: %d bytes at 0x%08X' % (image.name, len(data), base)]
    if image.footer:
        lines.append('; stream 0x%X..0x%X, footer at ROM 0x%X, decompressed %d bytes' %
                     (image.footer['stream_start'],
                      image.footer['footer_end'] - ARM9_FOOTER_SIZE,
                      image.footer['footer_end'] - FOOTER_LEN, len(data)))
    lines.append('')
    count = 0
    for ins in md.disasm(data, base):
        addr = ins.address
        if addr in labels:
            lines.append('')
            lines.append('%08X  <%s>:' % (addr, labels[addr]))
        off = addr - base
        raw = data[off:off + 4]
        lines.append('%08X  %s %-8s %s' % (addr, raw[::-1].hex(), ins.mnemonic, ins.op_str))
        count += 1
        if max_lines and count >= max_lines:
            lines.append('; ... truncated ...')
            break
    return '\n'.join(lines)


# ---------------------------------------------------------------- level table
# The game keeps its level list as 24 fixed 48-byte records in the ARM9 image.
# Record 0 is the level a new game starts on; each record starts with a pointer
# to a NUL-terminated "/levels/<folder>" path.  Reordering the records changes
# campaign order (the NitroFS directory order is NOT used for this).
LEVEL_TABLE_OFF = 0x4E2D0
LEVEL_STRIDE = 0x30
LEVEL_COUNT = 24


def read_level_order(image):
    """Folder names from the ARM9 level table, in game order.

    The retail ROM has 24 records, but repacked ROMs can have appended ones.
    Read until the pointer stops being a valid "/levels/" path instead of
    assuming LEVEL_COUNT.
    """
    out = []
    for i in range(64):
        off = LEVEL_TABLE_OFF + LEVEL_STRIDE * i
        if off + LEVEL_STRIDE > len(image.data):
            break
        ptr = struct.unpack_from('<I', image.data, off)[0]
        so = ptr - image.base
        if not (0 <= so < len(image.data)):
            break
        end = image.data.find(b'\x00', so)
        if end < 0:
            break
        path = bytes(image.data[so:end]).decode('latin-1')
        name = re.sub(r'^.*/levels/', '', path, flags=re.I)
        if not name:
            break
        out.append(name)
    return out


def apply_level_order(image, order):
    """Rewrite the 48-byte level records into `order` (in place)."""
    current = read_level_order(image)
    if len(order) != len(current) or set(order) != set(current):
        raise ArmError('the new order must list every level exactly once')
    recs = {n: bytes(image.data[LEVEL_TABLE_OFF + LEVEL_STRIDE * i:
                               LEVEL_TABLE_OFF + LEVEL_STRIDE * (i + 1)])
            for i, n in enumerate(current)}
    blob = b''.join(recs[n] for n in order)
    image.data[LEVEL_TABLE_OFF:LEVEL_TABLE_OFF + len(blob)] = blob
    return image


# ------------------------------------------------------------------ repack
def repack_with_arm(rom, work, out, log=print, level_order=None):
    """Repack a ROM after ARM edits: patch the ARM binaries in the ROM image."""
    from nds_repack import crc16, repack as nds_repack

    images = load(work)
    if level_order and 'arm9' in images:
        apply_level_order(images['arm9'], level_order)
        log('reordered the ARM9 level table')
    # First let the normal repacker rebuild the filesystem, then patch ARM bytes
    # into that output (ARM binaries are not part of the FAT).
    nds_repack(rom, work, out, log=lambda *a: None)
    data = bytearray(open(out, 'rb').read())
    d = open(rom, 'rb').read()
    for name, img in images.items():
        # The ARM binaries are not part of the FAT, so nds_repack never copies
        # them.  Always write the work folder's version, changed or not.
        new = bytes(img.data) if name == 'arm7' else _build_arm9(img)
        off, _entry, _ram, size = struct.unpack_from(
            '<IIII', d, 0x20 if name == 'arm9' else 0x30)
        if len(new) > size:
            raise ArmError('%s grew (%d > %d); repack cannot extend it' %
                           (name, len(new), size))
        if data[off:off + size] == new + b'\xFF' * (size - len(new)):
            continue
        data[off:off + len(new)] = new
        data[off + len(new):off + size] = b'\xFF' * (size - len(new))
        log('patched %s at ROM 0x%X (%d bytes)' % (name, off, len(new)))
    struct.pack_into('<H', data, 0x15E, crc16(bytes(data[:0x15E])))
    open(out, 'wb').write(bytes(data))
    log('ARM-aware repack written to %s' % out)


def _build_arm9(img):
    """Rebuild an ARM9 binary of the original size from an edited image."""
    tmp = img.path + '.tmp'
    try:
        img.save(tmp)
        return open(tmp, 'rb').read()
    finally:
        if os.path.isfile(tmp):
            os.remove(tmp)


def rom_info(rom):
    d = open(rom, 'rb').read(0x200)
    out = {}
    for name, off in (('arm9', 0x20), ('arm7', 0x30)):
        o, e, ram, size = struct.unpack_from('<IIII', d, off)
        out[name] = dict(rom_offset=o, entry=e, ram=ram, size=size)
    return out


def main():
    if len(sys.argv) < 3:
        print(__doc__)
        return 1
    cmd, work = sys.argv[1], sys.argv[2]
    images = load(work)
    if cmd == 'info':
        for n, img in images.items():
            print('%s: %d readable bytes at 0x%08X%s' %
                  (n, len(img.data), img.base, ' (dirty)' if img.dirty() else ''))
    elif cmd == 'test':
        img = images.get('arm9')
        if not img:
            print('no arm9 image')
            return 1
        stream = lzss_compress(bytes(img.original))
        footer_end = img.footer['footer_end']
        buf = bytearray(footer_end)
        buf[footer_end - ARM9_FOOTER_SIZE - len(stream):
            footer_end - ARM9_FOOTER_SIZE] = stream
        body, left, _p = lzss_decompress(
            buf, footer_end - ARM9_FOOTER_SIZE - len(stream),
            footer_end, len(img.original))
        print('LZSS round-trip:', 'OK' if not left and body == bytes(img.original)
              else 'FAILED (%d bytes left)' % left)
        print('compressed %d -> %d bytes' % (len(img.original), len(stream)))
    elif cmd == 'dis':
        which = sys.argv[3] if len(sys.argv) > 3 else 'arm9'
        img = images[which]
        text = disassemble(img)
        if len(sys.argv) > 4:
            open(sys.argv[4], 'w', encoding='utf-8').write(text)
            print('wrote', sys.argv[4])
        else:
            print(text[:4000])
    else:
        print(__doc__)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
