# -*- coding: utf-8 -*-
"""
tk_views -- tkinter *views* bound to qt_shim *models*, plus the MultiMULES
visual theme and an embedded matplotlib live plot with the same API as the
old pyqtgraph ``realtimeplot.MakeGraph``.

Every ``attach_*`` factory creates a tkinter widget inside *parent* that is
two-way synced with a shim model:

* model -> view: the model posts a refresh through the qt_shim UI queue,
  so instrument worker threads can call ``setText`` / ``setValue`` /
  ``setChecked`` safely;
* view -> model: user edits write straight into the model and fire its
  change callbacks (the shim equivalent of Qt signals).

Views may be destroyed at any time (cards are removable); models persist
for the life of the application, so instrument modules keep a valid handle
no matter how the layout is rearranged.
"""

import tkinter as tk
from tkinter import ttk

import matplotlib
matplotlib.use('TkAgg')                                  # before pyplot
from matplotlib.figure import Figure
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg

# ---------------------------------------------------------------------------
# theme
# ---------------------------------------------------------------------------

PALETTE = {
    'bg':        '#eef0f3',   # app background
    'rail':      '#22262e',   # left rail (dark, ModalFit style)
    'rail_fg':   '#e8eaee',
    'rail_dim':  '#9aa1ad',
    'card':      '#ffffff',
    'card_edge': '#d4d8de',
    'header':    '#f6f7f9',
    'accent':    '#c96f1e',   # mule amber
    'accent_dk': '#a35812',
    'good':      '#2e7d32',
    'bad':       '#b3261e',
    'text':      '#20232a',
    'dim':       '#6b7280',
    'display':   '#111418',   # readout background
    'display_fg': '#7CFC98',  # readout text (instrument-panel green)
}

FONT      = ('Segoe UI', 10)
FONT_SM   = ('Segoe UI', 9)
FONT_BOLD = ('Segoe UI', 10, 'bold')
FONT_TITLE = ('Segoe UI', 11, 'bold')
FONT_MONO = ('Consolas', 9)


def init_style(root):
    root.configure(bg=PALETTE['bg'])
    style = ttk.Style(root)
    try:
        style.theme_use('clam')
    except tk.TclError:
        pass
    style.configure('.', font=FONT, background=PALETTE['bg'],
                    foreground=PALETTE['text'])
    style.configure('Card.TFrame', background=PALETTE['card'])
    style.configure('CardHeader.TFrame', background=PALETTE['header'])
    style.configure('Card.TLabel', background=PALETTE['card'])
    style.configure('CardDim.TLabel', background=PALETTE['card'],
                    foreground=PALETTE['dim'], font=FONT_SM)
    style.configure('Header.TLabel', background=PALETTE['header'],
                    font=FONT_TITLE)
    style.configure('Badge.TLabel', background=PALETTE['header'],
                    foreground=PALETTE['accent_dk'], font=FONT_SM)
    style.configure('Card.TCheckbutton', background=PALETTE['card'])
    style.map('Card.TCheckbutton', background=[('active', PALETTE['card'])])
    style.configure('Accent.TButton', font=FONT_SM)
    style.configure('Small.TButton', font=FONT_SM, padding=(6, 2))
    style.configure('TNotebook', background=PALETTE['card'], borderwidth=0)
    style.configure('TNotebook.Tab', font=FONT_SM, padding=(8, 3))
    return style


# ---------------------------------------------------------------------------
# model <-> view factories
# ---------------------------------------------------------------------------

def _bind_enabled(model, widget):
    def refresh():
        if not widget.winfo_exists():
            raise RuntimeError('dead view')
        try:
            widget.state(['!disabled'] if model.isEnabled() else ['disabled'])
        except (AttributeError, tk.TclError):
            try:
                widget.configure(
                    state='normal' if model.isEnabled() else 'disabled')
            except tk.TclError:
                pass
    return refresh


def attach_checkbox(parent, model, text, style='Card.TCheckbutton'):
    var = tk.BooleanVar(master=parent, value=model.isChecked())
    cb = ttk.Checkbutton(parent, text=text, variable=var, style=style,
                         command=lambda: model._user_set(var.get()))
    ena = _bind_enabled(model, cb)

    def refresh():
        if not cb.winfo_exists():
            raise RuntimeError('dead view')
        var.set(model.isChecked())
        ena()
    model._add_view(refresh)
    cb.bind('<Destroy>', lambda e: model._drop_view(refresh), add='+')
    return cb


def attach_entry(parent, model, width=12):
    var = tk.StringVar(master=parent, value=model.text())
    ent = ttk.Entry(parent, textvariable=var, width=width, font=FONT_SM)
    guard = {'editing': False}

    def on_edit(*_):
        if not guard['editing']:
            model._user_set(var.get())
    var.trace_add('write', lambda *a: on_edit())
    ena = _bind_enabled(model, ent)

    def refresh():
        if not ent.winfo_exists():
            raise RuntimeError('dead view')
        if var.get() != model.text():
            guard['editing'] = True
            var.set(model.text())
            guard['editing'] = False
        ena()
    model._add_view(refresh)
    ent.bind('<Destroy>', lambda e: model._drop_view(refresh), add='+')
    return ent


def attach_display(parent, model, width=10):
    """Read-only instrument readout bound to a QLabel/QLineEdit model."""
    lbl = tk.Label(parent, text=model.text() or '--', width=width,
                   anchor='e', font=FONT_MONO, bg=PALETTE['display'],
                   fg=PALETTE['display_fg'], padx=6, pady=1)

    def refresh():
        if not lbl.winfo_exists():
            raise RuntimeError('dead view')
        lbl.configure(text=model.text() or '--')
    model._add_view(refresh)
    lbl.bind('<Destroy>', lambda e: model._drop_view(refresh), add='+')
    return lbl


def attach_spin(parent, model, width=8):
    var = tk.StringVar(master=parent, value=str(model.value()))
    inc = getattr(model, '_step', 1)
    spn = ttk.Spinbox(parent, textvariable=var, width=width, font=FONT_SM,
                      from_=model.minimum(), to=model.maximum(),
                      increment=inc,
                      command=lambda: model._user_set(var.get()))
    spn.bind('<FocusOut>', lambda e: model._user_set(var.get()), add='+')
    spn.bind('<Return>',   lambda e: model._user_set(var.get()), add='+')
    ena = _bind_enabled(model, spn)

    def refresh():
        if not spn.winfo_exists():
            raise RuntimeError('dead view')
        cur = str(model.value())
        if var.get() != cur:
            var.set(cur)
        ena()
    model._add_view(refresh)
    spn.bind('<Destroy>', lambda e: model._drop_view(refresh), add='+')
    return spn


def attach_combo(parent, model, width=10):
    var = tk.StringVar(master=parent, value=model.currentText())
    cmb = ttk.Combobox(parent, textvariable=var, width=width, font=FONT_SM,
                       values=list(model._items), state='readonly')
    cmb.bind('<<ComboboxSelected>>',
             lambda e: model._user_set(var.get()), add='+')
    ena = _bind_enabled(model, cmb)

    def refresh():
        if not cmb.winfo_exists():
            raise RuntimeError('dead view')
        cmb.configure(values=list(model._items))
        if var.get() != model.currentText():
            var.set(model.currentText())
        ena()
    model._add_view(refresh)
    cmb.bind('<Destroy>', lambda e: model._drop_view(refresh), add='+')
    return cmb


def attach_button(parent, model, command, width=None, style='Small.TButton'):
    btn = ttk.Button(parent, text=model.text(), command=command, style=style)
    if width:
        btn.configure(width=width)
    ena = _bind_enabled(model, btn)

    def refresh():
        if not btn.winfo_exists():
            raise RuntimeError('dead view')
        ena()
    model._add_view(refresh)
    btn.bind('<Destroy>', lambda e: model._drop_view(refresh), add='+')
    return btn


def attach_table(parent, model, col_width=9, max_visible_rows=8):
    """Editable grid bound to a shim QTableWidget (fixed row/col count),
    inside a small scrollable viewport."""
    outer = ttk.Frame(parent, style='Card.TFrame')
    canvas = tk.Canvas(outer, bg=PALETTE['card'], highlightthickness=0,
                       height=max_visible_rows * 24 + 24, width=1)
    vsb = ttk.Scrollbar(outer, orient='vertical', command=canvas.yview)
    inner = ttk.Frame(canvas, style='Card.TFrame')
    canvas.configure(yscrollcommand=vsb.set)
    canvas.pack(side='left', fill='both', expand=True)
    vsb.pack(side='right', fill='y')
    win = canvas.create_window((0, 0), window=inner, anchor='nw')
    inner.bind('<Configure>',
               lambda e: canvas.configure(scrollregion=canvas.bbox('all')))
    canvas.bind('<Configure>',
                lambda e: canvas.itemconfigure(win, width=e.width))

    # header row
    ttk.Label(inner, text='#', style='CardDim.TLabel', width=3
              ).grid(row=0, column=0, padx=(2, 4))
    for c, h in enumerate(model._headers):
        ttk.Label(inner, text=h, style='CardDim.TLabel'
                  ).grid(row=0, column=c + 1, padx=2, sticky='w')

    for r in range(model.rowCount()):
        ttk.Label(inner, text=str(r + 1), style='CardDim.TLabel', width=3
                  ).grid(row=r + 1, column=0, padx=(2, 4))
        for c in range(model.columnCount()):
            var = tk.StringVar(master=inner)
            ent = ttk.Entry(inner, textvariable=var, width=col_width,
                            font=FONT_SM)
            ent.grid(row=r + 1, column=c + 1, padx=2, pady=1, sticky='we')
            ent.bind('<FocusOut>', lambda e, rr=r, cc=c, v=var:
                     model._user_set_cell(rr, cc, v.get()), add='+')
            ent.bind('<Return>', lambda e, rr=r, cc=c, v=var:
                     model._user_set_cell(rr, cc, v.get()), add='+')

            def make_refresh(rr=r, cc=c, v=var, w=ent):
                def refresh():
                    if not w.winfo_exists():
                        raise RuntimeError('dead view')
                    item = model.item(rr, cc)
                    txt = item.text() if item is not None else ''
                    if v.get() != txt:
                        v.set(txt)
                return refresh
            model._bind_cell(r, c, make_refresh())
    return outer


def attach_log(parent, model, height=8):
    """Scrolling log view bound to the shared output_box model."""
    frame = ttk.Frame(parent)
    txt = tk.Text(frame, height=height, wrap='word', font=FONT_MONO,
                  bg='#14161b', fg='#d7dbe2', insertbackground='#d7dbe2',
                  relief='flat', padx=8, pady=6, state='disabled')
    vsb = ttk.Scrollbar(frame, orient='vertical', command=txt.yview)
    txt.configure(yscrollcommand=vsb.set)
    txt.pack(side='left', fill='both', expand=True)
    vsb.pack(side='right', fill='y')

    def sink(line):
        if not txt.winfo_exists():
            raise RuntimeError('dead view')
        txt.configure(state='normal')
        txt.insert('end', line + '\n')
        # trim
        if int(txt.index('end-1c').split('.')[0]) > 3000:
            txt.delete('1.0', '500.0')
        txt.see('end')
        txt.configure(state='disabled')
    model._add_sink(sink)
    txt.bind('<Destroy>', lambda e: model._drop_sink(sink), add='+')
    return frame


# ---------------------------------------------------------------------------
# live plot: drop-in for realtimeplot.MakeGraph, embedded in a card
# ---------------------------------------------------------------------------

class LivePlot(object):
    """matplotlib TkAgg replacement for the pyqtgraph MakeGraph.

    Same API used by the main loop: ``append_data([x, y])``,
    ``add_data(data, xrange=None)``, ``show()`` and the ``xmax`` attribute.
    The plot is embedded (attach it to a card with :meth:`attach`) instead
    of popping up its own window.
    """

    def __init__(self, title='', xlabel='X', ylabel='Y', xmax=500):
        self.title, self.xlabel, self.ylabel = title, xlabel, ylabel
        self.xmax = xmax
        self.xs, self.ys = [], []
        self._xrange = None
        self._widget = None
        self._fig = self._ax = self._line = self._canvas = None
        self._dirty = False

    # -- MakeGraph API ----------------------------------------------------
    def append_data(self, data):
        self.xs.append(data[0])
        self.ys.append(data[1])
        self.xs = self.xs[-self.xmax:]
        self.ys = self.ys[-self.xmax:]
        self._dirty = True

    def add_data(self, data, xrange=None):
        self._xrange = xrange
        self.xs = [row[0] for row in data]
        self.ys = [row[1] for row in data]
        self._dirty = True

    def clear(self):
        self.xs, self.ys = [], []
        self._dirty = True

    def show(self):
        if self._canvas is None or not self._dirty:
            return
        self._dirty = False
        self._line.set_data(self.xs, self.ys)
        ax = self._ax
        if self._xrange is not None:
            ax.set_xlim(self._xrange[0], self._xrange[1])
        elif self.xs:
            lo, hi = min(self.xs), max(self.xs)
            pad = (hi - lo) * 0.03 or 1.0
            ax.set_xlim(lo - pad, hi + pad)
        if self.ys:
            lo, hi = min(self.ys), max(self.ys)
            pad = (hi - lo) * 0.06 or (abs(hi) * 0.05 + 1e-9)
            ax.set_ylim(lo - pad, hi + pad)
        self._canvas.draw_idle()

    # -- embedding ----------------------------------------------------------
    def attach(self, parent, height_px=190):
        if self._widget is not None and self._widget.winfo_exists():
            return self._widget
        self._fig = Figure(figsize=(3.6, height_px / 100.0), dpi=100,
                           facecolor=PALETTE['card'])
        self._ax = self._fig.add_subplot(111)
        self._ax.set_xlabel(self.xlabel, fontsize=8)
        self._ax.set_ylabel(self.ylabel, fontsize=8)
        self._ax.tick_params(labelsize=7)
        self._ax.grid(True, alpha=0.25)
        self._line, = self._ax.plot([], [], lw=1.1,
                                    color=PALETTE['accent_dk'])
        self._fig.tight_layout(pad=1.2)
        self._canvas = FigureCanvasTkAgg(self._fig, master=parent)
        self._widget = self._canvas.get_tk_widget()
        self._widget.configure(height=height_px)
        self._dirty = True
        self.show()
        return self._widget

    def detach(self):
        if self._widget is not None:
            try:
                self._widget.destroy()
            except tk.TclError:
                pass
        self._widget = self._canvas = self._fig = self._ax = self._line = None
