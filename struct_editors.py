#!/usr/bin/env python3
"""Structured models for Templates.CRT and Script.NSLBC.

The GUI's Data tab shows raw summaries, a hex view and a flat list of decoded
fields.  This module adds a *hierarchical* view with typed, checked edits:

  * CrtDoc     - object/AI template tables, AI model names, hint panel text
  * NslbcDoc   - callback blocks, their bytecode instructions and the strings

Both models keep every edit byte-for-byte in place (the one exception is a
hint message that is longer than its slot: it is appended at EOF and the
hint's pointer is redirected, exactly like hint_text.write_hint).  No section
is reordered and no file size changes without an explicit append.

`CrtDoc.entries()` / `NslbcDoc.entries()` return lists of dicts:

    {'gid': 'obj', 'index': 0, 'title': '...', 'fields': [field, ...]}

A field is a dict with `key`, `label`, `value` (display string), `kind`,
`editable`, `off` and `hint`.  `apply(entry, changes)` takes {key: new_text}
and returns the complete new file bytes, or raises ValueError on bad input.
"""
import os
import re
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import hint_text
import nslbc_dis
import nslbc_lib
from sound import java31

ZERO = 0xffffffff

# ---------------------------------------------------------------- utilities
def _hex(v):
    return '0x%08X' % (v & 0xffffffff)


def _u32(data, off):
    return struct.unpack_from('<I', data, off)[0]


def _parse_hash(text, names=None):
    """Accept a hex word or a name (java31 of its uppercase form)."""
    s = str(text).strip()
    if not s:
        raise ValueError('enter a hash or a name')
    if names and s in names:
        return names[s] & 0xffffffff
    try:
        return int(s, 16 if s.lower().startswith('0x') else 0) & 0xffffffff
    except ValueError:
        pass
    # A name typed by hand: the game hashes its uppercase form.
    if re.fullmatch(r'[A-Za-z0-9_ .-]+', s):
        return java31(s)
    raise ValueError('enter a 32-bit hex value (0x........) or a name')


def _parse_int(text):
    s = str(text).strip()
    try:
        v = int(s, 0)
    except ValueError:
        raise ValueError('enter a decimal number or 0x... hex')
    if not -0x80000000 <= v < 0x100000000:
        raise ValueError('value out of 32-bit range')
    return v & 0xffffffff


def _field(key, label, value, kind, off, hint='', editable=False,
           maxlen=None, annot=None):
    return dict(key=key, label=label, value=str(value), kind=kind, off=off,
                hint=hint, editable=editable, maxlen=maxlen,
                annotation=annot or '')


def _latin1(text, what):
    try:
        blob = str(text).encode('latin-1')
    except UnicodeEncodeError:
        raise ValueError('%s can only use latin-1 characters' % what)
    if any(b < 0x20 or b == 0x7f for b in blob):
        raise ValueError('%s cannot contain control characters' % what)
    return blob


def _lvl_names(lvl_path):
    """(AI NEO AGENT names, all quoted names) from Global.LVL."""
    try:
        text = open(lvl_path, 'rb').read().decode('latin-1')
    except OSError:
        return (), ()
    parts = re.split(r'(BEGIN "[^"]+")', text)
    cur, body = None, {}
    for part in parts:
        if part.startswith('BEGIN'):
            cur = part[7:-1]
            continue
        if cur is not None:
            body.setdefault(cur, []).append(part)
    ai = re.findall(r'"([^"]+)"', ''.join(body.get('AI NEO AGENT', [])))
    all_names = [nm for chunk in body.values()
                 for nm in re.findall(r'"([^"]+)"', ''.join(chunk))]
    return ai, all_names


# ====================================================================== CRT
class CrtDoc:
    """Structured view of Templates.CRT (the one in the ROM root)."""

    OBJ_TABLE = 0x6c0          # 74 object templates, 16 bytes each
    AI_TABLE = 0xb60           # 95 AI templates, 16 bytes each
    AI_RECORDS = 0x4148        # 95 records, 44 bytes each
    MODEL_BASE = 0x90b5        # 95 NUL-separated character-model names

    def __init__(self, path, data=None):
        self.path = path
        self.data = bytes(data) if data is not None else open(path, 'rb').read()
        self.work = os.path.dirname(os.path.abspath(path))
        self.lvl = os.path.join(self.work, 'Global.LVL')
        self.objects = []
        self.ai = []
        self.models = []
        self.hints = []
        self._parse()

    # ---------------------------------------------------------------- parse
    def _table(self, off, kind):
        out = []
        while off + 16 <= len(self.data) and _u32(self.data, off + 4) == kind:
            h, k, flags, index = struct.unpack_from('<IIII', self.data, off)
            out.append(dict(off=off, hash=h, kind=k, flags=flags, index=index))
            off += 16
        return out

    def _object_names(self):
        # 0x8C74 is the start of the main string block (and the base the hint
        # pointer table is relative to).  Searching for "Barrel" instead is
        # fragile: renaming the first template would move the anchor.
        base = hint_text.HINT_PTR_BASE
        if base >= len(self.data):
            m = re.search(rb'Barrel\x00', self.data)
            base = m.start() if m else len(self.data)
        return [(base + x.start(), x.group()[:-1].decode('latin-1'))
                for x in re.finditer(rb'[ -~]{3,}\x00', self.data[base:])]

    def _parse(self):
        data = self.data
        objs = self._table(self.OBJ_TABLE, 9)
        ais = self._table(self.AI_TABLE, 11)
        names = self._object_names()
        lvl_ai, lvl_all = _lvl_names(self.lvl)
        ai_by_hash = {}
        for nm in list(lvl_all) + [n for _o, n in names]:
            ai_by_hash.setdefault(java31(nm), nm)
        obj_names = [names[i][1] if i < len(names) else 'object %d' % i
                     for i in range(len(objs))]
        ai_names = []
        for i, ent in enumerate(ais):
            ai_names.append(ai_by_hash.get(ent['hash']) or
                            (lvl_ai[i] if i < len(lvl_ai) else 'AI template %d' % i))

        for i, ent in enumerate(objs):
            off = ent['off']
            nm = obj_names[i] if i < len(obj_names) else (
                names[i][1] if i < len(names) else 'object %d' % i)
            n_off = names[i][0] if i < len(names) else None
            fields = [
                _field('name', 'Template name', nm, 'text_exact', n_off,
                       'Display/debug name. Must fit the original byte slot. This does NOT '
                       'change the hash; edit the hash field separately to redirect the template.',
                       True, maxlen=len(nm) if n_off is not None else 0),
                _field('hash', 'Template hash', _hex(ent['hash']), 'hash', off,
                       'java31 of the UPPERCASE name. Objects.LP stores this as w1.', True),
                _field('flags', 'Flags', _hex(ent['flags']), 'u32ro', off + 8,
                       'Unknown flags word; shown read-only.'),
                _field('index', 'Resource index', ent['index'], 'u32ro', off + 12,
                       'Index into the level resource list; shown read-only.'),
                _field('offset', 'Offset', _hex(off), 'ro', off,
                       'Absolute byte offset of this 16-byte entry.'),
            ]
            self.objects.append(dict(gid='obj', index=i, title='%02d  %s' % (i + 1, nm),
                                     fields=fields, hash_off=off, name_off=n_off,
                                     maxlen=len(nm) if n_off is not None else 0))

        for i, ent in enumerate(ais):
            off = ent['off']
            nm = ai_names[i] if i < len(ai_names) else 'AI template %d' % i
            fields = [
                _field('name', 'Template name', nm, 'ro', off,
                       'Resolved from Global.LVL / the CRT strings by hash. Edit the '
                       'name in Global.LVL, then set the hash here to java31(name).'),
                _field('hash', 'Template hash', _hex(ent['hash']), 'hash', off,
                       'The w1 hash in flags-8 (AI) placement records.', True),
                _field('flags', 'Flags', _hex(ent['flags']), 'u32ro', off + 8,
                       'Unknown flags word; shown read-only.'),
                _field('index', 'Resource index', ent['index'], 'u32ro', off + 12,
                       'Shown read-only.'),
            ]
            rec = self.AI_RECORDS + 44 * i
            if rec + 44 <= len(data):
                for key, label, roff in (('kind', 'Kind hash', 0),
                                         ('anim', 'Animation hash', 8),
                                         ('class', 'Behaviour class', 0x0c),
                                         ('weapon', 'Weapon hash', 0x14)):
                    v = _u32(data, rec + roff)
                    annot = nslbc_dis.HASHNAMES.get(v, '')
                    fields.append(_field(key, label, _hex(v) + ('  ' + annot if annot else ''),
                                         'ro', rec + roff,
                                         'Behaviour/animation data of the AI template; shown read-only.'))
            fields.append(_field('offset', 'Offset', _hex(off), 'ro', off,
                                 'Absolute byte offset of this 16-byte entry.'))
            self.ai.append(dict(gid='ai', index=i, title='%02d  %s' % (i + 1, nm),
                                fields=fields, hash_off=off))

        # 95 parallel model-name slots at 0x90B5.
        p = self.MODEL_BASE
        for i in range(95):
            e = data.find(b'\x00', p)
            if e < 0 or e >= len(data):
                break
            name = data[p:e].decode('latin-1')
            slot = e + 1 - p
            nm = ai_names[i] if i < len(ai_names) else 'AI template %d' % i
            self.models.append(dict(gid='model', index=i, title='%02d  %s' % (i + 1, name or '(empty)'),
                                    fields=[
                                        _field('name', 'Character model', name, 'text_slot', p,
                                               'Model name for this AI template (e.g. GFT1). '
                                               'Up to %d characters; the NUL slot is preserved.' % (slot - 1),
                                               True, maxlen=slot - 1),
                                        _field('template', 'Template', nm, 'ro', self.AI_TABLE + 16 * i,
                                               'The AI template that uses this model.'),
                                        _field('offset', 'Offset', _hex(p), 'ro', p,
                                               'Absolute byte offset of the model name.'),
                                    ], model_off=p, slot=slot))

        for i, (off, text) in enumerate(hint_text.hint_strings(data)):
            cap = hint_text.hint_capacity(data, i + 1)
            self.hints.append(dict(gid='hint', index=i,
                                   title='%02d  %s' % (i + 1, text[:42]),
                                   fields=[
                                       _field('text', 'Hint message', text, 'hint', off,
                                              'Help Hint Panel text. Fits in place up to %d chars; '
                                              'a longer message is appended safely at EOF.' % cap,
                                              True, maxlen=cap),
                                       _field('number', 'Hint number', i + 1, 'ro',
                                              hint_text.HINT_PTR_TABLE + 8 * i,
                                              'STR_HINT%d uses pointer entry %d.' % (i + 1, i)),
                                       _field('offset', 'Text offset', _hex(off), 'ro', off,
                                              'Absolute byte offset of the current message.'),
                                   ], number=i + 1))

    def entries(self):
        return [('Object templates (%d)' % len(self.objects), self.objects),
                ('AI templates (%d)' % len(self.ai), self.ai),
                ('AI character models (%d)' % len(self.models), self.models),
                ('Help Hint Panel text (%d)' % len(self.hints), self.hints)]

    # ---------------------------------------------------------------- apply
    def apply(self, entry, changes):
        """Return new bytes with the changed fields applied."""
        data = bytearray(self.data)
        gid = entry['gid']
        for key, text in changes.items():
            if gid == 'obj':
                if key == 'name':
                    blob = _latin1(text, 'name')
                    if len(blob) != entry['maxlen']:
                        raise ValueError('the name must be exactly %d byte(s)'
                                         % entry['maxlen'])
                    off = entry['name_off']
                    if off is None:
                        raise ValueError('no name slot found for this template')
                    data[off:off + len(blob)] = blob
                elif key == 'hash':
                    struct.pack_into('<I', data, entry['hash_off'], _parse_hash(text))
                else:
                    raise ValueError('field %r cannot be edited' % key)
            elif gid == 'ai':
                if key == 'hash':
                    struct.pack_into('<I', data, entry['hash_off'], _parse_hash(text))
                else:
                    raise ValueError('field %r cannot be edited' % key)
            elif gid == 'model':
                if key == 'name':
                    blob = _latin1(text, 'model name')
                    if len(blob) > entry['slot'] - 1:
                        raise ValueError('model name is too long (max %d characters)'
                                         % (entry['slot'] - 1))
                    off = entry['model_off']
                    data[off:off + entry['slot']] = blob + b'\x00' * (entry['slot'] - len(blob))
                else:
                    raise ValueError('field %r cannot be edited' % key)
            elif gid == 'hint':
                if key == 'text':
                    new, _appended = hint_text.write_hint(bytes(data), entry['number'], text)
                    data = bytearray(new)
                else:
                    raise ValueError('field %r cannot be edited' % key)
            else:
                raise ValueError('unknown group %r' % gid)
        return bytes(data)


# ==================================================================== NSLBC
class NslbcDoc:
    """Structured view of a level's Script.NSLBC."""

    def __init__(self, path, data=None, work=None):
        self.path = path
        self.data = bytes(data) if data is not None else open(path, 'rb').read()
        self.work = work or os.path.abspath(os.path.join(
            os.path.dirname(os.path.abspath(path)), '..', '..'))
        self.lvl = os.path.basename(os.path.dirname(os.path.abspath(path)))
        self.parsed = nslbc_lib.parse(self.data)
        self.names = nslbc_dis.load_names(self.work, self.lvl)
        self.strmap = {o - self.parsed['s']['str']: s for o, s in self.parsed['strs']}
        self.blocks = []
        self.strings = []
        self._parse()

    # ---------------------------------------------------------------- parse
    def _name(self, h):
        v = self.names.get(h)
        return v if v else _hex(h)

    @staticmethod
    def _op_kind(op, i, n):
        """Return (label, kind) for operand i of opcode op."""
        if op == 0:
            return ('string offset %d' % (i + 1), 'strro')
        if op == 1:
            return (('action', 'target')[i], 'hash')
        if op == 2:
            return ('action on owner', 'hash')
        if op == 3:
            return (('property', 'value')[i], 'hash' if i == 0 else 'u32')
        if op == 4:
            return (('callback', 'target', 'delay ms')[i],
                    'hash' if i < 2 else 'u32')
        if op == 5:
            return (('action', 'delay ms')[i], 'hash' if i == 0 else 'u32')
        if op == 6:
            return ('state action', 'hash')
        if op == 7:
            return (('action', 'delay ms')[i], 'hash' if i == 0 else 'u32')
        if op == 0x10000:
            return ('config word', 'u32')
        if op == 0x10001:
            return ('apply (0/1)', 'u32')
        if op == 0x10002:
            return ('fog param %d' % (i + 1), 'u32')
        if op == 0x10003:
            return ('fog colour (R G B, 5-bit)', 'fogcol')
        if op == 0x20000:
            return ('string offset' if i == 0 else 'value', 'strro' if i == 0 else 'u32')
        if op in (0x20001, 0x20002, 0x20004, 0x20007, 0x20008, 0x20009):
            return ('event / sound hash', 'hash')
        if op == 0x30000:
            return ('flag (0/1)', 'u32')
        return ('operand %d' % (i + 1), 'u32')

    def _parse(self):
        s = self.parsed['s']
        code = self.parsed['code']
        for ci, (ch, off, ln, fl) in enumerate(self.parsed['C']):
            instrs = []
            if ln % 4 == 0 and off + ln <= len(code):
                w = struct.unpack_from('<%dI' % (ln // 4), code, off)
                i = 0
                while i < len(w):
                    op = w[i]
                    n = nslbc_dis.ARITY.get(op)
                    if n is None or i + 1 + n > len(w):
                        break
                    args = w[i + 1:i + 1 + n]
                    opname = nslbc_dis.OPNAME.get(op, 'OP%04x' % op)
                    pieces = []
                    fields = []
                    for j, a in enumerate(args):
                        label, kind = self._op_kind(op, j, n)
                        off_abs = s['code'] + off + 4 * (i + 1 + j)
                        if kind == 'hash':
                            annot = self._name(a)
                            val = annot if not annot.startswith('0x') else _hex(a)
                        elif kind == 'strro':
                            annot = self.strmap.get(a, '')
                            val = 'STR"%s"' % annot if annot else _hex(a)
                        elif kind == 'fogcol':
                            annot = '%d %d %d' % ((a >> 16) & 31, (a >> 8) & 31, a & 31)
                            val = annot
                        else:
                            annot = ''
                            val = str(a)
                        pieces.append(val)
                        fields.append(_field('arg%d' % j, label, val, kind, off_abs,
                                             'u32 operand at 0x%X.' % off_abs,
                                             editable=kind in ('hash', 'u32', 'fogcol'),
                                             annot=annot))
                    title = '%04X  %-8s %s' % (off + 4 * i, opname, ', '.join(pieces))
                    instrs.append(dict(gid='ins', index=len(instrs), title=title,
                                       block=ci, pc=off + 4 * i, op=op, opname=opname,
                                       fields=[
                                           _field('opcode', 'Opcode', '%s (0x%X)' % (opname, op),
                                                  'ro', s['code'] + off + 4 * i,
                                                  'Instruction opcode; shown read-only.'),
                                       ] + fields))
                    i += 1 + n
            cb_name = self._name(ch)
            self.blocks.append(dict(gid='block', index=ci,
                                    title='C#%-3d %s' % (ci, cb_name),
                                    fields=[
                                        _field('callback', 'Callback', cb_name, 'hash',
                                               s['c'] + 16 * ci,
                                               'Callback name (java31 of the uppercase name) or a '
                                               'hex hash. Only known callbacks are dispatched by the game.',
                                               True),
                                        _field('offset', 'Code offset', off, 'u32ro',
                                               s['c'] + 16 * ci + 4,
                                               'Start of this block in the bytecode; do not change.'),
                                        _field('length', 'Code length', ln, 'u32ro',
                                               s['c'] + 16 * ci + 8,
                                               'Length of this block in bytes; do not change.'),
                                        _field('flag', 'Flags', fl, 'u32ro',
                                               s['c'] + 16 * ci + 12,
                                               'Shown read-only.'),
                                    ], hash_off=s['c'] + 16 * ci, instructions=instrs))

        for j, (o, text) in enumerate(self.parsed['strs']):
            self.strings.append(dict(gid='str', index=j,
                                     title='%04X  %s' % (o - s['str'], text[:48]),
                                     fields=[
                                         _field('text', 'String', text, 'text_exact', o,
                                                'Debug/message text. Must use exactly the original '
                                                'byte length; offsets are referenced by opcodes.',
                                                True, maxlen=len(text.encode('latin-1'))),
                                         _field('offset', 'File offset', _hex(o), 'ro', o,
                                                'Absolute byte offset of this string.'),
                                     ], str_off=o, maxlen=len(text.encode('latin-1'))))

    def entries(self):
        out = [('Callback blocks (C)', self.blocks)]
        # Instructions are children of their block, not a separate top group.
        out.append(('Strings (%d)' % len(self.strings), self.strings))
        return out

    def children(self, entry):
        return entry.get('instructions', [])

    # ---------------------------------------------------------------- apply
    def apply(self, entry, changes):
        data = bytearray(self.data)
        gid = entry['gid']
        for key, text in changes.items():
            if gid == 'block':
                if key == 'callback':
                    struct.pack_into('<I', data, entry['hash_off'], _parse_hash(text, self.names))
                else:
                    raise ValueError('field %r cannot be edited' % key)
            elif gid == 'ins':
                fld = next((f for f in entry['fields'] if f['key'] == key), None)
                if fld is None or key == 'opcode':
                    raise ValueError('field %r cannot be edited' % key)
                off = fld['off']
                if fld['kind'] == 'hash':
                    v = _parse_hash(text, self.names)
                elif fld['kind'] == 'fogcol':
                    s = str(text).strip()
                    if s.lower().startswith('0x'):
                        v = _parse_int(s)
                        if (v >> 24) != 0x1f:
                            raise ValueError('fog colour must be 0x1FRRGGBB')
                    else:
                        parts = s.replace(',', ' ').split()
                        if len(parts) != 3:
                            raise ValueError('enter the colour as: R G B  (each 0..31)')
                        vals = [_parse_int(x) for x in parts]
                        if any(x > 31 for x in vals):
                            raise ValueError('each fog channel must be 0..31')
                        v = (0x1f << 24) | (vals[0] << 16) | (vals[1] << 8) | vals[2]
                elif fld['kind'] == 'u32':
                    v = _parse_int(text)
                else:
                    raise ValueError('field %r cannot be edited' % key)
                struct.pack_into('<I', data, off, v)
            elif gid == 'str':
                if key == 'text':
                    blob = _latin1(text, 'string')
                    if len(blob) != entry['maxlen']:
                        raise ValueError('exactly %d byte(s) required (got %d)'
                                         % (entry['maxlen'], len(blob)))
                    off = entry['str_off']
                    data[off:off + len(blob)] = blob
                else:
                    raise ValueError('field %r cannot be edited' % key)
            else:
                raise ValueError('unknown group %r' % gid)
        if len(data) != len(self.data):
            raise ValueError('edits would change the file size')
        return bytes(data)
