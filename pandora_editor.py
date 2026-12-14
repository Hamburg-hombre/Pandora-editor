#!/usr/bin/env python3
"""
GoldenEye: Rogue Agent (DS) - Pandora editor GUI
Run:  python pandora_editor.py
Needs: Python 3.8+, Pillow and numpy (pip install pillow numpy). Tkinter ships with Python on
Windows/macOS (Linux: sudo apt install python3-tk).
Keep this file in the same folder as nitro.py, scene.py, nitro_write.py, nds_unpack.py,
nds_repack.py, export_models.py, collision.py, objects_lp.py and extra_files.py.
"""
import os, sys, math, threading, queue, traceback, subprocess, platform, shutil

LOGFILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'pandora_editor_error.log')


def _fatal(msg):
    """Show a startup problem in the console AND a dialog, and keep the window open."""
    print('\n' + msg + '\n')
    try:
        with open(LOGFILE, 'a') as f:
            f.write(msg + '\n')
    except Exception:
        pass
    try:
        import tkinter as _tk
        from tkinter import messagebox as _mb
        r = _tk.Tk(); r.withdraw()
        _mb.showerror('Pandora editor', msg)
    except Exception:
        pass
    try:
        input('Press Enter to close...')
    except Exception:
        pass
    sys.exit(1)


if sys.version_info < (3, 8):
    _fatal('This tool needs Python 3.8 or newer (you have %s).' % sys.version.split()[0])

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

try:
    from PIL import Image
except ImportError:
    _fatal('The "pillow" package is missing.\nOpen a command prompt and run:\n    pip install pillow numpy')

try:
    import tkinter as tk
    from tkinter import ttk, filedialog, messagebox, colorchooser, simpledialog
    from PIL import ImageTk
except ImportError:          # headless use (tests); main() explains the problem
    tk = None

try:
    from nitro import *          # noqa
    import nds_unpack, nds_repack, export_models, collision, level_order
    import arm_tools as armtools
    import objects_lp as lpmod
    import extra_files
    import structured_edit
    import struct_editors
    import sound as soundmod
except Exception as _e:
    _fatal('Could not load the tool files (%s: %s).\nKeep ALL the .py files from the zip in the same folder.'
           % (type(_e).__name__, _e))

# the importers need numpy; everything else works without it
try:
    import nitro_write
    NW_ERROR = None
except Exception as _e:
    nitro_write = None
    NW_ERROR = '%s: %s' % (type(_e).__name__, _e)

FMT_NAMES = {1: 'A3I5', 2: '4-colour', 3: '16-colour', 4: '256-colour',
             5: '4x4 compressed', 6: 'A5I3', 7: 'direct colour'}


# ====================================================== helpers (no GUI needed)
def find_shared_tex(path, with_path=False):
    d = os.path.dirname(path)
    for f in sorted(os.listdir(d)):
        if f.lower().endswith('.nsbtx'):
            try:
                tex = NSBTX(open(os.path.join(d, f), 'rb').read()).tex
                return (tex, os.path.join(d, f)) if with_path else tex
            except Exception:
                pass
    return (None, None) if with_path else None


def read_text(path):
    raw = open(path, 'rb').read()
    if raw.startswith((b'\xff\xfe', b'\xfe\xff')):
        try:
            return raw.decode('utf-16').replace('\r\n', '\n')
        except UnicodeDecodeError:
            pass
    try:
        return raw.decode('utf-8-sig').replace('\r\n', '\n')
    except UnicodeDecodeError:
        return raw.decode('latin-1').replace('\r\n', '\n')


def read_text_doc(path):
    """Read a text file. Returns (text with \\n line endings, info for writing it back)."""
    raw = open(path, 'rb').read()
    if raw.startswith((b'\xff\xfe', b'\xfe\xff')):
        enc = 'utf-16-le' if raw[:2] == b'\xff\xfe' else 'utf-16-be'
        bom, body = raw[:2], raw[2:]
    elif raw.startswith(b'\xef\xbb\xbf'):
        enc, bom, body = 'utf-8', raw[:3], raw[3:]
    else:
        bom, body = b'', raw
        try:
            body.decode('utf-8')
            enc = 'utf-8'
        except UnicodeDecodeError:
            enc = 'latin-1'
    text = body.decode(enc, errors='replace')
    nl = '\r\n' if '\r\n' in text else ('\r' if '\r' in text else '\n')
    text = text.replace('\r\n', '\n').replace('\r', '\n')
    return text, {'encoding': enc, 'bom': bom, 'newline': nl}


def encode_text_doc(text, info):
    body = text.replace('\n', info['newline']).encode(info['encoding'])
    return info['bom'] + body


def backup_file(work_root, path):
    """Keep one pristine copy of a file before the first edit."""
    import shutil
    try:
        rel = os.path.relpath(path, work_root)
        if rel.startswith('..'):
            raise ValueError
        dest = os.path.join(work_root, '_backup', rel)
    except ValueError:
        dest = path + '.orig'
    if not os.path.exists(dest):
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        shutil.copy2(path, dest)
    return dest


def backup_path(work_root, path):
    try:
        rel = os.path.relpath(path, work_root)
        if not rel.startswith('..'):
            return os.path.join(work_root, '_backup', rel)
    except ValueError:
        pass
    return path + '.orig'


class Loaded:
    """A parsed .nsbmd / .nsbtx ready for previewing."""
    def __init__(self, path):
        self.path = path
        self.models, self.tex, self.tex_source = [], None, ''
        self.tex_path = path
        self.tex_pal = {}                      # texture name -> palette name used by a material
        data = open(path, 'rb').read()
        low = path.lower()
        if low.endswith('.nsbmd'):
            n = NSBMD(data)
            self.models, self.tex = n.models, n.tex
            if self.tex:
                self.tex_source = 'embedded in this file'
            else:
                self.tex, self.tex_path = find_shared_tex(path, True)
                if self.tex:
                    self.tex_source = 'shared .nsbtx from the same folder'
            for m in self.models:
                for mt in m.materials:
                    if mt['tex'] and mt['pal']:
                        self.tex_pal.setdefault(mt['tex'], mt['pal'])
        elif low.endswith('.nsbtx'):
            self.tex = NSBTX(data).tex
            self.tex_source = 'this file'
        else:
            raise NitroError('no preview for this file type')
        self._tris = None

    def triangles(self):
        if self._tris is None:
            tris = []
            for mdl in self.models:
                for si, mi, W in build_world_matrices(mdl):
                    for t in run_display_list(mdl.shapes[si]['dl'], mdl.pos_scale):
                        tris.append(tuple(mat_apply(W, v[:3]) for v in t))
            self._tris = tris
        return self._tris


def bounds(tris):
    if not tris:
        return (0, 0, 0), 1.0
    xs = [v[0] for t in tris for v in t]
    ys = [v[1] for t in tris for v in t]
    zs = [v[2] for t in tris for v in t]
    c = ((min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2, (min(zs) + max(zs)) / 2)
    r = max(max(xs) - min(xs), max(ys) - min(ys), max(zs) - min(zs)) / 2 or 1.0
    return c, r


def _camera(center, radius, yaw, pitch, zoom, w, h):
    """Shared 3D -> 2D transform for the preview canvas.  Returns (tf, screen)."""
    cy, sy_ = math.cos(yaw), math.sin(yaw)
    cp, sp = math.cos(pitch), math.sin(pitch)
    scale = zoom * min(w, h) / (2.2 * radius)
    cx0, cy0, cz0 = center

    def tf(v):
        x, y, z = v[0] - cx0, v[1] - cy0, v[2] - cz0
        x2 = x * cy + z * sy_
        z2 = -x * sy_ + z * cy
        y2 = y * cp - z2 * sp
        z3 = y * sp + z2 * cp
        return x2, y2, z3

    def screen(p):
        return w / 2 + p[0] * scale, h / 2 - p[1] * scale

    return tf, screen


def project(tris, center, radius, yaw, pitch, zoom, w, h, step=1, attrs=None):
    """Return [(depth, [x1,y1,x2,y2,x3,y3], shade 0..1[, attr])] sorted far -> near.

    When `attrs` is given (one entry per triangle), each tuple gets the matching
    attribute appended as a 4th element, so callers can colour-code triangle flags.
    """
    tf, screen = _camera(center, radius, yaw, pitch, zoom, w, h)

    out = []
    for i in range(0, len(tris), step):
        a, b, c = (tf(v) for v in tris[i])
        ux, uy, uz = b[0] - a[0], b[1] - a[1], b[2] - a[2]
        vx, vy, vz = c[0] - a[0], c[1] - a[1], c[2] - a[2]
        nx, ny, nz = uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx
        ln = math.sqrt(nx * nx + ny * ny + nz * nz)
        shade = 0.3 + 0.7 * (abs(nz / ln) if ln else 0.5)
        pts = []
        for p in (a, b, c):
            pts += list(screen(p))
        item = ((a[2] + b[2] + c[2]) / 3, pts, shade)
        if attrs is not None:
            item += (attrs[i],)
        out.append(item)
    out.sort(key=lambda t: t[0])
    return out


def box_edges(box):
    """The 12 edges of an axis-aligned box stored as [x0, y0, z0, x1, y1, z1]."""
    x0, y0, z0, x1, y1, z1 = box
    c = [(x0, y0, z0), (x1, y0, z0), (x1, y1, z0), (x0, y1, z0),
         (x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1)]
    return [(c[a], c[b]) for a, b in ((0, 1), (1, 2), (2, 3), (3, 0),
                                      (4, 5), (5, 6), (6, 7), (7, 4),
                                      (0, 4), (1, 5), (2, 6), (3, 7))]


def boxes_bounds(boxes):
    """Center/radius of a list of [x0, y0, z0, x1, y1, z1] boxes, for the 3D view."""
    if not boxes:
        return (0, 0, 0), 1.0
    lo = [min(b[k] for b in boxes) for k in range(3)]
    hi = [max(b[k + 3] for b in boxes) for k in range(3)]
    center = tuple((lo[k] + hi[k]) / 2 for k in range(3))
    radius = max(hi[k] - lo[k] for k in range(3)) / 2 or 1.0
    return center, radius


def texture_image(tex, pal):
    im = Image.new('RGBA', (tex.w, tex.h))
    im.putdata(tex.decode(pal))
    return im


def on_checker(im, scale):
    """Scale up with nearest-neighbour and put it on a grey checkerboard (to show transparency)."""
    im = im.resize((im.width * scale, im.height * scale), Image.NEAREST)
    bg = Image.new('RGBA', im.size, (200, 200, 200, 255))
    sq = max(4, scale * 4)
    px = bg.load()
    for y in range(im.height):
        for x in range(im.width):
            if ((x // sq) + (y // sq)) & 1:
                px[x, y] = (150, 150, 150, 255)
    bg.alpha_composite(im)
    return bg


def open_folder(path):
    try:
        if platform.system() == 'Windows':
            os.startfile(path)
        elif platform.system() == 'Darwin':
            subprocess.Popen(['open', path])
        else:
            subprocess.Popen(['xdg-open', path])
    except Exception:
        pass


# ============================================================================ GUI
if tk is not None:
    RELOAD_ICON = '\u21bb'      # clockwise open-circle arrow, like a browser reload button

    class ToolTip:
        """Tiny hover tooltip, so icon-only buttons still say what they do."""
        def __init__(self, widget, text):
            self.widget, self.text, self.tip = widget, text, None
            widget.bind('<Enter>', self._show, add='+')
            widget.bind('<Leave>', self._hide, add='+')
            widget.bind('<ButtonPress>', self._hide, add='+')

        def _show(self, _e=None):
            if self.tip or not self.text:
                return
            x = self.widget.winfo_rootx() + 4
            y = self.widget.winfo_rooty() + self.widget.winfo_height() + 4
            self.tip = tk.Toplevel(self.widget)
            self.tip.wm_overrideredirect(True)
            self.tip.wm_geometry('+%d+%d' % (x, y))
            tk.Label(self.tip, text=self.text, background='#ffffe0', relief='solid',
                     borderwidth=1, padx=4, pady=1).pack()

        def _hide(self, _e=None):
            if self.tip:
                self.tip.destroy()
                self.tip = None

    def reload_button(parent, command, tip='Reload from disk'):
        b = ttk.Button(parent, text=RELOAD_ICON, width=3, command=command)
        ToolTip(b, tip)
        return b

    class MapDialog(tk.Toplevel):
        """Choose each OBJ material's target: an existing material, or a new
        one whose texture is appended to the level's .nsbtx."""
        MAXROWS = 12
        NEW = 'NEW: create own material + texture'

        def __init__(self, parent, info, title='Replace model with OBJ'):
            super().__init__(parent)
            self.title(title)
            self.result = None
            self.info = info
            self.names = []
            for tg in info['targets']:
                tx = ('  [%s %dx%d]' % (tg['tex'], tg['size'][0], tg['size'][1])) if tg['tex'] else '  [no texture]'
                self.names.append('%d: %s%s' % (tg['idx'], tg['name'], tx))
            self.fmts = ['%d: %s' % (k, v) for k, v in info['fmt_labels'].items()]
            self.sizes = ['%dx%d' % (s, s) for s in info['sizes']]
            ttk.Label(self, wraplength=700, justify='left', padding=8, text=(
                'The model has %d shape slot(s) and %d material(s). For each part, choose an existing material '
                '(its texture is reused) or "NEW" to give the part its own material and append its texture to '
                'the level\'s .nsbtx (nothing is overwritten). NEW parts may still share a shape slot if the '
                'model has fewer slots than parts.' %
                (info['slots'], len(info['targets'])))).grid(row=0, column=0, columnspan=3, sticky='w')
            withtex = sum(1 for g in info['groups'] if g['tex'])
            if withtex:
                note = ('Your OBJ brings %d texture image(s) for %d part(s). Parts set to NEW get their own new '
                        'texture; the others are copied into the chosen material\'s existing texture slot '
                        '(if "copy textures" is ticked).' %
                        (len({g['tex'] for g in info['groups'] if g['tex']}), withtex))
            else:
                note = ('Your OBJ does not name any texture image (its .mtl has no map_Kd, or the images are not '
                        'next to the OBJ), so the parts can only use the textures this model already has; NEW '
                        'needs an image.')
            ttk.Label(self, wraplength=700, justify='left', padding=(8, 0, 8, 6),
                      foreground=('black' if withtex else '#a00000'),
                      text=note).grid(row=1, column=0, columnspan=3, sticky='w')
            ttk.Label(self, text='OBJ material', font='TkDefaultFont 9 bold').grid(row=2, column=0, sticky='w', padx=8)
            ttk.Label(self, text='target material', font='TkDefaultFont 9 bold').grid(row=2, column=1, sticky='w')
            ttk.Label(self, text='new texture format / size', font='TkDefaultFont 9 bold').grid(row=2, column=2, sticky='w')
            self.vars = {}
            groups = sorted(info['groups'], key=lambda g: -g['tris'])
            for r, g in enumerate(groups[:self.MAXROWS], start=3):
                lab = '%s  (%d triangles%s)' % (g['name'] or '(no material)', g['tris'],
                                                 ', ' + os.path.basename(g['tex']) if g['tex'] else ', no image')
                ttk.Label(self, text=lab).grid(row=r, column=0, sticky='w', padx=8, pady=2)
                start = self.NEW if g.get('new') else self.names[info['auto'][g['name']]]
                mv = tk.StringVar(value=start)
                self.vars[g['name']] = mv
                ttk.Combobox(self, textvariable=mv, values=self.names + [self.NEW],
                             state='readonly', width=44).grid(row=r, column=1, padx=8, pady=2)
                fv = tk.StringVar(value='%d: %s' % (g.get('fmt', 5), dict(info['fmt_labels']).get(g.get('fmt', 5), '')))
                sv = tk.StringVar(value='%dx%d' % (g.get('w', 64), g.get('h', 64)))
                row = ttk.Frame(self)
                row.grid(row=r, column=2, padx=8, pady=2)
                fc = ttk.Combobox(row, textvariable=fv, values=self.fmts, state='readonly', width=26)
                sc = ttk.Combobox(row, textvariable=sv, values=self.sizes, state='readonly', width=7)
                fc.pack(side='left'); sc.pack(side='left', padx=4)
                self.vars[g['name']] = (mv, fv, sv)
                def _toggle(_e=None, mv=mv, fc=fc, sc=sc):
                    state = 'readonly' if mv.get() == self.NEW else 'disabled'
                    fc.configure(state=state); sc.configure(state=state)
                mv.trace_add('write', _toggle)
                _toggle()
            r = min(len(groups), self.MAXROWS) + 3
            if len(groups) > self.MAXROWS:
                ttk.Label(self, foreground='gray', text='(+%d smaller parts use the automatic choice)' %
                          (len(groups) - self.MAXROWS)).grid(row=r, column=0, columnspan=3, sticky='w', padx=8)
                r += 1
            self.tex_var = tk.BooleanVar(value=True)
            ttk.Checkbutton(self, variable=self.tex_var, text="Also copy the OBJ's textures into existing "
                            "materials' texture slots (resized, palette-limited)").grid(
                row=r, column=0, columnspan=3, sticky='w', padx=8, pady=(6, 0))
            self.bb_var = tk.BooleanVar(value=True)
            ttk.Checkbutton(self, variable=self.bb_var, text='Turn off billboard nodes that receive new geometry '
                            '(stops those parts spinning around with the camera)').grid(
                row=r + 1, column=0, columnspan=3, sticky='w', padx=8, pady=(0, 6))
            bf = ttk.Frame(self)
            bf.grid(row=r + 2, column=0, columnspan=3, sticky='e', padx=8, pady=8)
            ttk.Button(bf, text='Cancel', command=self.destroy).pack(side='right', padx=4)
            ttk.Button(bf, text='Replace model', command=self.ok).pack(side='right')
            self.transient(parent)
            self.grab_set()
            parent.wait_window(self)

        def ok(self):
            mapping = {}
            for g, (mv, fv, sv) in self.vars.items():
                if mv.get() == self.NEW:
                    mapping[g] = dict(fmt=int(fv.get().split(':')[0]),
                                      w=int(sv.get().split('x')[0]), h=int(sv.get().split('x')[1]))
                else:
                    mapping[g] = int(mv.get().split(':')[0])
            self.result = (mapping, bool(self.tex_var.get()), bool(self.bb_var.get()))
            self.destroy()


    class CollisionDialog(tk.Toplevel):
        """Choose how an OBJ is placed before it becomes collision geometry."""

        def __init__(self, parent, col, obj_path):
            super().__init__(parent)
            self.title('Generate collision from OBJ')
            self.result = None
            self.mode = tk.StringVar(value='as-is')
            self.off = [tk.StringVar(value='0') for _ in range(3)]

            ob = collision.read_obj(obj_path)
            xs = [v[0] for v in ob.verts]
            ys = [v[1] for v in ob.verts]
            zs = [v[2] for v in ob.verts]
            nb = ((min(xs), min(ys), min(zs)), (max(xs), max(ys), max(zs)))
            ntris = sum(len(f) for _n, f in ob.groups)

            def box(b):
                return 'X %.2f..%.2f   Y %.2f..%.2f   Z %.2f..%.2f' % (
                    b[0][0], b[1][0], b[0][1], b[1][1], b[0][2], b[1][2])

            ttk.Label(self, wraplength=560, justify='left', padding=8, text=(
                'Collision file: %s  (version %d, %d mesh(es), %d triangles)\n%s\n\n'
                'Your OBJ: %s  (%d triangles)\n%s\n\n'
                'Exported models and collision are both in the level\'s world coordinates, so the\n'
                'normal choice is to keep them. Choose how to place the OBJ:'
                % (os.path.basename(col.path or '?'), col.version, len(col.meshes),
                   sum(len(m.tris) for m in col.meshes),
                   box(col.bounds()) if col.bounds() else '(empty)',
                   os.path.basename(obj_path), ntris, box(nb)))).pack(anchor='w')

            ttk.Radiobutton(self, variable=self.mode, value='as-is', text=(
                'Keep the OBJ coordinates (recommended - this is what the model importer does)')).pack(
                anchor='w', padx=12)
            ttk.Radiobutton(self, variable=self.mode, value='auto', text=(
                'Move the OBJ onto the old collision (only for a model you built around the origin)')).pack(
                anchor='w', padx=12)

            of = ttk.Frame(self)
            of.pack(anchor='w', padx=12, pady=(8, 0))
            ttk.Label(of, text='Extra offset (X Y Z, in level units):').pack(side='left')
            for v in self.off:
                ttk.Entry(of, textvariable=v, width=7).pack(side='left', padx=2)

            bf = ttk.Frame(self)
            bf.pack(fill='x', padx=8, pady=8)
            ttk.Button(bf, text='Cancel', command=self.destroy).pack(side='right', padx=4)
            ttk.Button(bf, text='Generate', command=self.ok).pack(side='right')
            self.transient(parent)
            self.grab_set()
            parent.wait_window(self)

        def ok(self):
            try:
                off = tuple(float(v.get()) for v in self.off)
            except ValueError:
                return messagebox.showerror('Generate collision', 'The offset must be three numbers.', parent=self)
            self.result = (self.mode.get(), off)
            self.destroy()

    class RestoreLevelDialog(tk.Toplevel):
        """Pick a backed-up level folder to restore."""
        def __init__(self, parent, names):
            super().__init__(parent)
            self.title('Restore level')
            self.transient(parent)
            self.resizable(False, False)
            self.result = None
            ttk.Label(self, text='Select a level to restore from _backup/Levels:',
                      padding=(12, 8, 12, 0)).pack(anchor='w')
            f = ttk.Frame(self, padding=12)
            f.pack(fill='both', expand=True)
            self.listbox = tk.Listbox(f, height=min(12, max(3, len(names))),
                                      exportselection=False)
            for n in names:
                self.listbox.insert('end', n)
            self.listbox.select_set(0)
            sb = ttk.Scrollbar(f, command=self.listbox.yview)
            self.listbox.configure(yscrollcommand=sb.set)
            self.listbox.pack(side='left', fill='both', expand=True)
            sb.pack(side='right', fill='y')
            self.listbox.bind('<Double-1>', lambda _e: self.ok())
            bar = ttk.Frame(self, padding=(0, 0, 12, 12))
            bar.pack(fill='x')
            ttk.Button(bar, text='Cancel', command=self.destroy).pack(side='right')
            ttk.Button(bar, text='Restore', command=self.ok).pack(
                side='right', padx=(0, 6))
            self.grab_set()
            self.focus_set()
            parent.wait_window(self)

        def ok(self):
            sel = self.listbox.curselection()
            if sel:
                self.result = self.listbox.get(sel[0])
            self.destroy()

    class RestoreConflictDialog(tk.Toplevel):
        """Ask how to restore a level whose name is already in use."""
        def __init__(self, parent, name):
            super().__init__(parent)
            self.title('Restore level')
            self.transient(parent)
            self.resizable(False, False)
            self.result = None
            ttk.Label(self, text='%s already exists in the work folder.' % name,
                      padding=(16, 12, 16, 4)).pack(anchor='w')
            bar = ttk.Frame(self, padding=(12, 8, 12, 12))
            bar.pack(fill='x')
            ttk.Button(bar, text='Cancel', command=self.destroy).pack(side='right')
            ttk.Button(bar, text='New name',
                       command=lambda: self.choose('new')).pack(side='right', padx=(0, 6))
            ttk.Button(bar, text='Replace',
                       command=lambda: self.choose('replace')).pack(side='right', padx=(0, 6))
            self.grab_set()
            self.focus_set()
            parent.wait_window(self)

        def choose(self, result):
            self.result = result
            self.destroy()

    class App(tk.Tk):
        def __init__(self):
            super().__init__()
            self.title('GoldenEye: Rogue Agent DS - Pandora editor')
            self.geometry('1150x780')
            self.minsize(900, 600)
            self.q = queue.Queue()
            self.busy = False
            self.loaded = None
            self.collision = None
            self.view_attrs = []                   # .CVHM triangle flags, aligned with view_tris
            self.hi_flags = tk.BooleanVar(value=False)
            self.roo = None
            self.roo_room = None
            self.roo_base_view = None
            self.room_vars = [tk.StringVar() for _ in range(6)]
            self.room_name_var = tk.StringVar()
            self.placement = None
            self.lp_sel = None           # selected LPRecord, or (path_obj, node_index), or LPPath
            self.lp_view_tris = []
            self.lp_vars = [tk.StringVar() for _ in range(6)]   # x,y,z, + angle/halfx/halfz/height
            self.lp_filter = tk.StringVar()
            self.lp_kind = tk.StringVar(value='all')
            self.lp_path_var = tk.StringVar()
            self.view_tris = []
            self.cur_path = None
            self.tree_paths = {}
            self.yaw, self.pitch, self.zoom = 0.6, 0.35, 1.0
            self.drag = None
            self.drag_r = None
            self.view = None
            self.base_view = None
            self.photo = None
            self.room_canvas = None
            self._last_tex = None
            self.text_path = None
            self.text_info = None
            self.text_dirty = False
            self.data = None
            self.data_raw = b''
            self._editor_restore = None    # (slot, entry key, Find text) across a reload
            self.data_hex_off = 0
            self.data_palette = None
            self.data_char_raw = None
            self.data_swatches = []
            self.data_photo = None
            self.anim_player = None        # animation playback state (Model tab)
            self.anim_candidates = []
            self.anim_path = None
            self.anim_model = None
            self.anim_frame = 0
            self.anim_frames = 0
            self.anim_tris = []
            self.anim_photo = None
            self.anim_playing = False
            self.anim_after = None
            self.menu_images = []          # (block index, PIL Image, offset, w, h) for menu.tex
            self.menu_index = 0
            self.chr_doc = None
            self.chr_path = None
            self.chr_refs = None
            self.chr_index = None
            self.chr_dirty = False
            self.chr_loading = False
            # .sd / .sdat sound archives
            self.sound_table = None          # SoundTable (.sd)
            self.sound_archive = None        # SoundArchive (.sdat)
            self.sound_sels = {}             # tree row id -> SdatSound
            self.sound_sel = None
            self.sound_filter = tk.StringVar()
            self.sound_table_sels = {}       # tree row id -> .sd entry index
            self.sound_paths = {}
            self._sound_temp_wav = None
            self._build()
            self.load_path_locks()
            self.set_browse_mode()
            work = self.work_var.get().strip()
            if work and os.path.isdir(work):
                self.load_level_order()
                self.fill_tree()
                self.arm_reload(show=False)
            self.after(100, self._poll)

        # ------------------------------------------------------------ layout
        def _build(self):
            top = ttk.Frame(self, padding=6)
            top.pack(fill='x')
            self.rom_var, self.work_var = tk.StringVar(), tk.StringVar()
            self.lock_rom = tk.BooleanVar(value=False)
            self.lock_work = tk.BooleanVar(value=False)
            ttk.Label(top, text='ROM (.nds):').grid(row=0, column=0, sticky='e')
            ttk.Entry(top, textvariable=self.rom_var).grid(row=0, column=1, sticky='ew', padx=4)
            ttk.Button(top, text='Browse…', command=self.pick_rom).grid(row=0, column=2)
            ttk.Button(top, text='Unpack ROM', command=self.do_unpack).grid(row=0, column=3, padx=(8, 0))
            ttk.Checkbutton(top, text='Lock', variable=self.lock_rom,
                            command=self.save_path_locks).grid(row=0, column=4, padx=(6, 0))
            ttk.Label(top, text='Work folder:').grid(row=1, column=0, sticky='e')
            ttk.Entry(top, textvariable=self.work_var).grid(row=1, column=1, sticky='ew', padx=4, pady=3)
            ttk.Button(top, text='Browse…', command=self.pick_work).grid(row=1, column=2)
            ttk.Button(top, text='Repack ROM…', command=self.do_repack).grid(row=1, column=3, padx=(8, 0))
            ttk.Checkbutton(top, text='Lock', variable=self.lock_work,
                            command=self.save_path_locks).grid(row=1, column=4, padx=(6, 0))
            top.columnconfigure(1, weight=1)
            self._loading_paths = False
            self.rom_var.trace_add('write', lambda *_a: self.save_path_locks())
            self.work_var.trace_add('write', lambda *_a: self.save_path_locks())

            # Pack the log before the body: a short window then shrinks the file
            # tree/viewport instead of pushing the log below the window edge.
            lf = ttk.Frame(self, padding=(6, 4))
            lf.pack(side='bottom', fill='x')
            self.progress = ttk.Progressbar(lf, mode='indeterminate')
            self.progress.pack(fill='x')
            self.log_text = tk.Text(lf, height=7, state='disabled', wrap='word')
            self.log_text.pack(fill='x', pady=(4, 0))

            body = ttk.PanedWindow(self, orient='horizontal')
            body.pack(fill='both', expand=True, padx=6)

            left = ttk.Frame(body)
            body.add(left, weight=1)
            self.browse_mode = tk.StringVar(value='simple')
            self.level_order = []          # Simple-mode order; written to the ROM on Repack
            self.level_order_base = []     # the order in the original ROM
            self.level_install = None      # (slot index, new folder name) on Repack
            self.level_appends = []        # new folder names for appended slots on Repack
            modebar = ttk.Frame(left)
            modebar.pack(fill='x', pady=(0, 3))
            for mode, label in (('simple', 'Simple'), ('advanced', 'Advanced')):
                tk.Radiobutton(modebar, text=label, value=mode, variable=self.browse_mode,
                               indicatoron=False, command=self.set_browse_mode,
                               padx=8, pady=1, borderwidth=1, relief='raised',
                               offrelief='raised', overrelief='raised',
                               selectcolor='#c8d8ee', font=('Segoe UI', 9)).pack(
                    side='left', padx=(0, 4))
            self.btn_level_up = ttk.Button(modebar, text='▲', width=2,
                                           command=lambda: self.move_level(-1), state='disabled')
            self.btn_level_up.pack(side='left', padx=(0, 2))
            self.btn_level_down = ttk.Button(modebar, text='▼', width=2,
                                             command=lambda: self.move_level(1), state='disabled')
            self.btn_level_down.pack(side='left', padx=(0, 2))
            ToolTip(self.btn_level_up,
                    'Move the selected level earlier in the game\'s level table (ARM9).')
            ToolTip(self.btn_level_down,
                    'Move the selected level later in the game\'s level table (ARM9).')

            # Simple mode: add/remove buttons.  Advanced mode: the file filter.
            self.level_actions = ttk.Frame(left)
            self.btn_level_add = ttk.Button(self.level_actions, text='Add level',
                                            command=self.add_level, state='disabled')
            self.btn_level_add.pack(side='left', padx=(0, 4))
            self.btn_level_del = ttk.Button(self.level_actions, text='Remove level',
                                            command=self.remove_level, state='disabled')
            self.btn_level_del.pack(side='left')
            self.btn_level_restore = ttk.Button(
                self.level_actions, text='Restore level',
                command=self.restore_level, state='disabled')
            self.btn_level_restore.pack(side='left', padx=(4, 0))
            self.btn_level_reset = ttk.Button(self.level_actions, text='Reset order',
                                              command=self.reset_level_order, state='disabled')
            self.btn_level_reset.pack(side='left', padx=(6, 0))
            ToolTip(self.btn_level_reset, 'Restore the original ROM order.')
            self.filter_frame = ttk.Frame(left)
            self.filter_var = tk.StringVar()
            self.filter_var.trace_add('write', lambda *a: self.fill_tree())
            ttk.Entry(self.filter_frame, textvariable=self.filter_var).pack(fill='x')
            self.filter_hint = tk.StringVar(
                value='filter files (.nsbmd, .nslbc, .nsbca, .tex, barrel, ...)')
            ttk.Label(self.filter_frame, textvariable=self.filter_hint,
                      foreground='gray').pack(anchor='w')
            tf = ttk.Frame(left)
            self.tree_frame = tf
            tf.pack(fill='both', expand=True)
            self.level_actions.pack(fill='x', before=self.tree_frame)
            # Two rows shorter: the mode buttons above take that height, so the left
            # column asks for no more room than before.
            self.tree = ttk.Treeview(tf, show='tree', selectmode='browse', height=8)
            sb = ttk.Scrollbar(tf, command=self.tree.yview)
            self.tree.configure(yscrollcommand=sb.set)
            self.tree.pack(side='left', fill='both', expand=True)
            sb.pack(side='right', fill='y')
            self.tree.bind('<<TreeviewSelect>>', self.on_select)
            self.tree.bind('<Double-1>', self.on_tree_double_click)       # Simple mode: open the 3D viewer
            ttk.Button(left, text='Export ALL models + collision (OBJ + PNG)…', command=self.do_export_all).pack(fill='x', pady=(4, 0))

            right = ttk.Frame(body)
            self.right_panel = right
            body.add(right, weight=3)
            ir = ttk.Frame(right)
            ir.pack(fill='x', pady=(0, 4))
            self.info = tk.StringVar(value='Choose a ROM and click Unpack, or pick an already-unpacked folder.')
            ttk.Label(ir, textvariable=self.info, wraplength=640, justify='left').pack(side='left', anchor='w')
            self.btn_revert = ttk.Button(ir, text='Revert file to original', command=self.do_revert, state='disabled')
            self.btn_revert.pack(side='right')
            self.nb = ttk.Notebook(right)
            self.nb.pack(fill='both', expand=True)

            # ---- model tab
            mt = ttk.Frame(self.nb)
            self.model_tab = mt
            self.nb.add(mt, text='Model')
            bar = ttk.Frame(mt)
            bar.pack(fill='x')
            self.model_bar = bar
            self.solid = tk.BooleanVar(value=True)
            ttk.Checkbutton(bar, text='Solid', variable=self.solid, command=self.redraw).pack(side='left')
            ttk.Button(bar, text='Reset view', command=self.reset_view).pack(side='left', padx=6)
            ttk.Button(bar, text='Replace with any OBJ…', command=self.do_replace_obj).pack(side='right')
            ttk.Button(bar, text='Export OBJ…', command=self.do_export_one).pack(side='right')
            ttk.Label(bar, text='drag = rotate, right-drag = pan, wheel = zoom', foreground='gray').pack(side='left', padx=8)
            # animation playback (Model tab)
            abar = ttk.Frame(mt)
            abar.pack(fill='x')
            self.anim_bar = abar
            ttk.Label(abar, text='Animation:').pack(side='left')
            self.anim_choice = ttk.Combobox(abar, state='readonly', width=26)
            self.anim_choice.pack(side='left')
            self.anim_choice.bind('<<ComboboxSelected>>', self.on_anim_choice)
            self.btn_anim_play = ttk.Button(abar, text='Play', command=self.toggle_anim_play,
                                            state='disabled')
            self.btn_anim_play.pack(side='left', padx=4)
            self.btn_anim_stop = ttk.Button(abar, text='Stop', command=self.stop_animation,
                                            state='disabled')
            self.btn_anim_stop.pack(side='left')
            ttk.Label(abar, text='Frame').pack(side='left', padx=(10, 2))
            self.anim_frame_var = tk.IntVar(value=0)
            self.anim_scale = ttk.Scale(abar, from_=0, to=1, variable=self.anim_frame_var,
                                       command=self.on_anim_scale, length=180)
            self.anim_scale.pack(side='left')
            self.anim_frame_label = ttk.Label(abar, text='0 / 0')
            self.anim_frame_label.pack(side='left', padx=4)
            self.anim_textured = tk.BooleanVar(value=True)
            ttk.Checkbutton(abar, text='Textured', variable=self.anim_textured,
                            command=self.redraw).pack(side='left', padx=(10, 0))
            self.anim_info = ttk.Label(abar, foreground='#606060')
            self.anim_info.pack(side='left', padx=8)
            cb = ttk.Frame(mt)
            cb.pack(fill='x', pady=(3, 0))
            self.collision_bar = cb
            ttk.Button(cb, text='Export collision OBJ…', command=self.do_export_collision).pack(side='left')
            ttk.Button(cb, text='Generate collision from OBJ…',
                       command=self.do_generate_collision).pack(side='left', padx=4)
            ttk.Label(cb, text='(.CVHM files - collision geometry lives in level space)',
                      foreground='gray').pack(side='left', padx=8)
            ttk.Checkbutton(cb, text='Highlight flag bit 15', variable=self.hi_flags,
                            command=self.redraw).pack(side='left', padx=(8, 0))
            def bind_view(c):
                c.bind('<ButtonPress-1>', self.on_press)
                c.bind('<B1-Motion>', self.on_drag)
                c.bind('<ButtonRelease-1>', self.on_release)
                c.bind('<ButtonPress-3>', self.on_press_r)
                c.bind('<B3-Motion>', self.on_drag_r)
                c.bind('<ButtonRelease-3>', self.on_release_r)
                c.bind('<MouseWheel>', self.on_wheel)
                c.bind('<Button-4>', lambda e: self.zoom_by(1.1))
                c.bind('<Button-5>', lambda e: self.zoom_by(1 / 1.1))
                c.bind('<Configure>', lambda e: self.redraw())

            self.canvas = tk.Canvas(mt, background='#202428', highlightthickness=0)
            self.model_canvas = self.canvas
            self.canvas.pack(fill='both', expand=True)
            bind_view(self.canvas)
            # Reserved for an in-editor 3D preview; hidden in Simple mode.
            self.simple_canvas = tk.Canvas(right, background='#202428', highlightthickness=0)
            bind_view(self.simple_canvas)
            # Simple mode controls replace the viewport entirely.
            self.simple_panel = ttk.Frame(right, padding=12)
            self.simple_level_label = ttk.Label(
                self.simple_panel, text='Select a level folder on the left.',
                font=('TkDefaultFont', 11, 'bold'))
            self.simple_level_label.pack(anchor='w', pady=(0, 8))
            self.btn_new_model = ttk.Button(
                self.simple_panel, text='New model (.nsbmd) from OBJ…',
                command=self.do_new_model, state='disabled')
            self.btn_new_model.pack(fill='x', pady=3)
            self.btn_new_collision = ttk.Button(
                self.simple_panel, text='New collision (.cvhm) from OBJ…',
                command=self.do_new_collision, state='disabled')
            self.btn_new_collision.pack(fill='x', pady=3)
            mf = ttk.Frame(self.simple_panel)
            mf.pack(fill='x', pady=(6, 0))
            ttk.Label(mf, text='Position:').pack(side='left')
            self.simple_pos_var = tk.StringVar()
            self.simple_pos_field = ttk.Entry(
                mf, textvariable=self.simple_pos_var, width=5)
            self.simple_pos_field.pack(side='left', padx=(6, 4))
            self.simple_pos_field.bind('<Return>', lambda _e: self.do_set_position())
            ttk.Button(mf, text='Apply', command=self.do_set_position).pack(side='left')
            self.simple_pos_label = ttk.Label(mf, foreground='#606060', text='')
            self.simple_pos_label.pack(side='left', padx=(10, 0))
            ttk.Label(self.simple_panel, foreground='#606060', text=(
                'The model is named after the OBJ and uses the same OBJ -> .nsbmd '
                'flow as Advanced mode. The collision is named after the OBJ; '
                'its bounds become a room in Global.ROO.'),
                wraplength=620, justify='left').pack(anchor='w', pady=(10, 0))
            nf = ttk.LabelFrame(self.simple_panel, text=' Level names ', padding=8)
            nf.pack(fill='x', pady=(10, 0))
            ttk.Label(nf, text='Folder:').grid(row=0, column=0, sticky='w')
            self.simple_name_var = tk.StringVar()
            e_name = ttk.Entry(nf, textvariable=self.simple_name_var, width=30)
            e_name.grid(row=0, column=1, sticky='w', padx=(6, 4))
            e_name.bind('<Return>', lambda _e: self.do_rename_level())
            ttk.Button(nf, text='Apply', command=self.do_rename_level).grid(
                row=0, column=2, sticky='w')
            ttk.Label(nf, text='In-game title:').grid(row=1, column=0, sticky='w', pady=(6, 0))
            self.simple_title_var = tk.StringVar()
            e_title = ttk.Entry(nf, textvariable=self.simple_title_var, width=30)
            e_title.grid(row=1, column=1, sticky='w', padx=(6, 4), pady=(6, 0))
            e_title.bind('<Return>', lambda _e: self.do_set_title())
            ttk.Button(nf, text='Apply', command=self.do_set_title).grid(
                row=1, column=2, sticky='w', pady=(6, 0))
            self.simple_status = ttk.Label(self.simple_panel, foreground='#606060',
                                           text='', wraplength=620, justify='left')
            self.simple_status.pack(anchor='w', pady=(8, 0))

            # ---- texture tab
            tt = ttk.Frame(self.nb)
            self.nb.add(tt, text='Textures')
            tl = ttk.Frame(tt)
            tl.pack(side='left', fill='y')
            self.texlist = tk.Listbox(tl, width=38, exportselection=False)
            self.texlist.pack(side='left', fill='y')
            tsb = ttk.Scrollbar(tl, command=self.texlist.yview)
            self.texlist.configure(yscrollcommand=tsb.set)
            tsb.pack(side='left', fill='y')
            self.texlist.bind('<<ListboxSelect>>', lambda e: self.show_texture())
            tr = ttk.Frame(tt)
            tr.pack(side='left', fill='both', expand=True, padx=6)
            pr = ttk.Frame(tr)
            pr.pack(fill='x')
            ttk.Label(pr, text='Palette:').pack(side='left')
            self.pal_var = tk.StringVar()
            self.pal_box = ttk.Combobox(pr, textvariable=self.pal_var, state='readonly', width=24)
            self.pal_box.pack(side='left', padx=4)
            self.pal_box.bind('<<ComboboxSelected>>', lambda e: self.show_texture())
            ttk.Button(pr, text='Import PNG…', command=self.do_import_png).pack(side='right')
            ttk.Button(pr, text='Save all PNGs…', command=self.save_all_textures).pack(side='right', padx=4)
            ttk.Button(pr, text='Save PNG…', command=self.save_texture).pack(side='right')
            self.tex_info = tk.StringVar()
            ttk.Label(tr, textvariable=self.tex_info, wraplength=520, justify='left').pack(anchor='w', pady=2)
            self.tex_canvas = tk.Canvas(tr, background='#303030', highlightthickness=0)
            self.tex_canvas.pack(fill='both', expand=True)

            # ---- text tab
            xt = ttk.Frame(self.nb)
            self.nb.add(xt, text='Text')
            xtb = ttk.Frame(xt)
            xtb.pack(fill='x')
            self.text_label = tk.StringVar(value='')
            ttk.Label(xtb, textvariable=self.text_label).pack(side='left')
            self.btn_text_save = ttk.Button(xtb, text='Save text', command=self.save_text, state='disabled')
            self.btn_text_save.pack(side='right')
            reload_button(xtb, self.reload_text).pack(side='right', padx=4)
            txtf = ttk.Frame(xt)
            txtf.pack(fill='both', expand=True)
            self.text = tk.Text(txtf, wrap='word', font=('Courier', 11), undo=True)
            xsb = ttk.Scrollbar(txtf, command=self.text.yview)
            self.text.configure(yscrollcommand=xsb.set)
            self.text.pack(side='left', fill='both', expand=True)
            xsb.pack(side='right', fill='y')
            self.text.bind('<<Modified>>', self.on_text_modified)
            self.text.bind('<Control-s>', lambda e: (self.save_text(), 'break')[1])

            # ---- rooms tab (.roo / Global.ROO)
            rt = ttk.Frame(self.nb)
            self.nb.add(rt, text='Rooms (.ROO)')
            rbar = ttk.Frame(rt)
            rbar.pack(fill='x')
            ttk.Button(rbar, text='Show all rooms', command=self.show_all_rooms).pack(side='left')
            ttk.Button(rbar, text='Zoom to room', command=self.zoom_room).pack(side='left', padx=4)
            self.rooms_hint = tk.StringVar(
                value='Open a level\'s Global.ROO in the list on the left to see and edit its room boxes.')
            ttk.Label(rt, textvariable=self.rooms_hint, foreground='#606060', wraplength=780,
                      justify='left').pack(anchor='w', pady=(4, 4))
            rf = ttk.PanedWindow(rt, orient='vertical')
            rf.pack(fill='both', expand=True)
            tablef = ttk.Frame(rf)
            rf.add(tablef, weight=3)
            cols = ('idx', 'name', 'flags', 'doors', 'x0', 'y0', 'z0', 'x1', 'y1', 'z1', 'size')
            heads = ('#', 'room', 'flags', 'doors', 'min X', 'min Y', 'min Z', 'max X', 'max Y', 'max Z', 'size (X x Y x Z)')
            widths = (34, 130, 52, 52, 66, 66, 66, 66, 66, 66, 150)
            self.room_tree = ttk.Treeview(tablef, columns=cols, show='headings', selectmode='browse', height=8)
            for c, hd, wd in zip(cols, heads, widths):
                self.room_tree.heading(c, text=hd)
                self.room_tree.column(c, width=wd, stretch=False, anchor='w' if c == 'name' else 'center')
            rsb = ttk.Scrollbar(tablef, command=self.room_tree.yview)
            self.room_tree.configure(yscrollcommand=rsb.set)
            self.room_tree.pack(side='left', fill='both', expand=True)
            rsb.pack(side='right', fill='y')
            self.room_tree.bind('<<TreeviewSelect>>', self.on_room_select)
            self.room_entries = []
            portalf = ttk.Frame(rf)
            rf.add(portalf, weight=1)
            pcols = ('idx', 'rooms', 'a', 'b', 'c', 'd', 'e', 'f')
            pheads = ('#', 'connects', 'x0', 'y0', 'z0', 'x1', 'y1', 'z1')
            self.portal_tree = ttk.Treeview(portalf, columns=pcols, show='headings',
                                            selectmode='browse', height=4)
            for col, hd in zip(pcols, pheads):
                self.portal_tree.heading(col, text=hd)
                self.portal_tree.column(col, width=46 if col == 'idx' else 86,
                                        stretch=(col == 'rooms'),
                                        anchor='w' if col == 'rooms' else 'center')
            psb = ttk.Scrollbar(portalf, command=self.portal_tree.yview)
            self.portal_tree.configure(yscrollcommand=psb.set)
            self.portal_tree.pack(side='left', fill='both', expand=True)
            psb.pack(side='right', fill='y')
            viewf = ttk.Frame(rf)
            rf.add(viewf, weight=2)
            self.room_canvas = tk.Canvas(viewf, background='#202428', highlightthickness=0, height=230)
            self.room_canvas.pack(fill='both', expand=True)
            self.room_canvas.bind('<ButtonPress-1>', self.on_press)
            self.room_canvas.bind('<B1-Motion>', self.on_drag)
            self.room_canvas.bind('<ButtonRelease-1>', self.on_release)
            self.room_canvas.bind('<ButtonPress-3>', self.on_press_r)
            self.room_canvas.bind('<B3-Motion>', self.on_drag_r)
            self.room_canvas.bind('<ButtonRelease-3>', self.on_release_r)
            self.room_canvas.bind('<MouseWheel>', self.on_wheel)
            self.room_canvas.bind('<Button-4>', lambda e: self.zoom_by(1.1))
            self.room_canvas.bind('<Button-5>', lambda e: self.zoom_by(1 / 1.1))
            self.room_canvas.bind('<Configure>', lambda e: self.redraw())
            ef = ttk.LabelFrame(rt, text=' Selected room box (level units, stored with 1/4096 precision) ',
                                padding=6)
            ef.pack(fill='x', pady=(6, 0))
            for k, ax in enumerate(('X', 'Y', 'Z')):
                ttk.Label(ef, text=ax).grid(row=0, column=k + 1)
            ttk.Label(ef, text='Min').grid(row=1, column=0, sticky='e', padx=(0, 6))
            ttk.Label(ef, text='Max').grid(row=2, column=0, sticky='e', padx=(0, 6))
            for i in range(6):
                ent = ttk.Entry(ef, textvariable=self.room_vars[i], width=13)
                ent.grid(row=1 + i // 3, column=1 + i % 3, padx=3, pady=2, sticky='w')
                self.room_entries.append(ent)
            self.room_tree.bind('<Double-1>', lambda e: self.room_entries[0].focus_set())
            ttk.Button(ef, text='Apply box and save', command=self.apply_room_box).grid(
                row=1, column=4, rowspan=2, padx=(10, 0))
            ttk.Label(ef, text='Name').grid(row=3, column=0, sticky='e', padx=(0, 6), pady=(6, 0))
            self.room_name_entry = ttk.Entry(ef, textvariable=self.room_name_var, width=18)
            self.room_name_entry.grid(row=3, column=1, columnspan=2, sticky='w', pady=(6, 0))
            ttk.Button(ef, text='Rename room and .CVHM…', command=self.rename_room).grid(
                row=3, column=3, columnspan=2, sticky='w', padx=(8, 0), pady=(6, 0))
            ttk.Label(ef, foreground='#606060', text=(
                'The game loads <room name>.nsbmd and <room name>.cvhm from this folder, so the room name must '
                'match those filenames. "Rename" rewrites Global.ROO and renames the matching .CVHM file '
                '(a backup is kept); scripts referring to the old name are not updated. Repack the ROM to test.'),
                wraplength=780, justify='left').grid(row=4, column=0, columnspan=5, sticky='w', pady=(4, 0))

            # ---- placement tab (Objects.LP)
            pt = ttk.Frame(self.nb)
            self.nb.add(pt, text='Placement (.LP)')
            pbar = ttk.Frame(pt)
            pbar.pack(fill='x')
            ttk.Button(pbar, text='Show all', command=self.lp_show_all).pack(side='left')
            ttk.Button(pbar, text='Zoom to selection', command=self.lp_zoom_sel).pack(side='left', padx=4)
            ttk.Label(pbar, text='Show:').pack(side='left', padx=(10, 2))
            self.lp_kind_box = ttk.Combobox(pbar, textvariable=self.lp_kind, state='readonly', width=15,
                                            values=['Everything', 'Objects', 'Enemies (AI)', 'Trigger boxes'])
            self.lp_kind_box.pack(side='left')
            self.lp_kind.trace_add('write', lambda *a: self.fill_lp_place_table())
            ttk.Label(pbar, text='filter name:').pack(side='left', padx=(10, 2))
            self.lp_filter_entry = ttk.Entry(pbar, textvariable=self.lp_filter, width=22)
            self.lp_filter_entry.pack(side='left')
            self.lp_filter.trace_add('write', lambda *a: self.fill_lp_place_table())
            self.lp_hint = tk.StringVar(value=(
                'Open a level\'s Objects.LP on the left. It holds everything the level places: objects, '
                'weapons, waypoints, trigger boxes (flags 0/2), the patrol path graph (flags 5) and the '
                'enemy spawn points with their facing (flags 8). Positions are 12.12 fixed point in the '
                'same space as the collision and models.'))
            ttk.Label(pt, textvariable=self.lp_hint, foreground='#606060', wraplength=780,
                      justify='left').pack(anchor='w', pady=(4, 4))
            self.lp_canvas = tk.Canvas(pt, background='#202428', highlightthickness=0, height=250)
            self.lp_canvas.pack(fill='both', expand=True)
            self.lp_canvas.bind('<ButtonPress-1>', self.on_press)
            self.lp_canvas.bind('<B1-Motion>', self.on_drag)
            self.lp_canvas.bind('<ButtonRelease-1>', self.on_release)
            self.lp_canvas.bind('<ButtonPress-3>', self.on_press_r)
            self.lp_canvas.bind('<B3-Motion>', self.on_drag_r)
            self.lp_canvas.bind('<ButtonRelease-3>', self.on_release_r)
            self.lp_canvas.bind('<MouseWheel>', self.on_wheel)
            self.lp_canvas.bind('<Button-4>', lambda e: self.zoom_by(1.1))
            self.lp_canvas.bind('<Button-5>', lambda e: self.zoom_by(1 / 1.1))
            self.lp_canvas.bind('<Configure>', lambda e: self.redraw())
            inner = ttk.Notebook(pt)
            inner.pack(fill='both', expand=True, pady=(4, 0))
            self.lp_inner = inner

            # ---- placements page
            pp = ttk.Frame(inner)
            inner.add(pp, text='Placements')
            pf = ttk.PanedWindow(pp, orient='vertical')
            pf.pack(fill='both', expand=True)
            tablef = ttk.Frame(pf)
            pf.add(tablef, weight=3)
            cols = ('idx', 'h1', 'name', 'template', 'x', 'y', 'z')
            heads = ('#', 'id', 'name (CodeStrings.CHR)', 'template', 'X', 'Y', 'Z')
            widths = (34, 44, 150, 200, 70, 70, 70)
            self.lp_place_tree = ttk.Treeview(tablef, columns=cols, show='headings', selectmode='browse',
                                               height=8)
            for c, hd, wd in zip(cols, heads, widths):
                self.lp_place_tree.heading(c, text=hd)
                self.lp_place_tree.column(c, width=wd, stretch=(c == 'template'),
                                          anchor='w' if c in ('name', 'template') else 'center')
            tsb = ttk.Scrollbar(tablef, command=self.lp_place_tree.yview)
            self.lp_place_tree.configure(yscrollcommand=tsb.set)
            self.lp_place_tree.pack(side='left', fill='both', expand=True)
            tsb.pack(side='right', fill='y')
            self.lp_place_tree.bind('<<TreeviewSelect>>', self.on_lp_place_select)
            self.lp_place_tree.bind('<Double-1>', lambda e: self.lp_focus_sel())
            ppan = ttk.LabelFrame(pp, text=' Selected placement ', padding=6)
            ppan.pack(fill='x', pady=(6, 0))
            for k, ax in enumerate(('X', 'Y', 'Z')):
                ttk.Label(ppan, text=ax).grid(row=0, column=k + 1)
            ttk.Label(ppan, text='Position').grid(row=1, column=0, sticky='e', padx=(0, 6))
            for i in range(3):
                ent = ttk.Entry(ppan, textvariable=self.lp_vars[i], width=11)
                ent.grid(row=1, column=1 + i, padx=3, pady=2, sticky='w')
            ttk.Label(ppan, text='Facing').grid(row=2, column=0, sticky='e', padx=(0, 6))
            self.lp_angle_ent = ttk.Entry(ppan, textvariable=self.lp_vars[3], width=11)
            self.lp_angle_ent.grid(row=2, column=1, padx=3, pady=2, sticky='w')
            ttk.Label(ppan, text='brads (4096 = 360°)').grid(row=2, column=2, columnspan=2,
                                                            sticky='w', padx=3)
            ttk.Label(ppan, text='Box').grid(row=2, column=3, sticky='e')
            self.lp_box_vars = [tk.StringVar() for _ in range(3)]     # half X, half Z, height
            for i in range(3):
                ttk.Entry(ppan, textvariable=self.lp_box_vars[i], width=8).grid(
                    row=2, column=4 + i, padx=3, pady=2, sticky='w')
            ttk.Label(ppan, text='half X / half Z / height').grid(row=2, column=7, sticky='w')
            ttk.Button(ppan, text='Apply and save', command=self.lp_apply_save).grid(
                row=1, column=8, rowspan=2, padx=(10, 0))
            qb = ttk.Frame(ppan)
            qb.grid(row=3, column=0, columnspan=10, sticky='w', pady=(6, 0))
            ttk.Button(qb, text='Add placement…', command=self.lp_add_placement).pack(side='left')
            ttk.Button(qb, text='Duplicate placement…', command=self.lp_duplicate_placement).pack(
                side='left', padx=6)
            ttk.Button(qb, text='Delete placement', command=self.lp_delete_placement).pack(side='left')
            ttk.Label(ppan, foreground='#606060', text=(
                'Coordinates are the level\'s world space. "Apply and save" rewrites the file (a backup is '
                'kept); repack the ROM to test it. Enemies store a facing; trigger boxes store a '
                'centred box.')).grid(row=4, column=0, columnspan=10, sticky='w', pady=(4, 0))

            # ---- paths page
            qp = ttk.Frame(inner)
            inner.add(qp, text='Paths')
            qf = ttk.PanedWindow(qp, orient='vertical')
            qf.pack(fill='both', expand=True)
            qtablef = ttk.Frame(qf)
            qf.add(qtablef, weight=3)
            qcols = ('node', 'x', 'y', 'z', 'deg')
            qheads = ('node', 'X', 'Y', 'Z', 'links')
            qwidths = (60, 90, 90, 90, 60)
            self.lp_path_tree = ttk.Treeview(qtablef, columns=qcols, show='tree headings',
                                             selectmode='browse', height=9)
            self.lp_path_tree.heading('#0', text='path')
            self.lp_path_tree.column('#0', width=170, stretch=True, anchor='w')
            for c, hd, wd in zip(qcols, qheads, qwidths):
                self.lp_path_tree.heading(c, text=hd)
                self.lp_path_tree.column(c, width=wd, stretch=False, anchor='center')
            qsb = ttk.Scrollbar(qtablef, command=self.lp_path_tree.yview)
            self.lp_path_tree.configure(yscrollcommand=qsb.set)
            self.lp_path_tree.pack(side='left', fill='both', expand=True)
            qsb.pack(side='right', fill='y')
            self.lp_path_tree.bind('<<TreeviewSelect>>', self.on_lp_path_select)
            self.lp_path_tree.bind('<Double-1>', lambda e: self.lp_focus_sel())
            qpan = ttk.LabelFrame(qp, text=' Selected path node ', padding=6)
            qpan.pack(fill='x', pady=(6, 0))
            for k, ax in enumerate(('X', 'Y', 'Z')):
                ttk.Label(qpan, text=ax).grid(row=0, column=k + 1)
            self.lp_pvars = [tk.StringVar() for _ in range(3)]
            for i in range(3):
                ttk.Entry(qpan, textvariable=self.lp_pvars[i], width=11).grid(
                    row=1, column=1 + i, padx=3, pady=2, sticky='w')
            ttk.Button(qpan, text='Apply and save', command=self.lp_path_apply_save).grid(
                row=1, column=4, padx=(10, 0))
            qb2 = ttk.Frame(qpan)
            qb2.grid(row=2, column=0, columnspan=5, sticky='w', pady=(6, 0))
            ttk.Button(qb2, text='Add node', command=self.lp_path_add_node).pack(side='left')
            ttk.Button(qb2, text='Remove node', command=self.lp_path_del_node).pack(side='left', padx=4)
            ttk.Button(qb2, text='Add path', command=self.lp_path_add_path).pack(side='left', padx=4)
            ttk.Button(qb2, text='Delete path', command=self.lp_path_del_path).pack(side='left', padx=4)
            qb3 = ttk.Frame(qpan)
            qb3.grid(row=3, column=0, columnspan=5, sticky='w', pady=(4, 0))
            ttk.Button(qb3, text='Link nodes…', command=self.lp_path_add_edge).pack(side='left')
            ttk.Button(qb3, text='Unlink', command=self.lp_path_del_edge).pack(side='left', padx=4)
            ttk.Label(qb3, foreground='#606060', text=(
                '  Edges are stored in both directions and their lengths are rewritten when you apply. '
                'The AI uses these graphs to walk patrol routes.')).pack(side='left', padx=6)

            # ---- data tab (.char .plt .ico .crt .nsbca .nslbc .tex)
            dt = ttk.Frame(self.nb)
            self.nb.add(dt, text='Data')
            self.data_tab = dt
            dbar = ttk.Frame(dt)
            dbar.pack(fill='x')
            self.data_label = tk.StringVar(value=(
                'Advanced mode: open .char/.plt/.ico, .crt, animations, .nslbc, .tex or credits.bin.'))
            ttk.Label(dbar, textvariable=self.data_label).pack(side='left')
            self.btn_data_reload = reload_button(dbar, self.reload_data)
            self.btn_data_reload.pack(side='right')
            self.btn_data_png = ttk.Button(dbar, text='Save PNG…', command=self.save_data_png,
                                           state='disabled')
            self.btn_data_png.pack(side='right', padx=4)
            self.btn_data_export_all = ttk.Button(dbar, text='Export PNGs…',
                                                  command=self.export_menu_tex, state='disabled')
            self.btn_data_export_all.pack(side='right', padx=4)
            self.btn_data_import = ttk.Button(dbar, text='Import PNG…', command=self.import_data_png,
                                              state='disabled')
            self.btn_data_import.pack(side='right')

            # Palette chips are shown only for .plt files.
            self.data_pal_bar = ttk.Frame(dt)
            palhdr = ttk.Frame(self.data_pal_bar)
            palhdr.pack(fill='x')
            ttk.Label(palhdr, text='Palette (click a colour to change it):').pack(side='left')
            self.btn_pal_apply = ttk.Button(palhdr, text='Apply palette and save',
                                            command=self.apply_data_palette)
            self.btn_pal_apply.pack(side='left', padx=8)
            chips = ttk.Frame(self.data_pal_bar)
            chips.pack(fill='x', pady=(2, 2))
            self.data_swatches = []
            for i in range(16):
                b = tk.Button(chips, text=str(i), width=2, relief='solid', borderwidth=1,
                              font=('Consolas', 8),
                              command=lambda i=i: self.edit_palette_color(i))
                b.pack(side='left', padx=1)
                self.data_swatches.append(b)
            self.data_pal_bar.pack_forget()

            pfb = ttk.LabelFrame(dt, text=' Byte patch (a backup is kept in _backup) ', padding=6)
            pfb.pack(side='bottom', fill='x', pady=(6, 0))
            ttk.Label(pfb, text='Offset (hex)').grid(row=0, column=0, sticky='e')
            self.data_patch_off = tk.StringVar(value='0')
            ttk.Entry(pfb, textvariable=self.data_patch_off, width=10).grid(
                row=0, column=1, padx=4)
            ttk.Label(pfb, text='Bytes (hex)').grid(row=0, column=2, sticky='e')
            self.data_patch_bytes = tk.StringVar()
            ttk.Entry(pfb, textvariable=self.data_patch_bytes, width=44).grid(
                row=0, column=3, padx=4, sticky='ew')
            ttk.Button(pfb, text='Apply patch', command=self.apply_data_patch).grid(
                row=0, column=4, padx=(8, 0))
            ttk.Label(pfb, foreground='#606060', text=(
                'Example: offset 200, bytes 00 FF 7A. The bytes are written into the file; '
                'The reload button (\u21bb) re-reads it. The hex view below is read-only.'), wraplength=780,
                justify='left').grid(row=1, column=0, columnspan=5, sticky='w', pady=(3, 0))
            pfb.columnconfigure(3, weight=1)

            db = ttk.PanedWindow(dt, orient='horizontal')
            db.pack(fill='both', expand=True, pady=(4, 0))
            self.data_split = db
            dl = ttk.Frame(db)
            db.add(dl, weight=2)
            ttk.Label(dl, text='File information', font=('Segoe UI', 9, 'bold')).pack(fill='x')
            smf = ttk.Frame(dl)
            smf.pack(fill='both', expand=True)
            self.data_summary = tk.Text(smf, width=40, wrap='word', state='disabled',
                                        background='#ffffff', foreground='#000000',
                                        relief='solid', borderwidth=1, font=('Consolas', 9))
            ssb = ttk.Scrollbar(smf, command=self.data_summary.yview)
            self.data_summary.configure(yscrollcommand=ssb.set)
            ssb.pack(side='right', fill='y')
            self.data_summary.pack(side='left', fill='both', expand=True)
            dr = ttk.Frame(db)
            db.add(dr, weight=5)
            self.data_nb = ttk.Notebook(dr)
            self.data_nb.pack(fill='both', expand=True)
            prev = ttk.Frame(self.data_nb, padding=2)
            self.data_nb.add(prev, text='Preview')
            self.data_preview_page = prev
            self.data_note = tk.StringVar(value='')
            ttk.Label(prev, textvariable=self.data_note, foreground='#606060').pack(anchor='w')
            # Navigation bar for Menus/menu.tex (hidden for other files).
            self.menu_nav = ttk.Frame(prev)
            self.menu_nav_label = tk.StringVar(value='Image 0 / 0')
            ttk.Button(self.menu_nav, text='◀  Prev', width=9,
                       command=self.menu_prev).pack(side='left', padx=(0, 4))
            ttk.Label(self.menu_nav, textvariable=self.menu_nav_label,
                      width=34, anchor='center').pack(side='left')
            ttk.Button(self.menu_nav, text='Next  ▶', width=9,
                       command=self.menu_next).pack(side='left', padx=(4, 8))
            ttk.Button(self.menu_nav, text='Save this PNG…',
                       command=self.save_current_menu_png).pack(side='left')
            self.menu_nav.pack_forget()
            self.data_preview = tk.Canvas(prev, background='#303030', highlightthickness=1,
                                          highlightbackground='#7a7a7a')
            self.data_preview.pack(fill='both', expand=True)
            self.data_preview.bind('<Configure>', lambda e: self._draw_data_preview())
            prev.bind('<Left>', self.on_menu_arrow)
            prev.bind('<Right>', self.on_menu_arrow)
            self.bind('<Left>', self.on_menu_arrow)
            self.bind('<Right>', self.on_menu_arrow)
            hx = ttk.Frame(self.data_nb, padding=2)
            self.data_nb.add(hx, text='Bytes (hex)')
            hbar = ttk.Frame(hx)
            hbar.pack(fill='x')
            ttk.Label(hbar, text='From offset (hex)').pack(side='left')
            self.data_hex_off_var = tk.StringVar(value='0')
            ttk.Entry(hbar, textvariable=self.data_hex_off_var, width=9).pack(side='left', padx=4)
            ttk.Button(hbar, text='Go', width=4,
                       command=self.goto_data_hex).pack(side='left')
            ttk.Button(hbar, text='◀ 8 KB',
                       command=lambda: self.page_data_hex(-1)).pack(side='left', padx=(8, 2))
            ttk.Button(hbar, text='8 KB ▶',
                       command=lambda: self.page_data_hex(1)).pack(side='left')
            self.data_hex_range = tk.StringVar(value='')
            ttk.Label(hbar, textvariable=self.data_hex_range,
                      foreground='#606060').pack(side='left', padx=8)
            self.data_hex = tk.Text(hx, wrap='none', state='disabled', font=('Consolas', 9),
                                    background='#ffffff', foreground='#000000',
                                    relief='solid', borderwidth=1)
            hsb = ttk.Scrollbar(hx, command=self.data_hex.yview)
            self.data_hex.configure(yscrollcommand=hsb.set)
            hsb.pack(side='right', fill='y')
            self.data_hex.pack(side='left', fill='both', expand=True)

            # Structured view / edit of the decoded fields of data files.
            st = ttk.Frame(self.data_nb, padding=2)
            self.data_nb.add(st, text='Structured')
            sf = ttk.Frame(st)
            sf.pack(fill='both', expand=True)
            self.struct_tree = ttk.Treeview(sf, show='headings', height=12)
            stsb = ttk.Scrollbar(sf, command=self.struct_tree.yview)
            self.struct_tree.configure(yscrollcommand=stsb.set)
            stsb.pack(side='right', fill='y')
            self.struct_tree.pack(side='left', fill='both', expand=True)
            self.struct_tree.bind('<<TreeviewSelect>>', self.on_struct_select)
            sef = ttk.LabelFrame(st, text=' Edit selected field (a backup is kept) ', padding=6)
            sef.pack(side='bottom', fill='x', pady=(6, 0))
            self.struct_hint = tk.StringVar(value='')
            ttk.Label(sef, textvariable=self.struct_hint, foreground='#606060',
                      wraplength=700).grid(row=0, column=0, columnspan=3, sticky='w')
            ttk.Label(sef, text='Value').grid(row=1, column=0, sticky='e')
            self.struct_value = tk.StringVar()
            self.struct_entry = ttk.Entry(sef, textvariable=self.struct_value, width=58)
            self.struct_entry.grid(row=1, column=1, padx=4, sticky='ew')
            self.btn_struct_apply = ttk.Button(sef, text='Apply edit',
                                               command=self.apply_struct_edit, state='disabled')
            self.btn_struct_apply.grid(row=1, column=2, padx=(8, 0))
            sef.columnconfigure(1, weight=1)
            self.struct_rows = {}

            # ---- dedicated structured editors for Templates.CRT and Script.NSLBC
            def _make_editor_page(tab_text, columns, hint, widths):
                page = ttk.Frame(self.data_nb, padding=2)
                self.data_nb.add(page, text=tab_text)
                bar = ttk.Frame(page)
                bar.pack(fill='x')
                label = tk.StringVar(value=hint)
                ttk.Label(bar, textvariable=label).pack(side='left')
                findbar = ttk.Frame(page)
                findbar.pack(fill='x', pady=(2, 0))
                ttk.Label(findbar, text='Find:').pack(side='left')
                search = tk.StringVar()
                box = ttk.Entry(findbar, textvariable=search, width=32)
                box.pack(side='left', padx=(4, 2))
                ttk.Button(findbar, text='Clear', width=7,
                           command=lambda: search.set('')).pack(side='left')
                match_var = tk.StringVar()
                matches = ttk.Label(findbar, textvariable=match_var, foreground='#606060')
                matches.pack(side='left', padx=8)
                pan = ttk.PanedWindow(page, orient='horizontal')
                pan.pack(fill='both', expand=True, pady=(4, 0))
                left, right = ttk.Frame(pan), ttk.Frame(pan)
                pan.add(left, weight=3)
                pan.add(right, weight=4)
                tree = ttk.Treeview(left, columns=columns, show='tree headings', height=12)
                tree.heading('#0', text='Section / item')
                tree.column('#0', width=250, stretch=True)
                for c, wd in zip(columns, widths):
                    tree.heading(c, text=c.capitalize())
                    tree.column(c, width=wd, stretch=(c == columns[0]))
                tsb = ttk.Scrollbar(left, command=tree.yview)
                tree.configure(yscrollcommand=tsb.set)
                tree.pack(side='left', fill='both', expand=True)
                tsb.pack(side='right', fill='y')
                frame = ttk.LabelFrame(right, text=' Selected item ', padding=6)
                frame.pack(fill='both', expand=True)
                slot = dict(page=page, label=label, tree=tree, frame=frame,
                            search=search, search_box=box, matches=match_var,
                            default=hint, vars={}, current=None, doc=None, items={},
                            groups=(), values_for=None, children_for=None, on_select=None)
                search.trace_add('write', lambda *_a, s=slot: self.on_editor_search(s))
                box.bind('<Return>', lambda _e, s=slot: self.editor_select_first(s))
                return slot

            crt_hint = ('Open Templates.CRT to edit object/AI templates, AI character models '
                        'and Help Hint Panel text.')
            self.crt_slot = _make_editor_page(
                'CRT templates', ('hash', 'model', 'index'), crt_hint, (120, 130, 70))
            self.crt_slot['tree'].bind('<<TreeviewSelect>>', self.on_crt_select)
            self.crt_slot['on_select'] = self.on_crt_select
            nslbc_hint = ('Open a level\'s Script.NSLBC to edit callbacks, script instructions '
                          'and their strings. (Find can search opcodes such as TIMER.)')
            self.nslbc_slot = _make_editor_page(
                'Script', ('hash', 'offset', 'length'), nslbc_hint, (110, 80, 70))
            self.nslbc_slot['tree'].bind('<<TreeviewSelect>>', self.on_nslbc_select)
            self.nslbc_slot['on_select'] = self.on_nslbc_select

            # ---- names tab (CodeStrings.CHR)
            ct = ttk.Frame(self.nb)
            self.nb.add(ct, text='Names (.CHR)')
            cbar = ttk.Frame(ct)
            cbar.pack(fill='x')
            self.chr_label = tk.StringVar(value=(
                'Open a level\'s CodeStrings.CHR in the list on the left to see and edit its names.'))
            ttk.Label(cbar, textvariable=self.chr_label).pack(side='left')
            self.btn_chr_reload = reload_button(cbar, self.reload_chr)
            self.btn_chr_reload.pack(side='right')
            self.btn_chr_add = ttk.Button(cbar, text='Add name…', command=self.add_chr_name,
                                          state='disabled')
            self.btn_chr_add.pack(side='right', padx=4)

            cef = ttk.LabelFrame(ct, text=' Selected name ', padding=6)
            cef.pack(side='bottom', fill='x', pady=(6, 0))
            ttk.Label(cef, text='Index').grid(row=0, column=0, sticky='e')
            self.chr_index_var = tk.StringVar(value='—')
            ttk.Label(cef, textvariable=self.chr_index_var, width=5).grid(
                row=0, column=1, sticky='w', padx=(4, 12))
            ttk.Label(cef, text='Name (latin-1)').grid(row=0, column=2, sticky='e')
            self.chr_name_var = tk.StringVar()
            self.chr_entry = ttk.Entry(cef, textvariable=self.chr_name_var)
            self.chr_entry.grid(row=0, column=3, sticky='ew', padx=4)
            self.btn_chr_save = ttk.Button(cef, text='Apply and save', command=self.save_chr_name,
                                           state='disabled')
            self.btn_chr_save.grid(row=0, column=4, padx=(8, 0))
            ttk.Label(cef, foreground='#606060', text=(
                'CodeStrings.CHR is the name table that Objects.LP points into (its "id" column). '
                'Changing a name keeps every id, so placements keep working and the table may grow '
                'or shrink. Use "Add name…" to append; existing entries are never reordered or '
                'deleted. A backup is kept in _backup.'), wraplength=760,
                justify='left').grid(row=1, column=0, columnspan=5, sticky='w', pady=(4, 0))
            cef.columnconfigure(3, weight=1)
            self.chr_name_var.trace_add('write', self._on_chr_edit)

            cf = ttk.Frame(ct)
            cf.pack(fill='both', expand=True, pady=(4, 0))
            cols = ('idx', 'offset', 'length', 'used', 'name')
            heads = ('#', 'offset', 'bytes', 'used by', 'name')
            widths = (46, 72, 52, 60, 300)
            self.chr_tree = ttk.Treeview(cf, columns=cols, show='headings',
                                         selectmode='browse', height=10)
            for c, hd, wd in zip(cols, heads, widths):
                self.chr_tree.heading(c, text=hd)
                self.chr_tree.column(c, width=wd, stretch=(c == 'name'),
                                     anchor='w' if c == 'name' else 'center')
            csb = ttk.Scrollbar(cf, command=self.chr_tree.yview)
            self.chr_tree.configure(yscrollcommand=csb.set)
            csb.pack(side='right', fill='y')
            self.chr_tree.pack(side='left', fill='both', expand=True)
            self.chr_tree.bind('<<TreeviewSelect>>', self.on_chr_select)
            self.chr_tree.bind('<Double-1>', lambda e: self.chr_entry.focus_set())

            # ---- sounds tab (.sd / .sdat)
            st = ttk.Frame(self.nb)
            self.nb.add(st, text='Sounds')
            self.sound_nb = ttk.Notebook(st)
            self.sound_nb.pack(fill='both', expand=True)

            # page 1: the named sounds in a .sdat
            sp = ttk.Frame(self.sound_nb, padding=2)
            self.sound_nb.add(sp, text='Sounds (.sdat)')
            sbar = ttk.Frame(sp)
            self.sound_label = tk.StringVar(value=(
                'Open Sounds\\Sound_All.sdat (or its .sd) in the list on the left.'))
            ttk.Label(sp, textvariable=self.sound_label).pack(fill='x', anchor='w')
            sbar.pack(fill='x', pady=(2, 0))
            self.btn_sound_reload = reload_button(sbar, self.reload_sounds)
            self.btn_sound_reload.pack(side='right')
            self.btn_sound_export_all = ttk.Button(sbar, text='Export all WAVs…',
                                                   command=self.export_all_sounds,
                                                   state='disabled')
            self.btn_sound_export_all.pack(side='right', padx=4)
            self.btn_sound_export = ttk.Button(sbar, text='Export WAV…',
                                               command=self.export_sound_wav,
                                               state='disabled')
            self.btn_sound_export.pack(side='right')
            self.btn_sound_rename = ttk.Button(sbar, text='Rename…',
                                               command=self.rename_sound,
                                               state='disabled')
            self.btn_sound_rename.pack(side='right', padx=4)
            self.btn_sound_replace = ttk.Button(sbar, text='Replace with WAV…',
                                                command=self.replace_sound_wav,
                                                state='disabled')
            self.btn_sound_replace.pack(side='right')
            self.btn_sound_stop = ttk.Button(sbar, text='Stop', width=6,
                                             command=self.stop_sound, state='disabled')
            self.btn_sound_stop.pack(side='right', padx=4)
            self.btn_sound_play = ttk.Button(sbar, text='Play', width=6,
                                             command=self.play_sound, state='disabled')
            self.btn_sound_play.pack(side='right')

            filt = ttk.Frame(sp)
            filt.pack(fill='x', pady=(3, 2))
            ttk.Label(filt, text='filter:').pack(side='left')
            self.sound_filter.trace_add('write', lambda *a: self.fill_sound_list())
            ttk.Entry(filt, textvariable=self.sound_filter).pack(side='left', fill='x',
                                                                 expand=True, padx=4)

            spw = ttk.PanedWindow(sp, orient='horizontal')
            spw.pack(fill='both', expand=True)
            sl = ttk.Frame(spw)
            spw.add(sl, weight=3)
            cols = ('name', 'kind', 'sample', 'rate', 'length')
            heads = ('sound name', 'kind', 'sample', 'Hz', 'seconds')
            widths = (150, 52, 82, 48, 62)
            self.sound_tree = ttk.Treeview(sl, columns=cols, show='headings',
                                           selectmode='browse', height=11)
            for c, hd, wd in zip(cols, heads, widths):
                self.sound_tree.heading(c, text=hd)
                self.sound_tree.column(c, width=wd, minwidth=30 if c != 'name' else 40,
                                       stretch=(c == 'name'),
                                       anchor='w' if c == 'name' else 'center')
            ssl = ttk.Scrollbar(sl, command=self.sound_tree.yview)
            self.sound_tree.configure(yscrollcommand=ssl.set)
            ssl.pack(side='right', fill='y')
            self.sound_tree.pack(side='left', fill='both', expand=True)
            self.sound_tree.bind('<<TreeviewSelect>>', self.on_sound_select)
            self.sound_tree.bind('<Double-1>', lambda e: self.play_sound())

            sr = ttk.Frame(spw)
            spw.add(sr, weight=2)

            def _initial_sash(e, _done=[False]):
                # start with the list taking ~65% so the info panel is the skinnier side
                if not _done[0] and e.width > 300:
                    _done[0] = True
                    spw.sashpos(0, int(e.width * 0.49))
            spw.bind('<Configure>', _initial_sash, add='+')
            ttk.Label(sr, text='Sound information', font=('Segoe UI', 9, 'bold')).pack(fill='x')
            inf = ttk.Frame(sr)
            inf.pack(fill='both', expand=True)
            self.sound_info = tk.Text(inf, height=9, width=36, wrap='word', state='disabled',
                                      font=('Consolas', 9), background='#ffffff',
                                      foreground='#000000', relief='solid', borderwidth=1)
            isb = ttk.Scrollbar(inf, command=self.sound_info.yview)
            self.sound_info.configure(yscrollcommand=isb.set)
            isb.pack(side='right', fill='y')
            self.sound_info.pack(side='left', fill='both', expand=True)
            ttk.Label(sr, text='Waveform', font=('Segoe UI', 9, 'bold')).pack(fill='x',
                                                                               pady=(5, 0))
            self.sound_wave = tk.Canvas(sr, height=90, background='#202428',
                                        highlightthickness=1, highlightbackground='#7a7a7a')
            self.sound_wave.pack(fill='x')
            self.sound_wave.bind('<Configure>', lambda e: self._draw_sound_wave())
            ttk.Label(sr, foreground='#606060', text=(
                'Play writes a temporary WAV and uses Windows sound. Music is rendered by a '
                'simple SSEQ player, so it is an approximation. A backup is kept before edits.'),
                wraplength=360, justify='left').pack(fill='x', pady=(4, 0))

            # page 2: the hash/index table in the .sd
            sdp = ttk.Frame(self.sound_nb, padding=2)
            self.sound_nb.add(sdp, text='IDs (.sd)')
            sdbar = ttk.Frame(sdp)
            sdbar.pack(fill='x')
            self.sd_label = tk.StringVar(value='Open a .sd file to see its hash/index table.')
            ttk.Label(sdbar, textvariable=self.sd_label).pack(side='left')
            self.btn_sd_reload = reload_button(sdbar, self.reload_sounds)
            self.btn_sd_reload.pack(side='right')
            sdbox = ttk.Frame(sdp)
            sdbox.pack(fill='both', expand=True, pady=(4, 0))
            self.sd_tree = ttk.Treeview(sdbox, columns=('idx', 'hash', 'name', 'type', 'sid'),
                                        show='headings', selectmode='browse', height=12)
            for c, hd, wd in zip(('idx', 'hash', 'name', 'type', 'sid'),
                                 ('#', 'name hash', 'sound name', 'kind', 'index'),
                                 (40, 100, 220, 60, 50)):
                self.sd_tree.heading(c, text=hd)
                self.sd_tree.column(c, width=wd,
                                    stretch=(c == 'name'),
                                    anchor='w' if c == 'name' else 'center')
            sdsb = ttk.Scrollbar(sdbox, command=self.sd_tree.yview)
            self.sd_tree.configure(yscrollcommand=sdsb.set)
            sdsb.pack(side='right', fill='y')
            self.sd_tree.pack(side='left', fill='both', expand=True)
            self.sd_tree.bind('<<TreeviewSelect>>', self.on_sd_select)
            sef = ttk.LabelFrame(sdp, text=' Selected .sd entry ', padding=6)
            sef.pack(side='bottom', fill='x', pady=(6, 0))
            ttk.Label(sef, text='Index').grid(row=0, column=0, sticky='e')
            self.sd_idx_var = tk.StringVar(value='—')
            ttk.Label(sef, textvariable=self.sd_idx_var, width=6).grid(row=0, column=1, sticky='w')
            ttk.Label(sef, text='Name').grid(row=0, column=2, sticky='e')
            self.sd_name_var = tk.StringVar()
            ttk.Label(sef, textvariable=self.sd_name_var, width=30, anchor='w').grid(
                row=0, column=3, sticky='w', padx=4)
            ttk.Label(sef, text='Hash (hex)').grid(row=0, column=4, sticky='e')
            self.sd_hash_var = tk.StringVar()
            ttk.Entry(sef, textvariable=self.sd_hash_var, width=12).grid(
                row=0, column=5, padx=4)
            ttk.Label(sef, text='Index used by game').grid(row=0, column=6, sticky='e')
            self.sd_id_var = tk.StringVar()
            ttk.Entry(sef, textvariable=self.sd_id_var, width=7).grid(row=0, column=7, padx=4)
            self.btn_sd_apply = ttk.Button(sef, text='Apply and save',
                                           command=self.apply_sd_entry, state='disabled')
            self.btn_sd_apply.grid(row=0, column=8, padx=(8, 0))
            ttk.Label(sef, foreground='#606060', text=(
                'Changing the index redirects that sound to another one of the same kind. '
                'Changing the hash changes which name the game looks up. A backup is kept.'),
                wraplength=820, justify='left').grid(row=1, column=0, columnspan=9,
                                                     sticky='w', pady=(4, 0))

            # ---- ARM tab (decoded ARM9 / ARM7 code)
            atf = ttk.Frame(self.nb)
            self.nb.add(atf, text='ARM')
            abar = ttk.Frame(atf)
            abar.pack(fill='x')
            ttk.Label(abar, text='CPU:').pack(side='left')
            self.arm_cpu = ttk.Combobox(abar, values=('arm9', 'arm7'), state='readonly', width=8)
            self.arm_cpu.set('arm9')
            self.arm_cpu.pack(side='left')
            self.arm_cpu.bind('<<ComboboxSelected>>', lambda e: self.arm_show())
            ttk.Button(abar, text='Reload', command=self.arm_reload).pack(side='left', padx=5)
            ttk.Button(abar, text='Save .bin', command=self.arm_save).pack(side='left')
            ttk.Button(abar, text='Repack ROM…', command=self.arm_repack).pack(side='left', padx=5)
            self.arm_info = ttk.Label(abar, text='Unpack a ROM first.', foreground='#606060')
            self.arm_info.pack(side='left', padx=10)
            af = ttk.Frame(atf)
            af.pack(fill='both', expand=True)
            self.arm_text = tk.Text(af, wrap='none', state='disabled', font=('Consolas', 9))
            asb = ttk.Scrollbar(af, command=self.arm_text.yview)
            self.arm_text.configure(yscrollcommand=asb.set)
            self.arm_text.pack(side='left', fill='both', expand=True)
            asb.pack(side='right', fill='y')
            pf = ttk.LabelFrame(atf, text=' Patch readable bytes ', padding=5)
            pf.pack(fill='x')
            ttk.Label(pf, text='Offset (hex):').grid(row=0, column=0, sticky='e')
            self.arm_off = ttk.Entry(pf, width=12)
            self.arm_off.insert(0, '0')
            self.arm_off.grid(row=0, column=1)
            ttk.Label(pf, text='Bytes (hex):').grid(row=0, column=2, sticky='e')
            self.arm_bytes = ttk.Entry(pf, width=30)
            self.arm_bytes.grid(row=0, column=3, sticky='ew')
            ttk.Button(pf, text='Apply', command=self.arm_patch).grid(row=0, column=4, padx=6)
            ttk.Label(pf, text=('ARM9 is decompressed in memory (base 0x0206F26C); patching writes '
                                'into that view. Save .bin recompresses it; Repack ROM writes a new '
                                '.nds with both ARM binaries. The listing shows the first 20,000 '
                                'instructions; `python arm_tools.py dis <work> arm9 out.txt` writes all.'),
                      foreground='#606060',
                      wraplength=760, justify='left').grid(row=1, column=0, columnspan=5,
                                                          sticky='w', pady=(4, 0))
            self.arm_images = {}

        # ------------------------------------------------------------- ARM code
        def arm_reload(self, show=True):
            work = self.work_var.get().strip()
            if not work or not os.path.isdir(work):
                self.arm_info.configure(text='Set a work folder (Unpack ROM) first.')
                return
            try:
                self.arm_images = armtools.load(work)
            except Exception as e:
                self.arm_info.configure(text='Could not load ARM binaries: %s' % e)
                return
            if show:
                self.arm_show()
            else:
                self.arm_info.configure(text='%d ARM image(s) loaded. Open the ARM tab to disassemble.'
                                        % len(self.arm_images))

        def arm_show(self):
            img = self.arm_images.get(self.arm_cpu.get())
            if img is None:
                self.arm_info.configure(text='No %s binary in the work folder.' % self.arm_cpu.get())
                return
            self.arm_info.configure(text='%s: %d bytes at 0x%08X%s' %
                                    (img.name, len(img.data), img.base,
                                     '  (patched, not saved)' if img.dirty() else ''))
            try:
                text = armtools.disassemble(img, max_lines=20000)
            except Exception as e:
                text = 'Disassembly unavailable: %s' % e
            self.arm_text.configure(state='normal')
            self.arm_text.delete('1.0', 'end')
            self.arm_text.insert('1.0', text)
            self.arm_text.configure(state='disabled')
            self.arm_text.yview('moveto', 0.0)

        def arm_patch(self):
            img = self.arm_images.get(self.arm_cpu.get())
            if img is None:
                return messagebox.showerror('ARM', 'Load the work folder first.')
            try:
                off = int(self.arm_off.get().strip(), 16)
                raw = bytes.fromhex(self.arm_bytes.get().strip().replace(' ', ''))
            except ValueError as e:
                return messagebox.showerror('ARM', 'Offset must be hex and bytes must be hex pairs.\n%s' % e)
            if off < 0 or off + len(raw) > len(img.data):
                return messagebox.showerror('ARM', 'Patch is outside the readable image (0..0x%X).'
                                            % (len(img.data) - 1))
            img.write_bytes(off, raw)
            self.log('arm: patched %d byte(s) at 0x%X in %s' % (len(raw), off, img.name))
            self.arm_show()

        def arm_save(self):
            img = self.arm_images.get(self.arm_cpu.get())
            if img is None:
                return messagebox.showerror('ARM', 'Load the work folder first.')
            try:
                n = img.save()
            except Exception as e:
                return messagebox.showerror('ARM', 'Could not write %s:\n%s' % (img.path, e))
            self.log('wrote %s (%d bytes) - use Repack ROM to put it in a new .nds'
                     % (img.path, n))
            self.arm_show()

        def arm_repack(self):
            return messagebox.showerror(
                'ARM',
                'Writing edited ARM binaries is disabled: this ROM rejects our recompressed '
                'ARM9 stream (the game white-screens). Level order changes are written safely '
                'by the normal Repack button, which patches the compressed stream in place.')
            work = self.work_var.get().strip()
            rom = self.rom_var.get().strip()
            if not work or not rom or not os.path.isfile(rom):
                return messagebox.showerror('ARM', 'Select a ROM and unpack it first.')
            out = filedialog.asksaveasfilename(title='Write ARM-aware ROM',
                                               defaultextension='.nds',
                                               filetypes=[('Nintendo DS ROM', '*.nds')])
            if not out:
                return
            self.run_job(lambda: armtools.repack_with_arm(rom, work, out, log=self.log),
                         after=lambda: self.log('ARM-aware ROM written: %s' % out))

        def report_callback_exception(self, exc, val, tb):
            msg = ''.join(traceback.format_exception(exc, val, tb))
            try:
                with open(LOGFILE, 'a') as f:
                    f.write(msg + '\n')
            except Exception:
                pass
            self.log('ERROR: %s' % val)
            self.log(msg)
            messagebox.showerror('Error', '%s\n\n(details in the log box and %s)' % (val, os.path.basename(LOGFILE)))

        # ------------------------------------------------------------- logging/jobs
        def log(self, msg):
            self.q.put(('log', str(msg)))

        def _poll(self):
            try:
                while True:
                    kind, val = self.q.get_nowait()
                    if kind == 'log':
                        self.log_text.configure(state='normal')
                        self.log_text.insert('end', val + '\n')
                        self.log_text.see('end')
                        self.log_text.configure(state='disabled')
                    elif kind == 'done':
                        self.busy = False
                        self.progress.stop()
                        if val:
                            val()
            except queue.Empty:
                pass
            self.after(100, self._poll)

        def run_job(self, fn, after=None):
            if self.busy:
                messagebox.showinfo('Busy', 'Another task is still running.')
                return
            self.busy = True
            self.progress.start(12)

            def work():
                try:
                    fn()
                except Exception as e:
                    self.log('ERROR: %s' % e)
                    if nitro_write is None or not isinstance(e, nitro_write.ImportError_):
                        self.log(traceback.format_exc())
                finally:
                    self.q.put(('done', after))
            threading.Thread(target=work, daemon=True).start()

        # ----------------------------------------------------------- ROM actions
        def pick_rom(self):
            p = filedialog.askopenfilename(title='Select GoldenEye: Rogue Agent .nds',
                                           filetypes=[('Nintendo DS ROM', '*.nds'), ('All files', '*.*')])
            if p:
                self.rom_var.set(p)
                if not self.work_var.get():
                    self.work_var.set(os.path.join(os.path.dirname(p), 'rogue_agent_extracted'))
                self.load_level_order()
                self.fill_tree()

        def pick_work(self):
            p = filedialog.askdirectory(title='Select work folder (unpacked files)')
            if p:
                self.work_var.set(p)
                self.load_level_order()
                self.fill_tree()

        def do_unpack(self):
            rom, out = self.rom_var.get().strip(), self.work_var.get().strip()
            if not os.path.isfile(rom):
                return messagebox.showerror('Unpack', 'Pick a valid .nds ROM first.')
            if not out:
                return messagebox.showerror('Unpack', 'Pick a work folder.')
            if os.path.isdir(out) and os.listdir(out):
                if not messagebox.askyesno('Unpack', 'The work folder is not empty. Files in it with the same names '
                                           'will be OVERWRITTEN (your edits would be lost). Continue?'):
                    return
            self.log('Unpacking %s …' % rom)
            self.run_job(lambda: nds_unpack.unpack(rom, out, self.log),
                         after=lambda: (self.load_level_order(), self.fill_tree(),
                                        self.arm_reload(show=False)))

        def do_repack(self):
            rom, work = self.rom_var.get().strip(), self.work_var.get().strip()
            if not os.path.isfile(rom) or not os.path.isdir(work):
                return messagebox.showerror('Repack', 'Pick the original ROM and the work folder first.')
            out = filedialog.asksaveasfilename(title='Save modified ROM as', defaultextension='.nds',
                                               initialfile='GoldenEye_RogueAgent_modded.nds',
                                               filetypes=[('Nintendo DS ROM', '*.nds')])
            if not out:
                return
            if os.path.abspath(out) == os.path.abspath(rom):
                return messagebox.showerror('Repack', 'Choose a different file name than the original ROM.')
            order = None
            if self.level_order and self.level_order != self.level_order_base:
                order = list(self.level_order)
                self.log('Repack will rewrite the ARM9 level table with the new order.')
            self.log('Repacking …')
            install = self.level_install
            if install:
                self.log('Repack will install %s at level slot %d.' % (install[1], install[0]))
            appends = list(self.level_appends)
            if appends:
                self.log('Repack will append new level slots: %s' % ', '.join(appends))
            self.run_job(lambda: nds_repack.repack_ex(rom, work, out, self.log,
                                                      level_order=order,
                                                      level_slot_path=install,
                                                      level_append=appends))

        # ---------------------------------------------------------------- tree
        def set_browse_mode(self):
            """Simple = the level folder names; Advanced = the full file tree."""
            simple = self.browse_mode.get() == 'simple'
            self.filter_hint.set('filter files (.nsbmd, .nslbc, .nsbca, .tex, barrel, ...)')
            self.canvas = self.model_canvas
            if simple:
                self.btn_level_up.pack(side='left', padx=(0, 2))
                self.btn_level_down.pack(side='left', padx=(0, 2))
                self.filter_frame.pack_forget()
                self.level_actions.pack(fill='x', before=self.tree_frame)
                # Simple mode is the level list plus the new-file controls.
                self.nb.pack_forget()
                self.simple_canvas.pack_forget()
                self.simple_panel.pack(fill='both', expand=True)
                self.fill_simple_panel()
            else:
                self.btn_level_up.pack_forget()
                self.btn_level_down.pack_forget()
                self.level_actions.pack_forget()
                self.filter_frame.pack(fill='x', before=self.tree_frame)
                self.simple_panel.pack_forget()
                self.simple_canvas.pack_forget()
                self.nb.pack(fill='both', expand=True)
                self.redraw()
            self.fill_tree()
            self._update_level_buttons()
            self.fill_simple_panel()

        def _simple_level_folder(self):
            work = self.work_var.get().strip()
            sel = self.tree.selection()
            if not work or not sel:
                return None
            name = self.tree.item(sel[0], 'text')
            folder = os.path.join(work, 'Levels', name)
            return folder if os.path.isdir(folder) else None

        def fill_simple_panel(self):
            folder = self._simple_level_folder()
            self.simple_level_label.configure(
                text=('Selected level: %s' % os.path.basename(folder)) if folder
                     else 'Select a level folder on the left.')
            state = 'normal' if folder else 'disabled'
            self.btn_new_model.configure(state=state)
            self.btn_new_collision.configure(state=state)
            name = os.path.basename(folder) if folder else ''
            idx = next((i for i, n in enumerate(self.level_order)
                        if n.lower() == name.lower()), -1)
            self.simple_pos_field.configure(
                state='normal' if idx >= 0 else 'disabled')
            self.simple_pos_var.set(str(idx + 1) if idx >= 0 else '')
            self.simple_pos_label.configure(
                text=('of %d' % len(self.level_order)) if idx >= 0
                     else ('not in the level table' if folder else ''))
            if folder:
                self.simple_name_var.set(os.path.basename(folder))
                import glob
                m = glob.glob(os.path.join(folder, '*_Mission_Eng.txt'))
                title = ''
                if m:
                    lines = open(m[0], 'rb').read().decode('latin-1').splitlines()
                    i = next((k for k, line in enumerate(lines)
                              if line.strip().lower().startswith('objectives')), None)
                    if i is not None:
                        k = i - 1
                        while k >= 0 and not lines[k].strip():
                            k -= 1
                        title = lines[k].strip() if k >= 0 else ''
                    else:
                        title = next((line.strip() for line in lines if line.strip()), '')
                self.simple_title_var.set(title)

        def do_rename_level(self):
            folder = self._simple_level_folder()
            if not folder:
                return
            name = self.simple_name_var.get().strip()
            old = os.path.basename(folder)
            if not name or name == old:
                return
            import new_level
            try:
                dst = new_level.rename_level(self.work_var.get().strip(), old, name,
                                             log=self.log)
            except Exception as e:
                return messagebox.showerror('Rename level', str(e))
            was_append = any(n.lower() == old.lower() for n in self.level_appends)
            self.level_appends = [name if n.lower() == old.lower() else n
                                  for n in self.level_appends]
            slot = next((k for k, s in enumerate(self.level_order)
                         if s.lower() == old.lower()), -1)
            if slot >= 0:
                self.level_order[slot] = name
                if not was_append:
                    self.level_install = (slot, name)
                    self.log('Repack will update the ROM path for slot %d.' % slot)
            self.save_level_order()
            self.log('renamed %s -> %s' % (old, name))
            self.fill_tree()
            for item in self.tree.get_children():
                if self.tree.item(item, 'text') == name:
                    self.tree.selection_set(item)
                    break
            self.fill_simple_panel()

        def do_set_title(self):
            folder = self._simple_level_folder()
            if not folder:
                return
            import new_level
            import glob
            work = self.work_var.get().strip()
            m = glob.glob(os.path.join(folder, '*_Mission_Eng.txt'))
            if m:
                backup_file(work, m[0])
            try:
                new_level.set_mission_title(folder, self.simple_title_var.get(), log=self.log)
            except Exception as e:
                return messagebox.showerror('Level title', str(e))

        def do_set_position(self):
            """Move the selected level to the entered position, shifting others down."""
            folder = self._simple_level_folder()
            if not folder:
                return
            name = os.path.basename(folder)
            idxs = [i for i, n in enumerate(self.level_order)
                    if n.lower() == name.lower()]
            if not idxs:
                return messagebox.showinfo('Level position',
                                           '%s is not in the level table.' % name)
            try:
                want = int(self.simple_pos_var.get().strip())
            except ValueError:
                messagebox.showerror('Level position', 'Enter a whole number.')
                self.fill_simple_panel()
                return
            self.level_order = [n for i, n in enumerate(self.level_order)
                                if i not in idxs]
            at = max(0, min(want - 1, len(self.level_order)))
            for k in range(len(idxs)):
                self.level_order.insert(min(at + k, len(self.level_order)), name)
            self.save_level_order()
            self.fill_tree()
            for iid in self.tree.get_children():
                if self.tree.item(iid, 'text') == name:
                    self.tree.selection_set(iid)
                    self.tree.see(iid)
                    break
            self.fill_simple_panel()
            self._update_level_buttons()
            self.log('level %s moved to position %d/%d. Repack to apply.'
                     % (name, at + 1, len(self.level_order)))
            self.info.set('Level table changed - Repack the ROM to apply it.')

        def refresh_tree_keep_selection(self):
            """Rebuild the tree without losing the current level selection."""
            selected = [self.tree.item(i, 'text') for i in self.tree.selection()]
            self.fill_tree()
            for name in selected:
                for iid in self.tree.get_children():
                    if self.tree.item(iid, 'text') == name:
                        self.tree.selection_add(iid)
                        self.tree.see(iid)
                        break
            self.fill_simple_panel()
            self._update_level_buttons()

        def do_new_model(self):
            folder = self._simple_level_folder()
            if not folder:
                return
            objs = filedialog.askopenfilenames(
                title='OBJ files for new .nsbmd models in %s' % os.path.basename(folder),
                filetypes=[('Wavefront OBJ', '*.obj'), ('All files', '*.*')])
            if not objs:
                return
            objs = list(objs)
            import new_level
            work = self.work_var.get().strip()

            def job():
                ok = 0
                for index, obj in enumerate(objs, 1):
                    try:
                        info = new_level.analyze_model(work, folder, obj, log=self.log)
                    except Exception as e:
                        self.log('new model FAILED for %s (could not read OBJ): %s'
                                 % (os.path.basename(obj), e))
                        continue
                    dlg = MapDialog(self, info, title='Model %d of %d: %s'
                                    % (index, len(objs), os.path.basename(obj)))
                    if dlg.result is None:
                        self.log('new model skipped: %s' % os.path.basename(obj))
                        continue
                    mapping, import_tex, disable_bb = dlg.result
                    try:
                        out, rep = new_level.create_model(
                            work, folder, obj, mapping=mapping,
                            import_textures=import_tex,
                            disable_billboards=disable_bb, log=self.log)
                        self.log('new model: %s' % out)
                        ok += 1
                    except Exception as e:
                        self.log('new model FAILED for %s: %s'
                                 % (os.path.basename(obj), e))
                self.log('models imported: %d/%d' % (ok, len(objs)))

            self.run_job(job, after=self.refresh_tree_keep_selection)

        def do_new_collision(self):
            folder = self._simple_level_folder()
            if not folder:
                return
            objs = filedialog.askopenfilenames(
                title='OBJ files for new .cvhm collision in %s' % os.path.basename(folder),
                filetypes=[('Wavefront OBJ', '*.obj'), ('All files', '*.*')])
            if not objs:
                return
            objs = list(objs)
            import new_level
            self.log('importing %d collision file(s)' % len(objs))

            def job():
                ok = 0
                for obj in objs:
                    try:
                        out = new_level.add_collision(folder, obj, log=self.log)
                        self.log('new collision: %s' % out)
                        ok += 1
                    except Exception as e:
                        self.log('new collision FAILED for %s: %s'
                                 % (os.path.basename(obj), e))
                self.log('collision files imported: %d/%d' % (ok, len(objs)))

            self.run_job(job, after=self.refresh_tree_keep_selection)

        def _paths_file(self):
            return os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                'viewer3d_data', '_pandora_paths.json')

        def save_path_locks(self):
            """Remember the current paths and which ones should auto-load."""
            if getattr(self, '_loading_paths', False):
                return
            import json
            try:
                path = self._paths_file()
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, 'w', encoding='utf-8') as f:
                    json.dump({'rom': self.rom_var.get(),
                               'work': self.work_var.get(),
                               'lock_rom': bool(self.lock_rom.get()),
                               'lock_work': bool(self.lock_work.get())}, f, indent=2)
            except Exception as e:
                self.log('could not save the path locks: %s' % e)

        def load_path_locks(self):
            """Auto-fill locked ROM/work paths; clear a lock whose path is gone."""
            import json
            self._loading_paths = True
            try:
                saved = json.load(open(self._paths_file(), encoding='utf-8'))
            except Exception:
                saved = {}
            changed = False
            for key, var, lock in (('rom', self.rom_var, self.lock_rom),
                                   ('work', self.work_var, self.lock_work)):
                if saved.get('lock_' + key):
                    path = saved.get(key) or ''
                    if path and os.path.exists(path):
                        var.set(path)
                        lock.set(True)
                    else:
                        lock.set(False)
                        self.log('locked %s path no longer exists; lock cleared.' % key)
                        changed = True
            self._loading_paths = False
            if changed:
                self.save_path_locks()

        def _level_order_file(self):
            return os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                'viewer3d_data', '_level_order.json')

        def save_level_order(self):
            """Remember the chosen order so it survives closing the editor."""
            import json
            rom = self.rom_var.get().strip()
            work = self.work_var.get().strip()
            if not (rom or work) or not self.level_order:
                return
            try:
                path = self._level_order_file()
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, 'w', encoding='utf-8') as f:
                    json.dump({'rom': os.path.abspath(rom) if rom else '',
                               'work': os.path.abspath(work) if work else '',
                               'appends': list(self.level_appends),
                               'order': self.level_order}, f, indent=2)
            except Exception as e:
                self.log('could not save the level order: %s' % e)

        def load_level_order(self):
            """Read the game's order from the ARM9 level table, then any saved order."""
            import json
            rom = self.rom_var.get().strip()
            self.level_order_base = []
            work = self.work_var.get().strip()
            if os.path.isdir(work):
                try:
                    images = armtools.load(work)
                    if 'arm9' in images:
                        self.level_order_base = armtools.read_level_order(images['arm9'])
                except Exception as e:
                    self.log('could not read the ARM9 level table: %s' % e)
            if not self.level_order_base and os.path.isfile(rom):
                try:
                    self.level_order_base = level_order.read(rom)
                except Exception as e:
                    self.log('could not read the ROM directory order: %s' % e)
            if not self.level_order_base:
                lv = os.path.join(self.work_var.get().strip(), 'Levels')
                try:
                    self.level_order_base = sorted(
                        d for d in os.listdir(lv) if os.path.isdir(os.path.join(lv, d)))
                except OSError:
                    pass
            self.level_order = list(self.level_order_base)
            try:
                saved = json.load(open(self._level_order_file(), encoding='utf-8'))
                order = saved.get('order') or []
                base_lower = {n.lower() for n in self.level_order_base}
                saved_lower = {n.lower() for n in order}
                # The order file is global.  Accept it whenever it contains
                # every level in the current work folder, regardless of which
                # of ROM / work is locked this session.
                if order and base_lower.issubset(saved_lower):
                    self.level_order = list(order)
                    # Levels in the saved order that are not in the ROM table
                    # are appended ones; restore the pending append list.
                    extras = [n for n in order if n.lower() not in base_lower]
                    extras = [n for n in extras
                              if os.path.isdir(os.path.join(work, 'Levels', n))]
                    self.level_appends = extras or [
                        n for n in (saved.get('appends') or [])
                        if os.path.isdir(os.path.join(work, 'Levels', n))]
            except Exception:
                pass
            self._update_level_buttons()
            self.fill_simple_panel()

        def _update_level_buttons(self):
            simple = self.browse_mode.get() == 'simple'
            sel = self.tree.selection()
            name = self.tree.item(sel[0], 'text') if sel else ''
            idx = next((i for i, n in enumerate(self.level_order)
                        if n.lower() == name.lower()), -1)
            self.btn_level_up.configure(
                state='normal' if simple and idx > 0 else 'disabled')
            self.btn_level_down.configure(
                state='normal' if simple and 0 <= idx < len(self.level_order) - 1 else 'disabled')
            self.btn_level_reset.configure(
                state='normal' if simple and self.level_order != self.level_order_base else 'disabled')
            self.btn_level_add.configure(state='normal' if simple else 'disabled')
            work = self.work_var.get().strip()
            backup = os.path.join(work, '_backup', 'Levels')
            has_backup = os.path.isdir(backup) and any(
                os.path.isdir(os.path.join(backup, d)) for d in os.listdir(backup))
            self.btn_level_restore.configure(
                state='normal' if simple and has_backup else 'disabled')
            can_remove = bool(name and os.path.isdir(
                os.path.join(work, 'Levels', name)))
            self.btn_level_del.configure(
                state='normal' if simple and can_remove else 'disabled')

        def reset_level_order(self):
            self.level_order = list(self.level_order_base)
            for name in self.level_appends:
                if name not in self.level_order:
                    self.level_order.append(name)
            self.save_level_order()
            self.fill_tree()
            self.log('level order reset to the original ROM order. Repack to apply.')
            self._update_level_buttons()

        def add_level(self):
            """Append a bare new level slot (no dialog, no copied template)."""
            if self.browse_mode.get() != 'simple':
                return
            work = self.work_var.get().strip()
            lv = os.path.join(work, 'Levels')
            if not os.path.isdir(lv):
                return messagebox.showerror('Add level', 'No Levels folder in the work folder.')
            if len(self.level_appends) >= 7:
                return messagebox.showerror(
                    'Add level', 'Only seven new slots can be appended (the ARM9 path area is finite).')
            import new_level
            names = [d for d in os.listdir(lv) if os.path.isdir(os.path.join(lv, d))]
            i = 9
            while '%d_0_NewLevel' % i in names:
                i += 1
            name = '%d_0_NewLevel' % i
            try:
                new_level.create_level(work, name, log=self.log)
            except Exception as e:
                return messagebox.showerror('Add level', 'Could not create the level:\n%s' % e)
            self.level_appends.append(name)
            self.level_order.append(name)
            self.save_level_order()
            self.log('appended a blank level %s at position %d/%d. Repack will add its ROM '
                     'table slot; use the Simple-mode controls to build models and collision.'
                     % (name, len(self.level_order), len(self.level_order)))
            self.fill_tree()
            self.fill_simple_panel()

        def remove_level(self):
            """Move a level folder out of the work folder (kept under _backup)."""
            if self.browse_mode.get() != 'simple':
                return
            sel = self.tree.selection()
            if not sel:
                return
            name = self.tree.item(sel[0], 'text')
            work = self.work_var.get().strip()
            src = os.path.join(work, 'Levels', name)
            if not os.path.isdir(src):
                return
            dst = os.path.join(work, '_backup', 'Levels', name)
            try:
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                if os.path.isdir(dst):
                    shutil.rmtree(dst)
                shutil.move(src, dst)
            except Exception as e:
                return messagebox.showerror('Remove level', 'Could not remove it:\n%s' % e)
            if self.level_install and self.level_install[1].lower() == name.lower():
                self.level_install = None
            self.level_appends = [n for n in self.level_appends
                                  if n.lower() != name.lower()]
            self.level_order = [n for n in self.level_order if n.lower() != name.lower()]
            self.save_level_order()
            self.log('removed level folder %s (backup kept). Repack to rebuild the ROM.' % name)
            self.fill_tree()
            self._update_level_buttons()

        def restore_level(self):
            """Move a level folder back from _backup/Levels."""
            if self.browse_mode.get() != 'simple':
                return
            work = self.work_var.get().strip()
            backup = os.path.join(work, '_backup', 'Levels')
            if not os.path.isdir(backup):
                return messagebox.showinfo('Restore level', 'No backed-up levels found.')
            names = sorted(d for d in os.listdir(backup)
                           if os.path.isdir(os.path.join(backup, d)))
            if not names:
                return messagebox.showinfo('Restore level', 'No backed-up levels found.')
            dlg = RestoreLevelDialog(self, names)
            if not dlg.result:
                return
            name = dlg.result
            src = os.path.join(backup, name)
            dst = os.path.join(work, 'Levels', name)
            if os.path.exists(dst):
                dlg = RestoreConflictDialog(self, name)
                if not dlg.result:
                    return
                if dlg.result == 'new':
                    i = 1
                    while os.path.exists(dst + '_restored' + (str(i) if i > 1 else '')):
                        i += 1
                    dst += '_restored' + (str(i) if i > 1 else '')
            try:
                if os.path.isdir(dst):
                    shutil.rmtree(dst)
                shutil.move(src, dst)
            except Exception as e:
                return messagebox.showerror('Restore level', 'Could not restore it:\n%s' % e)
            restored = os.path.basename(dst)
            if restored not in self.level_order:
                self.level_order.append(restored)
                self.save_level_order()
            self.log('restored %s from _backup/Levels%s.'
                     % (restored, '' if restored == name else ' as %s' % restored))
            self.fill_tree()
            for iid in self.tree.get_children():
                if self.tree.item(iid, 'text') == restored:
                    self.tree.selection_set(iid)
                    self.tree.see(iid)
                    break
            self.fill_simple_panel()
            self._update_level_buttons()

        def move_level(self, delta):
            """Swap the selected level with its neighbour in Simple mode."""
            if self.browse_mode.get() != 'simple':
                return
            sel = self.tree.selection()
            if not sel:
                return
            name = self.tree.item(sel[0], 'text')
            idxs = [k for k, n in enumerate(self.level_order)
                    if n.lower() == name.lower()]
            if not idxs:
                return messagebox.showinfo(
                    'Move level',
                    '%s is not in the game\'s level table, so it cannot be moved in the '
                    'in-game order. Only the 24 levels in the ARM9 table can be reordered.'
                    % name, parent=self)
            if any(not (0 <= k + delta < len(self.level_order)) for k in idxs):
                return
            # Some maps appear twice in the table (multiplayer + VR); move all
            # their records together.  Iterate away from the direction of travel.
            for i in (idxs if delta < 0 else idxs[::-1]):
                j = i + delta
                self.level_order[i], self.level_order[j] = self.level_order[j], self.level_order[i]
            i = idxs[0]
            self.fill_tree()
            for iid in self.tree.get_children():
                if self.tree.item(iid, 'text') == name:
                    self.tree.selection_set(iid)
                    self.tree.see(iid)
                    break
            self.save_level_order()
            self.log('level %s moved to position %d/%d in the game\'s level table. '
                     'Repack to write the change into ARM9.' % (name, j + 1, len(self.level_order)))
            self.info.set('Level table changed - Repack the ROM to apply it.')
            self._update_level_buttons()
            self.fill_simple_panel()

        def _fill_level_list(self, root, flt):
            """Simple mode: show only the folder names under <work folder>/Levels."""
            lv = os.path.join(root, 'Levels')
            if not os.path.isdir(lv):
                self.info.set('No Levels folder in %s  -  switch to Advanced to browse the files.'
                              % root)
                return
            actual = [d for d in os.listdir(lv) if os.path.isdir(os.path.join(lv, d))]
            by_lower = {d.lower(): d for d in actual}
            names = []
            for n in self.level_order:
                actual_name = by_lower.get(n.lower())
                if actual_name and actual_name not in names:
                    names.append(actual_name)
            names += [d for d in sorted(actual) if d not in names]
            shown = [d for d in names if not flt or flt in d.lower()]
            for d in shown:
                self.tree.insert('', 'end', text=d)
            self.info.set('%d level folder(s) in %s' % (len(shown), lv))

        def fill_tree(self):
            self.tree.delete(*self.tree.get_children())
            self.tree_paths = {}
            root = self.work_var.get().strip()
            if not os.path.isdir(root):
                return
            flt = self.filter_var.get().strip().lower()
            if self.browse_mode.get() == 'simple':
                self._fill_level_list(root, flt)
                return
            dirs = {'': ''}

            def ensure(rel):
                if rel in dirs:
                    return dirs[rel]
                parent = ensure(os.path.dirname(rel))
                iid = self.tree.insert(parent, 'end', text=os.path.basename(rel) + '/', open=bool(flt))
                dirs[rel] = iid
                return iid

            n = 0
            for r, ds, fs in os.walk(root):
                ds[:] = sorted(d for d in ds if d != '_backup')
                for f in sorted(fs):
                    if flt and flt not in f.lower():
                        continue
                    rel = os.path.relpath(r, root)
                    rel = '' if rel == '.' else rel
                    iid = self.tree.insert(ensure(rel), 'end', text=f)
                    self.tree_paths[iid] = os.path.join(r, f)
                    n += 1
            self.info.set('%d files in %s' % (n, root))

        def on_tree_double_click(self, event):
            """Simple mode: double-click a level name -> open it in the 3D viewer window."""
            if self.browse_mode.get() != 'simple':
                return
            iid = self.tree.identify_row(event.y)
            work = self.work_var.get().strip()
            if not iid or not os.path.isdir(os.path.join(work, 'Levels')):
                return
            name = self.tree.item(iid, 'text')
            try:
                import viewer3d_launcher as launcher
            except Exception as e:
                return messagebox.showerror('3D viewer', 'Keep the viewer3d_*.py files next to this file (%s: %s)'
                                            % (type(e).__name__, e))
            err = launcher.open_level(work, name)
            if err:
                messagebox.showerror('3D viewer', err)
            else:
                self.log('opening %s in the 3D viewer' % name)

        def on_select(self, _e=None):
            self._update_level_buttons()
            self.fill_simple_panel()
            sel = self.tree.selection()
            if not sel or sel[0] not in self.tree_paths:
                return
            if not self._confirm_discard_text():
                return
            if self.chr_dirty and not messagebox.askyesno(
                    'Names', 'Discard the change you typed for name %s?' % self.chr_index):
                return
            if self._room_dirty() and not messagebox.askyesno(
                    'Rooms', 'Discard the room box values you typed but did not save?'):
                return
            self.load_path(self.tree_paths[sel[0]])

        def _confirm_discard_text(self):
            if self.text_dirty and self.text_path:
                return messagebox.askyesno('Text', 'Discard the unsaved changes to %s?'
                                           % os.path.basename(self.text_path))
            return True

        def _has_backup(self, path):
            work = self.work_var.get().strip()
            return os.path.exists(backup_path(work, path)) if path else False

        def load_path(self, path, tex_index=None, editor_restore=None):
            self._editor_restore = editor_restore
            low = path.lower()
            self.cur_path = path
            self.loaded = None
            self.collision = None
            self.roo = None
            self.roo_room = None
            self.roo_base_view = None
            self.placement = None
            self.lp_view_tris = []
            self.base_view = None
            if getattr(self, 'lp_place_tree', None) is not None:
                self.lp_place_tree.delete(*self.lp_place_tree.get_children())
                self.lp_path_tree.delete(*self.lp_path_tree.get_children())
                self.lp_hint.set('Open a level\'s Objects.LP on the left to see and edit its enemy and '
                                 'object placements and its patrol paths.')
                for v in self.lp_vars:
                    v.set('')
                for v in self.lp_pvars:
                    v.set('')
                for v in self.lp_box_vars:
                    v.set('')
            self.room_tree.delete(*self.room_tree.get_children())
            self.portal_tree.delete(*self.portal_tree.get_children())
            self.rooms_hint.set('Open a level\'s Global.ROO in the list on the left to see and edit its room boxes.')
            for v in self.room_vars:
                v.set('')
            self.view_tris = []
            self.view_attrs = []
            self.stop_animation(quiet=True)
            self._last_tex = None
            self.canvas.delete('all')
            if self.room_canvas is not None:
                self.room_canvas.delete('all')
            self.texlist.delete(0, 'end')
            self.tex_canvas.delete('all')
            self.pal_box['values'] = ()
            self.pal_var.set('')
            self.tex_info.set('')
            self._set_text('', False)
            self._clear_data()
            self._clear_chr()
            self.stop_sound()
            self._clear_sounds()
            self.btn_revert.configure(state='normal' if self._has_backup(path) else 'disabled')
            name = os.path.basename(path)
            if low.endswith(('.nsbca', '.nsbma', '.nsbta', '.nsbtp')):
                if self.open_animation_file(path):
                    return
            if soundmod.is_sound_file(path):
                self.load_sounds(path)
                return
            if low.endswith(('.txt', '.lvl')):
                try:
                    txt, info = read_text_doc(path)
                except Exception as e:
                    self.info.set('%s: could not read (%s)' % (name, e))
                    return
                self.text_path, self.text_info = path, info
                self._set_text(txt, True)
                self.text_label.set('%s  (%s line endings, %s) - editable'
                                    % (name, 'CRLF' if info['newline'] == '\r\n' else 'LF', info['encoding']))
                if low.endswith('.lvl'):
                    sections = extra_files.lvl_sections(txt)
                    self.info.set('%s  -  level text, %d section(s): %s'
                                  % (name, len(sections), ', '.join(sections)))
                else:
                    self.info.set('%s  -  text, %d lines, %d characters'
                                  % (name, txt.count('\n') + 1, len(txt)))
                self.nb.select(2)
                return
            if extra_files.is_data_file(path):
                self.load_data(path)
                return
            if low.endswith('.chr'):
                self.load_chr(path)
                return
            if low.endswith('.cvhm'):
                try:
                    col = collision.parse(path)
                except Exception as e:
                    self.info.set('%s: could not parse collision (%s)' % (name, e))
                    return
                self.collision = col
                self.view_tris = col.triangles()
                self.view_attrs = [f for m in col.meshes for f in m.attrs]
                self.view = bounds(self.view_tris)
                self.base_view = self.view
                parts = ', '.join('%s: %d verts / %d tris' % (m.name, len(m.verts), len(m.tris))
                                  for m in col.meshes)
                self.info.set('%s  -  collision v%d, %d triangle(s)  -  %s  -  flags %s'
                              % (name, col.version, len(self.view_tris), parts,
                                 col.flagged_triangles()))
                self.nb.select(0)
                self.reset_view()
                return
            if low.endswith('.lp'):
                try:
                    lp = lpmod.parse(path)
                except Exception as e:
                    self.info.set('%s: could not parse placement file (%s)' % (name, e))
                    return
                self.lp_load(path, lp)
                return
            if low.endswith('.roo'):
                try:
                    roo = collision.Roo(open(path, 'rb').read(), path)
                except Exception as e:
                    self.info.set('%s: not a level room table (%s)' % (name, e))
                    return
                self.roo = roo
                self.roo_room = 0 if roo.rooms else None
                self.roo_base_view = boxes_bounds([r['box'] for r in roo.rooms])
                self.view = self.roo_base_view
                self.base_view = self.view
                self.fill_rooms()
                self.rooms_hint.set(
                    '%s: %d room box(es). Pick a room, then edit its Min/Max values below. The game only '
                    'runs collision inside the room the player is in, so each box has to contain the '
                    'walkable area of that room. The pink markers are the decoded door/portal graph.'
                    % (name, roo.room_count))
                self.info.set('%s  -  %d room box(es), %d portal(s), room table version %d'
                              % (name, roo.room_count, len(roo.portals), roo.version))
                self.nb.select(3)
                self.reset_view()
                return
            if not (low.endswith('.nsbmd') or low.endswith('.nsbtx')):
                self.info.set('%s  (%d bytes) - no preview for this type' % (name, os.path.getsize(path)))
                return
            try:
                self.loaded = Loaded(path)
            except Exception as e:
                self.info.set('%s: could not parse (%s)' % (name, e))
                return
            L = self.loaded
            if L.tex_path and L.tex_path != path and self._has_backup(L.tex_path):
                self.btn_revert.configure(state='normal')
            tris = L.triangles() if L.models else []
            self.view_tris = tris
            self.view = bounds(tris)
            self.base_view = self.view
            msg = name
            if L.models:
                msg += '  -  %d model(s), %d triangles' % (len(L.models), len(tris))
            msg += '  -  %d textures (%s)' % (len(L.tex.textures) if L.tex else 0, L.tex_source or 'none')
            self.info.set(msg)
            if L.tex:
                for t in L.tex.textures:
                    self.texlist.insert('end', '%s   [%s %dx%d]' % (t.name, FMT_NAMES.get(t.fmt, t.fmt), t.w, t.h))
                self.pal_box['values'] = list(L.tex.palettes.keys())
                if self.texlist.size():
                    i = tex_index if tex_index is not None and tex_index < self.texlist.size() else 0
                    self.texlist.selection_set(i)
                    self.show_texture()
            self.nb.select(0 if L.models else 1)
            self.reset_view()
            if low.endswith('.nsbmd'):
                self.auto_load_animation(path)          # no file picking needed

        def _set_text(self, txt, editable=False):
            self.text.configure(state='normal')
            self.text.delete('1.0', 'end')
            self.text.insert('1.0', txt)
            self.text.edit_modified(False)
            self.text.edit_reset()
            self.text.configure(state='normal' if editable else 'disabled')
            self.text_dirty = False
            self.btn_text_save.configure(state='disabled')
            if not editable:
                self.text_path, self.text_info = None, None
                self.text_label.set('')

        def on_text_modified(self, _e=None):
            if self.text.edit_modified():
                self.text.edit_modified(False)      # fires again, then it is already False
                if self.text_path:
                    self.text_dirty = True
                    self.btn_text_save.configure(state='normal')

        def save_text(self):
            if not self.text_path or not self.text_info:
                return
            txt = self.text.get('1.0', 'end-1c')
            try:
                data = encode_text_doc(txt, self.text_info)
            except UnicodeEncodeError:
                return messagebox.showerror(
                    'Save text', 'This file uses %s and cannot store the characters you typed.\n'
                    'Only ASCII / latin-1 text can be written back into it.' % self.text_info['encoding'])
            work = self.work_var.get().strip()
            try:
                backup_file(work, self.text_path)
                with open(self.text_path, 'wb') as f:
                    f.write(data)
            except Exception as e:
                return messagebox.showerror('Save text', 'Could not save:\n%s' % e)
            self.text_dirty = False
            self.btn_text_save.configure(state='disabled')
            self.btn_revert.configure(state='normal' if self._has_backup(self.text_path) else 'disabled')
            self.log('saved %s (%d bytes)' % (self.text_path, len(data)))
            self.log('Repack the ROM to test it.')

        def reload_text(self):
            if not self.text_path:
                return
            if self.text_dirty and not messagebox.askyesno(
                    'Reload', 'Discard the unsaved changes to %s?' % os.path.basename(self.text_path)):
                return
            self.load_path(self.text_path)

        # ------------------------------------------------------- sounds (.sd / .sdat)
        def _clear_sounds(self):
            self.sound_table = None
            self.sound_archive = None
            self.sound_sels = {}
            self.sound_sel = None
            self.sound_paths = {}
            self.sound_table_sels = {}
            self.sd_row_by_index = {}
            self._sound_wave_samples = None
            self.sound_tree.delete(*self.sound_tree.get_children())
            self.sd_tree.delete(*self.sd_tree.get_children())
            self._set_readonly_text(self.sound_info, '')
            self.sound_wave.delete('all')
            self.sound_label.set('Open Sounds\\Sound_All.sdat (or its .sd) in the list on the left.')
            self.sd_label.set('Open a .sd file to see its hash/index table.')
            self.sd_idx_var.set('—')
            self.sd_name_var.set('')
            self.sd_hash_var.set('')
            self.sd_id_var.set('')
            for b in (self.btn_sound_play, self.btn_sound_stop, self.btn_sound_export,
                      self.btn_sound_export_all, self.btn_sound_replace,
                      self.btn_sound_rename, self.btn_sd_apply):
                b.configure(state='disabled')

        def load_sounds(self, path):
            name = os.path.basename(path)
            try:
                table, arch = soundmod.open_sound(path)
            except Exception as e:
                self.info.set('%s: could not read sound file (%s)' % (name, e))
                return
            self.sound_table, self.sound_archive = table, arch
            self.sound_paths = {'sd': table.path if table else None,
                                'sdat': arch.path if arch else None}
            parts = []
            if arch:
                parts.append('%d sounds (%d music, %d effects, %d samples)' %
                             (len(arch.sounds),
                              len([s for s in arch.sounds if s.kind == 'music']),
                              len([s for s in arch.sounds if s.kind == 'sfx']),
                              sum(len(a['samples']) for a in arch.swar)))
            if table:
                parts.append('%d name ids' % table.count)
            self.info.set('%s  -  %s' % (name, ', '.join(parts)))
            self.sound_label.set('%s  -  %s' % (name, ', '.join(parts)))
            self.sd_label.set('%s  -  %s' % (
                os.path.basename(table.path) if table else name,
                'name hash -> index table' if table else 'no .sd table found'))
            self._set_readonly_text(self.sound_info, arch.describe() if arch else
                                    (table.describe() if table else ''))
            self.fill_sound_list()
            self.fill_sd_table()
            self.sound_filter.set('')
            rows = self.sound_tree.get_children()
            if rows:
                self.sound_tree.selection_set(rows[0])
                self.on_sound_select()
                self.sound_nb.select(0)
            elif self.sound_table:
                srows = self.sd_tree.get_children()
                if srows:
                    self.sd_tree.selection_set(srows[0])
                    self.on_sd_select()
                self.sound_nb.select(1)
            self.nb.select(7)

        def reload_sounds(self):
            if self.cur_path and soundmod.is_sound_file(self.cur_path):
                self.load_path(self.cur_path)

        def fill_sound_list(self):
            tree = self.sound_tree
            tree.delete(*tree.get_children())
            self.sound_sels = {}
            arch = self.sound_archive
            if not arch:
                return
            flt = self.sound_filter.get().strip().lower()
            for s in arch.sounds:
                if flt and flt not in s.name.lower():
                    continue
                w = s.sample
                sample = ('%s #%d' % (w.type_name().split()[0], w.index)) if w else '—'
                rate = str(w.rate) if w else '—'
                dur = '%.2f' % s.duration if s.duration else '—'
                iid = tree.insert('', 'end', values=(
                    s.name, 'music' if s.kind == 'music' else 'effect', sample, rate, dur))
                self.sound_sels[iid] = s

        def fill_sd_table(self):
            tree = self.sd_tree
            tree.delete(*tree.get_children())
            self.sound_table_sels = {}
            self.sd_row_by_index = {}
            table = self.sound_table
            if not table:
                return
            names = {}
            arch = self.sound_archive
            if arch:
                for s in arch.sounds:
                    names[soundmod.java31(s.name)] = (s.name, 'music' if s.kind == 'music' else 'effect')
                for nm in arch.all_names:
                    names.setdefault(soundmod.java31(nm), (nm, 'name'))
                    names.setdefault(soundmod.java31(nm.upper()), (nm, 'name'))
            for e in table.entries:
                nm, kind = names.get(e['hash'], ('?', '—'))
                iid = tree.insert('', 'end', values=(
                    e['index'], '%08X' % e['hash'], nm, kind, e['id']))
                self.sound_table_sels[iid] = e['index']
                self.sd_row_by_index[e['index']] = iid

        def on_sound_select(self, _e=None):
            sel = self.sound_tree.selection()
            s = self.sound_sels.get(sel[0]) if sel else None
            self.sound_sel = s
            if not s:
                self._set_readonly_text(self.sound_info, self.sound_archive.describe()
                                        if self.sound_archive else '')
                self._sound_wave_samples = None
                self.sound_wave.delete('all')
                return
            self._set_readonly_text(self.sound_info, self.sound_archive.describe_sound(s))
            for b in (self.btn_sound_play, self.btn_sound_export, self.btn_sound_export_all):
                b.configure(state='normal')
            self.btn_sound_replace.configure(state='normal' if s.sample else 'disabled')
            self.btn_sound_rename.configure(state='normal')
            self._sound_wave_samples = s.sample.samples if s.sample else None
            self._draw_sound_wave()
            if self.sound_table:
                e = soundmod.sd_entry_for_name(self.sound_table, s.name)
                row = self.sd_row_by_index.get(e['index']) if e else None
                if row:
                    self.sd_tree.selection_set(row)
                    self.sd_tree.see(row)

        def on_sd_select(self, _e=None):
            sel = self.sd_tree.selection()
            idx = self.sound_table_sels.get(sel[0]) if sel else None
            if idx is None or not self.sound_table:
                return
            e = self.sound_table.entries[idx]
            vals = self.sd_tree.item(sel[0], 'values')
            self.sd_idx_var.set(str(idx))
            self.sd_name_var.set(vals[2] if len(vals) > 2 else '')
            self.sd_hash_var.set('%08X' % e['hash'])
            self.sd_id_var.set(str(e['id']))
            self.btn_sd_apply.configure(state='normal')

        def apply_sd_entry(self):
            sel = self.sd_tree.selection()
            idx = self.sound_table_sels.get(sel[0]) if sel else None
            if idx is None or not self.sound_table:
                return
            txt = self.sd_hash_var.get().strip().lower()
            if txt.startswith('0x'):
                txt = txt[2:]
            try:
                h = int(txt, 16)
                sid = int(self.sd_id_var.get().strip(), 0)
            except ValueError:
                return messagebox.showerror('Save .sd', 'The hash must be hexadecimal and the '
                                            'index a number.')
            if not 0 <= h <= 0xffffffff or not 0 <= sid <= 0xffff:
                return messagebox.showerror('Save .sd', 'The hash or index is out of range.')
            try:
                new = self.sound_table.set_field(idx, hash_value=h, sid=sid)
            except Exception as e:
                return messagebox.showerror('Save .sd', str(e))
            path = self.sound_table.path
            try:
                backup_file(self.work_var.get().strip(), path)
                with open(path, 'wb') as f:
                    f.write(new)
            except Exception as e:
                return messagebox.showerror('Save .sd', 'Could not write the file:\n%s' % e)
            self.log('updated .sd entry %d (hash 0x%08X, index %d)' % (idx, h, sid))
            self.load_path(path)

        def _draw_sound_wave(self):
            c = self.sound_wave
            c.delete('all')
            w = max(1, c.winfo_width())
            h = max(1, c.winfo_height())
            smp = getattr(self, '_sound_wave_samples', None)
            if not smp:
                c.create_text(w // 2, h // 2, anchor='center', fill='#9aa0a6',
                              text='No raw sample (sequenced music) - press Play to render',
                              font=('Segoe UI', 9))
                return
            step = max(1, len(smp) // max(1, w))
            mid = h / 2.0
            for x in range(0, max(1, w)):
                lo = x * step
                hi = min(len(smp), lo + step)
                if lo >= hi:
                    break
                chunk = smp[lo:hi]
                a = min(chunk) / 32768.0 * (h / 2 - 4)
                b = max(chunk) / 32768.0 * (h / 2 - 4)
                c.create_line(x, mid - b, x, mid - a, fill='#6cc644')

        def _temp_wav(self, samples, rate):
            import tempfile
            path = os.path.join(tempfile.gettempdir(), 'pandora_sound_%d.wav' % os.getpid())
            soundmod.write_wav(path, samples, rate)
            self._sound_temp_wav = path
            return path

        def play_sound(self):
            s = self.sound_sel
            if not s or not self.sound_archive:
                return
            self.log('rendering %s ...' % s.name)
            self.update_idletasks()
            try:
                smp, rate = self.sound_archive.render(s, max_seconds=20)
            except Exception as e:
                return messagebox.showerror('Play', str(e))
            if not smp:
                return messagebox.showerror('Play', 'This sound produced no audio.')
            self._sound_wave_samples = smp
            self._draw_sound_wave()
            path = self._temp_wav(smp, rate)
            try:
                import winsound
                winsound.PlaySound(None, winsound.SND_PURGE)
                winsound.PlaySound(path, winsound.SND_FILENAME | winsound.SND_ASYNC)
                self.btn_sound_stop.configure(state='normal')
                self.log('playing %s (%.2f s at %d Hz)' % (s.name, len(smp) / float(rate), rate))
            except Exception as e:
                self.log('playback unavailable (%s); use Export WAV' % e)
                messagebox.showinfo('Play', 'Audio playback is not available here (%s).\n'
                                    'Use "Export WAV" and open the file in another player.' % e)

        def stop_sound(self):
            try:
                import winsound
                winsound.PlaySound(None, winsound.SND_PURGE)
            except Exception:
                pass
            try:
                self.btn_sound_stop.configure(state='disabled')
            except Exception:
                pass

        def _sound_file_name(self, s):
            return ''.join(ch if (ch.isalnum() or ch in '_-') else '_' for ch in s.name)

        def export_sound_wav(self):
            s = self.sound_sel
            if not s or not self.sound_archive:
                return
            p = filedialog.asksaveasfilename(
                title='Export %s as WAV' % s.name, defaultextension='.wav',
                initialfile=self._sound_file_name(s) + '.wav',
                filetypes=[('WAV audio', '*.wav'), ('All files', '*.*')])
            if not p:
                return
            limit = min(300, max(30, (s.duration or 60) + 1))
            try:
                smp, rate = self.sound_archive.render(s, max_seconds=limit)
                soundmod.write_wav(p, smp, rate)
                self.log('exported %s -> %s (%.2f s)' % (s.name, p, len(smp) / float(rate)))
            except Exception as e:
                messagebox.showerror('Export WAV', str(e))

        def export_all_sounds(self):
            arch = self.sound_archive
            if not arch:
                return
            folder = filedialog.askdirectory(title='Export all sounds as WAV')
            if not folder:
                return

            def job():
                n = 0
                for s in arch.sounds:
                    limit = min(300, max(30, (s.duration or 60) + 1))
                    smp, rate = arch.render(s, max_seconds=limit)
                    if smp:
                        soundmod.write_wav(os.path.join(folder, self._sound_file_name(s) + '.wav'),
                                           smp, rate)
                        n += 1
                self.log('exported %d WAV file(s) to %s' % (n, folder))

            self.run_job(job)

        def replace_sound_wav(self):
            s = self.sound_sel
            path = self.sound_paths.get('sdat')
            if not s or not s.sample or not path:
                return messagebox.showinfo('Replace sound', 'Select a sound that has a raw sample.')
            p = filedialog.askopenfilename(
                title='WAV to replace %s' % s.name,
                filetypes=[('WAV audio', '*.wav'), ('All files', '*.*')])
            if not p:
                return
            if not messagebox.askyesno(
                    'Replace sound',
                    'Replace the sample of "%s" with:\n%s\n\n'
                    'The WAV is resampled to the game rate and encoded to IMA-ADPCM. '
                    'The .sdat grows; a backup is kept in _backup.'
                    % (s.name, p)):
                return
            work = self.work_var.get().strip()
            arc, si = s.sample.archive, s.sample.index

            def job():
                new = self.sound_archive.replace_sample(arc, si, p)
                oldsize = os.path.getsize(path)
                backup_file(work, path)
                with open(path, 'wb') as f:
                    f.write(new)
                self.log('replaced sample for %s with %s (%s -> %s bytes)' %
                         (s.name, os.path.basename(p), format(oldsize, ','),
                          format(len(new), ',')))

            self.run_job(job, after=lambda: self.load_path(path))

        def rename_sound(self):
            s = self.sound_sel
            if not s:
                return
            new = simpledialog.askstring(
                'Rename sound',
                'New name for "%s" (latin-1, any length):' % s.name,
                initialvalue=s.name)
            if not new or new == s.name:
                return
            try:
                sdat_new, h_old, h_new = self.sound_archive.rename(s.name, new)
            except Exception as e:
                return messagebox.showerror('Rename sound', str(e))
            sd_path = self.sound_paths.get('sd')
            sd_new = None
            if self.sound_table:
                e = soundmod.sd_entry_for_name(self.sound_table, s.name)
                if e:
                    # Effects are hashed from the upper-case name.
                    old_upper = soundmod.java31(s.name.upper()) == e['hash'] and \
                        soundmod.java31(s.name) != e['hash']
                    h = soundmod.java31(new.upper()) if old_upper else h_new
                    sd_new = self.sound_table.set_field(e['index'], hash_value=h)
            work = self.work_var.get().strip()
            sdat_path = self.sound_paths['sdat']
            try:
                if sd_new is not None:
                    backup_file(work, sd_path)
                    with open(sd_path, 'wb') as f:
                        f.write(sd_new)
                if sdat_new is not None:
                    backup_file(work, sdat_path)
                    with open(sdat_path, 'wb') as f:
                        f.write(sdat_new)
            except Exception as e:
                return messagebox.showerror('Rename sound', 'Could not save:\n%s' % e)
            self.log('renamed %s -> %s' % (s.name, new))
            self.load_path(sdat_path or sd_path)

        # ------------------------------------------------------- data files view
        def _set_readonly_text(self, widget, text):
            widget.configure(state='normal')
            widget.delete('1.0', 'end')
            widget.insert('1.0', text)
            widget.configure(state='disabled')

        def _clear_data(self):
            self.data = None
            self.data_raw = b''
            self.data_hex_off = 0
            self.data_palette = None
            self.data_char_raw = None
            self.btn_data_import.configure(state='disabled')
            self.btn_data_png.configure(state='disabled')
            self.btn_data_export_all.configure(state='disabled')
            self.data_label.set('Open a .char, .plt, .ico, .crt, .nsbca/.nsbma/.nsbta/.nsbtp, '
                                '.nslbc, .tex or credits.bin file in Advanced mode.')
            self.data_note.set('')
            self.data_pal_bar.pack_forget()
            self.struct_rows = {}
            self.struct_tree['columns'] = ()
            for iid in self.struct_tree.get_children():
                self.struct_tree.delete(iid)
            self.struct_value.set('')
            self.struct_hint.set('')
            self.btn_struct_apply.configure(state='disabled')
            restore = getattr(self, '_editor_restore', None)
            for slot in (self.crt_slot, self.nslbc_slot):
                slot.update(vars={}, current=None, doc=None, items={},
                            groups=(), values_for=None, children_for=None)
                if not (restore and restore[0] is slot):
                    slot['search'].set('')
                for iid in slot['tree'].get_children():
                    slot['tree'].delete(iid)
                for w in slot['frame'].winfo_children():
                    w.destroy()
                slot['matches'].set('')
                slot['label'].set(slot['default'])
            self._set_readonly_text(self.data_summary, '')
            self.data_preview.delete('all')
            self.data_photo = None
            self.menu_images = []
            self.menu_index = 0
            self.menu_nav.pack_forget()
            self._set_hex_text('', 0)

        def _fill_struct(self, path, raw):
            cols, rows = structured_edit.build_rows(path, raw)
            self.struct_rows = {}
            if not cols:
                self.struct_tree['columns'] = ()
                for iid in self.struct_tree.get_children():
                    self.struct_tree.delete(iid)
                self.btn_struct_apply.configure(state='disabled')
                return False
            self.struct_tree['columns'] = cols
            for c in cols:
                self.struct_tree.heading(c, text=c)
                self.struct_tree.column(c, width=160, stretch=(c == cols[0]))
            for iid in self.struct_tree.get_children():
                self.struct_tree.delete(iid)
            for i, r in enumerate(rows):
                iid = self.struct_tree.insert('', 'end', values=r['values'])
                self.struct_rows[iid] = r
            self.struct_value.set('')
            self.struct_hint.set('%d editable/viewable field(s). Select one to see its current '
                                 'value and format.' % len(rows))
            self.btn_struct_apply.configure(state='disabled')
            return True

        def on_struct_select(self, _event=None):
            sel = self.struct_tree.selection()
            if not sel:
                return
            r = self.struct_rows.get(sel[0])
            if not r:
                return
            self.struct_value.set(r['text'])
            editable = r['kind'] != 'none'
            self.btn_struct_apply.configure(state='normal' if editable else 'disabled')
            self.struct_hint.set('%s   %s' % (r['hint'] or r['kind'],
                                              'offset 0x%X' % r['off'] if r['off'] else ''))

        def apply_struct_edit(self):
            sel = self.struct_tree.selection()
            if not sel or not self.cur_path:
                return
            r = self.struct_rows.get(sel[0])
            if not r:
                return
            try:
                new = structured_edit.apply_edit(self.cur_path, self.data_raw, r,
                                                 self.struct_value.get())
            except Exception as e:
                messagebox.showerror('Edit field', str(e))
                return
            if not messagebox.askyesno(
                    'Edit field',
                    'Change "%s" to "%s" at 0x%X?\n\nA copy of the original is kept in _backup.'
                    % (r['kind'], self.struct_value.get(), r['off'])):
                return
            work = self.work_var.get().strip()
            try:
                backup_file(work, self.cur_path)
                with open(self.cur_path, 'wb') as f:
                    f.write(new)
            except Exception as e:
                return messagebox.showerror('Edit field', 'Could not save:\n%s' % e)
            self.log('edited %s at 0x%X (%s)' % (os.path.basename(self.cur_path),
                                                 r['off'], r['kind']))
            self.log('Repack the ROM to test it.')
            self.load_path(self.cur_path)

        # ------------------------------------------ CRT / NSLBC structured editors
        def _fill_editor(self, slot, doc, groups, values_for, children_for=None):
            """Fill one of the dedicated Data-tab trees from a structured model."""
            for w in slot['frame'].winfo_children():
                w.destroy()
            slot.update(vars={}, current=None, doc=doc, items={}, groups=groups,
                        values_for=values_for, children_for=children_for)
            return self._redraw_editor(slot)

        def _redraw_editor(self, slot):
            """Rebuild the tree, keeping only items matching the Find box."""
            tree = slot['tree']
            for iid in tree.get_children():
                tree.delete(iid)
            slot.update(items={}, current=None)
            doc = slot['doc']
            if doc is None or not slot['groups']:
                slot['matches'].set('')
                return 0
            q = slot['search'].get().strip().lower()
            values_for, children_for = slot['values_for'], slot['children_for']

            def matches(entry):
                if not q:
                    return True
                bits = [entry['title']] + [str(f['value']) for f in entry['fields']]
                bits += [str(v) for v in values_for(entry)]
                return q in ' '.join(bits).lower()

            total = 0
            for gname, entries in slot['groups']:
                group_all = bool(q) and q in gname.lower()
                keep = []
                for entry in entries:
                    kids = list(children_for(doc, entry)) if children_for else []
                    if group_all or matches(entry):
                        keep.append((entry, kids))
                    else:
                        hit_kids = [c for c in kids if matches(c)]
                        if hit_kids:
                            keep.append((entry, hit_kids))
                if not keep:
                    continue
                gid = tree.insert('', 'end', text=gname,
                                  values=('',) * len(tree['columns']))
                tree.item(gid, open=True)
                for entry, kids in keep:
                    iid = tree.insert(gid, 'end', text=entry['title'],
                                      values=values_for(entry))
                    slot['items'][iid] = entry
                    total += 1
                    for child in kids:
                        cid = tree.insert(iid, 'end', text=child['title'],
                                          values=values_for(child))
                        slot['items'][cid] = child
                        total += 1
            slot['matches'].set('%d match(es)' % total if q else '')
            return total

        def on_editor_search(self, slot):
            """Live Find: filter the tree and jump to the first hit."""
            if not hasattr(self, 'crt_slot'):
                return
            self._redraw_editor(slot)
            if slot['search'].get().strip():
                self.editor_select_first(slot)

        def editor_select_first(self, slot):
            """Enter in the Find box selects the first result so it can be edited."""
            for iid in slot['tree'].get_children():
                for child in slot['tree'].get_children(iid):
                    target = child
                    # Prefer a leaf (instruction/string) over its parent block.
                    leaves = slot['tree'].get_children(child)
                    if leaves:
                        target = leaves[0]
                    slot['tree'].selection_set(target)
                    slot['tree'].focus(target)
                    slot['tree'].see(target)
                    if slot['on_select']:
                        slot['on_select']()
                    return
                if slot['tree'].get_children(iid):
                    continue
                slot['tree'].selection_set(iid)
                if slot['on_select']:
                    slot['on_select']()
                return

        def _show_editor_entry(self, slot, entry, apply_cmd):
            frame = slot['frame']
            for w in frame.winfo_children():
                w.destroy()
            slot['vars'] = {}
            ttk.Label(frame, text=entry['title'], font=('Segoe UI', 9, 'bold')).pack(
                fill='x', pady=(0, 4))
            editable = False
            for f in entry['fields']:
                row = ttk.Frame(frame)
                row.pack(fill='x', pady=1)
                ttk.Label(row, text=f['label'], width=20, anchor='w').pack(side='left')
                if f['editable']:
                    v = tk.StringVar(value=f['value'])
                    box = ttk.Entry(row, textvariable=v)
                    box.pack(side='left', fill='x', expand=True)
                    slot['vars'][f['key']] = (v, f['value'])
                    if f['hint']:
                        ToolTip(box, f['hint'])
                    editable = True
                else:
                    ttk.Label(row, text=f['value'], foreground='#606060').pack(
                        side='left', fill='x', expand=True)
                    if f['hint']:
                        ToolTip(row, f['hint'])
            if editable:
                ttk.Button(frame, text='Apply and save', command=apply_cmd).pack(
                    side='bottom', fill='x', pady=(8, 0))
            else:
                ttk.Label(frame, foreground='#606060',
                          text='All fields of this item are view-only.').pack(
                              side='bottom', fill='x', pady=(8, 0))

        def _apply_editor(self, slot, title):
            entry, doc = slot['current'], slot['doc']
            if not entry or not doc:
                return
            changes = {k: v.get() for k, (v, old) in slot['vars'].items()
                       if v.get() != old}
            if not changes:
                return messagebox.showinfo(title, 'No changes to apply.')
            try:
                new = doc.apply(entry, changes)
            except Exception as e:
                return messagebox.showerror(title, str(e))
            desc = '\n'.join('  %s: %s' % (k, v) for k, v in changes.items())
            extra = ''
            if len(new) != len(self.data_raw):
                extra = ('\n\nThe file grows by %d bytes (text appended at EOF). '
                         'Repack handles files that grow.' % (len(new) - len(self.data_raw)))
            if not messagebox.askyesno(
                    title, 'Change %s?\n\n%s\n\nA copy of the original is kept in _backup.%s'
                    % (entry['title'], desc, extra)):
                return
            try:
                backup_file(self.work_var.get().strip(), self.cur_path)
                with open(self.cur_path, 'wb') as f:
                    f.write(new)
            except Exception as e:
                return messagebox.showerror(title, 'Could not save:\n%s' % e)
            self.log('edited %s: %s' % (os.path.basename(self.cur_path), entry['title']))
            self.log('Repack the ROM to test the change.')
            key = self._editor_entry_key(entry)
            self.load_path(self.cur_path,
                           editor_restore=(slot, key, slot['search'].get()))

        def _editor_entry_key(self, entry):
            """Stable identity across a reload (tree item ids are recreated)."""
            if entry['gid'] == 'ins':
                return ('ins', entry['block'], entry['index'])
            return (entry['gid'], entry['index'])

        def _restore_editor_selection(self):
            restore = getattr(self, '_editor_restore', None)
            if not restore:
                return
            slot, key, query = restore
            tree = slot['tree']
            if slot['search'].get() != query:
                slot['search'].set(query)
                self._redraw_editor(slot)

            def find(parent):
                for iid in tree.get_children(parent):
                    entry = slot['items'].get(iid)
                    if entry and self._editor_entry_key(entry) == key:
                        return iid
                    hit = find(iid)
                    if hit:
                        return hit
                return None

            iid = find('')
            if iid:
                tree.selection_set(iid)
                tree.focus(iid)
                tree.see(iid)
                if slot['on_select']:
                    slot['on_select']()
            self._editor_restore = None

        def on_crt_select(self, _event=None):
            sel = self.crt_slot['tree'].selection()
            if not sel:
                return
            entry = self.crt_slot['items'].get(sel[0])
            if entry:
                self.crt_slot['current'] = entry
                self._show_editor_entry(self.crt_slot, entry, self.apply_crt_edit)

        def apply_crt_edit(self):
            self._apply_editor(self.crt_slot, 'Edit CRT field')

        def _fill_crt(self, path, raw):
            slot = self.crt_slot
            try:
                doc = struct_editors.CrtDoc(path, raw)
            except Exception as e:
                slot['label'].set('Could not parse Templates.CRT: %s: %s'
                                  % (type(e).__name__, e))
                self._fill_editor(slot, None, (), None)
                return False

            def values(e):
                g = e['gid']
                if g == 'obj':
                    return (e['fields'][1]['value'], '', e['fields'][3]['value'])
                if g == 'ai':
                    return (e['fields'][1]['value'], e['fields'][0]['value'],
                            e['fields'][3]['value'])
                if g == 'model':
                    return ('', e['fields'][0]['value'], '')
                return (e['fields'][0]['value'][:48], '', '')

            n = self._fill_editor(slot, doc, doc.entries(), values)
            slot['label'].set('Templates.CRT: %d editable item(s). Select one to change its '
                              'name, hash, model or hint text.' % n)
            return n > 0

        def on_nslbc_select(self, _event=None):
            sel = self.nslbc_slot['tree'].selection()
            if not sel:
                return
            entry = self.nslbc_slot['items'].get(sel[0])
            if entry:
                self.nslbc_slot['current'] = entry
                self._show_editor_entry(self.nslbc_slot, entry, self.apply_nslbc_edit)

        def apply_nslbc_edit(self):
            self._apply_editor(self.nslbc_slot, 'Edit script field')

        def _fill_nslbc(self, path, raw):
            slot = self.nslbc_slot
            try:
                doc = struct_editors.NslbcDoc(path, raw)
            except Exception as e:
                slot['label'].set('Could not parse Script.NSLBC: %s: %s'
                                  % (type(e).__name__, e))
                self._fill_editor(slot, None, (), None)
                return False

            def values(e):
                g = e['gid']
                if g == 'block':
                    return (e['fields'][0]['value'], str(e['fields'][1]['value']),
                            str(e['fields'][2]['value']))
                if g == 'ins':
                    return ('', '%04X' % e['pc'], str(len(e['fields']) - 1))
                return ('', e['fields'][1]['value'], str(e['maxlen']))

            n = self._fill_editor(slot, doc, doc.entries(), values,
                                  children_for=lambda d, e: d.children(e))
            slot['label'].set('%s: %d callback/instruction/string item(s). Edit a callback name, '
                              'an operand or a string; edits stay in place.'
                              % (os.path.basename(os.path.dirname(path)), n))
            return n > 0

        def load_data(self, path):
            name = os.path.basename(path)
            try:
                ex = extra_files.open_extra(path)
                raw = open(path, 'rb').read()
            except Exception as e:
                self.info.set('%s: could not read (%s)' % (name, e))
                return
            self.data = ex
            self.data_raw = raw
            self.data_label.set('%s  (%s bytes) - view and edit below'
                                % (name, format(len(raw), ',')))
            self._set_readonly_text(self.data_summary, ex.summary)
            self.btn_data_import.configure(state='normal' if ex.import_kind else 'disabled')
            self.btn_data_png.configure(state='normal' if ex.image else 'disabled')
            self.btn_data_export_all.configure(state='normal' if name.lower() == 'menu.tex' else 'disabled')
            self.data_note.set(ex.preview_note)
            self.data_palette = list(ex.palette) if ex.palette else None
            self.data_char_raw = ex.char_raw
            if ex.palette_editable:
                self.data_pal_bar.pack(fill='x', pady=(4, 0), before=self.data_split)
                self._update_swatches()
            else:
                self.data_pal_bar.pack_forget()
            self._load_menu_images(path)
            self._draw_data_preview()
            self.show_data_hex(0)
            has_struct = self._fill_struct(path, raw)
            low = name.lower()
            if low.endswith('.crt'):
                self._fill_crt(path, raw)
                self.data_nb.select(3)
                self._restore_editor_selection()
            elif low.endswith('.nslbc'):
                self._fill_nslbc(path, raw)
                self.data_nb.select(4)
                self._restore_editor_selection()
            elif self.menu_images:
                self.data_nb.select(0)          # show the browsable image gallery
            else:
                self.data_nb.select(2 if has_struct else (0 if ex.kind == 'image' else 1))
            self.nb.select(5)
            self.info.set('%s  -  %s' % (name, 'picture' if ex.kind == 'image' else 'data file'))

        def reload_data(self):
            if self.cur_path and self.data:
                restore = None
                for slot in (self.crt_slot, self.nslbc_slot):
                    if slot['current']:
                        restore = (slot, self._editor_entry_key(slot['current']),
                                   slot['search'].get())
                        break
                self.load_path(self.cur_path, editor_restore=restore)

        def _update_swatches(self):
            for i, b in enumerate(self.data_swatches):
                if self.data_palette and i < len(self.data_palette):
                    r, g, bl = self.data_palette[i][:3]
                    lum = (r + g + bl) / 3
                    col = '#%02X%02X%02X' % (r, g, bl)
                    b.configure(background=col, activebackground=col,
                                foreground='#000000' if lum > 128 else '#ffffff')
                else:
                    b.configure(background='#f0f0f0', activebackground='#f0f0f0',
                                foreground='#000000')

        def edit_palette_color(self, index):
            if not self.data_palette or index >= len(self.data_palette):
                return
            col = self.data_palette[index]
            rgb, _hex = colorchooser.askcolor(
                color='#%02X%02X%02X' % tuple(col[:3]),
                title='Palette colour %d' % index)
            if not rgb:
                return
            self.data_palette[index] = tuple(int(v) for v in rgb)
            self._update_swatches()
            if self.data_char_raw:
                self.data.image = extra_files.decode_char(self.data_char_raw, self.data_palette)
            else:
                self.data.image = extra_files.palette_strip(self.data_palette)
            self._draw_data_preview()

        def _load_menu_images(self, path):
            self.menu_images = []
            self.menu_index = 0
            if not path.lower().endswith('menu.tex'):
                self.menu_nav.pack_forget()
                return
            try:
                for b in extra_files.mtex.blocks(path):
                    im = extra_files.mtex.to_image(b['payload'], rec=b.get('rec'))
                    if im is not None:
                        self.menu_images.append((b['index'], im, b['offset']))
            except Exception as e:
                self.log('menu.tex: could not decode images (%s)' % e)
            if self.menu_images:
                self.menu_nav.pack(fill='x', before=self.data_preview)
                self._update_menu_nav()
            else:
                self.menu_nav.pack_forget()

        def _update_menu_nav(self):
            if not self.menu_images:
                self.menu_nav_label.set('Image 0 / 0')
                return
            i, im, off = self.menu_images[self.menu_index]
            self.menu_nav_label.set('Image %d / %d  -  #%03d  %dx%d  @ 0x%X'
                                    % (self.menu_index + 1, len(self.menu_images),
                                       i, im.width, im.height, off))

        def show_menu_image(self, i):
            if not self.menu_images:
                return
            self.menu_index = max(0, min(len(self.menu_images) - 1, i))
            self._update_menu_nav()
            self._draw_data_preview()

        def menu_prev(self):
            self.show_menu_image(self.menu_index - 1)

        def menu_next(self):
            self.show_menu_image(self.menu_index + 1)

        def on_menu_arrow(self, event=None):
            if not self.menu_images:
                return
            if self.nb.select() != str(self.data_tab):
                return
            if self.data_nb.select() != str(self.data_preview_page):
                return
            focused = self.focus_get()
            if focused is not None and isinstance(focused, (tk.Entry, ttk.Entry, tk.Text)):
                return
            if event is not None and event.keysym == 'Left':
                self.menu_prev()
            elif event is not None and event.keysym == 'Right':
                self.menu_next()

        def save_current_menu_png(self):
            if not self.menu_images:
                return
            i, im, off = self.menu_images[self.menu_index]
            p = filedialog.asksaveasfilename(
                title='Save menu image #%d' % i, defaultextension='.png',
                initialfile='menu_%03d.png' % i, filetypes=[('PNG picture', '*.png')])
            if not p:
                return
            try:
                im.save(p)
            except Exception as e:
                return messagebox.showerror('Save PNG', 'Could not save:\n%s' % e)
            self.log('saved menu image #%d (%dx%d) to %s' % (i, im.width, im.height, p))

        def _draw_data_preview(self):
            c = self.data_preview
            c.delete('all')
            if self.menu_images:
                im = self.menu_images[self.menu_index][1]
                w = max(1, c.winfo_width())
                h = max(1, c.winfo_height())
                scale = max(1, min((w - 16) // im.width, (h - 16) // im.height))
                scale = min(scale, 16)
                self.data_photo = ImageTk.PhotoImage(
                    im.resize((im.width * scale, im.height * scale), Image.NEAREST))
                c.create_image(w // 2, h // 2, image=self.data_photo, anchor='center')
                c.create_text(6, 6, anchor='nw',
                              text='#%d  %dx%d  (shown %dx)  -  use ◀ ▶ or arrow keys'
                                   % (self.menu_images[self.menu_index][0],
                                      im.width, im.height, scale),
                              fill='#c8c8c8', font=('Segoe UI', 8))
                return
            im = self.data.image if self.data else None
            w = max(1, c.winfo_width())
            h = max(1, c.winfo_height())
            if im is None:
                if self.data:
                    c.create_text(w // 2, h // 2, anchor='center', fill='#c8c8c8',
                                  justify='center', font=('Segoe UI', 10),
                                  text='No picture preview for this format.\n'
                                       'Use the "Bytes (hex)" page and the patch box below.')
                return
            iw, ih = im.size
            scale = max(1, min((w - 16) // iw, (h - 16) // ih))
            scale = min(scale, 16)
            self.data_photo = ImageTk.PhotoImage(
                im.resize((iw * scale, ih * scale), Image.NEAREST))
            c.create_image(w // 2, h // 2, image=self.data_photo, anchor='center')
            c.create_text(6, 6, anchor='nw', text='%dx%d  (shown %dx)' % (iw, ih, scale),
                          fill='#c8c8c8', font=('Segoe UI', 8))

        def import_data_png(self):
            if not self.cur_path or not self.data or not self.data.import_kind:
                return
            p = filedialog.askopenfilename(
                title='PNG to import into %s' % os.path.basename(self.cur_path),
                filetypes=[('PNG picture', '*.png'), ('All files', '*.*')])
            if not p:
                return
            what = {'char': '32x32 graphic (and its 16-colour palette)',
                    'plt': '16 palette colours',
                    'ico': '64x64 portrait'}[self.data.import_kind]
            if not messagebox.askyesno(
                    'Import PNG', 'Replace the %s of\n%s\nwith the picture %s?\n\n'
                    'A copy of the original files is kept in _backup.'
                    % (what, os.path.basename(self.cur_path), os.path.basename(p))):
                return
            work = self.work_var.get().strip()
            try:
                backup_file(work, self.cur_path)
                if self.data.import_kind == 'char' and self.data.companion:
                    backup_file(work, self.data.companion)
                res = extra_files.import_png(self.cur_path, p)
            except Exception as e:
                return messagebox.showerror('Import PNG', 'Could not import:\n%s' % e)
            for path_, desc in res['written']:
                self.log('imported %s -> %s (%s)' % (os.path.basename(p), path_, desc))
            if res['note']:
                self.log(res['note'])
            self.log('Repack the ROM to test it.')
            self.load_path(self.cur_path)

        def save_data_png(self):
            if not self.cur_path or not self.data or not self.data.image:
                return
            base = os.path.splitext(os.path.basename(self.cur_path))[0]
            p = filedialog.asksaveasfilename(
                title='Save picture as PNG', defaultextension='.png',
                initialfile=base + '.png', filetypes=[('PNG picture', '*.png')])
            if not p:
                return
            try:
                self.data.image.save(p)
            except Exception as e:
                return messagebox.showerror('Save PNG', 'Could not save:\n%s' % e)
            self.log('saved picture %s' % p)

        def export_menu_tex(self):
            """Write every LZSS image block of Menus/menu.tex as a PNG."""
            if not self.cur_path or not self.cur_path.lower().endswith('menu.tex'):
                return
            out = filedialog.askdirectory(title='Folder for exported menu images')
            if not out:
                return
            try:
                n = ok = 0
                for b in extra_files.mtex.blocks(self.cur_path):
                    n += 1
                    img = extra_files.mtex.parse_image(b['payload'], b.get('rec'))
                    if not img:
                        continue
                    w, h = extra_files.mtex.guess_width(len(img[1]), b.get('rec'))
                    if not w:
                        continue
                    fn = os.path.join(out, 'menu_%03d_%dx%d.png' % (b['index'], w, h))
                    if extra_files.mtex.save_png(b['payload'], fn, w, h, b.get('rec')):
                        ok += 1
            except Exception as e:
                return messagebox.showerror('Export PNGs', 'Could not export:\n%s' % e)
            self.log('exported %d of %d menu images to %s' % (ok, n, out))

        def apply_data_palette(self):
            if not self.cur_path or not self.data_palette:
                return
            work = self.work_var.get().strip()
            try:
                backup_file(work, self.cur_path)
                extra_files.write_plt(self.cur_path, self.data_palette)
            except Exception as e:
                return messagebox.showerror('Palette', 'Could not save:\n%s' % e)
            self.log('saved palette %s (%d colours)' % (self.cur_path, len(self.data_palette)))
            self.log('Repack the ROM to test it.')
            self.load_path(self.cur_path)

        def _set_hex_text(self, text, offset):
            self.data_hex.configure(state='normal')
            self.data_hex.delete('1.0', 'end')
            self.data_hex.insert('1.0', text)
            self.data_hex.configure(state='disabled')
            self.data_hex.yview_moveto(0)
            self.data_hex_off = offset
            self.data_hex_off_var.set('0x%X' % offset)
            if self.data_raw:
                end = min(len(self.data_raw), offset + extra_files.HEX_PAGE)
                self.data_hex_range.set('0x%X - 0x%X of 0x%X'
                                        % (offset, max(offset, end - 1), len(self.data_raw)))
            else:
                self.data_hex_range.set('')

        def show_data_hex(self, offset):
            if not self.data_raw:
                self._set_hex_text('', 0)
                return
            offset = max(0, min(offset, len(self.data_raw) - 1))
            offset -= offset % 16
            self._set_hex_text('\n'.join(extra_files.hex_lines(self.data_raw, offset)), offset)

        def goto_data_hex(self):
            if not self.data_raw:
                return
            try:
                off = extra_files.parse_offset(self.data_hex_off_var.get(), len(self.data_raw))
            except Exception as e:
                return messagebox.showerror('Hex view', str(e))
            self.show_data_hex(off)

        def page_data_hex(self, direction):
            if not self.data_raw:
                return
            self.show_data_hex(self.data_hex_off + direction * extra_files.HEX_PAGE)

        def apply_data_patch(self):
            if not self.cur_path or not self.data:
                return
            try:
                off = extra_files.parse_offset(self.data_patch_off.get(), len(self.data_raw))
                blob = extra_files.parse_hex_bytes(self.data_patch_bytes.get())
                if off + len(blob) > len(self.data_raw):
                    raise extra_files.ExtraError(
                        'the patch runs past the end of the file (size 0x%X)' % len(self.data_raw))
            except Exception as e:
                return messagebox.showerror('Byte patch', str(e))
            if not messagebox.askyesno(
                    'Byte patch', 'Write %d byte(s) at 0x%X of %s?\n\n'
                    'A copy of the original is kept in _backup.'
                    % (len(blob), off, os.path.basename(self.cur_path))):
                return
            work = self.work_var.get().strip()
            try:
                backup_file(work, self.cur_path)
                extra_files.apply_patch(self.cur_path, off, blob)
            except Exception as e:
                return messagebox.showerror('Byte patch', 'Could not write:\n%s' % e)
            self.log('patched %s: %d byte(s) at 0x%X'
                     % (self.cur_path, len(blob), off))
            self.log('Repack the ROM to test it.')
            self.load_path(self.cur_path)
            self.show_data_hex(off)

        # ------------------------------------------------------- names view (.CHR)
        def _clear_chr(self):
            self.chr_doc = None
            self.chr_path = None
            self.chr_refs = None
            self.chr_index = None
            self.chr_dirty = False
            self.chr_loading = True
            self.chr_name_var.set('')
            self.chr_loading = False
            self.chr_index_var.set('—')
            self.chr_label.set('Open a level\'s CodeStrings.CHR in the list on the left to see and '
                               'edit its names.')
            self.chr_tree.delete(*self.chr_tree.get_children())
            self.btn_chr_add.configure(state='disabled')
            self.btn_chr_save.configure(state='disabled')

        def _chr_references(self, path):
            """Count how many Objects.LP records point at each CHR index."""
            lp_path = os.path.join(os.path.dirname(path), 'Objects.LP')
            if not os.path.exists(lp_path):
                return None
            try:
                lp = lpmod.parse(lp_path)
                counts = {}
                for rec in lp.records():
                    counts[rec.h1] = counts.get(rec.h1, 0) + 1
                return counts
            except Exception:
                return None

        def load_chr(self, path, select=None):
            name = os.path.basename(path)
            try:
                doc = lpmod.load_chr(path)
            except Exception as e:
                self.info.set('%s: could not parse CodeStrings.CHR (%s)' % (name, e))
                return
            self.chr_doc = doc
            self.chr_path = path
            self.chr_refs = self._chr_references(path)
            self._fill_chr_table()
            self.chr_label.set('%s  (%s bytes, %d names) - edit a name below'
                               % (name, format(os.path.getsize(path), ','), doc.count))
            self.chr_dirty = False
            self.btn_chr_add.configure(state='normal')
            self.btn_chr_save.configure(state='disabled')
            self.info.set('%s  -  %d name(s), %d byte(s) of strings'
                          % (name, doc.count, doc.string_size))
            self.nb.select(6)
            if doc.count:
                idx = select if select is not None and 0 <= select < doc.count else 0
                self.chr_tree.selection_set(str(idx))
                self.chr_tree.see(str(idx))
                self.on_chr_select()

        def _fill_chr_table(self):
            tree = self.chr_tree
            tree.delete(*tree.get_children())
            doc = self.chr_doc
            if doc is None:
                return
            for i, s in enumerate(doc.strings):
                off = doc.base + doc.offsets[i]
                used = ('?' if self.chr_refs is None
                        else str(self.chr_refs.get(i, 0)))
                tree.insert('', 'end', iid=str(i), values=(
                    i, '0x%X' % off, len(s.encode('latin-1')) + 1, used, s))

        def _on_chr_edit(self, *_):
            if self.chr_loading or self.chr_doc is None or self.chr_index is None:
                return
            self.chr_dirty = True
            self.btn_chr_save.configure(state='normal')

        def on_chr_select(self, _e=None):
            sel = self.chr_tree.selection()
            if not sel or self.chr_doc is None:
                return
            idx = int(sel[0])
            if idx >= self.chr_doc.count:
                return
            if idx != self.chr_index and self.chr_dirty:
                if not messagebox.askyesno(
                        'Names', 'Discard the change you typed for name %s?' % self.chr_index):
                    if self.chr_index is not None:
                        self.chr_tree.selection_set(str(self.chr_index))
                    return
            if idx == self.chr_index and self.chr_dirty:
                # The selection was just put back after a declined discard; keep the
                # text the user typed instead of reloading the saved name.
                return
            self.chr_index = idx
            self.chr_loading = True
            self.chr_name_var.set(self.chr_doc.strings[idx])
            self.chr_loading = False
            self.chr_dirty = False
            self.chr_index_var.set(str(idx))
            self.btn_chr_save.configure(state='normal')

        @staticmethod
        def _check_chr_name(text):
            if '\x00' in text:
                raise ValueError('A name cannot contain a NUL character.')
            try:
                text.encode('latin-1')
            except UnicodeEncodeError:
                raise ValueError('This file stores latin-1 text only; remove the characters '
                                 'that have no latin-1 equivalent.')

        def _write_chr(self, data):
            work = self.work_var.get().strip()
            backup_file(work, self.chr_path)
            with open(self.chr_path, 'wb') as f:
                f.write(data)

        def save_chr_name(self):
            doc, idx = self.chr_doc, self.chr_index
            if doc is None or idx is None:
                return
            text = self.chr_name_var.get()
            try:
                self._check_chr_name(text)
            except ValueError as e:
                return messagebox.showerror('Names', str(e))
            old = doc.strings[idx]
            if text == old:
                self.chr_dirty = False
                self.btn_chr_save.configure(state='disabled')
                return self.log('name %d unchanged' % idx)
            doc.strings[idx] = text
            try:
                data = doc.to_bytes()
            except Exception as e:
                doc.strings[idx] = old
                return messagebox.showerror('Names', 'The name table is too large:\n%s' % e)
            try:
                self._write_chr(data)
            except Exception as e:
                doc.strings[idx] = old
                return messagebox.showerror('Names', 'Could not save:\n%s' % e)
            self.log('saved name %d: "%s" (%d -> %d bytes)'
                     % (idx, text, len(old.encode('latin-1')) + 1,
                        len(text.encode('latin-1')) + 1))
            self.log('Repack the ROM to test it.')
            self.load_chr(self.chr_path, select=idx)

        def add_chr_name(self):
            doc = self.chr_doc
            if doc is None:
                return
            if self.chr_dirty and not messagebox.askyesno(
                    'Add name', 'Discard the change you typed for name %s?' % self.chr_index):
                return
            name = simpledialog.askstring(
                'Add name', 'Append a new name to CodeStrings.CHR:\n\n'
                'The new entry gets the next id; existing ids do not change.', parent=self)
            if name is None:
                return
            if not name:
                return messagebox.showerror('Add name', 'Enter a name first.')
            try:
                self._check_chr_name(name)
            except ValueError as e:
                return messagebox.showerror('Add name', str(e))
            old_strings = list(doc.strings)
            old_offsets = list(doc.offsets)
            old_size = doc.string_size
            try:
                new_index = doc.append([name])[0]
                data = doc.to_bytes()
            except Exception as e:
                doc.strings = old_strings
                doc.offsets = old_offsets
                doc.string_size = old_size
                return messagebox.showerror('Add name', 'The name table is too large:\n%s' % e)
            try:
                self._write_chr(data)
            except Exception as e:
                doc.strings = old_strings
                doc.offsets = old_offsets
                doc.string_size = old_size
                return messagebox.showerror('Add name', 'Could not save:\n%s' % e)
            self.log('added name %d: "%s"' % (new_index, name))
            self.log('Repack the ROM to test it.')
            self.load_chr(self.chr_path, select=new_index)

        def reload_chr(self):
            if not self.chr_path:
                return
            if self.chr_dirty and not messagebox.askyesno(
                    'Reload', 'Discard the change you typed for name %s?' % self.chr_index):
                return
            self.load_chr(self.chr_path, select=self.chr_index)

        # ------------------------------------------------------------ rooms view
        def fill_rooms(self):
            tree = self.room_tree
            tree.delete(*tree.get_children())
            pt = self.portal_tree
            pt.delete(*pt.get_children())
            roo = self.roo
            if not roo:
                self.room_name_var.set('')
                return
            for p in roo.portals:
                rooms = ' <-> '.join(str(r) for r in p['rooms']) or '-'
                pt.insert('', 'end', iid='p%d' % p['index'], values=(
                    p['index'], rooms,
                    '%.2f' % p['world'][0][0], '%.2f' % p['world'][0][1], '%.2f' % p['world'][0][2],
                    '%.2f' % p['world'][1][0], '%.2f' % p['world'][1][1], '%.2f' % p['world'][1][2]))
            for room in roo.rooms:
                b = room['box']
                tree.insert('', 'end', iid=str(room['index']), values=(
                    room['index'], room['name'] or '(unnamed)', '0x%03x' % room['flags'],
                    room['portal_count'],
                    '%.2f' % b[0], '%.2f' % b[1], '%.2f' % b[2],
                    '%.2f' % b[3], '%.2f' % b[4], '%.2f' % b[5],
                    '%.1f x %.1f x %.1f' % (b[3] - b[0], b[4] - b[1], b[5] - b[2])))
            if self.roo_room is None and roo.rooms:
                self.roo_room = 0
            if self.roo_room is not None:
                tree.selection_set(str(self.roo_room))
                tree.see(str(self.roo_room))
                self._load_room_vars(self.roo_room)

        def _load_room_vars(self, idx):
            b = self.roo.rooms[idx]['box']
            for i in range(6):
                self.room_vars[i].set('%.3f' % b[i])
            self.room_name_var.set(self.roo.rooms[idx]['name'] or '')

        def _room_entry_vals(self):
            try:
                return [float(v.get().strip().replace(',', '.')) for v in self.room_vars]
            except ValueError:
                return None

        def _room_dirty(self):
            if self.roo is None or self.roo_room is None:
                return False
            vals = self._room_entry_vals()
            if vals is None:
                return True
            if self.room_name_var.get().strip() != (self.roo.rooms[self.roo_room]['name'] or ''):
                return True
            return any(abs(vals[i] - self.roo.rooms[self.roo_room]['box'][i]) > 0.002 for i in range(6))

        def on_room_select(self, _e=None):
            sel = self.room_tree.selection()
            if not sel or self.roo is None:
                return
            idx = int(sel[0])
            if idx >= len(self.roo.rooms):
                return
            if idx != self.roo_room and self._room_dirty():
                room = self.roo.rooms[self.roo_room]
                if not messagebox.askyesno('Rooms', 'Discard the name/box values you typed for room %s without '
                                           'saving them?' % (room['name'] or self.roo_room)):
                    self.room_tree.selection_set(str(self.roo_room))
                    self._load_room_vars(self.roo_room)
                    return
            self.roo_room = idx
            self._load_room_vars(idx)
            self._focus_room()

        def _focus_room(self):
            """Centre the view on the selected room.  Rotation and zoom stay untouched."""
            if self.roo is None or self.roo_room is None or self.view is None:
                return
            b = self.roo.rooms[self.roo_room]['box']
            mid = ((b[0] + b[3]) / 2, (b[1] + b[4]) / 2, (b[2] + b[5]) / 2)
            self.view = (mid, self.view[1])          # same radius -> same apparent size
            self.redraw()

        def apply_room_box(self):
            roo, idx = self.roo, self.roo_room
            if roo is None or idx is None:
                return messagebox.showinfo('Rooms', 'Select a level\'s Global.ROO file and one of its rooms first.')
            vals = self._room_entry_vals()
            if vals is None:
                return messagebox.showerror('Rooms', 'Every box value must be a number (level units, e.g. -12.5).')
            bmin, bmax = vals[:3], vals[3:]
            if any(bmin[k] > bmax[k] for k in range(3)):
                return messagebox.showerror('Rooms', 'Each Min value has to be smaller than the matching Max value.')
            if any(abs(v) > 1e6 for v in vals):
                return messagebox.showerror('Rooms', 'Those coordinates are far outside the level (limit 1,000,000).')
            room = roo.rooms[idx]
            work = self.work_var.get().strip()
            if not roo.set_box(idx, bmin, bmax):
                self._load_room_vars(idx)
                return self.log('room %s: box unchanged' % (room['name'] or idx))
            try:
                backup_file(work, roo.path)
                roo.write()
            except Exception as e:
                return messagebox.showerror('Rooms', 'Could not save the room box:\n%s' % e)
            b = room['box']
            self.fill_rooms()
            self.btn_revert.configure(state='normal' if self._has_backup(roo.path) else 'disabled')
            self.redraw()
            self.log('room %s (%s): box set to [%.2f, %.2f, %.2f] .. [%.2f, %.2f, %.2f]'
                     % (room['name'] or '(unnamed)', os.path.basename(roo.path),
                        b[0], b[1], b[2], b[3], b[4], b[5]))
            self.log('Repack the ROM to test it. "Revert file to original" restores the old boxes.')

        def rename_room(self):
            """Rename the selected room and the .CVHM whose stem is the old name.

            The game opens <room>.nsbmd / <room>.cvhm using the name from
            Global.ROO, so a room whose name does not match its files shows a
            blank void.  Renaming the room alone is only half the fix.
            """
            roo, idx = self.roo, self.roo_room
            if roo is None or idx is None:
                return messagebox.showinfo('Rooms', 'Select a level\'s Global.ROO file and one of its rooms first.')
            room = roo.rooms[idx]
            old = room['name'] or ''
            new = self.room_name_var.get().strip()
            if not new:
                return messagebox.showerror('Rooms', 'Type a new room name first.')
            if new == old:
                return messagebox.showinfo('Rooms', 'The room already has that name.')
            from collision import valid_room_name
            err = valid_room_name(new)
            if err:
                return messagebox.showerror('Rooms', err)
            folder = os.path.dirname(roo.path) or '.'
            try:
                entries = os.listdir(folder)
            except OSError as e:
                return messagebox.showerror('Rooms', 'Could not read the level folder:\n%s' % e)
            # Match the old room name to a .CVHM, allowing T_/H_ two-mesh prefixes.
            plans = []
            for f in entries:
                low = f.lower()
                prefix = next((p for p in ('', 'h_', 't_')
                               if low == p + old.lower() + '.cvhm'), None)
                if prefix is None:
                    continue
                target = prefix + new + os.path.splitext(f)[1]
                if any(x.lower() == target.lower() for x in entries if x != f):
                    return messagebox.showerror('Rooms', '%s already exists in this folder.' % target)
                plans.append((os.path.join(folder, f), os.path.join(folder, target), f, target))
            has_model = any(x.lower() == new.lower() + '.nsbmd' for x in entries)
            note = '' if has_model else (
                '\n\nNote: there is no %s.nsbmd in this folder, so the game will still '
                'draw nothing for this room. Name the room after the model file.' % new)
            msg = ["Rename room '%s' to '%s'?" % (old or '(unnamed)', new)]
            msg += ['%s  ->  %s' % (f, t) for _s, _d, f, t in plans]
            if not plans:
                msg.append('(no matching .CVHM file was found)')
            msg.append('Global.ROO will be updated and backups kept.')
            if note:
                msg.append(note)
            if not messagebox.askyesno('Rename room', '\n'.join(msg)):
                return
            work = self.work_var.get().strip()
            try:
                backup_file(work, roo.path)
                for src, _dst, _f, _t in plans:
                    backup_file(work, src)
                if not roo.set_name(idx, new):
                    return messagebox.showinfo('Rooms', 'Nothing changed.')
                roo.write()
                for src, dst, _f, _t in plans:
                    os.rename(src, dst)
                    if work:
                        bsrc, bdst = backup_path(work, src), backup_path(work, dst)
                        if os.path.isfile(bsrc):
                            os.makedirs(os.path.dirname(bdst), exist_ok=True)
                            shutil.copy2(bsrc, bdst)
            except Exception as e:
                return messagebox.showerror('Rooms', 'Could not rename the room:\n%s' % e)
            self.fill_rooms()
            self.room_name_var.set(new)
            self.btn_revert.configure(state='normal' if self._has_backup(roo.path) else 'disabled')
            self.redraw()
            self.log('room %d: %s -> %s' % (idx, old or '(unnamed)', new))
            for _src, _dst, f, t in plans:
                self.log('renamed %s -> %s' % (f, t))
            self.log('Repack the ROM to test it.')

        def show_all_rooms(self):
            if self.roo is None:
                return
            self.view = self.roo_base_view or self.view
            self.yaw, self.pitch, self.zoom = 0.6, 0.35, 1.0
            self.redraw()

        def zoom_room(self):
            if self.roo is None or self.roo_room is None or not self.roo_base_view:
                return
            b = self.roo.rooms[self.roo_room]['box']
            center, room_radius = boxes_bounds([b])
            self.view = (center, self.roo_base_view[1])   # radius stays fixed, zoom does the work
            self.zoom = max(0.02, min(500.0, self.roo_base_view[1] / room_radius))
            self.redraw()

        # ------------------------------------------------------- placement view (.LP)
        def lp_load(self, path, lp):
            folder = os.path.dirname(path)
            tris = []
            for f in sorted(os.listdir(folder)):
                if f.lower().endswith('.cvhm'):
                    try:
                        tris.extend(collision.parse(os.path.join(folder, f)).triangles())
                    except Exception:
                        pass
            name = os.path.basename(path)
            chr_obj = None
            try:
                chr_obj = lpmod.load_chr(os.path.join(folder, 'CodeStrings.CHR'))
            except Exception:
                pass
            root = self.work_var.get().strip() or os.path.dirname(path)
            template_details = lpmod.load_template_details(os.path.join(root, 'Templates.CRT'),
                                                           os.path.join(root, 'Global.LVL'))
            p = dict(path=path, lp=lp, chr=chr_obj, templates={d['w1']: d['name'] for d in template_details},
                     template_details=template_details,
                     context_tris=tris,
                     sel_rec=None, sel_node=None, sel_path=None, rows={})
            p['base_view'] = self.lp_compute_view(lp, tris)
            self.placement = p
            self.view = p['base_view']
            self.base_view = p['base_view']
            n_ai = len(lp.records(lpmod.REC_AI))
            n_tr = len(lp.records(lpmod.REC_TRIGGER))
            n_ob = len(lp.records(lpmod.REC_STATIC))
            n_nodes = sum(pp.node_count for pp in lp.paths())
            self.lp_hint.set('%s  -  %d placements (%d objects, %d enemies, %d trigger boxes), '
                             '%d path(s) with %d node(s)  -  %s'
                             % (name, n_ob + n_ai + n_tr, n_ob, n_ai, n_tr, len(lp.paths()), n_nodes,
                                'CodeStrings.CHR loaded' if chr_obj else 'no CodeStrings.CHR found'))
            self.fill_lp_place_table()
            self.fill_lp_path_tree()
            self.info.set('%s  -  %d placements, %d path(s), %d path node(s)'
                          % (name, n_ob + n_ai + n_tr, len(lp.paths()), n_nodes))
            self.nb.select(4)
            self.reset_view()

        @staticmethod
        def lp_compute_view(lp, tris):
            pts = []
            for r in lp.records():
                pts.append(r.position)
                box = r.box
                if box:
                    pts += [box[0], box[1]]
            for path in lp.paths():
                for i in range(path.node_count):
                    pts.append(path.node_pos(i))
            if tris:
                c, r = bounds(tris)
                lo = [min(p[k] for p in tris for p in [p]) for k in range(3)] if False else None
                xs = [v[0] for t in tris for v in t]
                ys = [v[1] for t in tris for v in t]
                zs = [v[2] for t in tris for v in t]
                lo = (min(xs), min(ys), min(zs))
                hi = (max(xs), max(ys), max(zs))
            elif pts:
                lo = (min(p[0] for p in pts), min(p[1] for p in pts), min(p[2] for p in pts))
                hi = (max(p[0] for p in pts), max(p[1] for p in pts), max(p[2] for p in pts))
            else:
                lo = hi = (0, 0, 0)
            center = ((lo[0] + hi[0]) / 2, (lo[1] + hi[1]) / 2, (lo[2] + hi[2]) / 2)
            radius = max(hi[0] - lo[0], hi[1] - lo[1], hi[2] - lo[2]) / 2 or 1.0
            return center, radius

        def lp_context(self, c, w, h, fast=False):
            """Wireframe of the level geometry, faint, as a backdrop."""
            P = self.placement
            tris = P['context_tris']
            if not tris:
                return
            center, radius = self.view
            step = max(1, len(tris) // 1200) if fast else 1
            for i in range(0, len(tris), step):
                p = tris[i]
                pts = []
                for v in p:
                    x, y = self.lp_project(v, center, radius, w, h)
                    pts += [x, y]
                c.create_polygon(pts, fill='', outline='#3a4750')

        def lp_project(self, v, center, radius, w, h):
            tf, screen = _camera(center, radius, self.yaw, self.pitch, self.zoom, w, h)
            return screen(tf(v))

        def lp_draw_paths(self, c, w, h):
            P = self.placement
            center, radius = self.view
            tf, screen = _camera(center, radius, self.yaw, self.pitch, self.zoom, w, h)
            if not P or not P['lp'].paths():
                return
            paths = P['lp'].paths()
            sel_path, sel_node = P['sel_path'], P['sel_node']
            for pi, path in enumerate(paths):
                color = '#59b7e8' if sel_path == pi else '#2f7ba0'
                spts = [screen(tf(path.node_pos(i))) for i in range(path.node_count)]
                for a, b, _d in path.edges:
                    c.create_line(spts[a][0], spts[a][1], spts[b][0], spts[b][1],
                                  fill=color, width=2 if sel_path == pi else 1)
                for ni, sp in enumerate(spts):
                    is_sel = sel_node == (pi, ni)
                    r = 5 if is_sel else 3
                    c.create_oval(sp[0] - r, sp[1] - r, sp[0] + r, sp[1] + r,
                                  fill='#ffd24a' if is_sel else '#8fd0ff', outline='')

        def lp_draw_records(self, c, w, h):
            P = self.placement
            if not P:
                return
            center, radius = self.view
            tf, screen = _camera(center, radius, self.yaw, self.pitch, self.zoom, w, h)
            recs = P['lp'].records()
            for rec in recs:
                box = rec.box
                if box:
                    color = '#ffd24a' if rec is P['sel_rec'] else '#8a6d2f'
                    lo, hi = box
                    for p1, p2 in box_edges([lo[0], lo[1], lo[2], hi[0], hi[1], hi[2]]):
                        x1, y1 = screen(tf(p1))
                        x2, y2 = screen(tf(p2))
                        c.create_line(x1, y1, x2, y2, fill=color,
                                      width=2 if rec is P['sel_rec'] else 1)
                    continue
                x, y = screen(tf(rec.position))
                is_sel = rec is P['sel_rec']
                r = 6 if is_sel else 3
                if is_sel:
                    c.create_oval(x - r - 2, y - r - 2, x + r + 2, y + r + 2,
                                  outline='#ffffff', width=2)
                c.create_oval(x - r, y - r, x + r, y + r,
                              fill=('#ff7a5c' if rec.is_ai else '#7ce38b'), outline='')
                if is_sel:
                    name = self.lp_rec_name(rec)
                    c.create_text(x + 10, y - 8, anchor='w', fill='#ffffff',
                                  font=('TkDefaultFont', 8), text=name)
        
        def lp_rec_name(self, rec):
            P = self.placement
            ch = P.get('chr') if P else None
            if ch and rec.h1 < ch.count:
                return ch.strings[rec.h1]
            return 'placement %d' % rec.h1

        def lp_name(self, w1):
            P = self.placement
            return P['templates'].get(w1, 'template %08x' % w1) if P else 'template %08x' % w1

        def _draw_lp(self, c, w, h, fast=False):
            P = self.placement
            if not P:
                return
            self.lp_context(c, w, h, fast)
            self.lp_draw_paths(c, w, h)
            self.lp_draw_records(c, w, h)
            c.create_text(8, max(8, h - 8), anchor='sw', fill='#9fb2c4', font=('TkDefaultFont', 8),
                          text=('placement: red = enemy, green = object, yellow box = trigger, '
                                'blue line/dot = path, yellow dot = selected'))

        def lp_points_view(self):
            P = self.placement
            pts = []
            for r in P['lp'].records():
                pts.append(r.position)
                box = r.box
                if box:
                    pts += [box[0], box[1]]
            for path in P['lp'].paths():
                for i in range(path.node_count):
                    pts.append(path.node_pos(i))
            if pts:
                lo = [min(p[k] for p in pts) for k in range(3)]
                hi = [max(p[k] for p in pts) for k in range(3)]
                c = tuple((lo[k] + hi[k]) / 2 for k in range(3))
                r = max(hi[k] - lo[k] for k in range(3)) / 2 or 1.0
                return c, r
            return self.view

        def fill_lp_place_table(self):
            tree = getattr(self, 'lp_place_tree', None)
            if tree is None:
                return
            tree.delete(*tree.get_children())
            P = self.placement
            P and P.update(rows={})
            if not P:
                return
            kind = self.lp_kind.get()
            flt = self.lp_filter.get().strip().lower()
            want = {'Everything': None, 'Objects': lpmod.REC_STATIC,
                    'Enemies (AI)': lpmod.REC_AI, 'Trigger boxes': lpmod.REC_TRIGGER}.get(kind)
            idx = 0
            for rec in P['lp'].records():
                if want is not None and rec.flags != want:
                    continue
                nm = self.lp_rec_name(rec)
                tpl = self.lp_name(rec.w1) if rec.w1 else '(no template)'
                if flt and flt not in nm.lower() and flt not in tpl.lower():
                    continue
                pos = rec.position
                iid = str(idx)
                idx += 1
                tree.insert('', 'end', iid=iid, values=(idx, rec.h1, nm, tpl,
                                                       '%.2f' % pos[0], '%.2f' % pos[1], '%.2f' % pos[2]))
                P['rows'][iid] = rec
            if P['sel_rec'] is not None:
                for iid, rec in P['rows'].items():
                    if rec is P['sel_rec']:
                        tree.selection_set(iid)
                        tree.see(iid)
                        break

        def fill_lp_path_tree(self):
            tree = getattr(self, 'lp_path_tree', None)
            if tree is None:
                return
            tree.delete(*tree.get_children())
            P = self.placement
            if not P:
                return
            paths = P['lp'].paths()
            for pi, path in enumerate(paths):
                color = 'path %d  (hash %08x, %d nodes, %d edges)' % (
                    pi, path.hash, path.node_count, path.edge_count)
                pid = tree.insert('', 'end', iid='p%d' % pi, text=color)
                for ni in range(path.node_count):
                    pos = path.node_pos(ni)
                    deg = sum(1 for a, b, _ in path.edges if a == ni)
                    tree.insert(pid, 'end', iid='p%dn%d' % (pi, ni),
                                text='node %d' % ni,
                                values=('%d' % ni, '%.2f' % pos[0], '%.2f' % pos[1],
                                        '%.2f' % pos[2], deg))
                tree.item(pid, open=True)

        def lp_place_selected(self):
            P = self.placement
            if not P:
                return None
            sel = self.lp_place_tree.selection()
            if not sel:
                return None
            return P['rows'].get(sel[0])

        def on_lp_place_select(self, _e=None):
            rec = self.lp_place_selected()
            P = self.placement
            if P is None:
                return
            P['sel_rec'] = rec
            P['sel_node'] = None
            for v in self.lp_vars:
                v.set('')
            for v in self.lp_box_vars:
                v.set('')
            if rec is None:
                return
            pos = rec.position
            for i in range(3):
                self.lp_vars[i].set('%.4f' % pos[i])
            if rec.is_ai:
                self.lp_vars[3].set(str(rec.angle))
            if rec.is_trigger:
                box = rec.box
                if box:
                    lo, hi = box
                    self.lp_box_vars[0].set('%.3f' % (hi[0] - lo[0]) / 2)
                    self.lp_box_vars[1].set('%.3f' % (hi[2] - lo[2]) / 2)
                    self.lp_box_vars[2].set('%.3f' % (hi[1] - lo[1]))
            self.redraw()

        def on_lp_path_select(self, _e=None):
            P = self.placement
            if P is None:
                return
            sel = self.lp_path_tree.selection()
            if not sel:
                P['sel_node'] = None
                P['sel_path'] = None
                return
            iid = sel[0]
            if iid.startswith('p') and 'n' not in iid[1:]:
                P['sel_path'] = int(iid[1:])
                P['sel_node'] = None
                for v in self.lp_pvars:
                    v.set('')
            else:
                head, node = iid[1:].split('n', 1)
                P['sel_path'] = int(head)
                P['sel_node'] = (int(head), int(node))
                path = P['lp'].paths()[int(head)]
                pos = path.node_pos(int(node))
                for i in range(3):
                    self.lp_pvars[i].set('%.4f' % pos[i])
            P['sel_rec'] = None
            self.redraw()

        def lp_write_file(self):
            P = self.placement
            lp = P['lp']
            work = self.work_var.get().strip()
            backup_file(work, P['path'])
            data = lp.to_bytes()
            with open(P['path'], 'wb') as f:
                f.write(data)
            if P.get('chr') is not None:
                chr_path = os.path.join(os.path.dirname(P['path']), 'CodeStrings.CHR')
                if os.path.exists(chr_path):
                    backup_file(work, chr_path)
                    with open(chr_path, 'wb') as f:
                        f.write(P['chr'].to_bytes())
            self.btn_revert.configure(state='normal' if self._has_backup(P['path']) else 'disabled')
            return len(data)

        def lp_apply_save(self):
            rec = self.lp_place_selected()
            P = self.placement
            if rec is None or P is None:
                return messagebox.showinfo('Placement', 'Select a placement first.')
            try:
                vals = [float(v.get().strip().replace(',', '.')) for v in self.lp_vars[:3]]
            except ValueError:
                return messagebox.showerror('Placement', 'X, Y and Z must be numbers (level units).')
            if any(abs(v) > 1e6 for v in vals):
                return messagebox.showerror('Placement', 'Those coordinates are far outside the level.')
            rec.set_position(*vals)
            if rec.is_ai:
                try:
                    rec.set_angle(int(self.lp_vars[3].get().strip() or '0'))
                except ValueError:
                    return messagebox.showerror('Placement', 'Facing must be a whole number of brads '
                                                             '(4096 = 360°).')
            if rec.is_trigger:
                try:
                    bv = [float(v.get().strip().replace(',', '.')) for v in self.lp_box_vars]
                except ValueError:
                    return messagebox.showerror('Placement', 'Box half extents and height must be numbers.')
                if bv[0] <= 0 or bv[1] <= 0 or bv[2] <= 0:
                    return messagebox.showerror('Placement', 'Half X, half Z and height must be positive.')
                rec.set_box(bv[0], bv[1], bv[2])
            n = self.lp_write_file()
            self.fill_lp_place_table()
            self.redraw()
            self.log('saved %s (%d bytes)  -  %s moved to (%.2f, %.2f, %.2f)'
                     % (os.path.basename(P['path']), n, self.lp_rec_name(rec), vals[0], vals[1], vals[2]))
            self.log('Repack the ROM to test it.')

        def lp_duplicate_placement(self):
            P = self.placement
            if P is None:
                return
            src = P['sel_rec']
            if src is None:
                return messagebox.showinfo('Placement', 'Select the placement you want to duplicate.')
            self.lp_add_dialog(src)

        def lp_add_placement(self):
            P = self.placement
            if P is None:
                return
            self.lp_add_dialog(None)

        def lp_delete_placement(self):
            P = self.placement
            rec = P and P['sel_rec']
            if rec is None:
                return messagebox.showinfo('Placement', 'Select a placement first.')
            if not messagebox.askyesno('Delete placement',
                                       'Delete %s (id %d) from this level?\n'
                                       'The file is backed up, so "Revert file to original" undoes it.'
                                       % (self.lp_rec_name(rec), rec.h1)):
                return
            P['lp'].remove_record(rec)
            P['sel_rec'] = None
            n = self.lp_write_file()
            self.fill_lp_place_table()
            self.redraw()
            self.log('deleted placement id %d from %s (%d bytes)'
                     % (rec.h1, os.path.basename(P['path']), n))
            self.log('Repack the ROM to test it.')

        def lp_zoom_sel(self):
            P = self.placement
            if not P:
                return
            pos = self.lp_selection_pos()
            if pos is None:
                return messagebox.showinfo('Placement', 'Select a placement or a path node first.')
            self.view = (pos, self.view[1])
            self.redraw()

        def lp_selection_pos(self):
            P = self.placement
            if P['sel_rec'] is not None:
                rec = P['sel_rec']
                box = rec.box
                if box:
                    lo, hi = box
                    return ((lo[0] + hi[0]) / 2, (lo[1] + hi[1]) / 2, (lo[2] + hi[2]) / 2)
                return rec.position
            if P['sel_node'] is not None:
                pi, ni = P['sel_node']
                return P['lp'].paths()[pi].node_pos(ni)
            if P['sel_path'] is not None:
                path = P['lp'].paths()[P['sel_path']]
                if path.node_count:
                    return path.node_pos(0)
            return None

        def lp_focus_sel(self):
            self.lp_zoom_sel()

        def lp_show_all(self):
            P = self.placement
            if not P:
                return
            self.view = P['base_view'] or self.lp_points_view()
            self.yaw, self.pitch, self.zoom = 0.6, 0.35, 1.0
            self.redraw()

        def lp_add_dialog(self, src):
            P = self.placement
            lp = P['lp']
            dlg = tk.Toplevel(self)
            dlg.title('Duplicate placement' if src else 'Add placement')
            dlg.transient(self)
            dlg.grab_set()
            dlg.resizable(False, False)

            kind_var = tk.StringVar(value=('AI enemy' if src is not None and src.is_ai else
                                           'Trigger box' if src is not None and src.is_trigger else
                                           'Object'))
            details = P['template_details']
            kinds = {'Object': [d for d in details if d['kind'] == 'object'],
                     'AI enemy': [d for d in details if d['kind'] == 'ai']}
            tpl_var = tk.StringVar()
            name_var = tk.StringVar(value=(src and ('%s_copy' % self.lp_rec_name(src)) or 'new_object'))
            reuse_var = tk.BooleanVar(value=True)
            slot_var = tk.StringVar()

            ttk.Label(dlg, text='Kind:').grid(row=0, column=0, sticky='e', padx=6, pady=4)
            kind_box = ttk.Combobox(dlg, textvariable=kind_var, state='readonly',
                                    values=['Object', 'AI enemy', 'Trigger box'], width=20)
            kind_box.grid(row=0, column=1, sticky='w', padx=6, pady=4)

            ttk.Label(dlg, text='Template:').grid(row=1, column=0, sticky='e', padx=6, pady=4)
            tpl_box = ttk.Combobox(dlg, textvariable=tpl_var, state='readonly', width=42)
            tpl_box.grid(row=1, column=1, sticky='w', padx=6, pady=4)

            def refill_templates(*_):
                k = kind_var.get()
                if k == 'Trigger box':
                    tpl_box.configure(values=['(trigger volumes need no template)'], state='disabled')
                    tpl_var.set('(trigger volumes need no template)')
                    return
                opts = kinds.get(k) or [dict(w1=0, name='(no template)')]
                tpl_box.configure(values=['%s   [%08x]' % (d['name'], d['w1']) for d in opts],
                                  state='readonly')
                tpl_var.set('%s   [%08x]' % (opts[0]['name'], opts[0]['w1']))
            kind_box.bind('<<ComboboxSelected>>', refill_templates)
            refill_templates()

            ttk.Label(dlg, text='Name:').grid(row=2, column=0, sticky='e', padx=6, pady=4)
            ttk.Entry(dlg, textvariable=name_var, width=42).grid(row=2, column=1, sticky='w', padx=6, pady=4)

            # unused slots the user can reuse for the name (cheaper than extending CHR)
            ch = P['chr']
            unused = []
            if ch is not None:
                used = lp.h1_used()
                unused = [(h1, ch.strings[h1]) for h1 in range(ch.count) if h1 not in used]
            reuse = ttk.Frame(dlg)
            reuse.grid(row=3, column=0, columnspan=2, sticky='w', padx=6, pady=(2, 0))
            ttk.Checkbutton(reuse, text='Reuse an unused slot from the level\'s list:',
                            variable=reuse_var).pack(side='left')
            ttk.Combobox(reuse, textvariable=slot_var, state='readonly', width=30,
                         values=['%d: %s' % (h1, nm) for h1, nm in unused]).pack(side='left', padx=4)
            if unused:
                slot_var.set('%d: %s' % unused[0])
            ttk.Label(dlg, text='Otherwise a new name is appended to the level\'s CodeStrings.CHR.',
                      foreground='#606060').grid(row=4, column=0, columnspan=2, sticky='w', padx=6)

            ttk.Label(dlg, text='Position:').grid(row=5, column=0, sticky='e', padx=6, pady=4)
            posf = ttk.Frame(dlg)
            posf.grid(row=5, column=1, sticky='w', padx=6)
            pos_vars = [tk.StringVar() for _ in range(3)]
            view = self.view
            for i in range(3):
                ttk.Entry(posf, textvariable=pos_vars[i], width=9).pack(side='left', padx=2)
                pos_vars[i].set('%.2f' % view[0][i])
            ttk.Label(posf, text='  (view centre)', foreground='#606060').pack(side='left')

            def confirm():
                k = kind_var.get()
                try:
                    pos = [float(v.get().strip().replace(',', '.')) for v in pos_vars]
                except ValueError:
                    return messagebox.showerror('Add placement', 'Position must be three numbers.',
                                                parent=dlg)
                # name / h1
                if reuse_var.get() and unused:
                    sel = slot_var.get()
                    try:
                        h1 = int(sel.split(':', 1)[0])
                    except ValueError:
                        return messagebox.showerror('Add placement',
                                                    'Pick an unused slot from the list.', parent=dlg)
                    chr_obj = None
                else:
                    nm = name_var.get().strip()
                    if not nm:
                        return messagebox.showerror('Add placement',
                                                    'Enter a name for the new placement.', parent=dlg)
                    try:
                        nm.encode('ascii')
                    except UnicodeEncodeError:
                        return messagebox.showerror('Add placement',
                                                    'Names must be plain ASCII.', parent=dlg)
                    nm = nm.replace(' ', '_')
                    if ch is None:
                        return messagebox.showerror('Add placement',
                                                    'No CodeStrings.CHR found next to the level\'s '
                                                    'Objects.LP - cannot add new names.', parent=dlg)
                    h1 = ch.append([nm])[0]
                    chr_obj = ch
                # template / flags
                if k == 'Trigger box':
                    w1 = 0
                    flags = lpmod.REC_TRIGGER
                else:
                    tpl = tpl_var.get().rsplit('[', 1)
                    w1 = int(tpl[1].rstrip(']'), 16) if len(tpl) == 2 else 0
                    flags = lpmod.REC_AI if k == 'AI enemy' else lpmod.REC_STATIC
                w0s = [r.w0 for r in lp.records()]
                rec = lpmod.LPRecord(flags, lpmod.TRIGGER_SIZE if flags == lpmod.REC_TRIGGER
                                     else lpmod.RECORD_SIZE,
                                     (max(w0s) + 1) if w0s else 1, w1,
                                     [0, 0, 0], b'\x00\x00\x00\x00\x00\x00', h1, 0xffffffff, 0)
                rec.set_position(*pos)
                if flags == lpmod.REC_TRIGGER:
                    rec.set_box(1.0, 1.0, 3.0)
                if src is not None and src.is_ai:
                    rec.set_angle(src.angle)
                    rec.typ = src.typ
                if src is not None and src.is_trigger:
                    rec.extra6 = src.extra6
                if src is not None:
                    rec.typ = src.typ
                lp.add_record(rec)
                n = self.lp_write_file()
                self.fill_lp_place_table()
                self.redraw()
                self.log('added placement %s (id %d) to %s (%d bytes)'
                         % (name_var.get().strip() or 'new', rec.h1, os.path.basename(P['path']), n))
                self.log('Repack the ROM to test it.')
                dlg.destroy()

            bf = ttk.Frame(dlg)
            bf.grid(row=6, column=0, columnspan=2, pady=8)
            ttk.Button(bf, text='Cancel', command=dlg.destroy).pack(side='right', padx=4)
            ttk.Button(bf, text='Add', command=confirm).pack(side='right')
            dlg.wait_window(dlg)

        # ------------------------------------------------- path editing
        def lp_path_apply_save(self):
            P = self.placement
            if P is None:
                return
            sel = P['sel_node']
            if sel is None:
                return messagebox.showinfo('Paths', 'Select a path node first (click a node in the table '
                                                    'or the 3D view).')
            pi, ni = sel
            path = P['lp'].paths()[pi]
            try:
                vals = [float(v.get().strip().replace(',', '.')) for v in self.lp_pvars]
            except ValueError:
                return messagebox.showerror('Paths', 'X, Y and Z must be numbers (level units).')
            if any(abs(v) > 1e6 for v in vals):
                return messagebox.showerror('Paths', 'Those coordinates are far outside the level.')
            path.set_node_pos(ni, *vals)
            path.recompute_distances()
            n = self.lp_write_file()
            self.fill_lp_path_tree()
            self.redraw()
            self.log('path %d node %d moved to (%.2f, %.2f, %.2f)  -  saved %s (%d bytes)'
                     % (pi, ni, vals[0], vals[1], vals[2], os.path.basename(P['path']), n))
            self.log('Repack the ROM to test it.')

        def lp_path_selected_path(self):
            P = self.placement
            if P is None:
                return None, None
            if P['sel_path'] is not None:
                return P['lp'].paths()[P['sel_path']], P['sel_path']
            if P['sel_node'] is not None:
                pi, _ = P['sel_node']
                return P['lp'].paths()[pi], pi
            return None, None

        def lp_path_add_node(self):
            P = self.placement
            if P is None:
                return
            path, pi = self.lp_path_selected_path()
            if path is None:
                return messagebox.showinfo('Paths', 'Select a path first (or one of its nodes), or press '
                                                    '"Add path" to create a new one.')
            pos = self.view[0]
            path.nodes.append([lpmod._fixed_up(pos[0]), lpmod._fixed_up(pos[1]), lpmod._fixed_up(pos[2])])
            path.recompute_distances()
            n = self.lp_write_file()
            P['sel_node'] = (pi, path.node_count - 1)
            self.fill_lp_path_tree()
            self.redraw()
            self.log('path %d: added node %d at (%.2f, %.2f, %.2f)  -  saved %s (%d bytes)'
                     % (pi, path.node_count - 1, pos[0], pos[1], pos[2], os.path.basename(P['path']), n))

        def lp_path_del_node(self):
            P = self.placement
            if P is None:
                return
            sel = P['sel_node']
            if sel is None:
                return messagebox.showinfo('Paths', 'Select a node to remove.')
            pi, ni = sel
            path = P['lp'].paths()[pi]
            if not messagebox.askyesno('Remove node',
                                       'Remove node %d from path %d?\nEdges attached to it are removed too.'
                                       % (ni, pi)):
                return
            del path.nodes[ni]
            path.edges = [[a, b, d] for a, b, d in path.edges if a != ni and b != ni]
            path.edges = [[(a - 1 if a > ni else a), (b - 1 if b > ni else b), d]
                          for a, b, d in path.edges]
            path.recompute_distances()
            P['sel_node'] = None
            n = self.lp_write_file()
            self.fill_lp_path_tree()
            self.redraw()
            self.log('path %d: removed node %d  -  saved %s (%d bytes)'
                     % (pi, ni, os.path.basename(P['path']), n))

        def lp_path_add_path(self):
            P = self.placement
            if P is None:
                return
            hashes = [p.hash for p in P['lp'].paths()]
            new_hash = (max(hashes) + 1) if hashes else 0x1000
            P['lp'].add_path(lpmod.LPPath(new_hash, b'\x00' * 36, [], []))
            pi = len(P['lp'].paths()) - 1
            P['sel_path'] = pi
            P['sel_node'] = None
            n = self.lp_write_file()
            self.fill_lp_path_tree()
            self.redraw()
            self.log('added path %d (hash %08x)  -  saved %s (%d bytes)'
                     % (pi, new_hash, os.path.basename(P['path']), n))

        def lp_path_del_path(self):
            P = self.placement
            if P is None:
                return
            path, pi = self.lp_path_selected_path()
            if path is None:
                return messagebox.showinfo('Paths', 'Select a path to delete (click its title row).')
            if not messagebox.askyesno('Delete path',
                                       'Delete path %d (%d nodes, %d edges)?'
                                       % (pi, path.node_count, path.edge_count)):
                return
            P['lp'].remove_path(path)
            P['sel_path'] = None
            P['sel_node'] = None
            n = self.lp_write_file()
            self.fill_lp_path_tree()
            self.redraw()
            self.log('deleted path %d  -  saved %s (%d bytes)' % (pi, os.path.basename(P['path']), n))

        def lp_path_add_edge(self):
            P = self.placement
            if P is None:
                return
            path, pi = self.lp_path_selected_path()
            if path is None:
                return messagebox.showinfo('Paths', 'Select a path first (or one of its nodes).')
            if path.node_count < 2:
                return messagebox.showinfo('Paths', 'Add at least two nodes to the path first.')
            dlg = tk.Toplevel(self)
            dlg.title('Link nodes')
            dlg.transient(self)
            dlg.grab_set()
            dlg.resizable(False, False)
            opts = ['node %d   (%.2f, %.2f, %.2f)' % (
                i, path.node_pos(i)[0], path.node_pos(i)[1], path.node_pos(i)[2])
                for i in range(path.node_count)]
            fv, tv = tk.StringVar(value=opts[0]), tk.StringVar(value=opts[1])
            ttk.Label(dlg, text='From:').grid(row=0, column=0, sticky='e', padx=6, pady=4)
            ttk.Combobox(dlg, textvariable=fv, values=opts, state='readonly', width=34).grid(
                row=0, column=1, padx=6, pady=4)
            ttk.Label(dlg, text='To:').grid(row=1, column=0, sticky='e', padx=6, pady=4)
            ttk.Combobox(dlg, textvariable=tv, values=opts, state='readonly', width=34).grid(
                row=1, column=1, padx=6, pady=4)

            def confirm():
                a = int(fv.get().split()[1])
                b = int(tv.get().split()[1])
                if a == b:
                    return messagebox.showerror('Link nodes', 'Pick two different nodes.', parent=dlg)
                exists = any((x == a and y == b) or (x == b and y == a) for x, y, _ in path.edges)
                if exists:
                    return messagebox.showerror('Link nodes', 'Those nodes are already linked.',
                                                parent=dlg)
                path.edges.append([a, b, 0])
                path.edges.append([b, a, 0])
                path.recompute_distances()
                n = self.lp_write_file()
                self.fill_lp_path_tree()
                self.redraw()
                self.log('path %d: linked node %d and node %d  -  saved %s (%d bytes)'
                         % (pi, a, b, os.path.basename(P['path']), n))
                dlg.destroy()

            bf = ttk.Frame(dlg)
            bf.grid(row=2, column=0, columnspan=2, pady=8)
            ttk.Button(bf, text='Cancel', command=dlg.destroy).pack(side='right', padx=4)
            ttk.Button(bf, text='Link', command=confirm).pack(side='right')
            dlg.wait_window(dlg)

        def lp_path_del_edge(self):
            P = self.placement
            if P is None:
                return
            path, pi = self.lp_path_selected_path()
            if path is None:
                return messagebox.showinfo('Paths', 'Select a path first (or one of its nodes).')
            seen = set()
            pairs = []
            for a, b, _d in path.edges:
                key = (min(a, b), max(a, b))
                if key in seen:
                    continue
                seen.add(key)
                pairs.append(key)
            if not pairs:
                return messagebox.showinfo('Paths', 'This path has no edges.')
            dlg = tk.Toplevel(self)
            dlg.title('Unlink nodes')
            dlg.transient(self)
            dlg.grab_set()
            dlg.resizable(False, False)
            ttk.Label(dlg, text='Select an edge to remove (both directions go):').pack(
                anchor='w', padx=8, pady=(8, 4))
            lb = tk.Listbox(dlg, height=min(12, len(pairs)), width=52, exportselection=False)
            for a, b in pairs:
                pa = path.node_pos(a)
                pb = path.node_pos(b)
                lb.insert('end', 'node %d (%.2f, %.2f, %.2f)  <->  node %d (%.2f, %.2f, %.2f)'
                              % (a, pa[0], pa[1], pa[2], b, pb[0], pb[1], pb[2]))
            lb.pack(padx=8, fill='both', expand=True)

            def confirm():
                sel = lb.curselection()
                if not sel:
                    return messagebox.showerror('Unlink nodes', 'Pick an edge to remove.', parent=dlg)
                a, b = pairs[sel[0]]
                path.edges = [[x, y, d] for x, y, d in path.edges
                              if not ((x == a and y == b) or (x == b and y == a))]
                path.recompute_distances()
                n = self.lp_write_file()
                self.fill_lp_path_tree()
                self.redraw()
                self.log('path %d: unlinked node %d and node %d  -  saved %s (%d bytes)'
                         % (pi, a, b, os.path.basename(P['path']), n))
                dlg.destroy()

            bf = ttk.Frame(dlg)
            bf.pack(pady=8)
            ttk.Button(bf, text='Cancel', command=dlg.destroy).pack(side='right', padx=4)
            ttk.Button(bf, text='Unlink', command=confirm).pack(side='right')
            dlg.wait_window(dlg)

        # ------------------------------------------------------------ model view
        def reset_view(self):
            self.yaw, self.pitch, self.zoom = 0.6, 0.35, 1.0
            if self.roo is not None and self.roo_base_view:
                self.view = self.roo_base_view
            elif self.base_view:
                self.view = self.base_view
            self.redraw()

        def zoom_by(self, f):
            self.zoom = max(0.02, min(500, self.zoom * f))
            self.redraw()

        def on_wheel(self, e):
            self.zoom_by(1.1 if e.delta > 0 else 1 / 1.1)

        def on_press(self, e):
            self.drag = (e.x, e.y)

        def on_drag(self, e):
            if not self.drag:
                return
            dx, dy = e.x - self.drag[0], e.y - self.drag[1]
            self.drag = (e.x, e.y)
            self.yaw += dx * 0.01
            self.pitch = max(-1.55, min(1.55, self.pitch + dy * 0.01))
            self.redraw(fast=True)

        def on_release(self, _e):
            self.drag = None
            self.redraw()

        def on_press_r(self, e):
            self.drag_r = (e.x, e.y)

        def on_drag_r(self, e):
            if not self.drag_r:
                return
            dx, dy = e.x - self.drag_r[0], e.y - self.drag_r[1]
            self.drag_r = (e.x, e.y)
            self.pan_by(dx, dy, e.widget)

        def on_release_r(self, _e):
            self.drag_r = None
            self.redraw()

        def pan_by(self, dx, dy, canvas=None):
            """Move the view sideways: the scene follows the mouse, angles and zoom unchanged."""
            if self.view is None:
                return
            c = canvas or self.canvas
            w, h = max(c.winfo_width(), 50), max(c.winfo_height(), 50)
            center, radius = self.view
            scale = self.zoom * min(w, h) / (2.2 * radius)
            cy, sy_ = math.cos(self.yaw), math.sin(self.yaw)
            cp, sp = math.cos(self.pitch), math.sin(self.pitch)
            # screen delta -> camera-space move of the looked-at point (cam[1] is flipped on screen)
            u = -dx / scale
            v = dy / scale
            self.view = ((center[0] + cy * u + sy_ * sp * v,
                          center[1] + cp * v,
                          center[2] + sy_ * u - cy * sp * v), radius)
            self.redraw(fast=True)

        def find_animations(self, model_path):
            """Find .nsbca files that match a model, without asking the user.

            Exact filename matches first, then names that start/end with the
            model stem (auric_door -> auric_door_open, crusher -> crusherdown).
            """
            if not model_path:
                return []
            stem = os.path.splitext(os.path.basename(model_path))[0].lower()
            folders = [os.path.join(self.work_var.get().strip(), 'Animations'),
                       os.path.dirname(model_path)]
            found = []
            for folder in folders:
                if not os.path.isdir(folder):
                    continue
                for f in os.listdir(folder):
                    if not f.lower().endswith('.nsbca'):
                        continue
                    a = os.path.splitext(f)[0].lower()
                    if a == stem:
                        rank = 0
                    elif a.startswith(stem) or a.endswith(stem):
                        rank = 1
                    else:
                        continue
                    p = os.path.join(folder, f)
                    if p not in [x[1] for x in found]:
                        found.append((rank, p))
            found.sort(key=lambda x: (x[0], os.path.basename(x[1]).lower()))
            return [p for _r, p in found]

        def load_animation_path(self, p, model=None, quiet=False):
            """Load a known animation path (no file dialog)."""
            if not p:
                return
            try:
                import anim_player
                if model is None:
                    stem = os.path.splitext(os.path.basename(p))[0]
                    guesses = [os.path.join(self.work_var.get().strip(), 'Models', stem + '.nsbmd'),
                               os.path.join(os.path.dirname(p), stem + '.nsbmd')]
                    model = next((x for x in guesses if os.path.isfile(x)), None)
                if model is None:
                    raise ValueError('no matching .nsbmd for %s' % os.path.basename(p))
                shared = None
                for f in os.listdir(os.path.dirname(model)):
                    if f.lower().endswith('.nsbtx'):
                        shared = nitro.NSBTX(open(os.path.join(os.path.dirname(model), f), 'rb').read()).tex
                        break
                tris, info = anim_player.frame_triangles(model, p, 0, shared_tex=shared)
            except Exception as e:
                if quiet:
                    self.anim_info.configure(text='animation unavailable: %s' % e)
                    return
                return messagebox.showerror('Animation', 'Could not load animation:\n%s' % e)
            # reset playback only - keep the dropdown and its candidates intact
            self.anim_playing = False
            if self.anim_after:
                try:
                    self.after_cancel(self.anim_after)
                except Exception:
                    pass
                self.anim_after = None
            self.anim_player = anim_player
            self.anim_model = model
            self.anim_path = p
            self.anim_shared = shared
            self.anim_frames = max(1, int(info.get('frames', 1)))
            self.anim_scale.configure(to=max(1, self.anim_frames - 1))
            self.btn_anim_play.configure(state='normal')
            self.btn_anim_stop.configure(state='normal')
            extra = info.get('errors', [])
            self.anim_info.configure(text='%s  (%d frames)%s' % (
                os.path.basename(p), self.anim_frames,
                ' - ' + '; '.join(extra[:1]) if extra else ''))
            self.set_anim_frame(0)

        def auto_load_animation(self, model_path):
            """Pick the matching animation for a model automatically."""
            cands = self.find_animations(model_path)
            self.anim_candidates = cands
            self.anim_choice['values'] = [os.path.basename(x) for x in cands]
            if not cands:
                self.anim_choice.set('')
                self.anim_info.configure(text='no animation found for this model')
                return
            self.anim_choice.set(os.path.basename(cands[0]))
            self.load_animation_path(cands[0], model=model_path, quiet=True)
            if len(cands) > 1:
                self.log('model %s: auto-loaded %s (%d animations available in the dropdown)'
                         % (os.path.basename(model_path), os.path.basename(cands[0]), len(cands)))

        def open_animation_file(self, path):
            """Clicking an .nsbca in Advanced mode plays it on its model."""
            stem = os.path.splitext(os.path.basename(path))[0].lower()
            folders = [os.path.join(self.work_var.get().strip(), 'Models'),
                       os.path.dirname(path)]
            cands = []
            for folder in folders:
                if not os.path.isdir(folder):
                    continue
                for f in os.listdir(folder):
                    if not f.lower().endswith('.nsbmd'):
                        continue
                    m = os.path.splitext(f)[0].lower()
                    rank = 0 if m == stem else (1 if m in stem or stem in m else 2)
                    if rank < 2:
                        cands.append((rank, os.path.join(folder, f)))
            cands.sort(key=lambda x: (x[0], os.path.basename(x[1]).lower()))
            if not cands:
                return False
            model = cands[0][1]
            self.anim_candidates = self.find_animations(model)
            if path not in self.anim_candidates:
                self.anim_candidates.insert(0, path)
            self.anim_choice['values'] = [os.path.basename(x) for x in self.anim_candidates]
            self.anim_choice.set(os.path.basename(path))
            self.load_animation_path(path, model=model, quiet=True)
            self.nb.select(0)
            self.info.set('%s  -  animation %s playing on %s (%d frames)'
                          % (os.path.basename(path), os.path.basename(path),
                             os.path.basename(model), self.anim_frames))
            return True

        def on_anim_choice(self, _event=None):
            name = self.anim_choice.get()
            p = next((x for x in self.anim_candidates
                      if os.path.basename(x) == name), None)
            if p:
                self.load_animation_path(p, model=getattr(self, 'anim_model', None))

        def set_anim_frame(self, f):
            if not self.anim_player or not self.anim_model:
                return
            f = max(0, min(self.anim_frames - 1, int(round(float(f)))))
            try:
                tris, info = self.anim_player.frame_triangles(
                    self.anim_model, self.anim_path, f, shared_tex=getattr(self, 'anim_shared', None))
            except Exception as e:
                self.log('animation frame %d failed: %s' % (f, e))
                return
            self.anim_frame = f
            self.anim_tris = tris
            verts = [v for t in tris for v in t[0]]
            if verts:
                self.view = bounds([verts])
            self.anim_frame_var.set(f)
            self.anim_frame_label.configure(text='%d / %d' % (f + 1, self.anim_frames))
            self.redraw(fast=True)

        def on_anim_scale(self, _value=None):
            if not self.anim_playing:
                self.set_anim_frame(self.anim_frame_var.get())

        def toggle_anim_play(self):
            if self.anim_playing:
                self.anim_playing = False
                self.btn_anim_play.configure(text='Play')
                if self.anim_after:
                    self.after_cancel(self.anim_after)
                    self.anim_after = None
                return
            if not self.anim_player:
                return
            self.anim_playing = True
            self.btn_anim_play.configure(text='Pause')
            self._anim_tick()

        def _anim_tick(self):
            if not self.anim_playing:
                return
            nxt = (self.anim_frame + 1) % max(1, self.anim_frames)
            self.set_anim_frame(nxt)
            self.anim_after = self.after(100, self._anim_tick)

        def stop_animation(self, quiet=False):
            self.anim_playing = False
            if self.anim_after:
                try:
                    self.after_cancel(self.anim_after)
                except Exception:
                    pass
                self.anim_after = None
            self.anim_player = None
            self.anim_path = None
            self.anim_model = None
            self.anim_tris = []
            self.anim_frames = 0
            self.anim_frame = 0
            self.anim_candidates = []
            self.anim_choice['values'] = []
            self.anim_choice.set('')
            self.btn_anim_play.configure(text='Play', state='disabled')
            self.btn_anim_stop.configure(state='disabled')
            self.anim_scale.configure(to=1)
            self.anim_frame_var.set(0)
            self.anim_frame_label.configure(text='0 / 0')
            self.anim_info.configure(text='')
            if not quiet:
                self.redraw()

        def redraw(self, fast=False):
            c = self.canvas
            c.delete('all')
            w, h = max(c.winfo_width(), 50), max(c.winfo_height(), 50)
            if self.roo is not None:
                self._draw_rooms(c, w, h)
            elif self.placement is not None:
                self._draw_lp(c, w, h, fast)      # same overlay as the Placement tab
            else:
                self._draw_tris(c, w, h, fast)
            rc = getattr(self, 'room_canvas', None)
            if rc is not None:
                rc.delete('all')
                if self.roo is not None:
                    self._draw_rooms(rc, max(rc.winfo_width(), 50), max(rc.winfo_height(), 50))
            pc = getattr(self, 'lp_canvas', None)
            if pc is not None:
                pc.delete('all')
                if self.placement is not None:
                    self._draw_lp(pc, max(pc.winfo_width(), 50), max(pc.winfo_height(), 50), fast)

        def _draw_tris(self, c, w, h, fast=False):
            if self.anim_tris and self.anim_textured.get():
                try:
                    import soft_render
                    center, radius = self.view
                    step = max(1, len(self.anim_tris) // 1500) if fast else 1
                    img = soft_render.render_textured(
                        self.anim_tris, center, radius, self.yaw, self.pitch,
                        self.zoom, w, h, step=step)
                    self.anim_photo = ImageTk.PhotoImage(img)
                    c.create_image(0, 0, anchor='nw', image=self.anim_photo)
                except ImportError:
                    c.create_text(w // 2, h // 2, anchor='center', fill='#ffcc66',
                                  text='Textured animation needs numpy (pip install numpy)')
                return
            tris = self.view_tris
            if not tris:
                return
            step = max(1, len(tris) // 2500) if fast else 1
            center, radius = self.view
            solid = self.solid.get() and len(tris) <= 12000
            attrs = (self.view_attrs if self.hi_flags.get() and
                     len(self.view_attrs) == len(tris) and not self.anim_tris else None)
            for item in project(tris, center, radius, self.yaw, self.pitch, self.zoom,
                                w, h, step, attrs=attrs):
                _d, pts, shade = item[:3]
                flagged = bool(item[3] & collision.CVHM_FLAG_BIT15) if attrs is not None else False
                if solid:
                    g = int(60 + 180 * min(1.0, shade))
                    c.create_polygon(pts, fill='#ff9de2' if flagged else
                                     '#%02x%02x%02x' % (g, g, min(255, g + 12)), outline='')
                else:
                    c.create_polygon(pts, fill='', outline='#ff9de2' if flagged else '#8fd0ff')

        def _draw_rooms(self, c, w, h):
            """Wireframe of every room box of a Global.ROO, the selected one highlighted."""
            roo = self.roo
            if not roo or not roo.rooms:
                return
            center, radius = self.view
            tf, screen = _camera(center, radius, self.yaw, self.pitch, self.zoom, w, h)
            order = [r['index'] for r in roo.rooms if r['index'] != self.roo_room]
            if self.roo_room is not None:
                order.append(self.roo_room)          # selected box drawn last, on top
            for idx in order:
                room = roo.rooms[idx]
                b = room['box']
                sel = idx == self.roo_room
                color = '#ffd24a' if sel else '#7fa8c9'
                for p1, p2 in box_edges(b):
                    x1, y1 = screen(tf(p1))
                    x2, y2 = screen(tf(p2))
                    c.create_line(x1, y1, x2, y2, fill=color, width=2 if sel else 1)
                if room['name']:
                    x0, y0 = screen(tf((b[0], b[1], b[2])))
                    x1, y1 = screen(tf((b[3], b[4], b[5])))
                    if sel or max(abs(x1 - x0), abs(y1 - y0)) > 60:
                        mid = ((b[0] + b[3]) / 2, (b[1] + b[4]) / 2, (b[2] + b[5]) / 2)
                        sx, sy = screen(tf(mid))
                        c.create_text(sx, sy, text=room['name'], fill=color, font=('TkDefaultFont', 8),
                                      anchor='center')
            has_portals = False
            for p in roo.portals:
                a, b = p['world']
                xa, ya = screen(tf(a))
                xb, yb = screen(tf(b))
                c.create_line(xa, ya, xb, yb, fill='#ff7ad9', width=2)
                c.create_oval(xa - 3, ya - 3, xa + 3, ya + 3, fill='#ff7ad9', outline='')
                c.create_oval(xb - 3, yb - 3, xb + 3, yb + 3, fill='#ff7ad9', outline='')
                has_portals = True
            hint = 'room boxes: yellow = selected, blue = others'
            if has_portals:
                hint += ', pink = portals'
            c.create_text(8, max(8, h - 8), anchor='sw', fill='#9fb2c4', font=('TkDefaultFont', 8),
                          text=hint + '   -   drag = rotate, right-drag = pan, wheel = zoom')

        # ------------------------------------------------------------ texture view
        def _current_tex(self):
            L = self.loaded
            sel = self.texlist.curselection()
            if not L or not L.tex or not sel:
                return None, None
            t = L.tex.textures[sel[0]]
            name = self.pal_var.get()
            pal = L.tex.palettes.get(name) if name else None
            return t, pal

        def show_texture(self):
            L = self.loaded
            sel = self.texlist.curselection()
            if not L or not L.tex or not sel:
                return
            t = L.tex.textures[sel[0]]
            changed = (sel != self._last_tex)
            self._last_tex = sel
            if changed or not self.pal_var.get():
                pn = L.tex_pal.get(t.name)
                if pn not in L.tex.palettes:
                    pn = next(iter(L.tex.palettes), '')
                self.pal_var.set(pn)
            pal = L.tex.palettes.get(self.pal_var.get(), [])
            try:
                im = texture_image(t, pal)
            except Exception as e:
                self.tex_info.set('decode error: %s' % e)
                return
            scale = max(1, min(8, 384 // max(t.w, t.h)))
            self.photo = ImageTk.PhotoImage(on_checker(im, scale))
            self.tex_canvas.delete('all')
            self.tex_canvas.create_image(8, 8, anchor='nw', image=self.photo)
            self.tex_info.set('%s - %s %dx%d%s - palette has room for %d colours' % (
                t.name, FMT_NAMES.get(t.fmt, t.fmt), t.w, t.h,
                ' (colour 0 transparent)' if t.color0_transp else '', len(pal)))

        def save_texture(self):
            t, pal = self._current_tex()
            if not t:
                return
            p = filedialog.asksaveasfilename(defaultextension='.png', initialfile=t.name + '.png',
                                             filetypes=[('PNG image', '*.png')])
            if p:
                texture_image(t, pal or []).save(p)
                self.log('saved ' + p)

        def save_all_textures(self):
            L = self.loaded
            if not L or not L.tex:
                return
            d = filedialog.askdirectory(title='Folder for PNGs')
            if not d:
                return
            for t in L.tex.textures:
                pn = L.tex_pal.get(t.name)
                pal = L.tex.palettes.get(pn) or next(iter(L.tex.palettes.values()), [])
                try:
                    texture_image(t, pal).save(os.path.join(d, t.name + '.png'))
                except Exception as e:
                    self.log('skip %s: %s' % (t.name, e))
            self.log('saved %d textures to %s' % (len(L.tex.textures), d))

        # ---------------------------------------------------------------- imports
        def _need_writer(self):
            if nitro_write is None:
                messagebox.showerror('Import', 'Importing needs the numpy package (%s).\n\nOpen a command prompt and run:\n'
                                     '    pip install numpy\nthen restart the tool.' % NW_ERROR)
                return False
            return True

        def do_import_png(self):
            if not self._need_writer():
                return
            L = self.loaded
            t, _ = self._current_tex()
            if not L or not t:
                return messagebox.showinfo('Import PNG', 'Select a file with textures, then a texture in the list.')
            png = filedialog.askopenfilename(title='PNG to import into "%s"' % t.name,
                                             filetypes=[('PNG image', '*.png'), ('All images', '*.*')])
            if not png:
                return
            try:
                im = Image.open(png)
                im.load()
            except Exception as e:
                return messagebox.showerror('Import PNG', 'Could not open the image:\n%s' % e)
            if im.size != (t.w, t.h):
                if not messagebox.askyesno('Import PNG', 'The image is %dx%d but the texture is %dx%d.\n'
                                           'Resize the image to fit?' % (im.width, im.height, t.w, t.h)):
                    return
            tex_path, path, name = L.tex_path, L.path, t.name
            pal_name = self.pal_var.get() or None
            idx = self.texlist.curselection()[0]
            work = self.work_var.get().strip()

            def job():
                new = nitro_write.import_png_texture(tex_path, name, im, pal_name, True, self.log)
                backup_file(work, tex_path)
                with open(tex_path, 'wb') as f:
                    f.write(new)
                self.log('imported %s into %s. Repack the ROM to test it.' % (os.path.basename(png), os.path.basename(tex_path)))
            self.run_job(job, after=lambda: self.load_path(path, idx))

        def do_replace_obj(self):
            if not self._need_writer():
                return
            L = self.loaded
            if not L or not L.models:
                return messagebox.showinfo('Replace model', 'Select the .nsbmd model you want to replace first.')
            obj = filedialog.askopenfilename(title='OBJ that should replace %s' % os.path.basename(L.path),
                                             filetypes=[('Wavefront OBJ', '*.obj'), ('All files', '*.*')])
            if not obj:
                return
            path = L.path
            work = self.work_var.get().strip()
            shared_tex, shared_path = find_shared_tex(path, True)
            try:
                info = nitro_write.analyze_replace(path, obj, shared_tex)
            except Exception as e:
                return messagebox.showerror('Replace model', 'Could not read the OBJ:\n%s' % e)
            dlg = MapDialog(self, info)
            if dlg.result is None:
                return
            mapping, import_tex, disable_bb = dlg.result

            def job():
                files, rep = nitro_write.replace_model(path, obj, mapping, import_tex, shared_tex, shared_path,
                                                       self.log, disable_bb)
                for p, data in files.items():
                    backup_file(work, p)
                    with open(p, 'wb') as f:
                        f.write(data)
                self.log('replaced %s with %s: %d/%d shape slots used, %d triangles, %d texture(s) -> %s, '
                         'file size %+d bytes'
                         % (os.path.basename(path), os.path.basename(obj), rep['slots_used'], rep['slots'],
                            rep['total_tris'], len(rep['textures']), rep.get('texture_bank') or 'nothing',
                            rep['size_delta']))
                if rep.get('new_materials'):
                    self.log('appended %d new material(s)/texture(s) to the level texture bank: %s'
                             % (len(rep['new_materials']),
                                ', '.join('%s -> %s' % m for m in rep['new_materials'])))
                if rep['total_tris'] > 2048:
                    self.log('NOTE: the DS draws at most ~2048 triangles per frame; this model has %d.' % rep['total_tris'])
                cvs = sorted(f for f in os.listdir(os.path.dirname(path)) if f.lower().endswith('.cvhm'))
                if cvs:
                    self.log('This folder has %d collision file(s) (.CVHM). If the model changed shape, open the '
                             'matching .CVHM and use "Generate collision from OBJ" with this OBJ.' % len(cvs))
                self.log('Repack the ROM to test it.')
            self.run_job(job, after=lambda: self.load_path(path))

        def do_revert(self):
            path = self.cur_path
            L = self.loaded
            work = self.work_var.get().strip()
            targets = [path]
            if L and L.tex_path and L.tex_path != path:
                targets.append(L.tex_path)
            if self.data and self.data.import_kind == 'char' and self.data.companion:
                targets.append(self.data.companion)
            if self.sound_paths:
                for p in (self.sound_paths.get('sd'), self.sound_paths.get('sdat')):
                    if p:
                        targets.append(p)
            seen = set()
            targets = [p for p in targets
                       if p and p not in seen and not seen.add(p) and
                       os.path.exists(backup_path(work, p))]
            if not targets:
                return
            if not messagebox.askyesno('Revert', 'Restore the original version of:\n%s\n\nYour changes to these files '
                                       'will be lost.' % '\n'.join(os.path.basename(p) for p in targets)):
                return
            import shutil
            for p in targets:
                shutil.copy2(backup_path(work, p), p)
                self.log('restored ' + p)
            self.load_path(path)

        # ---------------------------------------------------------------- exports
        def do_export_one(self):
            L = self.loaded
            if not L or not L.models:
                return messagebox.showinfo('Export', 'Select a .nsbmd model first.')
            d = filedialog.askdirectory(title='Export folder')
            if not d:
                return
            path = L.path

            def job():
                s = export_models.export(path, d, find_shared_tex(path))
                self.log('exported %s: %d triangles, %d textures -> %s' % (os.path.basename(path), s['tris'], s['tex'], d))
                self.log('Keep the shpNNN_ prefix of the object names when editing, so "Replace with any OBJ" can match them.')
            self.run_job(job, after=lambda: open_folder(d))

        # ------------------------------------------------------------- collision
        def do_export_collision(self):
            col = self.collision
            if not col:
                return messagebox.showinfo('Collision', 'Select a .CVHM collision file in the list on the left first.')
            base = os.path.splitext(os.path.basename(col.path))[0]
            p = filedialog.asksaveasfilename(title='Save collision as OBJ', defaultextension='.obj',
                                             initialfile=base + '_collision.obj',
                                             filetypes=[('Wavefront OBJ', '*.obj')])
            if not p:
                return
            try:
                s = collision.export_obj(col, p)
            except Exception as e:
                return messagebox.showerror('Collision', 'Could not export:\n%s' % e)
            self.log('exported collision %s: %d triangles, %d vertices -> %s'
                     % (base, s['tris'], s['verts'], p))
            self.log('The collision OBJ is in the level\'s world position (the render model OBJ is not).')

        def do_generate_collision(self):
            col = self.collision
            if not col:
                return messagebox.showinfo('Collision', 'Select the .CVHM collision file you want to replace first, '
                                           'then choose the OBJ to build it from.')
            obj = filedialog.askopenfilename(title='OBJ to build %s from' % os.path.basename(col.path),
                                             filetypes=[('Wavefront OBJ', '*.obj'), ('All files', '*.*')])
            if not obj:
                return
            try:
                dlg = CollisionDialog(self, col, obj)
            except Exception as e:
                return messagebox.showerror('Generate collision', 'Could not read the OBJ:\n%s' % e)
            if dlg.result is None:
                return
            mode, off = dlg.result
            path, work = col.path, self.work_var.get().strip()

            def job():
                old_bounds = col.bounds()
                new, info = collision.generate_from_obj(obj, target_path=path, mode=mode,
                                                        offset=off, log=self.log)
                backup_file(work, path)
                size = new.write(path)
                self.log('wrote %s: %d triangles, %d vertices, %d bytes (%s)'
                         % (os.path.basename(path), info['tris'], info['verts'], size,
                            'moved onto the old collision' if mode == 'auto' else 'coordinates kept (as the model '
                            'importer does)'))
                grown = collision.grow_level_box(path, old_bounds, new.bounds(),
                                                 extra_names=new.names(), log=self.log)
                if grown:
                    roo_path, data, rinfo = grown
                    if rinfo['changed']:
                        backup_file(work, roo_path)
                        with open(roo_path, 'wb') as f:
                            f.write(data)
                if info['tris'] > 2048:
                    self.log('NOTE: this much collision is fine for the format but heavy for the DS; '
                             'the original had %d triangles' % sum(len(m.tris) for m in col.meshes))
                self.log('Repack the ROM to test it.')
            self.run_job(job, after=lambda: self.load_path(path))

        def do_export_all(self):
            root = self.work_var.get().strip()
            if not os.path.isdir(root):
                return messagebox.showerror('Export', 'Unpack the ROM (or pick a work folder) first.')
            d = filedialog.askdirectory(title='Export folder for ALL models')
            if not d:
                return

            def job():
                files, cvs = [], []
                for r, ds, fs in os.walk(root):
                    ds[:] = [x for x in ds if x != '_backup']
                    for f in fs:
                        low = f.lower()
                        if low.endswith('.nsbmd'):
                            files.append(os.path.join(r, f))
                        elif low.endswith('.cvhm'):
                            cvs.append(os.path.join(r, f))
                files.sort()
                cvs.sort()
                self.log('exporting %d models and %d collision map(s) …' % (len(files), len(cvs)))
                cache, bad = {}, 0
                for p in files:
                    dd = os.path.dirname(p)
                    if dd not in cache:
                        cache[dd] = find_shared_tex(p)
                    rel = os.path.relpath(dd, root)
                    try:
                        export_models.export(p, os.path.join(d, rel), cache[dd])
                    except Exception as e:
                        bad += 1
                        self.log('FAIL %s: %s' % (os.path.relpath(p, root), e))
                bad_col = 0
                for p in cvs:
                    rel = os.path.relpath(os.path.dirname(p), root)
                    out = os.path.join(d, rel)
                    os.makedirs(out, exist_ok=True)
                    try:
                        col = collision.parse(p)
                        name = os.path.splitext(os.path.basename(p))[0] + '_collision.obj'
                        collision.export_obj(col, os.path.join(out, name))
                    except Exception as e:
                        bad_col += 1
                        self.log('FAIL %s: %s' % (os.path.relpath(p, root), e))
                self.log('done: %d models and %d collision map(s) exported, %d failed -> %s'
                         % (len(files) - bad, len(cvs) - bad_col, bad + bad_col, d))
            self.run_job(job, after=lambda: open_folder(d))


def main():
    if tk is None:
        _fatal('Tkinter / Pillow ImageTk is not available.\n'
               '  Windows/macOS: install Python from python.org (it includes Tkinter), then: pip install pillow numpy\n'
               '  Linux: sudo apt install python3-tk python3-pil.imagetk')
    try:
        App().mainloop()
    except Exception:
        _fatal('The tool crashed:\n\n' + traceback.format_exc())


if __name__ == '__main__':
    main()
