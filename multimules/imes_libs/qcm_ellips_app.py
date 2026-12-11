#!/usr/bin/env python3
"""
QCM–Ellipsometry Measurement App
==================================
Real-time NanoVNA (QCM) + J.A. Woollam ellipsometry control.

GUI style mirrors fitter_debug.py: dark theme, green/teal accents,
black input fields, TkAgg matplotlib plots.

Place nanovna.py and woollam.py in the same directory as this file.

Dependencies:
    pip install numpy scipy matplotlib pandas pyserial

Usage:
    python qcm_ellips_app.py
"""

# ─────────────────────────────────────────────────────────────────────────────
# Stdlib
# ─────────────────────────────────────────────────────────────────────────────
import os
import sys
import queue
import threading
import time
import traceback
from datetime import datetime
from pathlib import Path

# ─────────────────────────────────────────────────────────────────────────────
# Numerics
# ─────────────────────────────────────────────────────────────────────────────
import numpy as np

# ─────────────────────────────────────────────────────────────────────────────
# GUI
# ─────────────────────────────────────────────────────────────────────────────
import tkinter as tk
from tkinter import filedialog, messagebox, ttk, scrolledtext

import matplotlib
matplotlib.use("TkAgg")
import matplotlib.pyplot as plt
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg, NavigationToolbar2Tk
from matplotlib.figure import Figure

# ─────────────────────────────────────────────────────────────────────────────
# Optional: pandas (required by nanovna / woollam internally)
# ─────────────────────────────────────────────────────────────────────────────
try:
    import pandas as pd
    _HAS_PANDAS = True
except ImportError:
    _HAS_PANDAS = False

# ─────────────────────────────────────────────────────────────────────────────
# Instrument modules  — must be in the same directory as this file.
# Import failures are handled gracefully; the app will still open but the
# relevant "Connect" buttons will show an error message.
# ─────────────────────────────────────────────────────────────────────────────
try:
    import nanovna
    _HAS_NANOVNA = True
except ImportError:
    _HAS_NANOVNA = False

try:
    import woollam
    _HAS_WOOLLAM = True
except ImportError:
    _HAS_WOOLLAM = False


# ═══════════════════════════════════════════════════════════════════════════════
# COLOUR PALETTE  (identical to fitter_debug.py)
# ═══════════════════════════════════════════════════════════════════════════════
DARK    = "#3C4650"
MID     = "#FFFFFF"
PANEL   = "#00865C"
ACC1    = "#00865C"
ACC2    = "#00865C"
ACC3    = "#1B96B4"
TEXT    = "#FFFFFF"
SUBTEXT = "#FFFFFF"
BORDER  = "#BDBDBD"
QCM_CLR = "#C8A951"   # gold
ELL_CLR = "#00853E"   # green
ERR_CLR = "#FF0000"
INP_BG  = "#000000"
INP_FG  = "#FFFFFF"
DARK_AX = "#1E242A"   # matplotlib axes face
FIT_CLR = "#FF8C00"   # BVD fit curve colour


# ═══════════════════════════════════════════════════════════════════════════════
# TKINTER ↔ PyQt5 ADAPTER WIDGETS
# ═══════════════════════════════════════════════════════════════════════════════
# nanovna.py / woollam.py expect PyQt5-style widget methods (.value(), .text(),
# .setText(), .isChecked(), .setEnabled(), .append()) on objects stored in
# sark_dict / ell_dict.  These thin wrappers let tkinter vars/widgets speak
# that interface.  All setters are thread-safe via root.after(0, …).

class _TkBase:
    """Mixin: schedule GUI updates on the main thread."""
    _root: tk.Tk = None   # set once by QCMEllipsApp.__init__

    def _schedule(self, fn):
        if self._root is not None:
            self._root.after(0, fn)
        else:
            try:
                fn()
            except Exception:
                pass


class TkIntWidget(_TkBase):
    """Wraps tk.IntVar — mimics QSpinBox (.value() / .setValue())."""
    def __init__(self, var: tk.IntVar):
        self._v = var

    def value(self):
        try:
            return int(self._v.get())
        except Exception:
            return 0

    def setValue(self, v):
        self._schedule(lambda: self._v.set(int(v)))


class TkStrWidget(_TkBase):
    """Wraps tk.StringVar — mimics QLineEdit (.text() / .setText())."""
    def __init__(self, var: tk.StringVar):
        self._v = var

    def text(self):
        return str(self._v.get())

    def setText(self, v):
        self._schedule(lambda: self._v.set(str(v)))


class TkCheckWidget(_TkBase):
    """Wraps tk.BooleanVar — mimics QCheckBox (.isChecked() / .setChecked())."""
    def __init__(self, var: tk.BooleanVar):
        self._v = var

    def isChecked(self):
        try:
            return bool(self._v.get())
        except Exception:
            return False

    def setChecked(self, v):
        self._schedule(lambda: self._v.set(bool(v)))


class TkButtonWidget(_TkBase):
    """Wraps a tk/ttk Button — mimics QPushButton (.setEnabled())."""
    def __init__(self, widget):
        self._w = widget

    def setEnabled(self, v):
        state = "normal" if v else "disabled"
        self._schedule(lambda: self._w.config(state=state))


class TkLabelWidget(_TkBase):
    """Wraps tk.StringVar label — mimics QLabel (.setText() / .text())."""
    def __init__(self, var: tk.StringVar):
        self._v = var

    def setText(self, v):
        self._schedule(lambda: self._v.set(str(v)))

    def text(self):
        return str(self._v.get())


class TkTextWidget(_TkBase):
    """Wraps ScrolledText — mimics QTextEdit (.append())."""
    def __init__(self, widget):
        self._w = widget

    def append(self, text):
        def _do():
            self._w.config(state="normal")
            self._w.insert(tk.END, str(text) + "\n")
            self._w.see(tk.END)
        self._schedule(_do)


# ═══════════════════════════════════════════════════════════════════════════════
# TTK STYLE  (mirrors fitter_debug.py apply_style)
# ═══════════════════════════════════════════════════════════════════════════════

def apply_style(root: tk.Tk):
    s = ttk.Style(root)
    s.theme_use("clam")

    # ── base ──────────────────────────────────────────────────────────────────
    s.configure(".",
        background=DARK, foreground=TEXT,
        fieldbackground=INP_BG, bordercolor=BORDER,
        troughcolor=DARK, focuscolor=ACC1)

    # ── containers ────────────────────────────────────────────────────────────
    s.configure("TFrame",      background=DARK)
    s.configure("TLabelframe", background=DARK, bordercolor=BORDER)
    s.configure("TLabelframe.Label",
        background=DARK, foreground=ACC3,
        font=("Helvetica", 9, "bold"))

    # ── labels ────────────────────────────────────────────────────────────────
    s.configure("TLabel",    background=DARK, foreground=TEXT)
    s.configure("Gold.TLabel",
        background=DARK, foreground=ACC3,
        font=("Helvetica", 9, "bold"))
    s.configure("Head.TLabel",
        background=DARK, foreground=ACC1,
        font=("Helvetica", 11, "bold"))
    s.configure("Value.TLabel",
        background=INP_BG, foreground=INP_FG,
        font=("Courier", 10, "bold"), padding=(3, 1))

    # ── buttons ───────────────────────────────────────────────────────────────
    s.configure("TButton",
        background=DARK, foreground=TEXT,
        bordercolor=BORDER, focuscolor=ACC1, padding=4)
    s.map("TButton",
        background=[("active", "#4A5562"), ("pressed", "#2E3540")],
        foreground=[("disabled", "#666666")])

    s.configure("Accent.TButton",
        background=ACC1, foreground=TEXT,
        bordercolor=ACC1, font=("Helvetica", 9, "bold"), padding=4)
    s.map("Accent.TButton",
        background=[("active", "#00A070"), ("pressed", "#005C40")],
        foreground=[("disabled", "#888888")])

    s.configure("Danger.TButton",
        background="#8B0000", foreground=TEXT,
        bordercolor="#8B0000", font=("Helvetica", 9, "bold"), padding=4)
    s.map("Danger.TButton",
        background=[("active", "#AA0000"), ("pressed", "#660000")])

    s.configure("Connect.TButton",
        background="#1A5276", foreground=TEXT,
        bordercolor="#1A5276", font=("Helvetica", 9, "bold"), padding=4)
    s.map("Connect.TButton",
        background=[("active", "#2471A3"), ("pressed", "#0E2F44")])

    # ── inputs ────────────────────────────────────────────────────────────────
    s.configure("TEntry",
        fieldbackground=INP_BG, foreground=INP_FG,
        insertcolor=TEXT, bordercolor=BORDER)
    s.configure("TCombobox",
        fieldbackground=INP_BG, foreground=INP_FG,
        selectbackground=ACC1, selectforeground=TEXT)

    # ── checkbox ──────────────────────────────────────────────────────────────
    s.configure("TCheckbutton", background=DARK, foreground=TEXT)
    s.map("TCheckbutton",
        background=[("active", DARK)],
        indicatorcolor=[("selected", ACC1), ("!selected", INP_BG)])

    # ── radiobutton ───────────────────────────────────────────────────────────
    s.configure("TRadiobutton", background=DARK, foreground=TEXT)
    s.map("TRadiobutton",
        background=[("active", DARK)],
        indicatorcolor=[("selected", QCM_CLR), ("!selected", INP_BG)])

    # ── notebook ──────────────────────────────────────────────────────────────
    s.configure("TNotebook",
        background=DARK, bordercolor=BORDER, tabmargins=0)
    s.configure("TNotebook.Tab",
        background="#2A3038", foreground=TEXT,
        padding=(9, 3), font=("Helvetica", 9))
    s.map("TNotebook.Tab",
        background=[("selected", ACC1)],
        foreground=[("selected", TEXT)])

    # ── scrollbar ─────────────────────────────────────────────────────────────
    s.configure("TScrollbar",
        background=DARK, troughcolor=INP_BG,
        arrowcolor=TEXT, bordercolor=BORDER)

    # ── separator ─────────────────────────────────────────────────────────────
    s.configure("TSeparator", background=BORDER)

    # ── global tk options ─────────────────────────────────────────────────────
    root.option_add("*Background", DARK)
    root.option_add("*Foreground", TEXT)


def style_ax(ax):
    """Apply dark theme to a matplotlib Axes (mirrors fitter_debug.py)."""
    ax.set_facecolor(DARK_AX)
    ax.tick_params(colors=TEXT, labelcolor=TEXT, which="both")
    for spine in ax.spines.values():
        spine.set_edgecolor(BORDER)
    ax.xaxis.label.set_color(TEXT)
    ax.yaxis.label.set_color(TEXT)
    ax.title.set_color(TEXT)
    ax.grid(True, color="#3A4550", linewidth=0.5, linestyle="--", alpha=0.7)


# ═══════════════════════════════════════════════════════════════════════════════
# SCROLLABLE FRAME HELPER
# ═══════════════════════════════════════════════════════════════════════════════

def make_scrollable(parent) -> ttk.Frame:
    """Return an inner Frame inside a Canvas+Scrollbar that auto-expands."""
    canvas = tk.Canvas(parent, bg=DARK, highlightthickness=0)
    vsb    = ttk.Scrollbar(parent, orient="vertical", command=canvas.yview)
    canvas.configure(yscrollcommand=vsb.set)
    vsb.pack(side=tk.RIGHT, fill=tk.Y)
    canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
    inner = ttk.Frame(canvas)
    win_id = canvas.create_window((0, 0), window=inner, anchor="nw")

    def _on_inner_conf(e):
        canvas.configure(scrollregion=canvas.bbox("all"))

    def _on_canvas_conf(e):
        canvas.itemconfig(win_id, width=e.width)

    inner.bind("<Configure>", _on_inner_conf)
    canvas.bind("<Configure>", _on_canvas_conf)

    # Mouse-wheel scrolling
    def _on_wheel(e):
        canvas.yview_scroll(int(-1 * (e.delta / 120)), "units")
    canvas.bind_all("<MouseWheel>", _on_wheel)

    return inner


# ═══════════════════════════════════════════════════════════════════════════════
# MAIN APPLICATION
# ═══════════════════════════════════════════════════════════════════════════════

class QCMEllipsApp(tk.Tk):
    """QCM (NanoVNA) + Ellipsometry (Woollam/CompleteEASE) measurement GUI."""

    HARMONICS = [1, 3, 5, 7, 9, 11, 13, 15, 17]
    POLL_MS   = 200   # GUI refresh interval (ms)

    def __init__(self):
        super().__init__()
        self.title("QCM–Ellipsometry")
        self.configure(bg=DARK)
        apply_style(self)
        _TkBase._root = self

        # ── shared state ─────────────────────────────────────────────────────
        self._start_date = datetime.now().strftime("%Y%m%d")
        self._save_dir   = tk.StringVar(value=str(Path.home()))
        self._sample_name = tk.StringVar(value="sample")

        # ── QCM plot caches ──────────────────────────────────────────────────
        # Background thread writes to sark_dict['new_data']; poll loop reads them
        self._qcm_data_cache     = None  # last seen new_data object id
        self._qcm_fitdata_cache  = None
        self._qcm_history: dict  = {n: {"f0": [], "D": []} for n in self.HARMONICS}
        self._qcm_last_results   = None  # sentinel for completed run

        # ── Ellipsometry plot cache ──────────────────────────────────────────
        self._ell_history: dict  = {"thickness": [], "mse": [], "idx": []}

        # ── QCM tk vars ──────────────────────────────────────────────────────
        self._v_qcm_port    = tk.StringVar(value="")
        self._v_qcm_f0      = tk.IntVar(value=5)         # MHz
        self._v_qcm_bpts    = tk.IntVar(value=200)
        self._v_qcm_avg     = tk.IntVar(value=1)
        self._v_qcm_dyn_bc  = tk.BooleanVar(value=False)
        self._v_qcm_n_on    = {n: tk.BooleanVar(value=(n == 1)) for n in self.HARMONICS}
        self._v_qcm_bc      = {n: tk.IntVar(value=n * 5_000_000) for n in self.HARMONICS}
        self._v_qcm_bw      = {n: tk.IntVar(value=n * 50_000)    for n in self.HARMONICS}
        self._v_qcm_f0_disp = {n: tk.StringVar(value="--")  for n in self.HARMONICS}
        self._v_qcm_D_disp  = {n: tk.StringVar(value="--")  for n in self.HARMONICS}
        self._v_qcm_status  = tk.StringVar(value="QCM: Disconnected")
        self._v_qcm_freq    = tk.StringVar(value="--")
        self._v_qcm_rs      = tk.StringVar(value="--")
        self._v_qcm_xs      = tk.StringVar(value="--")
        self._v_qcm_secband = tk.StringVar(value="--")
        self._v_qcm_plot_n  = tk.IntVar(value=1)

        # ── Ellipsometry tk vars ─────────────────────────────────────────────
        self._v_ell_host    = tk.StringVar(value="192.168.0.1")
        self._v_ell_port    = tk.IntVar(value=4444)
        self._v_ell_cepath  = tk.StringVar(value="C:\\Data\\")
        self._v_ell_watch   = tk.StringVar(value="")
        self._v_ell_status  = tk.StringVar(value="Ellipsometer: Disconnected")
        self._v_ell_thick   = tk.StringVar(value="--")
        self._v_ell_mse     = tk.StringVar(value="--")

        # ── build GUI ────────────────────────────────────────────────────────
        self._build_ui()
        self._make_sark_dict()
        self._make_ell_dict()
        self._poll_updates()  # start refresh loop

        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.geometry("1450x860")
        self.minsize(900, 600)

    # =========================================================================
    # UI construction
    # =========================================================================

    def _build_ui(self):
        # ── top bar ──────────────────────────────────────────────────────────
        top = ttk.Frame(self, padding=(8, 5))
        top.pack(side=tk.TOP, fill=tk.X)

        ttk.Label(top, text="QCM–Ellipsometry",
                  style="Head.TLabel").pack(side=tk.LEFT, padx=(2, 12))
        ttk.Label(top, textvariable=self._v_qcm_status,
                  style="Gold.TLabel").pack(side=tk.LEFT, padx=6)
        ttk.Label(top, textvariable=self._v_ell_status,
                  style="Gold.TLabel").pack(side=tk.LEFT, padx=6)

        # Right side of top bar: save dir + sample name
        ttk.Button(top, text="📁  Save Dir",
                   command=self._pick_save_dir).pack(side=tk.RIGHT, padx=4)
        ttk.Label(top, textvariable=self._save_dir,
                  foreground=BORDER, font=("Helvetica", 8)
                  ).pack(side=tk.RIGHT, padx=2)
        ttk.Label(top, text="Dir:", style="Gold.TLabel").pack(side=tk.RIGHT, padx=(6, 0))

        e_samp = ttk.Entry(top, textvariable=self._sample_name, width=14)
        e_samp.pack(side=tk.RIGHT, padx=4)
        ttk.Label(top, text="Sample:", style="Gold.TLabel").pack(side=tk.RIGHT)

        ttk.Separator(self, orient="horizontal").pack(fill=tk.X)

        # ── three-pane horizontal split ──────────────────────────────────────
        pw = ttk.PanedWindow(self, orient="horizontal")
        pw.pack(fill=tk.BOTH, expand=True, padx=2, pady=2)

        left   = ttk.Frame(pw, width=330)
        center = ttk.Frame(pw)
        right  = ttk.Frame(pw, width=290)
        left.pack_propagate(False)
        right.pack_propagate(False)

        pw.add(left,   weight=0)
        pw.add(center, weight=3)
        pw.add(right,  weight=0)

        self._build_left(left)
        self._build_plots(center)
        self._build_right(right)

    # ── LEFT PANE ────────────────────────────────────────────────────────────

    def _build_left(self, parent):
        nb = ttk.Notebook(parent)
        nb.pack(fill=tk.BOTH, expand=True, padx=2, pady=2)

        qcm_tab = ttk.Frame(nb)
        ell_tab  = ttk.Frame(nb)
        nb.add(qcm_tab, text="   QCM   ")
        nb.add(ell_tab,  text=" Ellipsometry ")

        self._build_qcm_panel(qcm_tab)
        self._build_ell_panel(ell_tab)

    def _build_qcm_panel(self, parent):
        inner = make_scrollable(parent)

        # ── Connection ───────────────────────────────────────────────────────
        cf = ttk.LabelFrame(inner, text="Connection", padding=5)
        cf.pack(fill=tk.X, padx=4, pady=4)

        row = ttk.Frame(cf); row.pack(fill=tk.X, pady=2)
        ttk.Label(row, text="COM Port:", width=11).pack(side=tk.LEFT)
        ttk.Entry(row, textvariable=self._v_qcm_port, width=10).pack(side=tk.LEFT, padx=2)
        self._btn_qcm_connect = ttk.Button(
            row, text="Connect", style="Connect.TButton",
            command=self._toggle_qcm_connect)
        self._btn_qcm_connect.pack(side=tk.LEFT, padx=4)

        # ── Crystal settings ─────────────────────────────────────────────────
        csf = ttk.LabelFrame(inner, text="Crystal / Sweep Settings", padding=5)
        csf.pack(fill=tk.X, padx=4, pady=4)

        for label, var, lo, hi, inc in [
            ("f₀ (MHz):",     self._v_qcm_f0,   1,    30,      1),
            ("Band points:",   self._v_qcm_bpts, 10,   2000,   10),
            ("Averages:",      self._v_qcm_avg,  1,    20,      1),
        ]:
            r = ttk.Frame(csf); r.pack(fill=tk.X, pady=1)
            ttk.Label(r, text=label, width=14).pack(side=tk.LEFT)
            tk.Spinbox(r, textvariable=var, from_=lo, to=hi, increment=inc,
                       width=7, bg=INP_BG, fg=INP_FG,
                       buttonbackground=DARK, relief="flat",
                       disabledbackground=DARK).pack(side=tk.LEFT, padx=2)

        r_dyn = ttk.Frame(csf); r_dyn.pack(fill=tk.X, pady=2)
        ttk.Checkbutton(r_dyn, text="Dynamic band center (track f₀)",
                        variable=self._v_qcm_dyn_bc).pack(side=tk.LEFT)

        # ── Harmonics table ──────────────────────────────────────────────────
        hf = ttk.LabelFrame(inner, text="Harmonics", padding=5)
        hf.pack(fill=tk.X, padx=4, pady=4)

        hdr = ttk.Frame(hf); hdr.pack(fill=tk.X)
        for txt, w in [("n", 3), ("On", 4), ("Center (Hz)", 13), ("Width (Hz)", 11)]:
            ttk.Label(hdr, text=txt, width=w, style="Gold.TLabel").pack(side=tk.LEFT)

        self._qcm_bc_sb = {}   # spinbox widgets for band center
        self._qcm_bw_sb = {}   # spinbox widgets for bandwidth

        for n in self.HARMONICS:
            r = ttk.Frame(hf); r.pack(fill=tk.X, pady=1)
            ttk.Label(r, text=str(n), width=3).pack(side=tk.LEFT)
            ttk.Checkbutton(r, variable=self._v_qcm_n_on[n]).pack(side=tk.LEFT)

            bc_sb = tk.Spinbox(r, textvariable=self._v_qcm_bc[n],
                               from_=1_000_000, to=200_000_000, increment=1000,
                               width=12, bg=INP_BG, fg=INP_FG,
                               buttonbackground=DARK, relief="flat")
            bc_sb.pack(side=tk.LEFT, padx=2)
            self._qcm_bc_sb[n] = bc_sb

            bw_sb = tk.Spinbox(r, textvariable=self._v_qcm_bw[n],
                               from_=1000, to=10_000_000, increment=1000,
                               width=11, bg=INP_BG, fg=INP_FG,
                               buttonbackground=DARK, relief="flat")
            bw_sb.pack(side=tk.LEFT, padx=2)
            self._qcm_bw_sb[n] = bw_sb

        # ── Live readout ─────────────────────────────────────────────────────
        lf = ttk.LabelFrame(inner, text="Live Readout", padding=5)
        lf.pack(fill=tk.X, padx=4, pady=4)
        for lbl, var in [
            ("Freq (MHz):",  self._v_qcm_freq),
            ("Rs (Ω):",      self._v_qcm_rs),
            ("Xs (Ω):",      self._v_qcm_xs),
            ("s / band:",    self._v_qcm_secband),
        ]:
            lr = ttk.Frame(lf); lr.pack(fill=tk.X, pady=1)
            ttk.Label(lr, text=lbl, width=13).pack(side=tk.LEFT)
            ttk.Label(lr, textvariable=var,
                      style="Value.TLabel", width=14).pack(side=tk.LEFT)

        # ── Actions ──────────────────────────────────────────────────────────
        af = ttk.Frame(inner)
        af.pack(fill=tk.X, padx=4, pady=6)

        self._btn_find_res = ttk.Button(
            af, text="Find Resonances",
            style="Accent.TButton", command=self._find_resonances)
        self._btn_find_res.pack(fill=tk.X, pady=2)

        self._btn_meas_bands = ttk.Button(
            af, text="Measure Bands",
            style="Accent.TButton", command=self._measure_bands)
        self._btn_meas_bands.pack(fill=tk.X, pady=2)

    def _build_ell_panel(self, parent):
        # ── Connection ───────────────────────────────────────────────────────
        cf = ttk.LabelFrame(parent, text="Connection", padding=5)
        cf.pack(fill=tk.X, padx=4, pady=4)

        r1 = ttk.Frame(cf); r1.pack(fill=tk.X, pady=2)
        ttk.Label(r1, text="Host:", width=7).pack(side=tk.LEFT)
        ttk.Entry(r1, textvariable=self._v_ell_host, width=16).pack(side=tk.LEFT, padx=2)

        r2 = ttk.Frame(cf); r2.pack(fill=tk.X, pady=2)
        ttk.Label(r2, text="Port:", width=7).pack(side=tk.LEFT)
        tk.Spinbox(r2, textvariable=self._v_ell_port, from_=1, to=65535,
                   width=7, bg=INP_BG, fg=INP_FG,
                   buttonbackground=DARK, relief="flat").pack(side=tk.LEFT, padx=2)

        r3 = ttk.Frame(cf); r3.pack(fill=tk.X, pady=2)
        self._btn_ell_connect = ttk.Button(
            r3, text="Connect", style="Connect.TButton",
            command=self._toggle_ell_connect)
        self._btn_ell_connect.pack(side=tk.LEFT)

        # ── CE save path ─────────────────────────────────────────────────────
        spf = ttk.LabelFrame(parent, text="CompleteEASE Save Path", padding=5)
        spf.pack(fill=tk.X, padx=4, pady=4)
        ttk.Label(spf, text="Windows path on CE machine:",
                  foreground=BORDER, font=("Helvetica", 8)).pack(anchor="w")
        ttk.Entry(spf, textvariable=self._v_ell_cepath).pack(fill=tk.X, pady=2)

        # ── Watch parameters ─────────────────────────────────────────────────
        wf = ttk.LabelFrame(parent, text="Watch Parameters", padding=5)
        wf.pack(fill=tk.X, padx=4, pady=4)
        ttk.Label(wf, text="CompleteEASE parameters (comma-separated):",
                  foreground=BORDER, font=("Helvetica", 8)).pack(anchor="w")
        ttk.Entry(wf, textvariable=self._v_ell_watch).pack(fill=tk.X, pady=2)
        ttk.Label(wf, text="e.g.:  thickness_1, MSE, n_1",
                  foreground=BORDER, font=("Helvetica", 8)).pack(anchor="w")

        # ── Live results ─────────────────────────────────────────────────────
        rf = ttk.LabelFrame(parent, text="Live Results", padding=5)
        rf.pack(fill=tk.X, padx=4, pady=4)
        for lbl, var in [
            ("Thickness (Å):", self._v_ell_thick),
            ("MSE:",           self._v_ell_mse),
        ]:
            lr = ttk.Frame(rf); lr.pack(fill=tk.X, pady=1)
            ttk.Label(lr, text=lbl, width=14).pack(side=tk.LEFT)
            ttk.Label(lr, textvariable=var,
                      style="Value.TLabel", width=12).pack(side=tk.LEFT)

        # ── Actions ──────────────────────────────────────────────────────────
        af = ttk.Frame(parent)
        af.pack(fill=tk.X, padx=4, pady=6)

        self._btn_ell_start = ttk.Button(
            af, text="Start In-Situ",
            style="Accent.TButton", command=self._ell_start_insitu)
        self._btn_ell_start.pack(fill=tk.X, pady=2)

        self._btn_ell_stop = ttk.Button(
            af, text="Stop In-Situ",
            style="Danger.TButton", command=self._ell_stop_insitu)
        self._btn_ell_stop.pack(fill=tk.X, pady=2)

        self._btn_ell_meas = ttk.Button(
            af, text="Measure Point",
            style="Accent.TButton", command=self._ell_measure_point)
        self._btn_ell_meas.pack(fill=tk.X, pady=2)

    # ── CENTER PANE (plots) ──────────────────────────────────────────────────

    def _build_plots(self, parent):
        nb = ttk.Notebook(parent)
        nb.pack(fill=tk.BOTH, expand=True, padx=2, pady=2)

        # ── Tab 1: QCM Spectra ───────────────────────────────────────────────
        tab_spec = ttk.Frame(nb)
        nb.add(tab_spec, text="  QCM Spectra  ")

        self._fig_spec = Figure(figsize=(7, 4.5), facecolor=DARK)
        self._fig_spec.subplots_adjust(
            left=0.10, right=0.97, top=0.91, bottom=0.10, hspace=0.45)
        self._ax_g = self._fig_spec.add_subplot(211)
        self._ax_b = self._fig_spec.add_subplot(212)
        for ax, lbl in [(self._ax_g, "G (mS)"), (self._ax_b, "B (mS)")]:
            style_ax(ax)
            ax.set_xlabel("f (MHz)", fontsize=8)
            ax.set_ylabel(lbl, fontsize=8)
            ax.tick_params(labelsize=7)
        self._ax_g.set_title("Conductance G(f)", color=QCM_CLR, fontsize=9)
        self._ax_b.set_title("Susceptance B(f)", color=QCM_CLR, fontsize=9)

        cv1 = FigureCanvasTkAgg(self._fig_spec, master=tab_spec)
        cv1.draw()
        tb1 = NavigationToolbar2Tk(cv1, tab_spec)
        tb1.configure(background=DARK)
        tb1.update()
        cv1.get_tk_widget().pack(fill=tk.BOTH, expand=True)
        self._canvas_spec = cv1

        # Harmonic selector row
        sel_row = ttk.Frame(tab_spec)
        sel_row.pack(fill=tk.X, pady=2)
        ttk.Label(sel_row, text="Display harmonic n =",
                  style="Gold.TLabel").pack(side=tk.LEFT, padx=6)
        for n in self.HARMONICS:
            ttk.Radiobutton(sel_row, text=str(n), value=n,
                            variable=self._v_qcm_plot_n,
                            command=self._redraw_spec_plot).pack(side=tk.LEFT)

        # ── Tab 2: QCM History ───────────────────────────────────────────────
        tab_hist = ttk.Frame(nb)
        nb.add(tab_hist, text="  QCM History  ")

        self._fig_hist = Figure(figsize=(7, 4.5), facecolor=DARK)
        self._fig_hist.subplots_adjust(
            left=0.11, right=0.97, top=0.91, bottom=0.10, hspace=0.50)
        self._ax_f0 = self._fig_hist.add_subplot(211)
        self._ax_D  = self._fig_hist.add_subplot(212)
        for ax in (self._ax_f0, self._ax_D):
            style_ax(ax)
            ax.set_xlabel("Measurement #", fontsize=8)
            ax.tick_params(labelsize=7)
        self._ax_f0.set_title("Δf₀ vs Measurement", color=QCM_CLR, fontsize=9)
        self._ax_f0.set_ylabel("Δf (Hz)", fontsize=8)
        self._ax_D.set_title("Dissipation D vs Measurement", color=QCM_CLR, fontsize=9)
        self._ax_D.set_ylabel("D", fontsize=8)

        cv2 = FigureCanvasTkAgg(self._fig_hist, master=tab_hist)
        cv2.draw()
        tb2 = NavigationToolbar2Tk(cv2, tab_hist)
        tb2.configure(background=DARK)
        tb2.update()
        cv2.get_tk_widget().pack(fill=tk.BOTH, expand=True)
        self._canvas_hist = cv2

        # ── Tab 3: Ellipsometry ──────────────────────────────────────────────
        tab_ell = ttk.Frame(nb)
        nb.add(tab_ell, text="  Ellipsometry  ")

        self._fig_ell = Figure(figsize=(7, 4.5), facecolor=DARK)
        self._fig_ell.subplots_adjust(
            left=0.12, right=0.97, top=0.91, bottom=0.10, hspace=0.50)
        self._ax_thick = self._fig_ell.add_subplot(211)
        self._ax_mse   = self._fig_ell.add_subplot(212)
        for ax in (self._ax_thick, self._ax_mse):
            style_ax(ax)
            ax.set_xlabel("Measurement #", fontsize=8)
            ax.tick_params(labelsize=7)
        self._ax_thick.set_title("Thickness vs Measurement", color=ELL_CLR, fontsize=9)
        self._ax_thick.set_ylabel("Thickness (Å)", fontsize=8)
        self._ax_mse.set_title("MSE vs Measurement", color=ELL_CLR, fontsize=9)
        self._ax_mse.set_ylabel("MSE", fontsize=8)

        cv3 = FigureCanvasTkAgg(self._fig_ell, master=tab_ell)
        cv3.draw()
        tb3 = NavigationToolbar2Tk(cv3, tab_ell)
        tb3.configure(background=DARK)
        tb3.update()
        cv3.get_tk_widget().pack(fill=tk.BOTH, expand=True)
        self._canvas_ell = cv3

        # ── Tab 4: Log ───────────────────────────────────────────────────────
        tab_log = ttk.Frame(nb)
        nb.add(tab_log, text="  Log  ")
        self._log_text = scrolledtext.ScrolledText(
            tab_log, bg=INP_BG, fg="#00FF88",
            font=("Courier", 9), wrap=tk.WORD,
            insertbackground=TEXT, state="normal")
        self._log_text.pack(fill=tk.BOTH, expand=True)
        # colour tags
        self._log_text.tag_configure("err", foreground=ERR_CLR)
        self._log_text.tag_configure("qcm", foreground=QCM_CLR)
        self._log_text.tag_configure("ell", foreground="#88DDFF")

        # Keep a reference so wrappers can write to the same widget
        self._log_widget = self._log_text

    # ── RIGHT PANE ───────────────────────────────────────────────────────────

    def _build_right(self, parent):
        ttk.Label(parent, text="Results",
                  style="Head.TLabel").pack(pady=(8, 4), padx=6, anchor="w")

        # ── QCM last results ─────────────────────────────────────────────────
        qf = ttk.LabelFrame(parent, text="QCM — Last Run", padding=5)
        qf.pack(fill=tk.X, padx=4, pady=4)

        hdr = ttk.Frame(qf); hdr.pack(fill=tk.X)
        for txt, w in [("n", 4), ("f₀ (Hz)", 13), ("D", 10)]:
            ttk.Label(hdr, text=txt, width=w, style="Gold.TLabel").pack(side=tk.LEFT)

        for n in self.HARMONICS:
            r = ttk.Frame(qf); r.pack(fill=tk.X, pady=1)
            ttk.Label(r, text=str(n), width=4).pack(side=tk.LEFT)
            ttk.Label(r, textvariable=self._v_qcm_f0_disp[n],
                      style="Value.TLabel", width=13).pack(side=tk.LEFT, padx=1)
            ttk.Label(r, textvariable=self._v_qcm_D_disp[n],
                      style="Value.TLabel", width=10).pack(side=tk.LEFT)

        # ── Ellipsometry current values ───────────────────────────────────────
        ef = ttk.LabelFrame(parent, text="Ellipsometer — Current", padding=5)
        ef.pack(fill=tk.X, padx=4, pady=4)
        for lbl, var in [
            ("Thickness (Å):", self._v_ell_thick),
            ("MSE:",           self._v_ell_mse),
        ]:
            er = ttk.Frame(ef); er.pack(fill=tk.X, pady=1)
            ttk.Label(er, text=lbl, width=14).pack(side=tk.LEFT)
            ttk.Label(er, textvariable=var,
                      style="Value.TLabel", width=11).pack(side=tk.LEFT)

        # ── Mini log ─────────────────────────────────────────────────────────
        ttk.Label(parent, text="Output", style="Head.TLabel").pack(
            pady=(10, 2), padx=6, anchor="w")
        self._mini_log = scrolledtext.ScrolledText(
            parent, bg=INP_BG, fg="#AAFFAA",
            font=("Courier", 8), wrap=tk.WORD, state="normal")
        self._mini_log.pack(fill=tk.BOTH, expand=True, padx=4, pady=(0, 4))

    # =========================================================================
    # sark_dict / ell_dict  wiring
    # =========================================================================

    def _make_sark_dict(self):
        """Construct the dict that nanovna.py functions read/write."""
        bc_fields   = {str(n): TkIntWidget(self._v_qcm_bc[n])      for n in self.HARMONICS}
        bw_fields   = {str(n): TkIntWidget(self._v_qcm_bw[n])      for n in self.HARMONICS}
        n_on_fields = {str(n): TkCheckWidget(self._v_qcm_n_on[n])  for n in self.HARMONICS}
        f0_displays = {str(n): TkLabelWidget(self._v_qcm_f0_disp[n]) for n in self.HARMONICS}

        # Shared log widget (writes to both Log tab and right-pane mini-log)
        log_wrap = _DualTextWidget(self._log_widget, self._mini_log)

        # Button wrappers
        self._sark_w_meas = TkButtonWidget(self._btn_meas_bands)
        self._sark_w_find = TkButtonWidget(self._btn_find_res)

        # Allocate spectrum DataFrames if pandas is available
        if _HAS_PANDAS:
            qcm_data = {str(n): pd.DataFrame(index=range(10000))
                        for n in self.HARMONICS}
        else:
            qcm_data = {str(n): {} for n in self.HARMONICS}

        self.sark_dict: dict = {
            # ── device ──────────────────────────────────────────────────────
            "sark_dev":   None,
            "sark_busy":  False,
            "nth_qcm_loop": 0,
            # ── widgets ─────────────────────────────────────────────────────
            "output_box":        log_wrap,
            "set_f0":            TkIntWidget(self._v_qcm_f0),
            "set_band_points":   TkIntWidget(self._v_qcm_bpts),
            "set_qcm_averaging": TkIntWidget(self._v_qcm_avg),
            "dynamic_bc":        TkCheckWidget(self._v_qcm_dyn_bc),
            "measure_bands":     self._sark_w_meas,
            "find_resonances":   self._sark_w_find,
            "actual_frequency":  TkLabelWidget(self._v_qcm_freq),
            "qcm_rs":            TkLabelWidget(self._v_qcm_rs),
            "qcm_xs":            TkLabelWidget(self._v_qcm_xs),
            "sec_per_band":      TkLabelWidget(self._v_qcm_secband),
            "bc_fields":         bc_fields,
            "bw_fields":         bw_fields,
            "n_on_fields":       n_on_fields,
            "f0_displays":       f0_displays,
            # ── live data (written by background thread) ────────────────────
            "new_data":          None,
            "new_fit_data":      None,
            "band_range":        None,
            "_last_run_results": None,
            # ── CSV storage ─────────────────────────────────────────────────
            "qcm_data":    qcm_data,
            "save_file_dir": self._save_dir.get(),
            "sample_name": TkStrWidget(self._sample_name),
            "start_date":  self._start_date,
            # ── cross-link to ellipsometer (for auto-correlation) ───────────
            # Populated in _make_ell_dict() after ell_dict exists
            "ellips_dict": None,
        }

    def _make_ell_dict(self):
        """Construct the dict that woollam.py functions read/write."""
        log_wrap = _DualTextWidget(self._log_widget, self._mini_log)

        # Internal on/off checkbox var (checked/unchecked programmatically)
        self._ell_on_var = tk.BooleanVar(value=False)

        self.ell_dict: dict = {
            # ── device ──────────────────────────────────────────────────────
            "ellips_dev":      None,
            "ellips_reporter": None,
            "ellips_busy":     False,
            "seq_running":     False,
            "seq_count":       0,
            # ── widgets ─────────────────────────────────────────────────────
            "ellips_on":       TkCheckWidget(self._ell_on_var),
            "ellips_host":     TkStrWidget(self._v_ell_host),
            "output_box":      log_wrap,
            "ellips_status":   TkLabelWidget(self._v_ell_status),
            "ellips_thickness": TkLabelWidget(self._v_ell_thick),
            "ellips_mse":      TkLabelWidget(self._v_ell_mse),
            "ellips_savepath": TkStrWidget(self._v_ell_cepath),
            # ── data ────────────────────────────────────────────────────────
            "watch_parms":   [],
            "save_file_dir": self._save_dir.get(),
            "sample_name":   TkStrWidget(self._sample_name),
            "start_date":    self._start_date,
        }

        # Cross-link
        self.sark_dict["ellips_dict"] = self.ell_dict

    # =========================================================================
    # QCM handlers
    # =========================================================================

    def _toggle_qcm_connect(self):
        if self.sark_dict["sark_dev"] is not None:
            self._qcm_disconnect()
        else:
            self._qcm_connect()

    def _qcm_connect(self):
        if not _HAS_NANOVNA:
            messagebox.showerror(
                "Module not found",
                "nanovna.py is missing.\nPlace it in the same folder as this app.")
            return
        port = self._v_qcm_port.get().strip() or None
        try:
            dev = nanovna.NanoVNA(port=port)
            self.sark_dict["sark_dev"] = dev
            ver = dev.version()
            short = ver[:40] if len(ver) > 40 else ver
            self._v_qcm_status.set(f"QCM: {short}")
            self._btn_qcm_connect.config(text="Disconnect")
            self._log(f"QCM connected: {ver}", tag="qcm")
        except Exception as exc:
            self._log(f"QCM connection failed: {exc}", tag="err")
            messagebox.showerror("QCM Connection Error", str(exc))

    def _qcm_disconnect(self):
        try:
            if _HAS_NANOVNA:
                nanovna.sark_close(self.sark_dict["sark_dev"])
        except Exception:
            pass
        self.sark_dict["sark_dev"] = None
        self._v_qcm_status.set("QCM: Disconnected")
        self._btn_qcm_connect.config(text="Connect")
        self._log("QCM disconnected.", tag="qcm")

    def _find_resonances(self):
        if not self._qcm_ready():
            return
        self._sync_sark_dict()
        t = threading.Thread(
            target=nanovna.find_resonances,
            args=(self.sark_dict,), daemon=True)
        t.start()

    def _measure_bands(self):
        if not self._qcm_ready():
            return
        self._sync_sark_dict()
        t = threading.Thread(
            target=nanovna.measure_bands,
            args=(self.sark_dict,), daemon=True)
        t.start()

    def _qcm_ready(self) -> bool:
        if self.sark_dict["sark_dev"] is None:
            messagebox.showwarning("Not Connected", "Connect the NanoVNA first.")
            return False
        if self.sark_dict["sark_busy"]:
            self._log("A QCM measurement is already in progress.", tag="qcm")
            return False
        return True

    def _sync_sark_dict(self):
        """Refresh runtime-variable fields before starting a measurement."""
        self.sark_dict["save_file_dir"] = self._save_dir.get()
        self.sark_dict["start_date"]    = self._start_date

    # =========================================================================
    # Ellipsometry handlers
    # =========================================================================

    def _toggle_ell_connect(self):
        if self.ell_dict["ellips_dev"] is not None:
            self._ell_disconnect()
        else:
            self._ell_connect()

    def _ell_connect(self):
        if not _HAS_WOOLLAM:
            messagebox.showerror(
                "Module not found",
                "woollam.py is missing.\nPlace it in the same folder as this app.")
            return
        host = self._v_ell_host.get().strip() or None
        port = self._v_ell_port.get()
        try:
            dev = woollam.ell_open(host=host, port=port)
            self.ell_dict["ellips_dev"] = dev
            self._ell_on_var.set(True)
            ver = dev.version()
            self._v_ell_status.set("Ellipsometer: Connected")
            self._btn_ell_connect.config(text="Disconnect")
            self._log(f"Ellipsometer connected: {ver}", tag="ell")
            # Start async reporter for auto-fit notifications
            try:
                rep = woollam.AsyncReporter(dev.host, dev.port + 1)
                rep.start()
                self.ell_dict["ellips_reporter"] = rep
            except Exception as exc:
                self._log(f"AsyncReporter could not start: {exc}", tag="err")
        except Exception as exc:
            self._log(f"Ellipsometer connection failed: {exc}", tag="err")
            messagebox.showerror("Ellipsometer Connection Error", str(exc))

    def _ell_disconnect(self):
        try:
            rep = self.ell_dict.get("ellips_reporter")
            if rep is not None:
                rep.stop()
        except Exception:
            pass
        try:
            if _HAS_WOOLLAM:
                woollam.ell_close(self.ell_dict["ellips_dev"])
        except Exception:
            pass
        self.ell_dict["ellips_dev"]      = None
        self.ell_dict["ellips_reporter"] = None
        self.ell_dict["ellips_busy"]     = False
        self._ell_on_var.set(False)
        self._v_ell_status.set("Ellipsometer: Disconnected")
        self._btn_ell_connect.config(text="Connect")
        self._log("Ellipsometer disconnected.", tag="ell")

    def _ell_start_insitu(self):
        if not self._ell_ready():
            return
        self._sync_ell_dict()
        t = threading.Thread(
            target=woollam.start_insitu,
            args=(self.ell_dict,), daemon=True)
        t.start()

    def _ell_stop_insitu(self):
        if self.ell_dict["ellips_dev"] is None:
            return
        t = threading.Thread(
            target=woollam.stop_insitu,
            args=(self.ell_dict,), daemon=True)
        t.start()

    def _ell_measure_point(self):
        if not self._ell_ready():
            return
        self._sync_ell_dict()

        def _do():
            values = woollam.measure_point(self.ell_dict)
            # Update history from returned values dict
            thick_key = "thickness_1" if "thickness_1" in values else "thickness"
            thick_raw = values.get(thick_key, "")
            mse_raw   = values.get("mse", "")
            try:
                thick = float(thick_raw)
                mse   = float(mse_raw)
                self._ell_history["thickness"].append(thick)
                self._ell_history["mse"].append(mse)
                self._ell_history["idx"].append(len(self._ell_history["thickness"]))
                self.after(0, self._redraw_ell_plot)
            except (ValueError, TypeError):
                pass

        t = threading.Thread(target=_do, daemon=True)
        t.start()

    def _ell_ready(self) -> bool:
        if self.ell_dict["ellips_dev"] is None:
            messagebox.showwarning("Not Connected", "Connect the ellipsometer first.")
            return False
        return True

    def _sync_ell_dict(self):
        """Refresh runtime-variable fields in ell_dict."""
        self.ell_dict["save_file_dir"] = self._save_dir.get()
        self.ell_dict["start_date"]    = self._start_date
        raw = self._v_ell_watch.get().strip()
        self.ell_dict["watch_parms"] = (
            [p.strip() for p in raw.split(",") if p.strip()] if raw else []
        )

    # =========================================================================
    # Plot redraw methods
    # =========================================================================

    def _redraw_spec_plot(self):
        """Redraw QCM spectra tab from the cached new_data / new_fit_data."""
        raw = self.sark_dict.get("new_data")
        fit = self.sark_dict.get("new_fit_data")
        if raw is None:
            return

        n_sel = self._v_qcm_plot_n.get()

        self._ax_g.cla()
        self._ax_b.cla()
        style_ax(self._ax_g)
        style_ax(self._ax_b)

        # raw is [freq_MHz, G_mS]  (2 columns — set by nanovna.measure_band)
        freq_mhz = raw[:, 0]
        g_ms     = raw[:, 1]

        self._ax_g.plot(freq_mhz, g_ms, color=QCM_CLR, lw=1.3,
                        label="G (data)")
        if fit is not None:
            # fit is [freq_MHz, G_fit_mS]
            self._ax_g.plot(fit[:, 0], fit[:, 1], color=FIT_CLR,
                            lw=1.2, ls="--", label="BVD fit")
            self._ax_g.legend(fontsize=7, framealpha=0.3,
                              facecolor=DARK, edgecolor=BORDER,
                              labelcolor=TEXT)

        # Susceptance B is not in new_data; show a placeholder or skip
        self._ax_b.plot([], [], color=ACC3)
        self._ax_b.text(0.5, 0.5, "B(f) available after\nfull band saved to CSV",
                        transform=self._ax_b.transAxes,
                        ha="center", va="center", color=BORDER, fontsize=8)

        self._ax_g.set_title(f"Conductance G(f)  n={n_sel}", color=QCM_CLR, fontsize=9)
        self._ax_g.set_xlabel("f (MHz)", fontsize=8)
        self._ax_g.set_ylabel("G (mS)", fontsize=8)
        self._ax_b.set_title(f"Susceptance B(f)  n={n_sel}", color=QCM_CLR, fontsize=9)
        self._ax_b.set_xlabel("f (MHz)", fontsize=8)
        self._ax_b.set_ylabel("B (mS)", fontsize=8)

        try:
            self._fig_spec.tight_layout(pad=0.5)
        except Exception:
            pass
        self._canvas_spec.draw_idle()

    def _redraw_hist_plot(self):
        """Redraw Δf₀ and D history from _qcm_history."""
        self._ax_f0.cla()
        self._ax_D.cla()
        style_ax(self._ax_f0)
        style_ax(self._ax_D)

        cmap = plt.cm.viridis
        n_total = len(self.HARMONICS)

        for idx, n in enumerate(self.HARMONICS):
            f0s = self._qcm_history[n]["f0"]
            Ds  = self._qcm_history[n]["D"]
            if not f0s:
                continue
            xs    = list(range(len(f0s)))
            f0arr = np.array(f0s)
            df    = f0arr - f0arr[0]
            color = cmap(idx / max(n_total - 1, 1))
            kw    = dict(marker="o", ms=4, lw=1.2, color=color, label=f"n={n}")
            self._ax_f0.plot(xs, df, **kw)
            self._ax_D.plot(xs, Ds, **kw)

        self._ax_f0.set_title("Δf₀ vs Measurement", color=QCM_CLR, fontsize=9)
        self._ax_f0.set_xlabel("Measurement #", fontsize=8)
        self._ax_f0.set_ylabel("Δf (Hz)", fontsize=8)
        if any(self._qcm_history[n]["f0"] for n in self.HARMONICS):
            self._ax_f0.legend(fontsize=7, framealpha=0.3,
                               facecolor=DARK, edgecolor=BORDER, labelcolor=TEXT)

        self._ax_D.set_title("Dissipation D vs Measurement", color=QCM_CLR, fontsize=9)
        self._ax_D.set_xlabel("Measurement #", fontsize=8)
        self._ax_D.set_ylabel("D", fontsize=8)
        if any(self._qcm_history[n]["D"] for n in self.HARMONICS):
            self._ax_D.legend(fontsize=7, framealpha=0.3,
                              facecolor=DARK, edgecolor=BORDER, labelcolor=TEXT)

        try:
            self._fig_hist.tight_layout(pad=0.5)
        except Exception:
            pass
        self._canvas_hist.draw_idle()

    def _redraw_ell_plot(self):
        """Redraw ellipsometry thickness / MSE from _ell_history."""
        self._ax_thick.cla()
        self._ax_mse.cla()
        style_ax(self._ax_thick)
        style_ax(self._ax_mse)

        thick = self._ell_history["thickness"]
        mse   = self._ell_history["mse"]

        if thick:
            xs = list(range(len(thick)))
            self._ax_thick.plot(xs, thick, color=ELL_CLR,
                                marker="o", ms=4, lw=1.3)
        if mse:
            xs = list(range(len(mse)))
            self._ax_mse.plot(xs, mse, color=ACC3,
                              marker="s", ms=4, lw=1.3)

        self._ax_thick.set_title("Thickness vs Measurement",
                                 color=ELL_CLR, fontsize=9)
        self._ax_thick.set_xlabel("Measurement #", fontsize=8)
        self._ax_thick.set_ylabel("Thickness (Å)", fontsize=8)
        self._ax_mse.set_title("MSE vs Measurement", color=ELL_CLR, fontsize=9)
        self._ax_mse.set_xlabel("Measurement #", fontsize=8)
        self._ax_mse.set_ylabel("MSE", fontsize=8)

        try:
            self._fig_ell.tight_layout(pad=0.5)
        except Exception:
            pass
        self._canvas_ell.draw_idle()

    # =========================================================================
    # GUI refresh polling loop
    # =========================================================================

    def _poll_updates(self):
        """Called every POLL_MS ms on the main thread.  Detects new data
        written by background threads and updates plots / status labels."""

        # ── QCM live spectral data ────────────────────────────────────────────
        nd = self.sark_dict.get("new_data")
        if nd is not None and nd is not self._qcm_data_cache:
            self._qcm_data_cache    = nd
            nfd = self.sark_dict.get("new_fit_data")
            if nfd is not None:
                self._qcm_fitdata_cache = nfd
            self._redraw_spec_plot()

        # ── QCM completed run ────────────────────────────────────────────────
        last = self.sark_dict.get("_last_run_results")
        if last is not None and last is not self._qcm_last_results:
            self._qcm_last_results = last
            for n, (f0, D) in last.items():
                if isinstance(n, int) and n in self.HARMONICS:
                    self._qcm_history[n]["f0"].append(f0)
                    self._qcm_history[n]["D"].append(D)
                    self._v_qcm_D_disp[n].set(f"{D:.4g}")
            # Clear the sentinel so we don't re-process
            self.sark_dict["_last_run_results"] = None
            self._redraw_hist_plot()

        # ── Keep save_file_dir in sync ────────────────────────────────────────
        sd = self._save_dir.get()
        if self.sark_dict["save_file_dir"] != sd:
            self.sark_dict["save_file_dir"] = sd
            self.ell_dict["save_file_dir"]  = sd

        self.after(self.POLL_MS, self._poll_updates)

    # =========================================================================
    # Misc helpers
    # =========================================================================

    def _pick_save_dir(self):
        d = filedialog.askdirectory(initialdir=self._save_dir.get(),
                                    title="Select save directory")
        if d:
            self._save_dir.set(d)

    def _log(self, msg: str, tag: str = ""):
        """Append a timestamped message to both the Log tab and the mini-log."""
        ts  = datetime.now().strftime("%H:%M:%S")
        out = f"[{ts}]  {msg}"

        def _do():
            for widget in (self._log_widget, self._mini_log):
                widget.config(state="normal")
                widget.insert(tk.END, out + "\n", tag if tag else "")
                widget.see(tk.END)
        self.after(0, _do)

    def _on_close(self):
        """Graceful shutdown: close instruments, destroy window."""
        # QCM
        try:
            if _HAS_NANOVNA and self.sark_dict.get("sark_dev") is not None:
                nanovna.sark_close(self.sark_dict["sark_dev"])
        except Exception:
            pass
        # Ellipsometer
        try:
            rep = self.ell_dict.get("ellips_reporter")
            if rep is not None:
                rep.stop()
        except Exception:
            pass
        try:
            if _HAS_WOOLLAM and self.ell_dict.get("ellips_dev") is not None:
                woollam.ell_close(self.ell_dict["ellips_dev"])
        except Exception:
            pass
        # Close any dangling matplotlib figures
        try:
            plt.close("all")
        except Exception:
            pass
        self.destroy()


# ═══════════════════════════════════════════════════════════════════════════════
# DUAL TEXT WIDGET HELPER
# ═══════════════════════════════════════════════════════════════════════════════

class _DualTextWidget(_TkBase):
    """output_box wrapper that writes to two ScrolledText widgets simultaneously
    (the Log tab and the right-pane mini-log)."""

    def __init__(self, primary, secondary):
        self._p = primary
        self._s = secondary

    def append(self, text: str):
        def _do():
            ts  = datetime.now().strftime("%H:%M:%S")
            out = f"[{ts}]  {text}\n"
            for w in (self._p, self._s):
                w.config(state="normal")
                w.insert(tk.END, out)
                w.see(tk.END)
        self._schedule(_do)


# ═══════════════════════════════════════════════════════════════════════════════
# ENTRY POINT
# ═══════════════════════════════════════════════════════════════════════════════

if __name__ == "__main__":
    # Ensure nanovna / woollam can be found when the user double-clicks the file
    _here = Path(__file__).resolve().parent
    if str(_here) not in sys.path:
        sys.path.insert(0, str(_here))

    # Re-import after path fix (no-op if already imported above)
    if not _HAS_NANOVNA:
        try:
            import nanovna     # noqa: F811
            _HAS_NANOVNA = True
        except ImportError:
            pass

    if not _HAS_WOOLLAM:
        try:
            import woollam     # noqa: F811
            _HAS_WOOLLAM = True
        except ImportError:
            pass

    app = QCMEllipsApp()
    app.mainloop()
