#!/usr/bin/env python3
"""Create a bare level folder and populate it from OBJ files.

A new level folder starts with only the four files the game needs to accept a
level: CodeStrings.CHR, Objects.LP, Global.ROO and room_textures.nsbtx.  The
Simple-mode controls then turn an OBJ into a .nsbmd and a .cvhm, and keep
Global.ROO in sync so the collision has a room box to run in.
"""
import os
import shutil
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import collision
import nitro
import nitro_append
import nitro_write

BLANK_FILES = ('CodeStrings.CHR', 'Objects.LP', 'Global.ROO',
               'room_textures.nsbtx', 'Script.NSLBC')
PLACEHOLDER_ROOM = 'ROOM01'


class NewLevelError(Exception):
    pass


def blank_chr(names=('DM',)):
    """A minimal CodeStrings.CHR with at least one name.

    A zero-name file works in DeSmuME but makes the game fail to load the
    level in melonds / on hardware - the engine indexes name 0 at boot.
    """
    names = list(names) or ['DM']
    blob = b''.join(n.encode('latin-1') + b'\x00' for n in names)
    offs, p = [], 0
    for n in names:
        offs.append(p)
        p += len(n) + 1
    return (struct.pack('<HHHHI', 1, len(names), len(blob), 0xCCCC, 0) +
            struct.pack('<%dI' % len(offs), *offs) + blob)


def blank_lp():
    """Header-only Objects.LP: version 6, no reserved ids, no records."""
    return struct.pack('<HHI', 6, 0, 0)


def _box_raw(bmin, bmax):
    return struct.pack('<6i',
                       collision._roo_fixed(bmin[0]), collision._roo_fixed(bmin[1]),
                       collision._roo_fixed(bmin[2]), collision._roo_fixed_hi(bmax[0]),
                       collision._roo_fixed_hi(bmax[1]), collision._roo_fixed_hi(bmax[2]))


def build_roo(rooms):
    """Build a version-4 Global.ROO from [(name, bmin, bmax, doors)]."""
    n = len(rooms)
    if not 1 <= n < 256:
        raise NewLevelError('a Global.ROO needs 1..255 rooms')
    out = bytearray(struct.pack('<HHHH', 4, n, 0, 0))
    out += _box_raw(rooms[0][1], rooms[0][2])
    names = bytearray()
    offs = []
    for name, bmin, bmax, doors in rooms:
        enc = (name or 'ROOM').encode('latin-1')[:15] + b'\x00'
        offs.append(len(names))
        names += enc
    for i, (name, bmin, bmax, doors) in enumerate(rooms):
        out += struct.pack('<II', (int(doors) << 24) | offs[i], 0)
        if i < n - 1:
            out += _box_raw(rooms[i + 1][1], rooms[i + 1][2])
    out += names
    return bytes(out)


def blank_roo():
    """A valid one-room Global.ROO, matching the shop levels' header layout."""
    b = (-8.0, -8.0, -8.0)
    return build_roo([(PLACEHOLDER_ROOM, b, (8.0, 8.0, 8.0), 0)])


def blank_nsbtx(levels_dir):
    """An empty BTX0/TEX0 bank, built from a real level's TEX0 header."""
    source = None
    for root, _ds, fs in os.walk(levels_dir):
        for f in fs:
            if f.lower() == 'room_textures.nsbtx':
                source = os.path.join(root, f)
                break
        if source:
            break
    if not source:
        raise NewLevelError('no room_textures.nsbtx found to use as a TEX0 template')
    data = open(source, 'rb').read()
    t = nitro.NSBTX(data)
    if t.tex is None:
        raise NewLevelError('the template .nsbtx has no TEX0 block')
    o = next((struct.unpack_from('<I', data, 0x10 + 4 * i)[0]
              for i in range(struct.unpack_from('<H', data, 0x0E)[0])
              if data[struct.unpack_from('<I', data, 0x10 + 4 * i)[0]:][:4] == b'TEX0'), None)
    if o is None:
        raise NewLevelError('could not locate the template TEX0 block')
    specs, pal_specs, header, total, _b = nitro_append._parse_tex0(data, o)
    del specs, pal_specs
    new_tex0 = nitro_append._tex0_from_specs(([], []), header)
    return nitro_append.replace_tex0(data, new_tex0, o, total)


def create_level(work, name, log=print):
    """Create <work>/Levels/<name> with just the four blank files."""
    folder = os.path.join(work, 'Levels', name)
    if os.path.exists(folder):
        raise NewLevelError('%s already exists' % name)
    if not name or '/' in name or '\\' in name or name in ('.', '..'):
        raise NewLevelError('invalid level folder name %r' % name)
    os.makedirs(folder)
    # The engine also needs a level script file; an empty CHR alone fails on
    # melonds/hardware.  Copy the smallest real script from the work folder.
    script = None
    for root, _ds, fs in os.walk(os.path.join(work, 'Levels')):
        if 'Script.NSLBC' in fs:
            cand = os.path.join(root, 'Script.NSLBC')
            if script is None or os.path.getsize(cand) < os.path.getsize(script):
                script = cand
    if script is None:
        raise NewLevelError('no Script.NSLBC found in the work folder')
    files = {
        'CodeStrings.CHR': blank_chr(),
        'Objects.LP': blank_lp(),
        'Global.ROO': blank_roo(),
        'room_textures.nsbtx': blank_nsbtx(os.path.join(work, 'Levels')),
        'Script.NSLBC': open(script, 'rb').read(),
    }
    for fn, data in files.items():
        with open(os.path.join(folder, fn), 'wb') as f:
            f.write(data)
    log('created %s with %s' % (name, ', '.join(sorted(files))))
    return folder


def read_roo_rooms(roo_path):
    """Return a room list [(name, bmin, bmax, doors)] from a Global.ROO."""
    r = collision.Roo(open(roo_path, 'rb').read(), roo_path)
    return [(rm['name'], tuple(rm['box'][:3]), tuple(rm['box'][3:]),
             rm.get('portal_count', 0)) for rm in r.rooms]


def add_room(roo_path, name, bmin, bmax, log=print):
    """Rename the placeholder room (first use) or append a new room."""
    rooms = read_roo_rooms(roo_path)
    if rooms and rooms[0][0] == PLACEHOLDER_ROOM:
        rooms[0] = (name, tuple(bmin), tuple(bmax), 0)
        log('Global.ROO: named the placeholder room %s and set its box' % name)
    else:
        rooms.append((name, tuple(bmin), tuple(bmax), 0))
        log('Global.ROO: added room %d (%s) with a box from the collision' % (len(rooms), name))
    with open(roo_path, 'wb') as f:
        f.write(build_roo(rooms))


def rename_level(work, old, new, log=print):
    """Rename a level folder on disk (and its prefixed files)."""
    if not new or new in ('.', '..') or '/' in new or '\\' in new:
        raise NewLevelError('invalid level folder name %r' % new)
    base = os.path.join(work, 'Levels')
    src, dst = os.path.join(base, old), os.path.join(base, new)
    if not os.path.isdir(src):
        raise NewLevelError('no such level folder: %s' % old)
    if os.path.exists(dst):
        raise NewLevelError('%s already exists' % new)
    os.rename(src, dst)
    for fn in os.listdir(dst):
        if fn.startswith(old + '_'):
            os.rename(os.path.join(dst, fn),
                      os.path.join(dst, new + fn[len(old):]))
    log('renamed level folder %s -> %s' % (old, new))
    return dst


def set_mission_title(folder, title, log=print):
    """Set the title line of the level's _Mission_Eng.txt (keeps line endings)."""
    import glob
    title = title.strip()
    if not title:
        raise NewLevelError('the title cannot be empty')
    files = glob.glob(os.path.join(folder, '*_Mission_Eng.txt'))
    path = files[0] if files else os.path.join(
        folder, os.path.basename(folder) + '_Mission_Eng.txt')
    data = open(path, 'rb').read() if os.path.isfile(path) else b''
    text = data.decode('latin-1')
    nl = '\r\n' if '\r\n' in text else '\n'
    lines = text.splitlines()
    idx = next((i for i, line in enumerate(lines)
                if line.strip().lower().startswith('objectives')), None)
    if idx is not None:
        pos = idx - 1
        while pos >= 0 and not lines[pos].strip():
            pos -= 1
        if pos < 0:
            pos = 0
    else:
        pos = next((i for i, line in enumerate(lines) if line.strip()), 0)
    if lines:
        lines[pos] = title
    else:
        lines = ['', '', title]
    with open(path, 'wb') as f:
        f.write((nl.join(lines) + nl).encode('latin-1'))
    log('set mission title in %s to %r' % (os.path.basename(path), title))
    return path


def _source_model_for_obj(work, obj_path, log=print):
    """Find the model an OBJ was exported from, via its usemtl names.

    Pandora's OBJ export bakes each material's UV scale/offset into the UVs and
    names the MTL entries "<model>_<material>".  Using that source model as
    the scaffold keeps the material transforms, so textures map correctly.
    Returns (nsbmd_path, level_folder) or None.
    """
    import nitro_write
    try:
        obj = nitro_write.parse_obj(obj_path)
        mats = set()
        for _name, faces in obj.objs.items():
            for mat, _corners in faces:
                if mat:
                    mats.add(mat)
    except Exception:
        return None
    if not mats:
        return None
    levels = os.path.join(work, 'Levels')
    if not os.path.isdir(levels):
        return None
    best = None
    for root, _ds, fs in os.walk(levels):
        for f in fs:
            if not f.lower().endswith('.nsbmd'):
                continue
            stem = os.path.splitext(f)[0].lower() + '_'
            # Match against the real filename, so names such as
            # FK_heli_ground resolve to FK_heli.nsbmd.
            prefixed = [m for m in mats if m.lower().startswith(stem)]
            if not prefixed:
                continue
            try:
                n = nitro.NSBMD(open(os.path.join(root, f), 'rb').read())
                names = {mt['name'].lower() for mt in n.models[0].materials}
            except Exception:
                continue
            hits = sum(1 for m in prefixed if m.lower()[len(stem):] in names)
            if best is None or hits > best[0]:
                best = (hits, os.path.join(root, f), root)
    if best and best[0]:
        log('using source model %s as the scaffold (%d matching material(s))'
            % (os.path.basename(best[1]), best[0]))
        return best[1], best[2]
    return None


def _smallest_model(work):
    """The smallest single-model .nsbmd in the work folder (our scaffold)."""
    best = None
    for root, _ds, fs in os.walk(os.path.join(work, 'Levels')):
        for f in fs:
            if not f.lower().endswith('.nsbmd'):
                continue
            p = os.path.join(root, f)
            try:
                if len(nitro.NSBMD(open(p, 'rb').read()).models) != 1:
                    continue
            except Exception:
                continue
            sz = os.path.getsize(p)
            if best is None or sz < best[0]:
                best = (sz, p)
    if not best:
        raise NewLevelError('no usable .nsbmd found in the work folder')
    return best[1]


def _mtl_colors(obj_path):
    """material name -> (r, g, b) floats from the MTL's Kd lines."""
    import nitro_write
    obj = nitro_write.parse_obj(obj_path)
    colors = {}
    for lib in obj.mtllibs:
        p = os.path.join(obj.dir, lib)
        if not os.path.isfile(p):
            continue
        cur = None
        for line in open(p, encoding='utf-8', errors='replace'):
            q = line.split()
            if not q:
                continue
            if q[0].lower() == 'newmtl' and len(q) > 1:
                cur = q[1]
            elif q[0].lower() == 'kd' and cur and len(q) >= 4:
                try:
                    colors[cur] = tuple(float(x) for x in q[1:4])
                except ValueError:
                    pass
    return colors, obj


def _obj_with_colors(obj_path, colors):
    """Write a temp OBJ beside the original with MTL Kd colours on v lines.

    Keeping it beside the original lets relative mtllib/map_Kd paths resolve,
    so the usual texture import still works.  Returns (path, cleanup).
    """
    import tempfile
    obj = colors[1]
    pal = colors[0]
    fd, out = tempfile.mkstemp(prefix='_pandora_colors_', suffix='.obj',
                               dir=os.path.dirname(os.path.abspath(obj_path)))
    os.close(fd)
    member = None
    for _name, faces in obj.objs.items():
        for _mat, corners in faces:
            if corners and corners[0] and corners[0][1] is not None:
                member = True
    with open(out, 'w', encoding='utf-8') as f:
        for lib in obj.mtllibs:
            f.write('mtllib %s\n' % lib)
        index = 0
        uv_index = 0
        for name, faces in obj.objs.items():
            f.write('o %s\n' % name)
            for mat, corners in faces:
                col = pal.get(mat, (1.0, 1.0, 1.0))
                f.write('usemtl %s\n' % (mat or 'default'))
                for k in range(1, len(corners) - 1):
                    parts = []
                    for c in (corners[0], corners[k], corners[k + 1]):
                        v = obj.V[c[0]]
                        index += 1
                        f.write('v %.6f %.6f %.6f %.4f %.4f %.4f\n' %
                                (v[0], v[1], v[2], col[0], col[1], col[2]))
                        s = str(index)
                        if member:
                            if c[1] is not None and obj.VT[c[1]]:
                                uv_index += 1
                                uv = obj.VT[c[1]]
                                f.write('vt %.6f %.6f\n' % (uv[0], uv[1]))
                                s += '/%d' % uv_index
                            else:
                                s += '/'
                        parts.append(s)
                    f.write('f %s\n' % ' '.join(parts))
    return out


def _vertex_color_flag(data):
    """Ensure the single shape's display list accepts vertex colours."""
    m = nitro.NSBMD(data).models[0]
    ss = m.pos + m.shp_o
    ents = nitro.parse_dict(data, ss)
    if not ents:
        return data
    entry_tbl = ss + struct.unpack_from('<H', data, ss + 6)[0] + 4
    off = ss + struct.unpack_from('<I', data, entry_tbl)[0]
    fl = struct.unpack_from('<I', data, off + 4)[0]
    if fl & 2:
        return data
    out = bytearray(data)
    struct.pack_into('<I', out, off + 4, fl | 2)
    return bytes(out)


def analyze_model(work, folder, obj_path, log=print):
    """Same analysis as the Advanced-mode Replace-with-OBJ dialog."""
    import nitro_write
    nsbtx_path = os.path.join(folder, 'room_textures.nsbtx')
    shared = (nitro.NSBTX(open(nsbtx_path, 'rb').read()).tex
              if os.path.isfile(nsbtx_path) else None)
    scaffold = _smallest_model(work)
    return nitro_write.analyze_replace(scaffold, obj_path, shared_tex=shared)


def create_model(work, folder, obj_path, mapping=None, import_textures=True,
                 disable_billboards=True, log=print):
    """Create <OBJ stem>.nsbmd from an OBJ, no template chosen by the user.

    Starts from the smallest valid single-model file as an internal scaffold
    and runs the same geometry replacement as the Advanced-mode "Replace with
    any OBJ" button.  MTL Kd colours are attached to the vertices, and texture
    images from map_Kd are appended to the level's .nsbtx.
    """
    import tempfile
    stem = os.path.splitext(os.path.basename(obj_path))[0]
    nsbtx_path = os.path.join(folder, 'room_textures.nsbtx')
    source = _source_model_for_obj(work, obj_path, log=log)
    if source:
        scaffold, source_folder = source
        src_tex = os.path.join(source_folder, 'room_textures.nsbtx')
        # Only seed an empty bank.  Re-copying on every import would wipe
        # textures appended by earlier models in the same level, leaving
        # those models white.
        have = 0
        if os.path.isfile(nsbtx_path):
            try:
                have = len(nitro.NSBTX(open(nsbtx_path, 'rb').read()).tex.textures)
            except Exception:
                have = 0
        if not have and os.path.isfile(src_tex):
            with open(src_tex, 'rb') as f:
                tex_data = f.read()
            with open(nsbtx_path, 'wb') as f:
                f.write(tex_data)
            log('seeded the texture bank from %s' % os.path.basename(source_folder))
    else:
        scaffold = _smallest_model(work)
    # Keep the scaffold's basename: replace_model() matches usemtl names
    # "<model>_<material>" against os.path.basename(scaffold).  A random temp
    # name makes every group look new and appends wrong textures/palettes.
    tmpdir = tempfile.mkdtemp(prefix='pandora_model_')
    tmp = os.path.join(tmpdir, os.path.basename(scaffold))
    tmp_obj = None
    try:
        with open(tmp, 'wb') as f:
            f.write(_vertex_color_flag(open(scaffold, 'rb').read()))
        pal = _mtl_colors(obj_path)
        if pal[0]:
            tmp_obj = _obj_with_colors(obj_path, pal)
            source_obj = tmp_obj
        else:
            source_obj = obj_path
        shared = (nitro.NSBTX(open(nsbtx_path, 'rb').read()).tex
                  if os.path.isfile(nsbtx_path) else None)
        files, rep = nitro_write.replace_model(
            tmp, source_obj, mapping=mapping, import_textures=import_textures,
            shared_tex=shared, shared_path=nsbtx_path, log=log,
            disable_billboards=disable_billboards)
        data = files.get(tmp)
        if data is None:
            raise NewLevelError('the model writer returned no data')
        out = os.path.join(folder, stem + '.nsbmd')
        with open(out, 'wb') as f:
            f.write(data)
        for p, blob in files.items():
            if p == tmp:
                continue
            with open(p, 'wb') as f:
                f.write(blob)
        log('created %s from %s (%d triangles, %d shapes)'
            % (os.path.basename(out), os.path.basename(obj_path),
               rep.get('total_tris', 0), rep.get('slots_used', 0)))
        return out, rep
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
        if tmp_obj and os.path.isfile(tmp_obj):
            os.remove(tmp_obj)


def add_collision(folder, obj_path, log=print):
    """Generate <OBJ stem>.cvhm from an OBJ and add/rename its Global.ROO room."""
    stem = os.path.splitext(os.path.basename(obj_path))[0]
    out = os.path.join(folder, stem + '.CVHM')
    coll, info = collision.generate_from_obj(obj_path, target_path=None,
                                             mode='as-is', log=log)
    bmin, bmax = coll.bounds()
    if bmin is None:
        raise NewLevelError('the generated collision has no geometry')
    os.makedirs(folder, exist_ok=True)
    with open(out, 'wb') as f:
        f.write(collision.build_bytes(coll))
    roo = os.path.join(folder, 'Global.ROO')
    if os.path.isfile(roo):
        add_room(roo, stem.upper(), bmin, bmax, log=log)
    log('created %s (%d triangles), room box %s..%s'
        % (os.path.basename(out), info['tris'], bmin, bmax))
    return out
