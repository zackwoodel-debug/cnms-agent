# -*- coding: utf-8 -*-
"""
qt_shim -- a minimal, tkinter-friendly stand-in for PyQt5.

The MultiMULES tkinter GUI reuses the existing ``imes_libs`` instrument
modules *unchanged*.  Those modules were written against PyQt5: they call
``.value()``, ``.isChecked()``, ``.setText()`` ... on widgets handed to them
inside settings dictionaries, they import ``QtWidgets`` / ``QtCore``
directly (QTableWidgetItem, QFileDialog, QSettings, Q_ARG/invokeMethod) and
they perform ``isinstance(obj, QComboBox)``-style checks when exporting
settings.

This module provides *model* classes that expose the same API surface the
instrument modules use, backed by plain Python state (thread safe under the
GIL) plus a UI event queue.  Instrument worker threads may freely call any
setter; the visible tkinter widgets are refreshed on the main thread when
the application drains the queue each main-loop tick.

Call :func:`install` **before** importing any ``imes_libs`` module.  It
registers fake ``PyQt5`` / ``PyQt5.QtWidgets`` / ``PyQt5.QtCore`` /
``PyQt5.QtGui`` modules in ``sys.modules`` so every ``from PyQt5 import
QtWidgets`` inside imes_libs resolves to this shim -- no PyQt5 installation
is required (and any installed PyQt5 is deliberately shadowed so that the
isinstance checks match the shim classes actually used by the GUI).
"""

import sys
import queue
import types
import threading
import configparser

# ---------------------------------------------------------------------------
# UI event queue: worker threads post callables; the tkinter main loop drains
# ---------------------------------------------------------------------------

_UI_QUEUE = queue.Queue()
_MAIN_THREAD = threading.main_thread()


def post(fn):
    """Queue *fn* to run on the GUI thread (or run now if already on it)."""
    if threading.current_thread() is _MAIN_THREAD:
        fn()
    else:
        _UI_QUEUE.put(fn)


def process_ui_queue(max_events=500):
    """Drain queued UI updates.  Call from the tkinter main loop."""
    for _ in range(max_events):
        try:
            fn = _UI_QUEUE.get_nowait()
        except queue.Empty:
            return
        try:
            fn()
        except Exception as exc:                        # never kill the loop
            print('qt_shim UI-queue error: %r' % (exc,))


# ---------------------------------------------------------------------------
# base model
# ---------------------------------------------------------------------------

class _Widget(object):
    """Base class for all shim widgets (models).

    A model owns the value; zero or more tkinter *views* may be attached
    (see tk_views.py).  Views register a refresh callback via
    :meth:`_add_view`; models notify views through the UI queue so that
    setters are safe from any thread.
    """

    def __init__(self, name=''):
        self._name = name
        self._enabled = True
        self._views = []          # callables: refresh(view state from model)
        self._callbacks = []      # user callbacks fired on value change

    # -- Qt API -------------------------------------------------------------
    def objectName(self):
        return self._name

    def setObjectName(self, name):
        self._name = name

    def setEnabled(self, state):
        self._enabled = bool(state)
        post(self._refresh)

    def isEnabled(self):
        return self._enabled

    # -- shim plumbing -------------------------------------------------------
    def _add_view(self, refresh_cb):
        self._views.append(refresh_cb)
        refresh_cb()                                    # initial sync

    def _drop_view(self, refresh_cb):
        try:
            self._views.remove(refresh_cb)
        except ValueError:
            pass

    def _refresh(self):
        for cb in list(self._views):
            try:
                cb()
            except Exception:
                self._views.remove(cb)                  # dead view -> drop

    def connect_changed(self, fn):
        """Register *fn* to run (on the GUI thread) whenever the value
        changes -- shim equivalent of Qt's stateChanged/valueChanged."""
        self._callbacks.append(fn)

    def _fire(self):
        for fn in list(self._callbacks):
            try:
                fn()
            except Exception as exc:
                print('qt_shim callback error in %s: %r' % (self._name, exc))


# ---------------------------------------------------------------------------
# concrete widgets
# ---------------------------------------------------------------------------

class QCheckBox(_Widget):
    def __init__(self, checked=False, name=''):
        super().__init__(name)
        self._checked = bool(checked)

    def isChecked(self):
        return self._checked

    def checkState(self):
        return 2 if self._checked else 0                # Qt.Checked / Unchecked

    def setChecked(self, state):
        state = bool(state)
        if state == self._checked:
            return
        self._checked = state

        def _apply():
            self._refresh()
            self._fire()                                # Qt fires on setChecked
        post(_apply)

    # called by the view when the user toggles the box (GUI thread)
    def _user_set(self, state):
        state = bool(state)
        if state == self._checked:
            return
        self._checked = state
        self._fire()


class QRadioButton(QCheckBox):
    pass


class QLineEdit(_Widget):
    def __init__(self, text='', name=''):
        super().__init__(name)
        self._text = str(text)

    def text(self):
        return self._text

    def setText(self, text):
        self._text = str(text)
        post(self._refresh)

    def _user_set(self, text):
        self._text = str(text)
        self._fire()


class QLabel(_Widget):
    def __init__(self, text='', name=''):
        super().__init__(name)
        self._text = str(text)

    def text(self):
        return self._text

    def setText(self, text):
        self._text = str(text)
        post(self._refresh)


class QSpinBox(_Widget):
    _cast = int

    def __init__(self, value=0, minimum=0, maximum=10**9, step=1, name=''):
        super().__init__(name)
        self._min, self._max, self._step = minimum, maximum, step
        self._value = self._cast(value)

    def value(self):
        return self._value

    def setValue(self, value):
        try:
            value = self._cast(value)
        except (TypeError, ValueError):
            return
        self._value = min(max(value, self._min), self._max)
        post(self._refresh)

    def setMinimum(self, v):
        self._min = self._cast(v)

    def setMaximum(self, v):
        self._max = self._cast(v)

    def minimum(self):
        return self._min

    def maximum(self):
        return self._max

    def _user_set(self, value):
        try:
            value = self._cast(value)
        except (TypeError, ValueError):
            return
        self._value = min(max(value, self._min), self._max)
        self._fire()


class QDoubleSpinBox(QSpinBox):
    _cast = float


class QSlider(QSpinBox):
    pass


class QPushButton(_Widget):
    """Only setEnabled matters to imes_libs; clicks are wired in the view."""
    def __init__(self, text='', name=''):
        super().__init__(name)
        self._text = str(text)

    def text(self):
        return self._text


class QComboBox(_Widget):
    def __init__(self, items=None, index=0, name=''):
        super().__init__(name)
        self._items = list(items or [])
        self._index = index if self._items else -1

    def addItems(self, items):
        self._items.extend(str(i) for i in items)
        if self._index < 0 and self._items:
            self._index = 0
        post(self._refresh)

    def insertItems(self, pos, items):
        for i, it in enumerate(items):
            self._items.insert(pos + i, str(it))
        post(self._refresh)

    def count(self):
        return len(self._items)

    def itemText(self, i):
        try:
            return self._items[i]
        except IndexError:
            return ''

    def findText(self, text):
        try:
            return self._items.index(str(text))
        except ValueError:
            return -1

    def currentIndex(self):
        return self._index

    def currentText(self):
        return self.itemText(self._index)

    def setCurrentIndex(self, i):
        if 0 <= i < len(self._items):
            self._index = i
            post(self._refresh)

    def _user_set(self, text):
        i = self.findText(text)
        if i >= 0:
            self._index = i
            self._fire()


class QTextBrowser(_Widget):
    """Output/log box.  imes_libs uses .append() and .moveCursor()."""

    MAX_LINES = 3000

    def __init__(self, name=''):
        super().__init__(name)
        self._lines = []
        self._sinks = []          # callables(text_line) -> append to a view

    def append(self, text):
        text = str(text)
        self._lines.append(text)
        if len(self._lines) > self.MAX_LINES:
            del self._lines[: len(self._lines) - self.MAX_LINES]

        def _emit():
            for sink in list(self._sinks):
                try:
                    sink(text)
                except Exception:
                    self._sinks.remove(sink)
        post(_emit)

    def moveCursor(self, *_a, **_k):                    # views autoscroll
        pass

    def toPlainText(self):
        return '\n'.join(self._lines)

    def _add_sink(self, sink):
        self._sinks.append(sink)
        for line in self._lines:                        # replay history
            sink(line)

    def _drop_sink(self, sink):
        try:
            self._sinks.remove(sink)
        except ValueError:
            pass


class QTableWidgetItem(object):
    def __init__(self, text=''):
        self._text = str(text)
        self._table = None                              # (table, r, c)

    def text(self):
        return self._text

    def setText(self, text):
        self._text = str(text)
        if self._table is not None:
            table, r, c = self._table
            table._notify_cell(r, c)


class QTableWidget(_Widget):
    """Fixed-size editable table, mirroring the Qt Designer tables the
    imes_libs sequence code expects (item() returns None for untouched
    cells, exactly like Qt)."""

    def __init__(self, rows, cols, headers=None, name=''):
        super().__init__(name)
        self._rows, self._cols = rows, cols
        self._headers = list(headers or [''] * cols)
        # Qt Designer tables in IMES shipped with every cell holding a
        # '0' item ('0' in the time column marks an unused row); the
        # sequence code relies on item(r, c) never being None.
        self._items = [[None] * cols for _ in range(rows)]
        self._cell_views = {}     # (r, c) -> refresh callable
        for r in range(rows):
            for c in range(cols):
                self._link(r, c, QTableWidgetItem('0'))

    def _link(self, r, c, item):
        self._items[r][c] = item
        if item is not None:
            item._table = (self, r, c)

    def _notify_cell(self, r, c):
        def _apply():
            cb = self._cell_views.get((r, c))
            if cb:
                cb()
        post(_apply)

    def rowCount(self):
        return self._rows

    def columnCount(self):
        return self._cols

    def item(self, r, c):
        try:
            return self._items[r][c]
        except IndexError:
            return None

    def setItem(self, r, c, item):
        if not (0 <= r < self._rows and 0 <= c < self._cols):
            return
        self._link(r, c, item)
        self._notify_cell(r, c)

    def clearContents(self):
        for r in range(self._rows):
            for c in range(self._cols):
                self.setItem(r, c, QTableWidgetItem('0'))

    # view plumbing -----------------------------------------------------
    def _bind_cell(self, r, c, refresh_cb):
        self._cell_views[(r, c)] = refresh_cb
        refresh_cb()

    def _user_set_cell(self, r, c, text):
        text = str(text).strip() or '0'                 # blank == unused row
        if self._items[r][c] is None:
            self._link(r, c, QTableWidgetItem(text))
        else:
            self._items[r][c]._text = text
        self._fire()


# ---------------------------------------------------------------------------
# dialogs / application / settings
# ---------------------------------------------------------------------------

class QFileDialog(object):
    """Static wrappers routing Qt-style calls to tkinter's file dialogs."""

    @staticmethod
    def _filetypes(filt):
        filt = str(filt or '')
        if '.csv' in filt:
            return [('CSV files', '*.csv'), ('All files', '*')]
        if '.ini' in filt:
            return [('INI files', '*.ini'), ('All files', '*')]
        return [('All files', '*')]

    @staticmethod
    def getOpenFileName(parent=None, caption='', filt='', **_k):
        from tkinter import filedialog
        path = filedialog.askopenfilename(
            title=caption or 'Open file',
            filetypes=QFileDialog._filetypes(filt))
        return (path or '', '')

    @staticmethod
    def getSaveFileName(parent=None, caption='', filt='', **_k):
        from tkinter import filedialog
        ft = QFileDialog._filetypes(filt)
        ext = ft[0][1].lstrip('*') if ft[0][1] != '*' else ''
        path = filedialog.asksaveasfilename(
            title=caption or 'Save file', defaultextension=ext,
            filetypes=ft)
        return (path or '', '')

    @staticmethod
    def getExistingDirectory(parent=None, caption='', **_k):
        from tkinter import filedialog
        return filedialog.askdirectory(title=caption or 'Select folder') or ''


class QMessageBox(object):
    @staticmethod
    def information(parent, title, text, *a, **k):
        from tkinter import messagebox
        messagebox.showinfo(title, text)

    @staticmethod
    def warning(parent, title, text, *a, **k):
        from tkinter import messagebox
        messagebox.showwarning(title, text)

    critical = warning


class QApplication(object):
    _instance = None

    def __init__(self, *a, **k):
        QApplication._instance = self

    @staticmethod
    def instance():
        return QApplication._instance

    @staticmethod
    def processEvents(*a, **k):
        pass


class QSettings(object):
    """configparser-backed .ini settings with the Qt API imes_libs uses."""

    IniFormat = 0

    def __init__(self, path, fmt=None):
        self._path = str(path)
        self._cp = configparser.ConfigParser()
        try:
            self._cp.read(self._path)
        except Exception:
            pass
        if not self._cp.has_section('General'):
            self._cp.add_section('General')

    def setValue(self, key, value):
        self._cp.set('General', str(key), str(value))
        self.sync()

    def value(self, key, default=None):
        if self._cp.has_option('General', str(key)):
            return self._cp.get('General', str(key))
        return default

    def sync(self):
        try:
            with open(self._path, 'w') as fh:
                self._cp.write(fh)
        except Exception as exc:
            print('QSettings write failed: %r' % (exc,))


# ---------------------------------------------------------------------------
# QtCore / QtGui odds and ends used by imes_libs
# ---------------------------------------------------------------------------

class QObject(object):
    """Placeholder base class.  Shim widgets deliberately do NOT inherit
    from it: nanovna/woollam's _gui_call() checks isinstance(w, QObject)
    to decide whether to queue via Qt -- with the shim it falls through to
    a direct call, and the shim setters are already thread safe."""


class _Qt(object):
    QueuedConnection = 0
    DirectConnection = 1
    Checked = 2
    Unchecked = 0
    lightGray = 'lightgray'


def Q_ARG(_type, value):
    return value


class QMetaObject(object):
    @staticmethod
    def invokeMethod(widget, method, _conn=None, *args):
        post(lambda: getattr(widget, method)(*args))


class QCoreApplication(object):
    @staticmethod
    def processEvents(*a, **k):
        pass


class QTimer(object):
    """Only .start(ms)/.stop() are used (ops.main_loop_update re-arms the
    timer each tick).  The tkinter app reads .interval to schedule after()."""

    def __init__(self, *a, **k):
        self.interval = 1000
        self._cb = None

    def start(self, ms=None):
        if ms is not None:
            try:
                self.interval = max(50, int(ms))
            except (TypeError, ValueError):
                pass

    def stop(self):
        pass

    class timeout(object):                              # .timeout.connect(...)
        @staticmethod
        def connect(fn):
            pass


class QTextCursor(object):
    End = 'end'
    Start = 'start'


class QColor(object):
    def __init__(self, *a, **k):
        pass


class QPen(object):
    def __init__(self, *a, **k):
        pass

    def setWidth(self, *a):
        pass


class QIcon(object):
    def __init__(self, *a, **k):
        pass


# ---------------------------------------------------------------------------
# module installation
# ---------------------------------------------------------------------------

def install():
    """Register the fake PyQt5 package in sys.modules.  Must run before any
    ``imes_libs`` import.  Existing PyQt5 imports are shadowed on purpose."""

    pyqt5 = types.ModuleType('PyQt5')
    qtw = types.ModuleType('PyQt5.QtWidgets')
    qtc = types.ModuleType('PyQt5.QtCore')
    qtg = types.ModuleType('PyQt5.QtGui')

    for cls in (QCheckBox, QRadioButton, QLineEdit, QLabel, QSpinBox,
                QDoubleSpinBox, QSlider, QComboBox, QPushButton,
                QTextBrowser, QTableWidget, QTableWidgetItem, QFileDialog,
                QMessageBox, QApplication):
        setattr(qtw, cls.__name__, cls)
    qtw.QWidget = _Widget
    qtw.QMainWindow = object

    qtc.QObject = QObject
    qtc.Qt = _Qt
    qtc.Q_ARG = Q_ARG
    qtc.QMetaObject = QMetaObject
    qtc.QCoreApplication = QCoreApplication
    qtc.QTimer = QTimer
    qtc.QSettings = QSettings
    qtc.pyqtSignal = lambda *a, **k: None

    qtg.QTextCursor = QTextCursor
    qtg.QColor = QColor
    qtg.QPen = QPen
    qtg.QIcon = QIcon

    pyqt5.QtWidgets = qtw
    pyqt5.QtCore = qtc
    pyqt5.QtGui = qtg

    sys.modules['PyQt5'] = pyqt5
    sys.modules['PyQt5.QtWidgets'] = qtw
    sys.modules['PyQt5.QtCore'] = qtc
    sys.modules['PyQt5.QtGui'] = qtg
    return pyqt5
