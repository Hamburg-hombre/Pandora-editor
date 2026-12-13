"""Main window: Mario Kart Toolbox 1680 RC1 style layout (menu strip, tool strips, left tab control,
central 3D view, right property panel, status strip) with Pandora's colours and button look."""
import os, json, math, re, struct, tempfile
import numpy as np
from PySide6.QtCore import Qt, QTimer, QRectF, QPointF, QSize, QEvent, QObject
from PySide6.QtGui import QAction, QActionGroup, QColor, QPainter, QPen, QFont, QKeySequence, QBrush
from PySide6.QtWidgets import (QButtonGroup, QMainWindow, QWidget, QDockWidget, QTabWidget, QTreeWidget, QTreeWidgetItem,
                               QLineEdit, QVBoxLayout, QHBoxLayout, QFormLayout, QLabel, QDoubleSpinBox,
                               QComboBox, QCheckBox, QPushButton, QToolBar, QToolButton, QMessageBox,
                               QDialog, QDialogButtonBox, QColorDialog, QInputDialog, QStatusBar, QApplication, QGroupBox,
                               QPlainTextEdit, QScrollArea, QSpinBox, QToolTip)

from viewer3d_gl import GLView, marker_kind, KIND_COLORS
import viewer3d_scene_data as sd
import objects_lp as lpmod
import hint_text as ht
import viewer3d_paths as vpaths
import nslbc_fog as nf

PANDORA_QSS = '''
QToolButton, QPushButton { color:black; background:#f0f0f0; border:1px solid #7a7a7a; padding:2px 8px; min-height:18px; }
QToolButton:hover, QPushButton:hover { background:#e6eef8; }
QToolButton:pressed, QPushButton:pressed { background:#d4dfee; }
QToolButton:checked { background:#c8d8ee; border:1px solid #5a7aa8; }
QToolBar { spacing:3px; padding:2px; border-bottom:1px solid #b5b5b5; }
QTreeWidget::item:selected { background:#c8d8ee; color:black; }
QMenuBar, QMenu, QLabel, QCheckBox, QGroupBox, QTabBar, QDockWidget { color:black; }
QMenu { background:#f0f0f0; }
QMenu::item:selected { background:#c8d8ee; color:black; }
QDockWidget::title { background:#e4e4e4; padding:3px; border:1px solid #b5b5b5; }
'''


def apply_light_theme(app):
    """Pandora's look: light grey windows with black text, even when Windows is in dark mode."""
    from PySide6.QtGui import QPalette
    app.setStyle('Fusion')
    p = QPalette()
    P = QPalette
    for role, col in ((P.Window, '#f0f0f0'), (P.WindowText, '#000000'), (P.Base, '#ffffff'),
                      (P.AlternateBase, '#f5f5f5'), (P.Text, '#000000'), (P.Button, '#f0f0f0'),
                      (P.ButtonText, '#000000'), (P.Highlight, '#c8d8ee'), (P.HighlightedText, '#000000'),
                      (P.ToolTipBase, '#ffffe0'), (P.ToolTipText, '#000000'), (P.PlaceholderText, '#808080')):
        p.setColor(role, QColor(col))
    for role in (P.WindowText, P.Text, P.ButtonText):
        p.setColor(P.Disabled, role, QColor('#808080'))
    app.setPalette(p)


class DragSpin(QDoubleSpinBox):
    """Number field you can also scrub: press on the number and drag left/right to change it live.
    Shift = fine (x0.1), Ctrl = coarse (x10). A plain click still edits the text."""
    PIXELS = 4

    def __init__(self):
        super().__init__()
        self._d = None
        self.lineEdit().installEventFilter(self)
        self.lineEdit().setCursor(Qt.SizeHorCursor)

    def eventFilter(self, obj, e):
        if obj is self.lineEdit():
            t = e.type()
            if t == QEvent.MouseButtonPress and e.button() == Qt.LeftButton:
                self._d = dict(x=e.globalPosition().x(), v=self.value(), on=False)
                return True                         # no text selection while dragging
            if t == QEvent.MouseMove and self._d is not None and (e.buttons() & Qt.LeftButton):
                dx = e.globalPosition().x() - self._d['x']
                if not self._d['on'] and abs(dx) >= self.PIXELS:
                    self._d['on'] = True
                    self.lineEdit().clearFocus()
                    self.lineEdit().deselect()
                if self._d['on']:
                    m = e.modifiers()
                    k = 0.1 if (m & Qt.ShiftModifier) else (10.0 if (m & Qt.ControlModifier) else 1.0)
                    self.setValue(self._d['v'] + dx * self.singleStep() * k)     # emits valueChanged live
                return True
            if t == QEvent.MouseButtonRelease and e.button() == Qt.LeftButton and self._d is not None:
                was = self._d['on']
                self._d = None
                if not was:                          # plain click: edit the text
                    self.lineEdit().setFocus(Qt.MouseFocusReason)
                    self.lineEdit().selectAll()
                return True
        return super().eventFilter(obj, e)


class LongTipFilter(QObject):
    """Give every widget tooltip a long duration instead of Qt's short timeout."""

    DURATION = 600000                     # ms; effectively until the mouse moves away

    def eventFilter(self, obj, e):
        if e.type() == QEvent.ToolTip and hasattr(obj, 'toolTip') and obj.toolTip():
            pos = e.globalPosition().toPoint() if hasattr(e, 'globalPosition') else e.globalPos()
            QToolTip.showText(pos, obj.toolTip(), obj, obj.rect(), self.DURATION)
            return True
        return False


class ViewCubeNet(QWidget):
    """Unwrapped-cube gizmo (cross layout). Click a labelled face to snap the camera to that view."""
    # Top face in the middle; Back / Front / Left / Right fold down from its edges, Bottom hangs off Front
    CELLS = {'Back': (1, 0), 'Left': (0, 1), 'Top': (1, 1), 'Right': (2, 1), 'Front': (1, 2), 'Bottom': (1, 3)}
    TINT = {'Top': '#7fb0ff', 'Bottom': '#7fb0ff', 'Front': '#ff9a9a', 'Back': '#ff9a9a',
            'Left': '#98e098', 'Right': '#98e098'}

    def __init__(self, view):
        super().__init__(view)
        self.view = view
        self.cell = 34
        self.setFixedSize(self.cell * 3 + 2, self.cell * 4 + 2)
        self.setCursor(Qt.PointingHandCursor)
        view.cameraChanged.connect(self.update)

    def reposition(self):
        self.move(self.view.width() - self.width() - 10, 10)

    def _rect(self, name):
        cx, cy = self.CELLS[name]
        return QRectF(1 + cx * self.cell, 1 + cy * self.cell, self.cell, self.cell)

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        cur = self.view.cam.nearest_view_name()
        f = QFont('Segoe UI', 8)
        p.setFont(f)
        for n in self.CELLS:
            r = self._rect(n)
            c = QColor(self.TINT[n])
            c.setAlpha(235 if n == cur else 150)
            p.setBrush(QBrush(c))
            p.setPen(QPen(QColor('#202428' if n == cur else '#606060'), 2 if n == cur else 1))
            p.drawRect(r)
            p.setPen(QColor('#101010'))
            p.drawText(r, Qt.AlignCenter, n)

    def mousePressEvent(self, e):
        for n in self.CELLS:
            if self._rect(n).contains(e.position()):
                self.view.snap_view(n)
                return


class LabelOverlay(QWidget):
    def __init__(self, view):
        super().__init__(view)
        self.view = view
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WA_NoSystemBackground)
        view.cameraChanged.connect(self.update)

    def paintEvent(self, _e):
        v = self.view
        lv = v.level
        if not lv or not v.opt['labels'] or not v.show_type['lp'] or not v.show_files.get(lv.lp_path, True):
            return
        p = QPainter(self)
        p.setFont(QFont('Segoe UI', 8))
        w, h = v.width(), v.height()
        cam = v.cam
        reach = max(cam.scene_size * 0.12, 20.0)
        drawn = 0
        for o in lv.objects:
            if not o.visible:
                continue
            pos = o.pos
            if np.linalg.norm(pos - cam.pos) > reach and o.idx != v.selected:
                continue
            x, y, ok = cam.project(pos + np.array([0, 0.5, 0]), w, h)
            if not ok or not (0 <= x <= w and 0 <= y <= h):
                continue
            col = KIND_COLORS.get(marker_kind(o), (1, 1, 1))
            p.setPen(QColor.fromRgbF(*col))
            p.drawText(QPointF(x + 4, y), o.name if o.idx != v.selected else '[%s]' % o.name)
            drawn += 1
            if drawn > 150:
                break


class EnvDialog(QDialog):
    def __init__(self, parent, env, opt):
        super().__init__(parent)
        self.setWindowTitle('Environment')
        self.env, self.opt = env, opt
        form = QFormLayout(self)
        self.btn_clear = self._color_btn(env.clear)
        form.addRow('Background / sky colour', self.btn_clear)
        self.amb = self._spin(env.ambient, 0, 2, 0.05)
        self.lcol = self._spin(env.light_col, 0, 2, 0.05)
        form.addRow('Ambient light', self.amb)
        form.addRow('Directional light', self.lcol)
        self.ld = [self._spin(v, -1, 1, 0.05) for v in env.light_dir]
        row = QHBoxLayout()
        for s in self.ld:
            row.addWidget(s)
        form.addRow('Light direction x/y/z', row)
        self.fog = QCheckBox('Fog')
        self.fog.setChecked(bool(opt['fog']))
        form.addRow(self.fog)
        self.btn_fog = self._color_btn(env.fog_col)
        form.addRow('Fog colour', self.btn_fog)
        self.fn = self._spin(env.fog_near, 0, 100000, 5)
        self.ff = self._spin(env.fog_far, 1, 100000, 10)
        form.addRow('Fog near', self.fn)
        form.addRow('Fog far', self.ff)
        src = getattr(env, 'fog_source', '') or 'none found'
        label = 'Game fog (Script.NSLBC): ' + src
        if getattr(env, 'fog_params', None):
            label += '  params ' + '/'.join(str(v) for v in env.fog_params)
        self.fog_src = QLabel(label)
        self.fog_src.setStyleSheet('color:#406080')
        self.fog_src.setWordWrap(True)
        form.addRow(self.fog_src)
        note = QLabel('Fog colour is read automatically from the level script when available; picking a '
                      'fog colour here overrides it. Sky background and directional light are still '
                      'manual (saved per work folder). Fog near/far are manual: the script stores the '
                      'game values but their exact mapping is not confirmed yet.')
        note.setStyleSheet('color:#606060')
        note.setWordWrap(True)
        form.addRow(note)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        form.addRow(bb)

    @staticmethod
    def _spin(v, lo, hi, step):
        s = QDoubleSpinBox()
        s.setRange(lo, hi); s.setSingleStep(step); s.setDecimals(3); s.setValue(float(v))
        return s

    def _color_btn(self, rgb):
        b = QPushButton()
        b._rgb = tuple(rgb)
        self._paint(b)
        b.clicked.connect(lambda: self._pick(b))
        return b

    @staticmethod
    def _paint(b):
        c = QColor.fromRgbF(*b._rgb)
        b.setStyleSheet('background:%s; min-width:60px; border:1px solid #606060;' % c.name())

    def _pick(self, b):
        c = QColorDialog.getColor(QColor.fromRgbF(*b._rgb), self)
        if c.isValid():
            b._rgb = (c.redF(), c.greenF(), c.blueF())
            self._paint(b)

    def apply(self):
        e = self.env
        e.clear = self.btn_clear._rgb
        e.fog_col = self.btn_fog._rgb
        e.fog_source = getattr(e, 'fog_source', '') or ''
        if getattr(e, 'game_fog_col', None) and e.fog_col != e.game_fog_col:
            e.fog_source = 'manual'          # do not overwrite this on the next level load
        e.ambient, e.light_col = self.amb.value(), self.lcol.value()
        e.light_dir = tuple(s.value() for s in self.ld)
        e.fog_near, e.fog_far = self.fn.value(), self.ff.value()
        self.opt['fog'] = self.fog.isChecked()


HELP = '''Camera
  Right-drag           rotate around the camera's own centre
  Alt + right-drag     orbit around the point in front of the camera
  Middle-drag          pan (Shift = default pan speed)
  Scroll               move along the view direction (Shift = faster; zoom in orthographic view)
  F / numpad .         focus the selection        Home      frame everything
  Numpad 5             perspective / orthographic
  Numpad 1 / 3 / 7     front / right / top  (Ctrl = back / left / bottom)
  Numpad 2 4 6 8       step-orbit 15 degrees
  Cube net (top right) click a face to snap to that view

Objects
  Left-click           select a placement           Esc       deselect
  Q / W / E            select / move / rotate tool; drag a coloured axis (Ctrl = snap to 1 unit / 22.5 degrees)
  Ctrl+Z               undo                         Ctrl+S    save Objects.LP
'''


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle('GoldenEye: Rogue Agent - 3D level viewer')
        self.resize(1400, 860)
        self.work = None
        self.level_name = None
        self.model_cache = {}
        self.path_sel = None                # selected path index in the Paths tab
        self.undo = []
        self._last_undo = (None, 0.0)
        self._updating = False
        app = QApplication.instance()
        if app:
            app.installEventFilter(LongTipFilter(app))

        self.view = GLView()
        self.view.attach_model_cache(self.model_cache)
        self.setCentralWidget(self.view)
        self.cube = ViewCubeNet(self.view)
        self.labels = LabelOverlay(self.view)
        self.view.cameraChanged.connect(self._status)
        self.view.objectSelected.connect(self._on_selected)
        self.view.objectEdited.connect(self._on_edited)
        self.view.editBegan.connect(self._push_undo)
        self.view.orthoChanged.connect(self._sync_ortho)
        self.view.status.connect(lambda m: self.sb.showMessage(m, 6000))
        self._build_menus()
        self._build_toolbars()
        self._build_left()
        self._build_props()
        self.pos_label = QLabel('')
        self.sb = QStatusBar()
        self.setStatusBar(self.sb)
        self.sb.addPermanentWidget(self.pos_label)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._status)
        self.timer.start(500)
        self.view.resized.connect(self._view_resized)

    def _view_resized(self):
        self.cube.reposition()
        self.labels.setGeometry(0, 0, self.view.width(), self.view.height())

    # ------------------------------------------------------------------ menus / toolbars
    def _act(self, text, slot=None, shortcut=None, checkable=False, checked=False):
        a = QAction(text, self)
        if shortcut:
            a.setShortcut(QKeySequence(shortcut))
        a.setCheckable(checkable)
        if checkable:
            a.setChecked(checked)
        if slot:
            (a.toggled if checkable else a.triggered).connect(slot)
        return a

    def _build_menus(self):
        mb = self.menuBar()
        f = mb.addMenu('&File')
        self.menu_levels = f.addMenu('Open level')
        self.act_save = self._act('Save Objects.LP', self.save, 'Ctrl+S')
        f.addAction(self.act_save)
        f.addAction(self._act('Reload level', self.reload))
        f.addSeparator()
        f.addAction(self._act('Close', self.close))
        e = mb.addMenu('&Edit')
        e.addAction(self._act('Undo', self.do_undo, 'Ctrl+Z'))
        e.addAction(self._act('Select nothing', lambda: self.view.select(-1)))
        e.addSeparator()
        for key, text, sc in (('select', 'Select tool', 'Q'), ('move', 'Move tool', 'W'), ('rotate', 'Rotate tool', 'E')):
            e.addAction(self._act(text, lambda _=False, k=key: self.tool_btns[k].setChecked(True), sc))
        v = mb.addMenu('&View')
        self.opt_actions = {}
        for key, text in (('textures', 'Textures'), ('vcolors', 'Vertex colours'), ('lighting', 'Lighting'),
                          ('translucent', 'Translucent polygons'), ('wireframe', 'Wireframe models'),
                          ('cull', 'Back-face culling (as in-game)'), ('sky', 'Sky'), ('fog', 'Fog'),
                          ('markers', 'LP markers / paths'), ('labels', 'LP labels'),
                          ('grid', 'Grid'), ('axes', 'Axes')):
            a = self._act(text, lambda on, k=key: self._set_opt(k, on), checkable=True, checked=self.view.opt[key])
            self.opt_actions[key] = a
            v.addAction(a)
        v.addSeparator()
        v.addAction(self._act('Environment...', self.env_dialog))
        v.addSeparator()
        v.addAction(self._act('Frame all', self.view.frame_all, 'Home'))
        v.addAction(self._act('Focus selected', self.view.focus_selected, 'F'))
        v.addAction(self._act('Go to player spawn', self.view.go_spawn))
        self.act_ortho = self._act('Orthographic', lambda on: self._ortho(on), checkable=True)
        v.addAction(self.act_ortho)
        vm = v.addMenu('Snap view')
        for n in ('Front', 'Back', 'Left', 'Right', 'Top', 'Bottom'):
            vm.addAction(self._act(n, lambda _=False, n=n: self.view.snap_view(n)))
        t = mb.addMenu('&Tools')
        em = t.addMenu('Euler order (LP rotation)')
        grp = QActionGroup(self)
        for o in ('YXZ', 'YZX', 'XYZ', 'XZY', 'ZXY', 'ZYX'):
            a = self._act(o, lambda on, o=o: on and self._euler(o), checkable=True, checked=(o == 'YXZ'))
            grp.addAction(a); em.addAction(a)
        fm = t.addMenu('Flip rotation direction')
        self.flip_acts = []
        for i, ax in enumerate('XYZ'):
            a = self._act('Flip %s rotation' % ax, lambda on, i=i: self._flip(i, on), checkable=True,
                          checked=(self.view.euler_sign[i] < 0))
            self.flip_acts.append(a)
            fm.addAction(a)
        t.addAction(self._act('Facing offset for arrows / spawn camera...', self._facing_dialog))
        h = mb.addMenu('&Help')
        h.addAction(self._act('Controls...', lambda: QMessageBox.information(self, 'Controls', HELP)))

    def _tool_btn(self, text, slot, checkable=False, tip=None):
        b = QToolButton()
        b.setText(text)
        b.setCheckable(checkable)
        b.setToolTip(tip or text)
        (b.toggled if checkable else b.clicked).connect(slot)
        return b

    def _build_toolbars(self):
        tb = QToolBar('Tools')
        tb.setMovable(False)
        self.addToolBar(Qt.TopToolBarArea, tb)
        self.tool_btns = {}
        self.tool_group = QButtonGroup(self)
        self.tool_group.setExclusive(True)
        for key, text, tip in (('select', 'Select', 'Click to select  (Q)'), ('move', 'Move', 'Drag an axis to move  (W)'),
                               ('rotate', 'Rotate', 'Drag an axis ring to rotate  (E)')):
            b = self._tool_btn(text, lambda on, k=key: on and self._set_tool(k), True, tip)
            self.tool_group.addButton(b)
            self.tool_btns[key] = b
            tb.addWidget(b)
        self.tool_btns['select'].setChecked(True)
        tb.addSeparator()
        tb.addWidget(self._tool_btn('Frame all', self.view.frame_all, tip='Home'))
        tb.addWidget(self._tool_btn('Focus selected', self.view.focus_selected, tip='F'))
        tb.addWidget(self._tool_btn('Player spawn', self.view.go_spawn))
        self.btn_ortho = self._tool_btn('Ortho', self._ortho, True, 'Numpad 5')
        tb.addWidget(self.btn_ortho)
        tb.addSeparator()
        tb.addWidget(self._tool_btn('Save LP', self.save, tip='Ctrl+S'))
        self.addToolBarBreak(Qt.TopToolBarArea)
        t2 = QToolBar('Show')
        t2.setMovable(False)
        self.addToolBar(Qt.TopToolBarArea, t2)
        t2.addWidget(QLabel(' Show: '))
        self.type_btns = {}
        tips = {'nsbmd': 'Room / sky models (.nsbmd)', 'cvhm': 'Collision wireframe (.cvhm)',
                'roo': 'Room boxes (.roo)', 'lp': 'Placements, paths and their models (.lp)',
                'nsbtx': 'Textures (.nsbtx) - off = models drawn untextured'}
        for t in sd.FILE_TYPES:
            b = self._tool_btn('.' + t, lambda on, t=t: self._set_type(t, on), True, tips[t])
            b.setChecked(True)
            self.type_btns[t] = b
            t2.addWidget(b)
        t2.addSeparator()
        t2.addWidget(QLabel(' Pan speed: '))
        self.pan_spin = DragSpin()
        self.pan_spin.setRange(0.001, 20.0)
        self.pan_spin.setDecimals(3)
        self.pan_spin.setSingleStep(0.005)
        self.pan_spin.setValue(self.view.cam.pan_speed)
        self.pan_spin.setSuffix(' u/px')
        self.pan_spin.setToolTip('Pan (middle-drag) speed in level units per pixel, constant. Hold Shift while dragging for the default (0.05).')
        self.pan_spin.valueChanged.connect(self._pan_speed_changed)
        t2.addWidget(self.pan_spin)

    # ------------------------------------------------------------------ docks
    def _build_left(self):
        dock = QDockWidget('Level', self)
        dock.setFeatures(QDockWidget.NoDockWidgetFeatures)
        tabs = QTabWidget()
        self.files_tree = QTreeWidget()
        self.files_tree.setHeaderLabels(['File', 'Info'])
        self.files_tree.itemChanged.connect(self._file_item_changed)
        tabs.addTab(self.files_tree, 'Files')
        ow = QWidget()
        lay = QVBoxLayout(ow)
        lay.setContentsMargins(2, 2, 2, 2)
        self.obj_filter = QLineEdit()
        self.obj_filter.setPlaceholderText('filter objects (name, kind, model)')
        self.obj_filter.textChanged.connect(self._fill_objects)
        lay.addWidget(self.obj_filter)
        ob = QHBoxLayout()
        for text, slot, tip in (
                ('Add object', self.add_object, 'Add a new placement to Objects.LP.'),
                ('Duplicate', self.duplicate_object, 'Copy the selected placement with a new name.'),
                ('Remove', self.remove_object, 'Delete the selected placement from Objects.LP.')):
            b = QPushButton(text)
            b.setToolTip(tip)
            b.clicked.connect(slot)
            ob.addWidget(b)
        lay.addLayout(ob)
        self.obj_tree = QTreeWidget()
        self.obj_tree.setHeaderLabels(['Name', 'Kind', 'Model'])
        self.obj_tree.itemSelectionChanged.connect(self._obj_list_selected)
        self.obj_tree.itemChanged.connect(self._obj_item_changed)
        lay.addWidget(self.obj_tree)
        tabs.addTab(ow, 'Objects')

        pw = QWidget()
        pl = QVBoxLayout(pw)
        pl.setContentsMargins(2, 2, 2, 2)
        pb = QHBoxLayout()
        for text, slot, tip in (
                ('Add path', self.add_path, 'Add an empty AI patrol path to Objects.LP.'),
                ('Remove path', self.remove_path, 'Delete the selected path from Objects.LP.')):
            b = QPushButton(text)
            b.setToolTip(tip)
            b.clicked.connect(slot)
            pb.addWidget(b)
        pl.addLayout(pb)
        self.path_tree = QTreeWidget()
        self.path_tree.setHeaderLabels(['#', 'Hash', 'Nodes', 'Edges'])
        self.path_tree.itemSelectionChanged.connect(self._path_list_selected)
        pl.addWidget(self.path_tree)
        tabs.addTab(pw, 'Paths')
        tabs.setCurrentIndex(1)                      # Objects list open by default
        dock.setWidget(tabs)
        dock.setMinimumWidth(300)
        self.addDockWidget(Qt.LeftDockWidgetArea, dock)

    @staticmethod
    def _field_row(form, label, widget, tip):
        """Add a labelled field whose label and widget both explain the field."""
        lab = QLabel(label)
        lab.setToolTip(tip)
        widget.setToolTip(tip)
        form.addRow(lab, widget)

    def _build_props(self):
        dock = QDockWidget('Properties', self)
        dock.setFeatures(QDockWidget.NoDockWidgetFeatures)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        w = QWidget()
        lay = QVBoxLayout(w)
        self.p_name = QLabel('-')
        self.p_name.setToolTip('The selected placement. Its name comes from CodeStrings.CHR.')
        self.p_info = QLabel('')
        self.p_info.setWordWrap(True)
        self.p_info.setStyleSheet('color:#606060')
        self.p_info.setToolTip('Record index, kind, template hash and source file of the selected placement.')
        lay.addWidget(self.p_name)
        lay.addWidget(self.p_info)

        # Every field of an Objects.LP placement, plus the CHR name it points at.
        ig = QGroupBox('Placement (Objects.LP record)')
        ig.setToolTip('The raw fields stored in one 44- or 68-byte record of the level\'s Objects.LP file.')
        inf = QFormLayout(ig)
        self.p_edit_name = QLineEdit()
        self.p_edit_name.editingFinished.connect(self._name_edited)
        self._field_row(inf, 'Instance name (CHR)', self.p_edit_name,
                        'Name in this level\'s CodeStrings.CHR. Editing it rewrites that name slot and '
                        'sets w0 = java31(NAME). Save writes both Objects.LP and CodeStrings.CHR.')
        self.p_h1 = QSpinBox()
        self.p_h1.setRange(0, 65535)
        self.p_h1.valueChanged.connect(self._h1_edited)
        self._field_row(inf, 'Name index h1', self.p_h1,
                        'Index into CodeStrings.CHR that supplies this placement\'s name. Changing it '
                        'points the record at a different string and recomputes w0.')
        self.p_kind = QComboBox()
        self.p_kind.addItems(['static (flags 0)', 'trigger (flags 2)', 'AI (flags 8)'])
        self.p_kind.currentIndexChanged.connect(self._kind_edited)
        self._field_row(inf, 'Kind (flags)', self.p_kind,
                        'Record type: 0 = placed object, 2 = trigger volume, 8 = enemy spawn. Changing it '
                        'also changes the record size and adds/removes the 24 trigger-box bytes.')
        self.p_size = QLabel('')
        self._field_row(inf, 'Record size', self.p_size,
                        'Byte size in Objects.LP: 44 for static/AI, 68 for a trigger. Derived from the '
                        'kind, so it cannot be edited directly.')
        self.p_w0 = QLineEdit()
        self.p_w0.editingFinished.connect(self._w0_edited)
        self._field_row(inf, 'w0 (name hash)', self.p_w0,
                        'java31 hash of the uppercase instance name. Editing the name keeps this in sync; '
                        'a raw edit here is allowed but will warn if it no longer matches the name.')
        self.p_w1 = QLineEdit()
        self.p_w1.editingFinished.connect(self._w1_edited)
        self._field_row(inf, 'w1 (template hash)', self.p_w1,
                        'java31 hash of the object or AI template name. Changing it re-resolves which '
                        'model the viewer draws at this placement.')
        self.p_template = QLabel('')
        self._field_row(inf, 'Template', self.p_template,
                        'Readable template name resolved from Templates.CRT / Global.LVL by the w1 hash. '
                        'Read-only; it is data from the game files, not stored in this record.')
        self.p_sent = QLineEdit()
        self.p_sent.editingFinished.connect(self._sent_edited)
        self._field_row(inf, 'sent (ref / FFFFFFFF)', self.p_sent,
                        'Raw u32 reference: FFFFFFFF for none, an h1 slot reference, or the hash of '
                        'a patrol path when "Points to path" is set below.')
        self.p_path = QComboBox()
        self.p_path.currentIndexChanged.connect(self._path_edited)
        self._field_row(inf, 'Points to path', self.p_path,
                        'Choose a patrol path: its hash is written to this record\'s sent field. '
                        'AI spawns are expected to follow that path in the game. "None" writes FFFFFFFF.')
        self.p_typ = QSpinBox()
        self.p_typ.setRange(0, 31)
        self.p_typ.valueChanged.connect(self._typ_edited)
        self._field_row(inf, 'typ (flags 0-31)', self.p_typ,
                        'Five-bit flags field in the record. Its exact meaning is not fully decoded; '
                        'the value is preserved verbatim when saving.')
        markers = QLabel('0xCCCC / 0xCCCC / 0x0000 (format constants)')
        self._field_row(inf, 'Fixed markers', markers,
                        'Two 0xCCCC markers and a trailing zero that the Objects.LP parser requires. '
                        'Shown for reference; they cannot be changed.')
        lay.addWidget(ig)

        gb = QGroupBox('Transform')
        gb.setToolTip('Where and how the placed model is drawn in the viewer and in the game files.')
        form = QFormLayout(gb)
        self.pos_spin = [self._spin(-1e6, 1e6, 0.05, 3) for _ in range(3)]      # drag the number to scrub
        self.rot_spin = [self._spin(-360, 360, 1.0, 2) for _ in range(3)]
        for lbl, sp in zip('XYZ', self.pos_spin):
            self._field_row(form, 'Position ' + lbl, sp,
                            'Placement position along %s in level units (stored as 12.12 fixed point). '
                            'The same world space as room models and collision.' % lbl)
            sp.valueChanged.connect(self._pos_edited)
        for lbl, sp in zip('XYZ', self.rot_spin):
            self._field_row(form, 'Rotation ' + lbl + ' (deg)', sp,
                            'Euler angle around %s in degrees, used to orient the placed model. '
                            'Derived from the three raw 16-bit values below.' % lbl)
            sp.valueChanged.connect(self._rot_edited)
        self.p_brads = QLineEdit()
        self.p_brads.editingFinished.connect(self._brads_edited)
        self._field_row(form, 'Raw (3 x s16, 4096/turn)', self.p_brads,
                        'The three signed 16-bit values at record offsets 0x18/0x1A/0x1C, in 4096 '
                        'steps per turn (enter as "x, y, z"). For AI records the middle one is the '
                        'spawn facing.')
        lay.addWidget(gb)

        tg = QGroupBox('Trigger box (24 extra bytes, 12.12)')
        tg.setToolTip('Only for flags-2 trigger records: six offsets that define the trigger volume.')
        tf = QFormLayout(tg)
        self.p_box = [self._spin(-2**31, 2**31 - 1, 1.0, 0) for _ in range(6)]
        names = ('min X', 'min Y', 'min Z', 'max X', 'max Y', 'max Z')
        for i, (lbl, sp) in enumerate(zip(names, self.p_box)):
            self._field_row(tf, lbl + ' (offset)', sp,
                            '%s corner offset relative to the placement position, in 12.12 level '
                            'units. These six values are the record\'s extra 24 bytes.' % lbl)
            sp.valueChanged.connect(lambda _, i=i: self._box_edited(i))
        self.p_box_world = QLabel('')
        self.p_box_world.setWordWrap(True)
        self._field_row(tf, 'World min / max', self.p_box_world,
                        'Absolute trigger corners after adding the offsets to the placement position. '
                        'Read-only; computed from the six offsets above.')
        self.trigger_group = tg
        lay.addWidget(tg)

        mg = QGroupBox('Model')
        mg.setToolTip('Which .nsbmd is drawn for this placement and how that choice was made.')
        mf = QFormLayout(mg)
        self.model_combo = QComboBox()
        self.model_combo.setEditable(True)
        self._field_row(mf, 'Shows', self.model_combo,
                        'Model file stem drawn here (work/Models/<name>.nsbmd). Choose one from the '
                        'list or type a stem to override the automatic choice.')
        self.p_how = QLabel('')
        self._field_row(mf, 'Found by', self.p_how,
                        'How the viewer chose this model: your override, template map, CHR name, spawn '
                        'name or level-specific rule. Read-only.')
        b1 = QPushButton('Use for this name')
        b2 = QPushButton('Use for this template (all placements sharing it)')
        b3 = QPushButton('Clear my override')
        b1.setToolTip('Save this model as an override for every placement with the same instance name.')
        b2.setToolTip('Save this model as an override for every placement with the same w1 template hash.')
        b3.setToolTip('Remove both name and template overrides that apply here and re-resolve the model.')
        b1.clicked.connect(lambda: self._assign_model('name'))
        b2.clicked.connect(lambda: self._assign_model('w1'))
        b3.clicked.connect(self._clear_override)
        for b in (b1, b2, b3):
            mf.addRow(b)
        lay.addWidget(mg)

        hg = QGroupBox('Hint panel text (Templates.CRT)')
        hg.setToolTip('The message shown when the player touches this Help Hint Panel.')
        hf = QFormLayout(hg)
        self.p_hint_index = QLabel('')
        self._field_row(hf, 'Hint number', self.p_hint_index,
                        'The STR_HINT number in this level; selects the Nth text in the CRT hint block.')
        self.p_hint_cap = QLabel('')
        self._field_row(hf, 'Capacity', self.p_hint_cap,
                        'Maximum characters this hint slot can hold. Longer text would move every '
                        'other string in Templates.CRT and break unrelated game text.')
        self.p_hint_warn = QLabel('')
        self.p_hint_warn.setWordWrap(True)
        self.p_hint_warn.setStyleSheet('color:#a00')
        hf.addRow(self.p_hint_warn)
        self.p_hint = QPlainTextEdit()
        self.p_hint.setMaximumHeight(110)
        self.p_hint.textChanged.connect(self._hint_warn)
        self.p_hint.setToolTip('Edit the displayed message, then press Apply hint text. Shorter text is '
                               'padded with spaces; Templates.CRT is written immediately.')
        hf.addRow('Text', self.p_hint)
        self.p_hint_apply = QPushButton('Apply hint text')
        self.p_hint_apply.setToolTip('Write the edited message to Templates.CRT (with a backup on first write).')
        self.p_hint_apply.clicked.connect(self._apply_hint)
        hf.addRow(self.p_hint_apply)
        self.hint_group = hg
        lay.addWidget(hg)

        self.p_visible = QCheckBox('Visible in viewer')
        self.p_visible.setToolTip('Viewer-only: hides this placement\'s model or marker without changing the level files.')
        self.p_visible.toggled.connect(self._visible_toggled)
        lay.addWidget(self.p_visible)
        lay.addStretch(1)
        scroll.setWidget(w)
        dock.setWidget(scroll)
        dock.setMinimumWidth(300)
        self.addDockWidget(Qt.RightDockWidgetArea, dock)
        self._set_props_enabled(False)

    @staticmethod
    def _spin(lo, hi, step, dec):
        s = DragSpin()
        s.setRange(lo, hi); s.setSingleStep(step); s.setDecimals(dec)
        s.setKeyboardTracking(False)
        return s

    def _set_props_enabled(self, on):
        for s in self.pos_spin + self.rot_spin + self.p_box:
            s.setEnabled(on)
        for e in (self.p_edit_name, self.p_w0, self.p_w1, self.p_sent, self.p_brads):
            e.setEnabled(on)
        for s in (self.p_h1, self.p_typ):
            s.setEnabled(on)
        self.p_kind.setEnabled(on)
        self.p_path.setEnabled(on)
        self.p_hint.setReadOnly(not on)
        self.p_hint_apply.setEnabled(on)
        self.model_combo.setEnabled(on)
        self.p_visible.setEnabled(on)

    # ------------------------------------------------------------------ options
    def _set_opt(self, k, on):
        self.view.opt[k] = bool(on)
        self.view.markers_dirty = True
        self.view.update()

    def _set_type(self, t, on):
        self.view.show_type[t] = bool(on)
        if t == 'nsbtx':
            self.view.opt['textures'] = bool(on)
            self.opt_actions['textures'].blockSignals(True)
            self.opt_actions['textures'].setChecked(bool(on))
            self.opt_actions['textures'].blockSignals(False)
        self.view.markers_dirty = True
        self.view.update()

    def _set_tool(self, k):
        self.view.tool = k
        for key, b in self.tool_btns.items():
            b.blockSignals(True)
            b.setChecked(key == k)
            b.blockSignals(False)
        if hasattr(self, 'sb'):
            self.sb.showMessage('%s tool%s' % (k.capitalize(), '' if k == 'select' else ' - select a placement, then drag a coloured axis'), 5000)
        self.view.update()

    def _sync_ortho(self, on):
        for w in (self.btn_ortho, self.act_ortho):
            w.blockSignals(True); w.setChecked(bool(on)); w.blockSignals(False)

    def _ortho(self, on):
        if bool(on) != self.view.cam.is_ortho:
            self.view.toggle_ortho()
        for w in (self.btn_ortho, self.act_ortho):
            w.blockSignals(True); w.setChecked(self.view.cam.is_ortho); w.blockSignals(False)

    def _euler(self, order=None, sign=None):
        self.view.set_euler(order or self.view.euler_order, sign if sign is not None else self.view.euler_sign)

    def _flip(self, axis, on):
        s = list(self.view.euler_sign)
        s[axis] = -1.0 if on else 1.0
        self._euler(None, tuple(s))

    def _pan_speed_changed(self, v):
        self.view.cam.pan_speed = float(v)
        self._save_env()

    def _facing_dialog(self):
        v, ok = QInputDialog.getDouble(self, 'Facing offset', 'Degrees added to the Y angle when drawing facing\n'
                                       'arrows and placing the camera at the player spawn:',
                                       self.view.facing_offset, -360.0, 360.0, 1)
        if ok:
            self.view.set_facing_offset(v)
            self._save_env()

    def env_dialog(self):
        d = EnvDialog(self, self.view.env, self.view.opt)
        if d.exec():
            d.apply()
            self.opt_actions['fog'].blockSignals(True)
            self.opt_actions['fog'].setChecked(self.view.opt['fog'])
            self.opt_actions['fog'].blockSignals(False)
            self._save_env()
            self.view.update()

    def _env_path(self, for_save=False):
        if not self.work:
            return None
        if for_save:
            return vpaths.save_path('_viewer3d_env.json')
        return vpaths.read_path('_viewer3d_env.json', self.work)

    def _save_env(self):
        p = self._env_path(for_save=True)
        if p:
            try:
                d = self.view.env.to_dict()
                d['pan_speed'] = self.view.cam.pan_speed
                d['facing_offset'] = self.view.facing_offset
                json.dump(d, open(p, 'w'), indent=1)
            except OSError:
                pass

    # ------------------------------------------------------------------ level loading
    def open_level(self, work, name):
        if self.level_name and self.view.level and (
                self.view.level.lp_dirty or any(o.dirty for o in self.view.level.objects)):
            r = QMessageBox.question(self, 'Unsaved changes', 'Save the edited placements of %s first?' % self.level_name,
                                     QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel)
            if r == QMessageBox.Cancel:
                return
            if r == QMessageBox.Save:
                self.save()
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            # Model files may have been replaced since the last open; never
            # reuse a cached model or texture for the same path.
            self.model_cache.clear()
            if hasattr(self.view, 'clear_cache'):
                self.view.clear_cache()
            if work != self.work:
                self.work = work
                p = self._env_path()
                if p and os.path.isfile(p):
                    try:
                        j = json.load(open(p))
                        self.view.env.from_dict(j)
                        if 'facing_offset' in j:
                            self.view.facing_offset = float(j['facing_offset'])
                        if 'pan_speed' in j:
                            self.view.cam.pan_speed = float(j['pan_speed'])
                            self.pan_spin.blockSignals(True)
                            self.pan_spin.setValue(self.view.cam.pan_speed)
                            self.pan_spin.blockSignals(False)
                    except Exception:
                        pass
                self._fill_level_menu()
            # Prefill the level's authored fog colour from Script.NSLBC, unless the
            # user has explicitly picked one in the Environment dialog.
            fog = nf.level_fog(work, name)
            env = self.view.env
            if getattr(env, 'fog_source', '') not in ('', 'manual'):
                env.fog_source = ''          # stale value from the previously open level
            env.game_fog_col = fog['rgb'] if fog else None
            env.fog_params = fog['params'] if fog else None
            if fog and getattr(env, 'fog_source', '') != 'manual':
                env.fog_col = fog['rgb']
                env.fog_source = fog['source']
            lv = sd.Level.load(work, name, self.model_cache)
            self.view.attach_model_cache(self.model_cache)
            self.level_name = name
            self.undo.clear()
            self.view.set_level(lv)
            self._fill_files()
            self._fill_objects()
            self._fill_paths()
            self.path_sel = None
            self._on_selected(-1)
            self._update_title()
            msg = 'Loaded %s' % name
            if lv.warnings:
                msg += '  (%d warning(s): %s)' % (len(lv.warnings), lv.warnings[0])
            self.sb.showMessage(msg, 8000)
        except Exception as e:
            import traceback
            traceback.print_exc()
            QMessageBox.critical(self, 'Could not load level', '%s: %s' % (type(e).__name__, e))
        finally:
            QApplication.restoreOverrideCursor()
        self.cube.reposition()
        self.raise_()
        self.activateWindow()

    def reload(self):
        if self.work and self.level_name:
            for o in (self.view.level.objects if self.view.level else []):
                o.dirty = False
            if self.view.level:
                self.view.level.lp_dirty = False
            self.model_cache.clear()
            self.open_level(self.work, self.level_name)

    def _fill_level_menu(self):
        self.menu_levels.clear()
        for n in sd.list_levels(self.work):
            self.menu_levels.addAction(self._act(n, lambda _=False, n=n: self.open_level(self.work, n)))

    def _update_title(self):
        lv = self.view.level
        dirty = lv and (lv.lp_dirty or any(o.dirty for o in lv.objects))
        self.setWindowTitle('%s%s - GoldenEye: Rogue Agent 3D viewer' % (self.level_name or '', ' *' if dirty else ''))

    # ------------------------------------------------------------------ left panels
    def _fill_files(self):
        t = self.files_tree
        t.blockSignals(True)
        t.clear()
        lv = self.view.level
        names = {'nsbmd': 'Models (.nsbmd)', 'cvhm': 'Collision (.cvhm)', 'roo': 'Room boxes (.roo)',
                 'lp': 'Placements (.lp)', 'nsbtx': 'Textures (.nsbtx)'}
        for kind in sd.FILE_TYPES:
            files = [f for f in lv.files if f.kind == kind]
            top = QTreeWidgetItem([names[kind], '%d' % len(files)])
            top.setFlags(top.flags() | Qt.ItemIsUserCheckable)
            top.setCheckState(0, Qt.Checked if self.view.show_type[kind] else Qt.Unchecked)
            top.setData(0, Qt.UserRole, ('type', kind))
            t.addTopLevelItem(top)
            for f in files:
                it = QTreeWidgetItem([f.label, f.info])
                it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
                it.setCheckState(0, Qt.Checked)
                it.setData(0, Qt.UserRole, ('file', f.path, kind))
                top.addChild(it)
            top.setExpanded(kind in ('nsbmd', 'lp', 'roo'))
        t.resizeColumnToContents(0)
        t.blockSignals(False)

    def _file_item_changed(self, it, _col):
        d = it.data(0, Qt.UserRole)
        on = it.checkState(0) == Qt.Checked
        if d[0] == 'type':
            self.type_btns[d[1]].setChecked(on)         # -> _set_type
        else:
            self.view.show_files[d[1]] = on
            self.view.markers_dirty = True
            self.view.update()

    def _fill_objects(self):
        t = self.obj_tree
        t.blockSignals(True)
        t.clear()
        lv = self.view.level
        flt = self.obj_filter.text().strip().lower()
        for o in lv.objects:
            row = [o.name, o.kind, o.model or '']
            if flt and not any(flt in r.lower() for r in row):
                continue
            it = QTreeWidgetItem(row)
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
            it.setCheckState(0, Qt.Checked if o.visible else Qt.Unchecked)
            it.setData(0, Qt.UserRole, o.idx)
            t.addTopLevelItem(it)
        t.resizeColumnToContents(0)
        t.blockSignals(False)

    def _obj_item_changed(self, it, _c):
        idx = it.data(0, Qt.UserRole)
        self.view.level.objects[idx].visible = it.checkState(0) == Qt.Checked
        self.view.markers_dirty = True
        self.view.update()

    def _obj_list_selected(self):
        if self._updating:
            return
        its = self.obj_tree.selectedItems()
        if its:
            self.view.select(its[0].data(0, Qt.UserRole))

    def _fill_paths(self):
        t = self.path_tree
        t.blockSignals(True)
        t.clear()
        lv = self.view.level
        if lv and lv.lp:
            for i, p in enumerate(lv.lp.paths()):
                it = QTreeWidgetItem(['%d' % i, '%08X' % p.hash,
                                      '%d' % p.node_count, '%d' % p.edge_count])
                it.setData(0, Qt.UserRole, i)
                t.addTopLevelItem(it)
        t.resizeColumnToContents(0)
        t.blockSignals(False)

    def _path_list_selected(self):
        if self._updating:
            return
        its = self.path_tree.selectedItems()
        self.path_sel = its[0].data(0, Qt.UserRole) if its else None

    def _path_combo_items(self):
        """Rebuild the Properties path list, keeping the current sent value."""
        lv = self.view.level
        cur = self.view.sel_obj()
        self.p_path.blockSignals(True)
        self.p_path.clear()
        self.p_path.addItem('None (FFFFFFFF)', 0xffffffff)
        for i, p in enumerate(lv.lp.paths() if lv and lv.lp else []):
            self.p_path.addItem('#%d  %08X  (%d nodes, %d edges)' % (
                i, p.hash, p.node_count, p.edge_count), p.hash)
        val = cur.rec.sent if cur else 0xffffffff
        idx = self.p_path.findData(val)
        self.p_path.setCurrentIndex(idx if idx >= 0 else 0)
        self.p_path.blockSignals(False)

    # ------------------------------------------------------------------ properties
    def _on_selected(self, idx):
        self._updating = True
        try:
            lv = self.view.level
            o = lv.objects[idx] if lv and 0 <= idx < len(lv.objects) else None
            self._set_props_enabled(o is not None)
            if o is None:
                self.p_name.setText('Nothing selected')
                self.p_info.setText('')
                self.p_how.setText('')
                self.trigger_group.setVisible(False)
                self.hint_group.setVisible(False)
                self.obj_tree.clearSelection()
                return
            self.p_name.setText('<b>%s</b>' % o.name)
            self.p_info.setText('%s placement #%d, template %08X\nsource: %s' % (
                o.kind, o.idx, o.rec.w1, os.path.basename(lv.lp_path)))
            r = o.rec
            self.p_edit_name.setText(o.name)
            self.p_h1.setValue(r.h1)
            self.p_kind.setCurrentIndex({0: 0, 2: 1, 8: 2}.get(r.flags, 0))
            self.p_size.setText('0x%02X (%d bytes)' % (r.size, r.size))
            self.p_w0.setText('%08X' % r.w0)
            self.p_w1.setText('%08X' % r.w1)
            self.p_template.setText(lv.template_names.get(r.w1, '-'))
            self.p_sent.setText('%08X' % r.sent)
            self._path_combo_items()
            self.p_typ.setValue(r.typ)
            self._refresh_transform(o)
            self.trigger_group.setVisible(r.is_trigger)
            if r.is_trigger and r.extra6 and len(r.extra6) == 24:
                offs = struct.unpack('<6i', r.extra6)
                for s, v in zip(self.p_box, offs):
                    s.setValue(v)
                lo, hi = o.trigger_box()
                self.p_box_world.setText('(%s) .. (%s)' % (
                    ', '.join('%.2f' % v for v in lo), ', '.join('%.2f' % v for v in hi)))
            else:
                self.p_box_world.setText('not a trigger record')
            num = self._hint_number(o)
            self.hint_group.setVisible(num is not None)
            if num is not None and lv.crt_path:
                self.p_hint_index.setText(str(num))
                try:
                    crt = open(lv.crt_path, 'rb').read()
                    off = ht.hint_offset(crt, num)
                    self.p_hint.setPlainText(ht.read_hint(crt, num))
                    extra = '; text at %06X' % off if off is not None else ''
                    self.p_hint_cap.setText('%d characters in slot (%d in use)%s' % (
                        ht.hint_capacity(crt, num), len(self.p_hint.toPlainText()), extra))
                    self._hint_warn()
                except OSError:
                    self.p_hint.setPlainText('')
                    self.p_hint_cap.setText('')
            self.p_visible.setChecked(o.visible)
            stems = sorted(lv.resolver.index.keys()) if lv.resolver else []
            self.model_combo.clear()
            self.model_combo.addItems([''] + stems)
            self.model_combo.setCurrentText(o.model or '')
            self.p_how.setText({'override': 'your override', 'level': 'level-specific model',
                                'builtin': 'built-in template map',
                                'ai-name': 'AI spawn name (inferred)',
                                'name': 'CHR name', 'template': 'shared template',
                                None: 'not found (marker shown)'}[o.how])
            for i in range(self.obj_tree.topLevelItemCount()):
                it = self.obj_tree.topLevelItem(i)
                if it.data(0, Qt.UserRole) == idx:
                    self.obj_tree.setCurrentItem(it)
                    break
        finally:
            self._updating = False

    def _refresh_transform(self, o):
        self._updating = True
        for s, v in zip(self.pos_spin, o.pos):
            s.setValue(float(v))
        e = o.euler
        for s, v in zip(self.rot_spin, e):
            s.setValue(v * 360.0 / 4096.0)
        self.p_brads.setText('%d, %d, %d' % e)
        self._updating = False

    # ------------------------------------------------- editable placement fields
    @staticmethod
    def _hex32(text):
        try:
            return int(str(text).strip(), 16) & 0xffffffff
        except (TypeError, ValueError):
            return None

    def _refresh_after_edit(self, o, resolve=False):
        lv = self.view.level
        o.dirty = True
        if resolve and lv and lv.resolver:
            o.model, o.how = lv.resolver.resolve(o.rec.w1, o.name, o.rec.is_ai)
            self.view.ensure_models()
        self.view.object_changed(o.idx)
        self._fill_objects()
        self._on_selected(o.idx)
        self._update_title()

    def _name_edited(self):
        if self._updating:
            return
        o, lv = self.view.sel_obj(), self.view.level
        if not o or not lv:
            return
        name = self.p_edit_name.text().strip()
        if not name:
            self.p_edit_name.setText(o.name)
            return
        if name == o.name:
            return
        if lv.chr is None or not (0 <= o.rec.h1 < len(lv.chr.strings)):
            QMessageBox.warning(self, 'Name', 'This record has no valid CodeStrings.CHR slot.')
            self.p_edit_name.setText(o.name)
            return
        lv.chr.strings[o.rec.h1] = name
        o.name = name
        o.rec.w0 = lpmod.java31(name)
        lv.chr_dirty = True
        self._refresh_after_edit(o, resolve=True)

    def _h1_edited(self):
        if self._updating:
            return
        o, lv = self.view.sel_obj(), self.view.level
        if not o or not lv or not lv.chr:
            return
        idx = self.p_h1.value()
        if idx == o.rec.h1:
            return
        if not (0 <= idx < len(lv.chr.strings)):
            QMessageBox.warning(self, 'Name index', 'No CodeStrings.CHR string at slot %d.' % idx)
            self.p_h1.setValue(o.rec.h1)
            return
        o.rec.h1 = idx
        o.name = lv.chr.strings[idx]
        o.rec.w0 = lpmod.java31(o.name)
        self._refresh_after_edit(o, resolve=True)

    def _w0_edited(self):
        if self._updating:
            return
        o = self.view.sel_obj()
        if not o:
            return
        v = self._hex32(self.p_w0.text())
        if v is None:
            self.p_w0.setText('%08X' % o.rec.w0)
            return
        o.rec.w0 = v
        if v != lpmod.java31(o.name):
            self.sb.showMessage('w0 does not match java31(instance name) - edit the name to keep them in sync', 5000)
        self._refresh_after_edit(o)

    def _w1_edited(self):
        if self._updating:
            return
        o, lv = self.view.sel_obj(), self.view.level
        if not o:
            return
        v = self._hex32(self.p_w1.text())
        if v is None:
            self.p_w1.setText('%08X' % o.rec.w1)
            return
        o.rec.w1 = v
        self.p_template.setText((lv.template_names if lv else {}).get(v, '-'))
        self._refresh_after_edit(o, resolve=True)

    def _sent_edited(self):
        if self._updating:
            return
        o = self.view.sel_obj()
        if not o:
            return
        v = self._hex32(self.p_sent.text())
        if v is None:
            self.p_sent.setText('%08X' % o.rec.sent)
            return
        o.rec.sent = v
        self._refresh_after_edit(o)

    def _path_edited(self):
        if self._updating:
            return
        o = self.view.sel_obj()
        data = self.p_path.currentData()
        if not o or data is None:
            return
        o.rec.sent = int(data) & 0xffffffff
        self.p_sent.setText('%08X' % o.rec.sent)
        o.dirty = True
        self.view.object_changed(o.idx)
        self._update_title()
        self.sb.showMessage('sent = %08X - this object will follow that path in the game' % o.rec.sent, 5000)

    def _typ_edited(self):
        if self._updating:
            return
        o = self.view.sel_obj()
        if o:
            o.rec.typ = self.p_typ.value()
            self._refresh_after_edit(o)

    def _kind_edited(self):
        if self._updating:
            return
        o = self.view.sel_obj()
        if not o:
            return
        flags = (0, 2, 8)[self.p_kind.currentIndex()]
        r = o.rec
        r.flags = flags
        r.size = 0x44 if flags == 2 else 0x2C
        if flags == 2:
            if not r.extra6 or len(r.extra6) != 24:
                r.extra6 = b'\x00' * 24
        else:
            r.extra6 = None
        o.kind = 'trigger' if flags == 2 else ('ai' if flags == 8 else 'static')
        self._refresh_after_edit(o, resolve=True)

    def _box_edited(self, i):
        if self._updating:
            return
        o = self.view.sel_obj()
        if not o or not o.rec.is_trigger or not o.rec.extra6:
            return
        vals = list(struct.unpack('<6i', o.rec.extra6))
        vals[i] = int(self.p_box[i].value())
        o.rec.extra6 = struct.pack('<6i', *vals)
        lo, hi = o.trigger_box()
        self.p_box_world.setText('(%s) .. (%s)' % (
            ', '.join('%.2f' % v for v in lo), ', '.join('%.2f' % v for v in hi)))
        self._refresh_after_edit(o)

    def _brads_edited(self):
        if self._updating:
            return
        o = self.view.sel_obj()
        if not o:
            return
        parts = [p for p in self.p_brads.text().replace(',', ' ').split() if p]
        try:
            vals = [int(p) for p in parts]
            if len(vals) != 3:
                raise ValueError
        except ValueError:
            self.p_brads.setText('%d, %d, %d' % o.euler)
            return
        vals = [max(-32768, min(32767, v)) for v in vals]
        o.rec.tail6 = struct.pack('<3h', *vals)
        for s, v in zip(self.rot_spin, vals):
            s.blockSignals(True)
            s.setValue(v * 360.0 / 4096.0)
            s.blockSignals(False)
        self._refresh_after_edit(o)

    def _visible_toggled(self, on):
        if self._updating:
            return
        o = self.view.sel_obj()
        if not o:
            return
        o.visible = bool(on)
        self.obj_tree.blockSignals(True)
        for i in range(self.obj_tree.topLevelItemCount()):
            it = self.obj_tree.topLevelItem(i)
            if it.data(0, Qt.UserRole) == o.idx:
                it.setCheckState(0, Qt.Checked if o.visible else Qt.Unchecked)
                break
        self.obj_tree.blockSignals(False)
        self.view.markers_dirty = True
        self.view.update()

    def _on_edited(self, idx):
        o = self.view.level.objects[idx]
        self._refresh_transform(o)
        self._update_title()

    def _push_undo(self, idx):
        import time
        o = self.view.level.objects[idx]
        now = time.time()
        if self._last_undo[0] == idx and now - self._last_undo[1] < 0.8:
            self._last_undo = (idx, now)
            return
        self.undo.append((idx, o.pos.copy(), tuple(o.euler)))
        self.undo = self.undo[-200:]
        self._last_undo = (idx, now)

    def _pos_edited(self):
        if self._updating:
            return
        o = self.view.sel_obj()
        if o is None:
            return
        self._push_undo(o.idx)
        o.set_pos([s.value() for s in self.pos_spin])
        self.view.object_changed(o.idx)
        self._update_title()

    def _rot_edited(self):
        if self._updating:
            return
        o = self.view.sel_obj()
        if o is None:
            return
        self._push_undo(o.idx)
        o.set_euler([s.value() * 4096.0 / 360.0 for s in self.rot_spin])
        self.p_brads.setText('%d, %d, %d' % o.euler)
        self.view.object_changed(o.idx)
        self._update_title()

    def do_undo(self):
        if not self.undo:
            return
        idx, pos, eul = self.undo.pop()
        o = self.view.level.objects[idx]
        o.set_pos(pos)
        o.rec.tail6 = __import__('struct').pack('<3h', *eul)
        self.view.object_changed(idx)
        if self.view.selected == idx:
            self._refresh_transform(o)
        self._update_title()

    def _assign_model(self, how):
        o = self.view.sel_obj()
        lv = self.view.level
        stem = self.model_combo.currentText().strip().lower()
        if o is None or not stem or stem not in lv.resolver.index:
            QMessageBox.information(self, 'Model', 'Pick a model name from the list first.')
            return
        if how == 'name':
            lv.resolver.by_name[o.name.lower()] = stem
        else:
            lv.resolver.by_w1['%08X' % o.rec.w1] = stem
        lv.resolver.save_overrides()
        for ob in lv.objects:
            ob.model, ob.how = lv.resolver.resolve(ob.rec.w1, ob.name, ob.rec.is_ai)
        self.view.ensure_models()
        self.view.object_changed()
        self._fill_objects()
        self._on_selected(o.idx)

    def _clear_override(self):
        o = self.view.sel_obj()
        lv = self.view.level
        if o is None:
            return
        lv.resolver.by_name.pop(o.name.lower(), None)
        lv.resolver.by_w1.pop('%08X' % o.rec.w1, None)
        lv.resolver.save_overrides()
        for ob in lv.objects:
            ob.model, ob.how = lv.resolver.resolve(ob.rec.w1, ob.name, ob.rec.is_ai)
        self.view.object_changed()
        self._fill_objects()
        self._on_selected(o.idx)

    @staticmethod
    def _hint_number(o):
        if not o:
            return None
        m = re.match(r'STR_HINT(\d+)$', o.name, re.I)
        return int(m.group(1)) if m else None

    def _hint_warn(self):
        words = ht.too_long_words(self.p_hint.toPlainText()) if hasattr(self, 'p_hint') else []
        if words:
            self.p_hint_warn.setText('Warning: %d word(s) may be wider than one game line '
                                     '(e.g. %r) and could crash the game.' % (len(words), words[0][0]))
        else:
            self.p_hint_warn.setText('')

    def _apply_hint(self):
        o = self.view.sel_obj()
        lv = self.view.level
        num = self._hint_number(o)
        if not o or num is None or not lv or not lv.crt_path:
            QMessageBox.information(self, 'Hint text', 'Select a Help Hint Panel (STR_HINT*) first.')
            return
        text = self.p_hint.toPlainText()
        long_words = ht.too_long_words(text)
        if long_words:
            shown = ', '.join('%r (~%s wide)' % (w, width) for w, width in long_words[:4])
            if len(long_words) > 4:
                shown += ', ...'
            r = QMessageBox.warning(
                self, 'Hint text too long',
                'These words have no spaces and may be wider than one line in the game, '
                'which can crash it:\n%s\n\nApply anyway?' % shown,
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if r != QMessageBox.Yes:
                return
        try:
            data, appended = ht.write_hint(open(lv.crt_path, 'rb').read(), num, text)
            lv.save_crt(data, lambda m: self.sb.showMessage(m, 8000))
        except Exception as e:
            QMessageBox.warning(self, 'Hint text', 'Could not write hint %d: %s' % (num, e))
            return
        if appended is None:
            msg = 'Hint %d saved in its original slot' % num
        else:
            msg = ('Hint %d: full text appended at %06X and the CRT pointer redirected to it '
                   '(original text left untouched)' % (num, appended))
        self.sb.showMessage(msg + ' - repack the ROM to test it', 10000)

    # ------------------------------------------------------------------ add / remove
    def _unused_h1(self):
        lv = self.view.level
        if not lv or not lv.chr or not lv.lp:
            return []
        used = lv.lp.h1_used()
        return [(i, lv.chr.strings[i]) for i in range(lv.chr.count) if i not in used]

    def add_object(self):
        self._object_dialog(None)

    def duplicate_object(self):
        o = self.view.sel_obj()
        if not o:
            QMessageBox.information(self, 'Duplicate', 'Select a placement first.')
            return
        self._object_dialog(o)

    def _object_dialog(self, src):
        lv = self.view.level
        if not lv or not lv.lp:
            return
        dlg = QDialog(self)
        dlg.setWindowTitle('Duplicate placement' if src else 'Add placement')
        form = QFormLayout(dlg)
        kind = QComboBox()
        kind.addItems(['Object', 'AI enemy', 'Trigger box'])
        kind.setCurrentIndex({0: 0, 8: 1, 2: 2}.get(src.rec.flags, 0) if src else 0)
        form.addRow('Kind', kind)
        tpl = QComboBox()
        form.addRow('Template', tpl)

        def refill_tpl():
            tpl.blockSignals(True)
            tpl.clear()
            tpl.addItem('(no template)', 0)
            k = kind.currentIndex()
            if k != 2:                         # triggers have no template
                want = 'ai' if k == 1 else 'object'
                for d in lv.template_details:
                    if d['kind'] == want:
                        tpl.addItem('%s  [%08X]' % (d['name'], d['w1']), d['w1'])
            if src:
                i = tpl.findData(src.rec.w1)
                if i >= 0:
                    tpl.setCurrentIndex(i)
                else:
                    tpl.addItem('current: %08X' % src.rec.w1, src.rec.w1)
                    tpl.setCurrentIndex(tpl.count() - 1)
            tpl.blockSignals(False)
        kind.currentIndexChanged.connect(refill_tpl)
        refill_tpl()

        name = QLineEdit((src.name + '_copy') if src else 'new_object')
        form.addRow('Instance name', name)
        unused = self._unused_h1()
        reuse = QCheckBox('Reuse an unused name slot')
        slot = QComboBox()
        slot.addItems(['%d: %s' % (h1, nm) for h1, nm in unused])
        form.addRow(reuse, slot)
        form.addRow(QLabel('Otherwise a new name is appended to CodeStrings.CHR.'))
        pos = [self._spin(-1e6, 1e6, 0.05, 3) for _ in range(3)]
        try:
            centre = self.view.cam.pivot()
        except Exception:
            centre = (0.0, 0.0, 0.0)
        start = src.pos if src else centre
        for s, v in zip(pos, start):
            s.setValue(float(v))
        for lbl, s in zip('XYZ', pos):
            form.addRow('Position ' + lbl, s)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        form.addRow(bb)
        bb.accepted.connect(dlg.accept)
        bb.rejected.connect(dlg.reject)
        if dlg.exec() != QDialog.Accepted:
            return

        flags = (0, 8, 2)[kind.currentIndex()]
        size = lpmod.TRIGGER_SIZE if flags == lpmod.REC_TRIGGER else lpmod.RECORD_SIZE
        w1 = 0 if flags == lpmod.REC_TRIGGER else (tpl.currentData() or 0)
        nm = name.text().strip().replace(' ', '_')
        if w1 == 0x3973BB0B:                    # Help Hint Panel: name encodes the text number
            used = set()
            for r in lv.lp.records():
                hname = lv.chr.strings[r.h1] if lv.chr and 0 <= r.h1 < len(lv.chr.strings) else ''
                m = re.match(r'STR_HINT(\d+)$', hname, re.I)
                if m:
                    used.add(int(m.group(1)))
            n = 1
            while n <= 19 and n in used:
                n += 1
            if n > 19:
                QMessageBox.warning(self, 'Add placement', 'All 19 hint text slots are in use.')
                return
            nm = 'STR_HINT%d' % n
        if reuse.isChecked() and unused:
            h1 = unused[slot.currentIndex()][0]
        else:
            if not nm:
                QMessageBox.warning(self, 'Add placement', 'Enter an instance name.')
                return
            if lv.chr is None:
                QMessageBox.warning(self, 'Add placement', 'No CodeStrings.CHR - cannot add a name.')
                return
            h1 = lv.chr.append([nm])[0]
            lv.chr_dirty = True
        if reuse.isChecked() and unused:
            if w1 == 0x3973BB0B:
                lv.chr.strings[h1] = nm         # write the hint name into the reused slot
                lv.chr_dirty = True
            else:
                nm = unused[slot.currentIndex()][1]
        w0 = lpmod.java31(nm)
        extra = (b'\x00' * 24)
        tail = b'\x00' * 6
        sent, typ = 0xffffffff, 0
        if src:
            extra = src.rec.extra6 or extra
            tail, sent, typ = src.rec.tail6, src.rec.sent, src.rec.typ
        rec = lpmod.LPRecord(flags, size, w0, w1, [0, 0, 0], tail, h1, sent, typ,
                             extra if flags == lpmod.REC_TRIGGER else None)
        rec.set_position(*[s.value() for s in pos])
        if flags == lpmod.REC_TRIGGER and not src:
            rec.set_box(1.0, 1.0, 3.0)
        lv.lp.add_record(rec)
        lv.lp_dirty = True
        lv.rebuild_objects()
        idx = next((i for i, o in enumerate(lv.objects) if o.rec is rec), -1)
        self.view.object_changed()
        self._fill_objects()
        self.view.select(idx)
        self._on_selected(idx)
        self._update_title()

    def remove_object(self):
        o = self.view.sel_obj()
        lv = self.view.level
        if not o or not lv or not lv.lp:
            QMessageBox.information(self, 'Remove', 'Select a placement first.')
            return
        if QMessageBox.question(self, 'Remove placement',
                                'Delete %s (h1 %d) from Objects.LP?' % (o.name, o.rec.h1)) != QMessageBox.Yes:
            return
        lv.lp.remove_record(o.rec)
        lv.lp_dirty = True
        lv.rebuild_objects()
        self.view.object_changed()
        self._fill_objects()
        self._fill_paths()
        self.view.select(-1)
        self._on_selected(-1)
        self._update_title()

    def add_path(self):
        lv = self.view.level
        if not lv or not lv.lp:
            return
        hashes = [p.hash for p in lv.lp.paths()]
        new_hash = (max(hashes) + 1) if hashes else 0x1000
        lv.lp.add_path(lpmod.LPPath(new_hash, b'\x00' * 36, [], []))
        lv.lp_dirty = True
        lv.rebuild_paths()
        self._fill_paths()
        self.path_sel = len(lv.lp.paths()) - 1
        self.path_tree.setCurrentItem(self.path_tree.topLevelItem(self.path_sel))
        self.view.markers_dirty = True
        self.view.update()
        self._update_title()
        self.sb.showMessage('Added empty path with hash %08X' % new_hash, 5000)

    def remove_path(self):
        lv = self.view.level
        if not lv or not lv.lp or self.path_sel is None:
            QMessageBox.information(self, 'Remove path', 'Select a path in the Paths tab first.')
            return
        paths = lv.lp.paths()
        if not (0 <= self.path_sel < len(paths)):
            return
        path = paths[self.path_sel]
        if QMessageBox.question(self, 'Remove path',
                                'Delete path %d (hash %08X, %d nodes, %d edges)?' % (
                                    self.path_sel, path.hash, path.node_count, path.edge_count)) != QMessageBox.Yes:
            return
        lv.lp.remove_path(path)
        for o in lv.objects:                       # clear references to the deleted path
            if o.rec.sent == path.hash:
                o.rec.sent = 0xffffffff
                o.dirty = True
        lv.lp_dirty = True
        lv.rebuild_paths()
        self.path_sel = None
        self._fill_paths()
        self._path_combo_items()
        self.view.markers_dirty = True
        self.view.update()
        self._update_title()

    # ------------------------------------------------------------------ misc
    def save(self):
        lv = self.view.level
        if not lv or not lv.lp:
            return
        try:
            saved_chr = bool(lv.chr_dirty)
            lv.save_lp(lambda m: self.sb.showMessage(m, 8000))
            if saved_chr:
                lv.save_chr(lambda m: self.sb.showMessage(m, 8000))
            self.sb.showMessage('Saved Objects.LP%s - press the reload button on Pandora\'s .lp tab, then Repack ROM.' % (
                ' and CodeStrings.CHR' if saved_chr else ''), 10000)
        except Exception as e:
            QMessageBox.critical(self, 'Save failed', str(e))
        self._update_title()

    def _status(self):
        c = self.view.cam
        self.pos_label.setText('cam %.1f, %.1f, %.1f   %s   %.0f fps   %d tris   %s' % (
            c.pos[0], c.pos[1], c.pos[2], 'ortho' if c.is_ortho else 'persp %d\u00b0' % c.fov,
            self.view.fps, self.view.tri_drawn, self.view.tool))

    def closeEvent(self, e):
        lv = self.view.level
        if lv and (lv.lp_dirty or any(o.dirty for o in lv.objects)):
            r = QMessageBox.question(self, 'Unsaved changes', 'Save the edited placements first?',
                                     QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel)
            if r == QMessageBox.Cancel:
                e.ignore()
                return
            if r == QMessageBox.Save:
                self.save()
        e.accept()
