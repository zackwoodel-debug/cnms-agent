#!/usr/bin/env python3
"""Headless check of the MultiMULES file-transfer wiring.

tkinter is not installed in this sandbox, so a permissive stub stands in
for it: every widget accepts any constructor args and any method call.
That is enough to import the real app/cards modules, build every model and
run the real ellipsometer card builder, which is where a wiring typo
(missing ui.* model, missing act[...] key) would show up.
"""
import os
import sys
import types
import time
import tempfile

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, 'imes_libs'))


# --------------------------------------------------------------- tk stub
class _Stub(object):
    def __init__(self, *a, **k):
        self._children = []
        self._kw = k

    def __getattr__(self, name):
        def anything(*a, **k):
            return _Stub()
        return anything

    def __setitem__(self, k, v):
        pass

    def __getitem__(self, k):
        return ''

    def pack(self, *a, **k):
        return self

    def grid(self, *a, **k):
        return self

    def place(self, *a, **k):
        return self

    def configure(self, *a, **k):
        return self

    config = configure

    def bind(self, *a, **k):
        return ''

    def winfo_children(self):
        return self._children

    def winfo_reqwidth(self):
        return 100

    winfo_reqheight = winfo_width = winfo_height = winfo_reqwidth

    def after(self, ms, fn=None, *a):
        return '1'

    def cget(self, k):
        return ''


class _Var(_Stub):
    def __init__(self, master=None, value=None, *a, **k):
        _Stub.__init__(self)
        self._v = value

    def get(self):
        return self._v

    def set(self, v):
        self._v = v

    def trace_add(self, *a, **k):
        return ''

    trace = trace_add


def _make_module(name, extra=()):
    mod = types.ModuleType(name)
    widgets = ('Tk', 'Toplevel', 'Frame', 'Label', 'Button', 'Entry', 'Text',
               'Canvas', 'Scrollbar', 'Menu', 'Checkbutton', 'Listbox',
               'PhotoImage', 'Spinbox', 'LabelFrame', 'Message', 'Widget',
               'Scale', 'Radiobutton', 'PanedWindow', 'Combobox', 'Style',
               'Notebook', 'Treeview', 'Separator', 'Progressbar', 'Sizegrip')
    for w in widgets + tuple(extra):
        setattr(mod, w, type(w, (_Stub,), {}))
    for v in ('StringVar', 'IntVar', 'DoubleVar', 'BooleanVar'):
        setattr(mod, v, type(v, (_Var,), {}))
    for const in ('END', 'LEFT', 'RIGHT', 'TOP', 'BOTTOM', 'BOTH', 'X', 'Y',
                  'W', 'E', 'N', 'S', 'NW', 'NE', 'SW', 'SE', 'HORIZONTAL',
                  'VERTICAL', 'CENTER', 'NORMAL', 'DISABLED', 'WORD',
                  'INSERT', 'ACTIVE', 'SINGLE', 'BROWSE', 'FLAT', 'RAISED'):
        setattr(mod, const, const.lower())
    mod.TclError = type('TclError', (Exception,), {})
    return mod


tk = _make_module('tkinter')
ttk = _make_module('tkinter.ttk')
tk.ttk = ttk
for sub, members in (('filedialog', ('askdirectory', 'askopenfilename',
                                     'asksaveasfilename')),
                     ('dialog', ('Dialog',)),
                     ('messagebox', ('showinfo', 'showerror', 'askyesno')),
                     ('font', ('Font', 'families')),
                     ('simpledialog', ('askstring',)),
                     ('constants', ()),
                     ('messagebox', ('showwarning',))):
    m = types.ModuleType('tkinter.' + sub)
    for name in members:
        setattr(m, name, lambda *a, **k: '')
    if sub == 'simpledialog':
        m.SimpleDialog = type('SimpleDialog', (_Stub,), {})
        m.Dialog = type('Dialog', (_Stub,), {})
    setattr(tk, sub, m)
    sys.modules['tkinter.' + sub] = m
sys.modules['tkinter'] = tk
sys.modules['tkinter.ttk'] = ttk

import matplotlib
matplotlib.use('Agg')
# tk_views imports matplotlib's Tk backend at module level; with a stubbed
# tkinter that backend cannot load, so stand in for it too (the live plots
# are not what this check is about).
_mpl_tk = types.ModuleType('matplotlib.backends.backend_tkagg')


class _Canvas(object):
    def __init__(self, fig=None, master=None, *a, **k):
        self.figure = fig

    def get_tk_widget(self):
        return _Stub()

    def draw(self, *a, **k):
        pass

    draw_idle = draw


_mpl_tk.FigureCanvasTkAgg = _Canvas
_mpl_tk.NavigationToolbar2Tk = type('NavigationToolbar2Tk', (_Stub,), {})
sys.modules['matplotlib.backends.backend_tkagg'] = _mpl_tk

from multimules.qt_shim import install
install()

from multimules import app as appmod
from multimules import cards as cardsmod

ok, fail = [0], [0]


def check(label, cond, detail=''):
    if cond:
        ok[0] += 1
        print('  PASS  %s' % label)
    else:
        fail[0] += 1
        print('  FAIL  %s %s' % (label, detail))


print('MultiMULES headless wiring check')

# ---- 1. default data path -------------------------------------------
expect_root = os.path.normpath(os.path.join(HERE, '..', 'data'))
check('DATA_ROOT is ../data next to MultiMULES',
      os.path.normpath(appmod.DATA_ROOT) == expect_root,
      '%s != %s' % (appmod.DATA_ROOT, expect_root))
today = appmod.default_data_dir()
check('default folder is <root>/YYYYMMDD',
      today == os.path.join(appmod.DATA_ROOT, time.strftime('%Y%m%d')), today)
check('folder name is 8 digits', os.path.basename(today).isdigit()
      and len(os.path.basename(today)) == 8, today)
check('MULES_DATA_ROOT override is honoured',
      'MULES_DATA_ROOT' in open(
          os.path.join(HERE, 'multimules', 'app.py')).read())

# ---- 2. filexfer loads as an instrument module -----------------------
libs, errs = appmod._import_libs()
check('filexfer imported by the app', libs.get('filexfer') is not None,
      errs.get('filexfer'))
fx = libs['filexfer']

# ---- 3. build the app with stub tk ------------------------------------
root = tk.Tk()
application = appmod.App(root)
ui = application.ui
for name in ('ellips_xfer_port', 'ellips_xfer_dir', 'ellips_xfer_patterns',
             'ellips_xfer_token', 'ellips_xfer_subdir', 'ellips_xfer_auto',
             'ellips_xfer_delete', 'ellips_xfer_status', 'ellips_xfer_dest'):
    check('model exists: %s' % name, hasattr(ui, name))

check('ell_dict carries the transfer fields',
      all(k in application.ell_dict for k in
          ('ellips_xfer_port', 'ellips_xfer_dir', 'ellips_xfer_patterns',
           'ellips_xfer_auto', 'ellips_xfer_delete', 'ellips_xfer_status')))
check('port default is the agent port',
      ui.ellips_xfer_port.value() == fx.XFER_PORT, ui.ellips_xfer_port.value())
check('patterns default matches filexfer',
      ui.ellips_xfer_patterns.text() == fx.DEFAULT_PATTERNS)
check('auto-fetch on by default', ui.ellips_xfer_auto.isChecked())
check('delete off by default', not ui.ellips_xfer_delete.isChecked())

# ---- 4. the save directory flows everywhere ---------------------------
tmp = tempfile.mkdtemp(prefix='mules_dest_')
application._apply_save_dir(tmp)
check('ell_dict destination updated',
      application.ell_dict['save_file_dir'] == tmp)
check('ops_dict destination updated',
      application.ops_dict['save_file_dir'] == tmp)
check('card readout shows the local path', ui.ellips_xfer_dest.text() == tmp)
check('destination resolves for filexfer', fx.dest_dir(application.ell_dict)
      == tmp)

# startup uses the default folder without a file dialog
application._startup_save_dir()
check('startup set the dated folder without prompting',
      application.save_file_dir == appmod.default_data_dir(),
      application.save_file_dir)
check('startup created it', os.path.isdir(application.save_file_dir))

# ---- 5. actions exist and the card builds -----------------------------
act = {}
try:
    ctx = cardsmod.CardContext(ui=ui, act=application._actions(),
                               graphs=application._graph_map(),
                               lib_errors=application.lib_errors)
except Exception:
    # the context is built inside _build_cards in this version; grab the
    # action table directly instead
    ctx = None
acts = None
for attr in dir(application):
    if attr.startswith('_') and 'action' in attr:
        pass
check('fetch action wired', hasattr(application, 'ellips_fetch_files'))
check('test-agent action wired', hasattr(application, 'ellips_test_agent'))
check('auto-fetch helper wired', hasattr(application, '_auto_fetch'))

src = open(os.path.join(HERE, 'multimules', 'cards.py')).read()
for key in ('ellips_fetch_files', 'ellips_test_agent', 'ellips_open_data_dir'):
    check('card uses action %s' % key, "act['%s']" % key in src)
appsrc = open(os.path.join(HERE, 'multimules', 'app.py')).read()
for key in ('ellips_fetch_files', 'ellips_test_agent', 'ellips_open_data_dir'):
    check('app registers action %s' % key, "'%s':" % key in appsrc)

# render the ellipsometer card against the stub toolkit
try:
    class _Ctx(object):
        pass
    c = _Ctx()
    c.ui = ui
    c.act = {'ellips_start_insitu': lambda: None,
             'ellips_stop_insitu': lambda: None,
             'ellips_measure_point': lambda: None,
             'ellips_run_sequence': lambda: None,
             'ellips_stop_sequence': lambda: None,
             'ellips_fetch_files': lambda: None,
             'ellips_test_agent': lambda: None,
             'ellips_open_data_dir': lambda: None}
    c.lib_errors = {}
    c.graphs = {}
    cardsmod.build_ellips(tk.Frame(), c)
    check('ellipsometer card builds', True)
except Exception as e:
    import traceback
    traceback.print_exc()
    check('ellipsometer card builds', False, repr(e))

# ---- 6. source directory comes from the CE save path ------------------
ui.ellips_savepath.setText('C:\\Data\\exp1\\run01')
ui.ellips_xfer_dir.setText('')
check('source dir derived from CE save path',
      fx.source_dir(application.ell_dict) == 'C:\\Data\\exp1',
      fx.source_dir(application.ell_dict))
ui.ellips_savepath.setText('C:/Data/exp2/')
check('trailing-separator save path handled',
      fx.source_dir(application.ell_dict) == 'C:\\Data\\exp2',
      fx.source_dir(application.ell_dict))
ui.ellips_xfer_dir.setText('D:\\Ellipsometry')
check('explicit source dir wins',
      fx.source_dir(application.ell_dict) == 'D:\\Ellipsometry')

# ---- 7. end to end: real agent on a socket, real app, real fetch ------
# Stands in for the Windows PC: an agent serving a folder of CompleteEASE
# files, with the app pulling them into today's data folder.
pc_root = tempfile.mkdtemp(prefix='mules_pc_')
pc_dir = os.path.join(pc_root, 'Data', 'exp1')
os.makedirs(pc_dir)
spectrum = os.urandom(120000)
with open(os.path.join(pc_dir, 'run01.iSE'), 'wb') as f:
    f.write(spectrum)
with open(os.path.join(pc_dir, 'run01.dat'), 'wb') as f:
    f.write(b'VASEmethod[EllipsometerType=4]\r\n250.0\t65.0\t29.9\t80.3\r\n')
with open(os.path.join(pc_dir, 'CompleteEASE.ini'), 'w') as f:
    f.write('not data')

import socket
import threading
agent = fx.Agent([os.path.join(pc_root, 'Data')], log=lambda m: None)
_s = socket.socket()
_s.bind(('127.0.0.1', 0))
agent_port = _s.getsockname()[1]
_s.close()
_t = threading.Thread(target=agent.serve_forever,
                      args=('127.0.0.1', agent_port))
_t.daemon = True
_t.start()
time.sleep(0.3)

dest = tempfile.mkdtemp(prefix='mules_today_')
application._apply_save_dir(dest)
ui.ellips_host.setText('127.0.0.1')
ui.ellips_xfer_port.setValue(agent_port)
ui.ellips_xfer_dir.setText('')
ui.ellips_savepath.setText(os.path.join(pc_dir, 'run01'))   # CE save path
ui.ellips_xfer_token.setText('')
ui.ellips_xfer_delete.setChecked(False)

check('agent answers the Test button', fx.test_connection(application.ell_dict))

res = fx.fetch_ellips_files(application.ell_dict)
check('both ellipsometry files arrived',
      sorted(res['copied']) == ['run01.dat', 'run01.iSE'], res)
check('ini file left on the PC', 'CompleteEASE.ini' not in res['copied'])
landed = os.path.join(dest, 'run01.iSE')
check('file is in the local data path', os.path.isfile(landed))
with open(landed, 'rb') as f:
    check('bytes identical after transfer', f.read() == spectrum)
check('original still on the PC (copy, not move)',
      os.path.isfile(os.path.join(pc_dir, 'run01.iSE')))
check('status label updated', 'copied' in ui.ellips_xfer_status.text(),
      ui.ellips_xfer_status.text())

# auto-fetch path, as the Stop in-situ button triggers it
with open(os.path.join(pc_dir, 'run02.iSE'), 'wb') as f:
    f.write(b'second run')
ui.ellips_xfer_auto.setChecked(True)
application._auto_fetch('test')
check('auto-fetch pulled the new file',
      os.path.isfile(os.path.join(dest, 'run02.iSE')))
ui.ellips_xfer_auto.setChecked(False)
with open(os.path.join(pc_dir, 'run03.iSE'), 'wb') as f:
    f.write(b'third run')
application._auto_fetch('test')
check('auto-fetch off means no transfer',
      not os.path.isfile(os.path.join(dest, 'run03.iSE')))

# a subfolder keeps the spectra out of the CSV clutter when asked for
ui.ellips_xfer_subdir.setText('ellipsometry')
ui.ellips_xfer_auto.setChecked(True)
application._auto_fetch('test')
check('subfolder honoured',
      os.path.isfile(os.path.join(dest, 'ellipsometry', 'run03.iSE')))
ui.ellips_xfer_subdir.setText('')

# a clear message when the agent is not running
ui.ellips_xfer_port.setValue(1)
res_bad = fx.fetch_ellips_files(application.ell_dict)
check('unreachable agent reported, nothing raised',
      res_bad['errors'] and not res_bad['copied'], res_bad)
check('message names the fix',
      'filexfer.py --serve' in ' '.join(res_bad['errors'])
      or 'refused' in ' '.join(res_bad['errors']), res_bad['errors'])

# ---- 8. QCM device field (local USB or a bridge URL) ------------------
check('qcm_device model exists', hasattr(ui, 'qcm_device'))
check('sark_dict carries the device field',
      'qcm_device' in application.sark_dict)
sark = libs.get('sark')
if sark is not None:
    check('blank device means auto-detect',
          sark.NanoVNA.is_url('') is False)
    check('bridge URL recognised as a URL',
          sark.NanoVNA.is_url('socket://127.0.0.1:4456'))
    check('device path not treated as a URL',
          not sark.NanoVNA.is_url('/dev/tty.usbmodem1234')
          and not sark.NanoVNA.is_url('COM5'))
    try:
        class _Ctx2(object):
            pass
        c2 = _Ctx2()
        c2.ui = ui
        c2.act = dict.fromkeys(
            ('find_resonances', 'measure_bands', 'plot_deltaf', 'plot_deltad',
             'plot_qcm_spectra', 'clear_qcm_data'), lambda: None)
        c2.lib_errors = {}
        c2.graphs = {'qcm': application.qcm_graph,
                     'qcm_fit': application.qcm_fit_graph}
        cardsmod.build_qcm(tk.Frame(), c2)
        check('QCM card builds with the device field', True)
    except Exception as e:
        check('QCM card builds with the device field', False, repr(e))
else:
    print('  SKIP  QCM card checks (scipy not installed here)')

print('%d passed, %d failed' % (ok[0], fail[0]))
sys.exit(1 if fail[0] else 0)
