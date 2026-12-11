# -*- coding: utf-8 -*-
"""
cards -- the modular technique boxes of the MultiMULES GUI.

Layout model (ModalFit style): a left rail toggles techniques on and off;
every enabled technique appears as a *card* in the centre grid.  Cards are

* **modular**   -- adding/removing a card never touches instrument state,
  because every control is a view onto a persistent qt_shim model;
* **repositionable** -- drag a card by its header to any slot in the grid;
* **self-contained** -- each card carries its connect checkbox, settings,
  action buttons and (where applicable) an embedded live plot.

``CARD_SPECS`` is the registry: adding a new instrument to the GUI means
adding one builder function and one entry there.
"""

import tkinter as tk
from tkinter import ttk

from . import tk_views as v
from .tk_views import PALETTE, FONT_SM, FONT_TITLE

CARD_WIDTH = 470          # px, fixed card width used for grid reflow


# ---------------------------------------------------------------------------
# card chrome
# ---------------------------------------------------------------------------

class Card(tk.Frame):
    """A technique box: drag-handle header + close button + body."""

    def __init__(self, grid, key, title, category):
        super().__init__(grid.inner, bg=PALETTE['card_edge'],
                         padx=1, pady=1)
        self.grid_owner = grid
        self.key = key

        self._frame = tk.Frame(self, bg=PALETTE['card'])
        self._frame.pack(fill='both', expand=True)

        header = tk.Frame(self._frame, bg=PALETTE['header'], cursor='fleur')
        header.pack(fill='x')
        self.header = header

        grip = tk.Label(header, text='\u2261', bg=PALETTE['header'],
                        fg=PALETTE['dim'], font=('Segoe UI', 12),
                        cursor='fleur')
        grip.pack(side='left', padx=(8, 4), pady=4)
        title_lbl = tk.Label(header, text=title, bg=PALETTE['header'],
                             fg=PALETTE['text'], font=FONT_TITLE,
                             cursor='fleur')
        title_lbl.pack(side='left', pady=4)
        badge = tk.Label(header, text=category.upper(),
                         bg=PALETTE['header'], fg=PALETTE['accent_dk'],
                         font=('Segoe UI', 8, 'bold'))
        badge.pack(side='left', padx=8)

        close = tk.Label(header, text='\u2715', bg=PALETTE['header'],
                         fg=PALETTE['dim'], font=FONT_SM, cursor='hand2',
                         padx=8)
        close.pack(side='right')
        close.bind('<Button-1>', lambda e: grid.app.hide_card(self.key))
        close.bind('<Enter>', lambda e: close.config(fg=PALETTE['bad']))
        close.bind('<Leave>', lambda e: close.config(fg=PALETTE['dim']))

        self.body = tk.Frame(self._frame, bg=PALETTE['card'],
                             padx=10, pady=8)
        self.body.pack(fill='both', expand=True)

        for w in (header, grip, title_lbl):
            w.bind('<ButtonPress-1>', self._drag_start)
            w.bind('<B1-Motion>', self._drag_motion)
            w.bind('<ButtonRelease-1>', self._drag_end)

    # -- drag & drop reposition --------------------------------------------
    def _drag_start(self, event):
        self.grid_owner.begin_drag(self)

    def _drag_motion(self, event):
        self.grid_owner.drag_to_pointer(self)

    def _drag_end(self, event):
        self.grid_owner.end_drag(self)


class CardGrid(ttk.Frame):
    """Scrollable, reflowing grid of Cards with drag-to-reorder."""

    def __init__(self, parent, app):
        super().__init__(parent)
        self.app = app
        self.cards = []                                  # ordered
        self._drag_last_slot = None

        self.canvas = tk.Canvas(self, bg=PALETTE['bg'],
                                highlightthickness=0)
        self.vsb = ttk.Scrollbar(self, orient='vertical',
                                 command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self.vsb.set)
        self.canvas.pack(side='left', fill='both', expand=True)
        self.vsb.pack(side='right', fill='y')

        self.inner = tk.Frame(self.canvas, bg=PALETTE['bg'])
        self._win = self.canvas.create_window((0, 0), window=self.inner,
                                              anchor='nw')
        self.inner.bind('<Configure>', lambda e: self.canvas.configure(
            scrollregion=self.canvas.bbox('all')))
        self.canvas.bind('<Configure>', self._on_canvas_resize)
        for w in (self.canvas, self.inner):
            w.bind('<MouseWheel>', self._on_wheel)       # Windows / mac
            w.bind('<Button-4>', self._on_wheel)         # X11
            w.bind('<Button-5>', self._on_wheel)
        self._cols = 2
        self._col_frames = []

    def _on_wheel(self, event):
        delta = -1 if getattr(event, 'num', 0) == 4 else 1
        if getattr(event, 'delta', 0):
            delta = -1 if event.delta > 0 else 1
        self.canvas.yview_scroll(delta, 'units')

    def _on_canvas_resize(self, event):
        self.canvas.itemconfigure(self._win, width=event.width)
        cols = max(1, event.width // (CARD_WIDTH + 16))
        if cols != self._cols:
            self._cols = cols
            self.reflow()

    # -- membership ----------------------------------------------------------
    def add_card(self, card, index=None):
        if index is None:
            self.cards.append(card)
        else:
            self.cards.insert(index, card)
        self.reflow()

    def remove_card(self, card):
        if card in self.cards:
            self.cards.remove(card)
        card.destroy()
        self.reflow()

    def reflow(self):
        """Masonry layout: keep self.cards order, place each card into the
        currently shortest column so no tall gaps appear."""
        for card in self.cards:
            card.pack_forget()
        while len(self._col_frames) < self._cols:
            f = tk.Frame(self.inner, bg=PALETTE['bg'])
            self._col_frames.append(f)
        for i, f in enumerate(self._col_frames):
            if i < self._cols:
                f.pack_forget()
                f.pack(side='left', fill='both', expand=True, anchor='n')
            else:
                f.pack_forget()
        heights = [0] * self._cols
        for card in self.cards:
            col = heights.index(min(heights))
            card.pack(in_=self._col_frames[col], padx=8, pady=8,
                      anchor='n', fill='x')
            card.lift(self._col_frames[col])   # cards created before the
            # column frames would otherwise be obscured by them (Tk
            # stacking rule for pack in_= non-parent containers)
            heights[col] += card.winfo_reqheight() + 16

    # -- drag & drop ----------------------------------------------------------
    def begin_drag(self, card):
        self._drag_last_slot = self.cards.index(card)
        card.configure(bg=PALETTE['accent'])

    def _pointer_slot(self):
        # root-window coordinates so it works with nested column frames
        px = self.inner.winfo_pointerx()
        py = self.inner.winfo_pointery()
        best, best_d = None, None
        for i, c in enumerate(self.cards):
            cx = c.winfo_rootx() + c.winfo_width() / 2
            cy = c.winfo_rooty() + c.winfo_height() / 2
            d = (px - cx) ** 2 + (py - cy) ** 2
            if best_d is None or d < best_d:
                best, best_d = i, d
        return best

    def drag_to_pointer(self, card):
        slot = self._pointer_slot()
        cur = self.cards.index(card)
        if slot is not None and slot != cur:
            self.cards.insert(slot, self.cards.pop(cur))
            self.reflow()
            self.inner.update_idletasks()

    def end_drag(self, card):
        card.configure(bg=PALETTE['card_edge'])
        self._drag_last_slot = None
        self.app.save_layout()


# ---------------------------------------------------------------------------
# small layout helpers used by the card builders
# ---------------------------------------------------------------------------

def _row(parent):
    f = tk.Frame(parent, bg=PALETTE['card'])
    f.pack(fill='x', pady=2, anchor='w')
    return f


def _lab(parent, text, dim=True):
    lbl = tk.Label(parent, text=text, bg=PALETTE['card'],
                   fg=PALETTE['dim'] if dim else PALETTE['text'],
                   font=FONT_SM)
    lbl.pack(side='left', padx=(0, 3))
    return lbl


def _btn(parent, text, cmd, model=None):
    if model is not None:
        b = v.attach_button(parent, model, cmd)
        b.configure(text=text)
    else:
        b = ttk.Button(parent, text=text, command=cmd, style='Small.TButton')
    b.pack(side='left', padx=2)
    return b


def _sep(parent, text=''):
    f = tk.Frame(parent, bg=PALETTE['card'])
    f.pack(fill='x', pady=(6, 2))
    if text:
        tk.Label(f, text=text, bg=PALETTE['card'], fg=PALETTE['accent_dk'],
                 font=('Segoe UI', 8, 'bold')).pack(side='left')
    tk.Frame(f, bg=PALETTE['card_edge'], height=1
             ).pack(side='left', fill='x', expand=True, padx=6, pady=6)


def _unavailable(body, key, ctx):
    err = ctx.lib_errors.get(key)
    if not err:
        return False
    tk.Label(body, text='Module unavailable on this machine:',
             bg=PALETTE['card'], fg=PALETTE['bad'], font=FONT_SM
             ).pack(anchor='w')
    tk.Label(body, text=str(err), bg=PALETTE['card'], fg=PALETTE['dim'],
             font=FONT_SM, wraplength=CARD_WIDTH - 40, justify='left'
             ).pack(anchor='w')
    tk.Label(body, text='(Install the driver package on the lab PC; the '
             'rest of MultiMULES keeps running.)', bg=PALETTE['card'],
             fg=PALETTE['dim'], font=FONT_SM,
             wraplength=CARD_WIDTH - 40, justify='left').pack(anchor='w')
    return True


# ---------------------------------------------------------------------------
# card builders -- one per technique
# ---------------------------------------------------------------------------

def build_rh(body, ctx):
    ui, act = ctx.ui, ctx.act
    if _unavailable(body, 'rh200', ctx):
        return
    r = _row(body)
    v.attach_checkbox(r, ui.rh200_on, 'Connect RH-200').pack(side='left')
    _lab(r, '   RH now:')
    v.attach_display(r, ui.rh_display, width=8).pack(side='left')
    _lab(r, ' %   Setpoint:')
    v.attach_spin(r, ui.set_rh, width=6).pack(side='left')

    _sep(body, 'RH SEQUENCE  (rows with hold = 0 are ignored)')
    v.attach_table(body, ui.rh_table, col_width=10,
                   max_visible_rows=6).pack(fill='x')
    r = _row(body)
    _lab(r, 'Step to append:')
    v.attach_spin(r, ui.rh_to_add, width=6).pack(side='left')
    _btn(r, 'Add step', act['add_rh_step'])
    _btn(r, 'Clear', act['clear_rh_seq'])
    r = _row(body)
    _btn(r, '\u25b6 Run sequence', act['run_rh_seq'], model=ui.run_rh_seq)
    _btn(r, '\u25a0 Stop', act['stop_rh_seq'])
    _btn(r, 'Plot seq', act['plot_rh_seq'])
    _btn(r, 'Plot RH', act['plot_rh_now'])
    r = _row(body)
    _btn(r, 'Import\u2026', act['import_rh_seq'])
    _btn(r, 'Export\u2026', act['export_rh_seq'])
    r = _row(body)
    _lab(r, 'Step:')
    v.attach_display(r, ui.rh_seq_step, width=7).pack(side='left')
    _lab(r, ' Elapsed:')
    v.attach_display(r, ui.elapsed_rh_seq_time, width=8).pack(side='left')
    _lab(r, ' Total:')
    v.attach_display(r, ui.tot_rh_seq_time, width=8).pack(side='left')
    r = _row(body)
    _lab(r, 'Sequence ends:')
    v.attach_display(r, ui.seq_end_time_display, width=22).pack(side='left')
    _sep(body, 'LIVE')
    ctx.graphs['rh'].attach(body).pack(fill='x')


def build_vac(body, ctx):
    ui, act = ctx.ui, ctx.act
    if _unavailable(body, 'vac', ctx):
        return
    r = _row(body)
    v.attach_checkbox(r, ui.mks_on, 'MKS-651').pack(side='left')
    _lab(r, 'addr:')
    v.attach_entry(r, ui.mks_address, width=6).pack(side='left')
    _lab(r, '   Pressure:')
    v.attach_display(r, ui.pressure_display, width=10).pack(side='left')
    _lab(r, 'Torr')
    r = _row(body)
    v.attach_checkbox(r, ui.pressure_mode, 'Pressure mode').pack(side='left')
    _lab(r, ' set:')
    v.attach_spin(r, ui.set_pressure, width=8).pack(side='left')
    v.attach_checkbox(r, ui.valve_mode, '  Valve mode').pack(side='left')
    _lab(r, ' pos:')
    v.attach_spin(r, ui.set_valve_pos, width=6).pack(side='left')
    v.attach_display(r, ui.valve_pos_display, width=6).pack(side='left')

    _sep(body, 'MASS-FLOW CONTROLLERS')
    for n, on, addr, gas, sp, disp in (
            (1, ui.mfc1_on, ui.mfc1_address, ui.gas1, ui.mfc1_sp,
             ui.mfc1_display),
            (2, ui.mfc2_on, ui.mfc2_address, ui.gas2, ui.mfc2_sp,
             ui.mfc2_display)):
        r = _row(body)
        v.attach_checkbox(r, on, 'MFC-%d' % n).pack(side='left')
        _lab(r, 'addr:')
        v.attach_entry(r, addr, width=5).pack(side='left')
        _lab(r, ' gas:')
        v.attach_combo(r, gas, width=5).pack(side='left')
        _lab(r, ' set:')
        v.attach_spin(r, sp, width=7).pack(side='left')
        _lab(r, ' flow:')
        v.attach_display(r, disp, width=8).pack(side='left')
    r = _row(body)
    _lab(r, 'MFC-3 set:')
    v.attach_spin(r, ui.mfc3_sp, width=7).pack(side='left')
    _lab(r, ' flow:')
    v.attach_display(r, ui.mfc3_display, width=8).pack(side='left')

    _sep(body, 'TURBO PUMP')
    r = _row(body)
    v.attach_checkbox(r, ui.turbo_on, 'Turbovac 90i').pack(side='left')
    _lab(r, 'addr:')
    v.attach_entry(r, ui.turbo_address, width=6).pack(side='left')
    v.attach_checkbox(r, ui.run_turbo, ' Run').pack(side='left')
    v.attach_checkbox(r, ui.turbo_auto_on, ' Auto').pack(side='left')
    _lab(r, ' speed:')
    v.attach_display(r, ui.turbo_speed, width=8).pack(side='left')

    _sep(body, 'PRESSURE SEQUENCE  (rows with hold = 0 are ignored)')
    v.attach_table(body, ui.vac_table, col_width=8,
                   max_visible_rows=5).pack(fill='x')
    r = _row(body)
    _btn(r, '\u25b6 Run sequence', act['run_vac_seq'], model=ui.run_vac_seq)
    _btn(r, '\u25a0 Stop', act['stop_vac_seq'])
    _btn(r, 'Plot seq', act['plot_vac_seq'])
    _btn(r, 'Clear', act['clear_vac_seq'])
    _btn(r, 'Import\u2026', act['import_vac_seq'])
    _btn(r, 'Export\u2026', act['export_vac_seq'])
    r = _row(body)
    _lab(r, 'Step:')
    v.attach_display(r, ui.vac_seq_step, width=7).pack(side='left')
    _lab(r, ' Elapsed:')
    v.attach_display(r, ui.elapsed_vac_seq_time, width=8).pack(side='left')
    _lab(r, ' Total:')
    v.attach_display(r, ui.tot_vac_seq_time, width=8).pack(side='left')
    r = _row(body)
    _lab(r, 'Sequence ends:')
    v.attach_display(r, ui.vac_seq_end_time_display, width=22
                     ).pack(side='left')
    _sep(body, 'LIVE')
    ctx.graphs['pressure'].attach(body).pack(fill='x')


def build_qcm(body, ctx):
    ui, act = ctx.ui, ctx.act
    if _unavailable(body, 'sark', ctx):
        return
    r = _row(body)
    v.attach_checkbox(r, ui.sark_on, 'Connect NanoVNA').pack(side='left')
    _lab(r, ' device:')
    v.attach_entry(r, ui.qcm_device, width=22).pack(side='left')
    _lab(r, ' (blank = USB on this machine)')
    r = _row(body)
    _lab(r, ' f0:')
    v.attach_spin(r, ui.set_f0, width=4).pack(side='left')
    _lab(r, 'MHz  pts/band:')
    v.attach_spin(r, ui.set_band_points, width=6).pack(side='left')
    _lab(r, ' avg:')
    v.attach_spin(r, ui.set_qcm_averaging, width=4).pack(side='left')
    r = _row(body)
    v.attach_checkbox(r, ui.dynamic_bc, 'Dynamic band centers'
                      ).pack(side='left')
    _lab(r, '  s/band:')
    v.attach_display(r, ui.sec_per_band, width=6).pack(side='left')
    _lab(r, ' f now:')
    v.attach_display(r, ui.actual_frequency, width=11).pack(side='left')
    r = _row(body)
    _lab(r, 'Rs:')
    v.attach_display(r, ui.qcm_rs, width=10).pack(side='left')
    _lab(r, '  Xs:')
    v.attach_display(r, ui.qcm_xs, width=10).pack(side='left')

    _sep(body, 'HARMONICS  (on | center Hz | width Hz | measured f0)')
    grid = tk.Frame(body, bg=PALETTE['card'])
    grid.pack(fill='x')
    for col, n in enumerate(['1', '3', '5', '7', '9',
                             '11', '13', '15', '17']):
        rr, cc = divmod(col, 2)
        cell = tk.Frame(grid, bg=PALETTE['card'])
        cell.grid(row=rr, column=cc, sticky='w', padx=2, pady=1)
        v.attach_checkbox(cell, ui.n_on_fields[n], 'n=%s' % n
                          ).pack(side='left')
        v.attach_spin(cell, ui.bc_fields[n], width=9).pack(side='left')
        v.attach_spin(cell, ui.bw_fields[n], width=6).pack(side='left')
        v.attach_display(cell, ui.f0_displays[n], width=9).pack(side='left')

    r = _row(body)
    _btn(r, 'Find resonances', act['find_resonances'],
         model=ui.find_resonances)
    _btn(r, 'Measure bands', act['measure_bands'], model=ui.measure_bands)
    _btn(r, 'Plot \u0394f', act['plot_deltaf'])
    _btn(r, 'Plot \u0394D', act['plot_deltad'])
    _btn(r, 'Spectra', act['plot_qcm_spectra'])
    _btn(r, 'Clear', act['clear_qcm_data'])
    r = _row(body)
    v.attach_checkbox(r, ui.qcm_rh_seq, 'Measure during RH sequence'
                      ).pack(side='left')
    v.attach_checkbox(r, ui.qcm_vac_seq, '  during vacuum sequence'
                      ).pack(side='left')
    _sep(body, 'LIVE')
    nb = ttk.Notebook(body)
    nb.pack(fill='x')
    sweep = tk.Frame(nb, bg=PALETTE['card'])
    fit = tk.Frame(nb, bg=PALETTE['card'])
    nb.add(sweep, text='Sweep')
    nb.add(fit, text='Fit')
    ctx.graphs['qcm'].attach(sweep).pack(fill='x')
    ctx.graphs['qcm_fit'].attach(fit).pack(fill='x')


def build_ellips(body, ctx):
    ui, act = ctx.ui, ctx.act
    if _unavailable(body, 'woollam', ctx):
        return
    r = _row(body)
    v.attach_checkbox(r, ui.ellips_on, 'Connect (TCP/IP)').pack(side='left')
    _lab(r, ' host:')
    v.attach_entry(r, ui.ellips_host, width=14).pack(side='left')
    _lab(r, ' status:')
    v.attach_display(r, ui.ellips_status, width=12).pack(side='left')
    r = _row(body)
    _lab(r, 'Save path on CompleteEASE PC:')
    v.attach_entry(r, ui.ellips_savepath, width=30).pack(side='left',
                                                         fill='x')
    r = _row(body)
    _lab(r, 'Thickness:')
    v.attach_display(r, ui.ellips_thickness, width=10).pack(side='left')
    _lab(r, '  MSE:')
    v.attach_display(r, ui.ellips_mse, width=8).pack(side='left')
    _lab(r, '  Seq:')
    v.attach_display(r, ui.ellips_seq_progress, width=12).pack(side='left')

    _sep(body, 'IN-SITU ACQUISITION')
    r = _row(body)
    _btn(r, '\u25b6 Start in-situ', act['ellips_start_insitu'])
    _btn(r, '\u25a0 Stop in-situ', act['ellips_stop_insitu'])
    _btn(r, '\u25cf Snap one point', act['ellips_measure_point'])

    _sep(body, 'CORRELATED QCM + ELLIPSOMETRY')
    r = _row(body)
    v.attach_checkbox(r, ui.ellips_with_qcm, 'Pair with QCM'
                      ).pack(side='left')
    _lab(r, ' interval (s):')
    v.attach_spin(r, ui.ellips_interval, width=5).pack(side='left')
    _lab(r, ' duration (min):')
    v.attach_spin(r, ui.ellips_duration, width=5).pack(side='left')
    r = _row(body)
    _btn(r, '\u25b6 Run correlated seq', act['ellips_run_sequence'])
    _btn(r, '\u25a0 Stop seq', act['ellips_stop_sequence'])
    r = _row(body)
    v.attach_checkbox(
        r, ui.ellips_rh_seq,
        'Fire correlated point on its own interval during RH sequence'
    ).pack(side='left')
    _sep(body, 'FILE TRANSFER (TCP/IP)')
    r = _row(body)
    _lab(r, 'Agent port:')
    v.attach_spin(r, ui.ellips_xfer_port, width=6).pack(side='left')
    _lab(r, ' token:')
    v.attach_entry(r, ui.ellips_xfer_token, width=10).pack(side='left')
    _lab(r, ' status:')
    v.attach_display(r, ui.ellips_xfer_status, width=20).pack(side='left')
    r = _row(body)
    _lab(r, 'Source dir on PC:')
    v.attach_entry(r, ui.ellips_xfer_dir, width=26).pack(side='left',
                                                         fill='x')
    _lab(r, ' (blank = the CE save path folder)')
    r = _row(body)
    _lab(r, 'File types:')
    v.attach_entry(r, ui.ellips_xfer_patterns, width=18).pack(side='left')
    _lab(r, ' subfolder:')
    v.attach_entry(r, ui.ellips_xfer_subdir, width=10).pack(side='left')
    r = _row(body)
    _lab(r, 'Local data path:')
    v.attach_display(r, ui.ellips_xfer_dest, width=34).pack(side='left')
    r = _row(body)
    _btn(r, '\u2b07 Fetch now', act['ellips_fetch_files'])
    _btn(r, 'Test agent', act['ellips_test_agent'])
    _btn(r, 'Open data folder', act['ellips_open_data_dir'])
    r = _row(body)
    v.attach_checkbox(r, ui.ellips_xfer_auto,
                      'Fetch automatically when an acquisition ends'
                      ).pack(side='left')
    r = _row(body)
    v.attach_checkbox(r, ui.ellips_xfer_delete,
                      'Delete from the PC after a verified copy'
                      ).pack(side='left')

    tk.Label(body, text='Spectra are written on the CompleteEASE PC; '
             'MultiMULES injects shared timestamps and RH markers so the '
             'files merge onto the common clock, then copies them here '
             'over TCP. Run  python filexfer.py --serve --root C:\\Data  '
             'on that PC first; copies are SHA-256 verified and files '
             'already present are skipped.', bg=PALETTE['card'],
             fg=PALETTE['dim'], font=FONT_SM,
             wraplength=CARD_WIDTH - 40, justify='left'
             ).pack(anchor='w', pady=(6, 0))


def build_eis(body, ctx):
    ui, act = ctx.ui, ctx.act
    if _unavailable(body, 'eis', ctx):
        return
    r = _row(body)
    v.attach_checkbox(r, ui.eis_on, 'Connect Solartron 1260'
                      ).pack(side='left')
    _lab(r, ' GPIB addr:')
    v.attach_entry(r, ui.solartron_address, width=5).pack(side='left')
    r = _row(body)
    _lab(r, 'Freq from:')
    v.attach_combo(r, ui.start_eis_freq, width=10).pack(side='left')
    _lab(r, ' to:')
    v.attach_combo(r, ui.end_eis_freq, width=10).pack(side='left')
    _lab(r, ' Hz   points:')
    v.attach_spin(r, ui.eis_points, width=5).pack(side='left')
    r = _row(body)
    _lab(r, 'AC bias (V):')
    v.attach_spin(r, ui.ac_bias, width=6).pack(side='left')
    _lab(r, ' DC offset (V):')
    v.attach_spin(r, ui.dc_offset, width=6).pack(side='left')
    _lab(r, ' avg:')
    v.attach_spin(r, ui.eis_averaging, width=4).pack(side='left')
    _lab(r, ' pause (s):')
    v.attach_spin(r, ui.pause_after_eis, width=5).pack(side='left')
    r = _row(body)
    _lab(r, '|Z|:')
    v.attach_display(r, ui.actual_eis_z, width=11).pack(side='left')
    _lab(r, ' f:')
    v.attach_display(r, ui.actual_eis_freq, width=10).pack(side='left')
    _lab(r, ' \u03c6:')
    v.attach_display(r, ui.actual_eis_phase, width=8).pack(side='left')
    r = _row(body)
    _lab(r, 'Last spectrum time:')
    v.attach_display(r, ui.eis_time, width=10).pack(side='left')

    r = _row(body)
    _btn(r, '\u25cf Measure EIS', act['measure_eis'])
    _btn(r, 'Preview freqs', act['preview_eis_freqs'])
    _btn(r, 'Clear', act['clear_ac_data'])
    r = _row(body)
    _btn(r, 'Plot |Z|', act['plot_z'])
    _btn(r, 'Phase', act['plot_phase'])
    _btn(r, 'Nyquist', act['plot_nyquist'])
    _btn(r, 'Low-f |Z| vs t', act['plot_low_freq_z'])
    r = _row(body)
    v.attach_checkbox(r, ui.eis_rh_seq, 'Measure during RH sequence'
                      ).pack(side='left')
    v.attach_checkbox(r, ui.eis_vac_seq, '  during vacuum sequence'
                      ).pack(side='left')
    _sep(body, 'LIVE')
    ctx.graphs['eis'].attach(body).pack(fill='x')


def build_keith(body, ctx):
    ui, act = ctx.ui, ctx.act
    if _unavailable(body, 'keith', ctx):
        return
    r = _row(body)
    v.attach_checkbox(r, ui.keithley_on, 'Connect Keithley 2400'
                      ).pack(side='left')
    _lab(r, ' VISA addr:')
    v.attach_entry(r, ui.keith_address, width=8).pack(side='left')
    r = _row(body)
    _lab(r, 'Bias (V):')
    v.attach_spin(r, ui.set_bias, width=6).pack(side='left')
    _lab(r, ' Max bias (V):')
    v.attach_spin(r, ui.max_bias, width=6).pack(side='left')
    _lab(r, ' steps:')
    v.attach_spin(r, ui.voltage_steps, width=5).pack(side='left')
    r = _row(body)
    _lab(r, 'C-V sweep rates (V/s, csv):')
    v.attach_entry(r, ui.cv_sweep_rates, width=14).pack(side='left')
    _lab(r, ' pause (s):')
    v.attach_spin(r, ui.set_keith_pause, width=5).pack(side='left')
    r = _row(body)
    v.attach_checkbox(r, ui.measure_current_now,
                      'Measure current continuously').pack(side='left')
    _lab(r, '  bias:')
    v.attach_display(r, ui.actual_bias, width=8).pack(side='left')
    _lab(r, ' I:')
    v.attach_display(r, ui.current_display, width=11).pack(side='left')

    r = _row(body)
    _btn(r, 'I-V now', act['measure_iv'], model=ui.measure_iv_now)
    _btn(r, 'C-V now', act['measure_cv'], model=ui.measure_cv_now)
    _btn(r, 'Preview I-V biases', act['preview_iv_biases'])
    _btn(r, 'Preview C-V', act['preview_cv_biases'])
    r = _row(body)
    _btn(r, 'View I-V data', act['view_iv_data'])
    _btn(r, 'View C-V', act['view_cv_data'])
    _btn(r, 'View bias-seq', act['view_bs_data'])
    _btn(r, 'Clear', act['clear_dc_data'])
    r = _row(body)
    _btn(r, 'I-V max vs t', act['iv_max_vs_time'])
    _btn(r, 'C-V max vs t', act['cv_max_vs_time'])
    _btn(r, 'C-V area vs t', act['cv_area_vs_time'])
    _btn(r, 'Plot I vs t', act['plot_current'])

    _sep(body, 'BIAS SEQUENCE  (rows with hold = 0 are ignored)')
    v.attach_table(body, ui.bias_seq_table, col_width=10,
                   max_visible_rows=4).pack(fill='x')
    r = _row(body)
    _btn(r, '\u25b6 Run bias sequence', act['measure_bias_seq'],
         model=ui.measure_bias_seq_now)
    _btn(r, 'Preview seq', act['preview_bias_seq'])
    r = _row(body)
    _lab(r, 'During RH seq:')
    v.attach_checkbox(r, ui.iv_rh_seq, 'I-V').pack(side='left')
    v.attach_checkbox(r, ui.cv_rh_seq, 'C-V').pack(side='left')
    v.attach_checkbox(r, ui.bs_rh_seq, 'bias-seq').pack(side='left')
    r = _row(body)
    _lab(r, 'During vac seq:')
    v.attach_checkbox(r, ui.iv_vac_seq, 'I-V').pack(side='left')
    v.attach_checkbox(r, ui.cv_vac_seq, 'C-V').pack(side='left')
    v.attach_checkbox(r, ui.bs_vac_seq, 'bias-seq').pack(side='left')
    _sep(body, 'LIVE')
    ctx.graphs['keith'].attach(body).pack(fill='x')


def build_spec(body, ctx):
    ui, act = ctx.ui, ctx.act
    if _unavailable(body, 'spec', ctx):
        return
    r = _row(body)
    v.attach_checkbox(r, ui.spec_on, 'Connect USB4000').pack(side='left')
    _lab(r, ' integration (ms):')
    v.attach_spin(r, ui.spec_int_time, width=7).pack(side='left')
    _lab(r, ' pause (s):')
    v.attach_spin(r, ui.set_spec_pause, width=5).pack(side='left')
    r = _row(body)
    _lab(r, 'Max intensity:')
    v.attach_display(r, ui.max_intensity, width=9).pack(side='left')
    _lab(r, ' \u03bb at max:')
    v.attach_display(r, ui.wavelength_at_max, width=9).pack(side='left')
    r = _row(body)
    _btn(r, '\u25cf Acquire spectrum', act['get_opt_spectrum'],
         model=ui.get_opt_spectrum)
    _btn(r, 'Plot spectra', act['plot_opt_spectra'])
    _btn(r, 'Clear', act['clear_optical_data'])
    r = _row(body)
    v.attach_checkbox(r, ui.optical_rh_seq, 'Measure during RH sequence'
                      ).pack(side='left')
    v.attach_checkbox(r, ui.optical_vac_seq, '  during vacuum sequence'
                      ).pack(side='left')
    _sep(body, 'LIVE')
    ctx.graphs['spec'].attach(body).pack(fill='x')


def build_probe(body, ctx):
    ui, act = ctx.ui, ctx.act
    if _unavailable(body, 'rhmeter', ctx):
        return
    tk.Label(body, text='Sper Scientific 800021 RH / temperature probe '
             '(read-only environmental reference).', bg=PALETTE['card'],
             fg=PALETTE['dim'], font=FONT_SM,
             wraplength=CARD_WIDTH - 40, justify='left').pack(anchor='w')
    r = _row(body)
    v.attach_checkbox(r, ui.rhmeter_on, 'Connect probe').pack(side='left')
    _lab(r, ' port:')
    v.attach_entry(r, ui.rhmeter_port, width=8).pack(side='left')
    r = _row(body)
    _lab(r, 'RH:')
    v.attach_display(r, ui.probe_rh_display, width=8).pack(side='left')
    _lab(r, ' %    T:')
    v.attach_display(r, ui.probe_temp_display, width=8).pack(side='left')
    _lab(r, ' \u00b0C')
    _btn(r, '   Read now', act['read_probe'])


# ---------------------------------------------------------------------------
# registry: key -> (title, category, builder)   -- extend to add instruments
# ---------------------------------------------------------------------------

CARD_SPECS = {
    'rh':     ('RH-200 Humidity Generator', 'driver',   build_rh),
    'vac':    ('Vacuum & Gas Flow',         'driver',   build_vac),
    'qcm':    ('QCM \u00b7 NanoVNA',        'detector', build_qcm),
    'ellips': ('Ellipsometer \u00b7 Woollam M-2000', 'detector',
               build_ellips),
    'eis':    ('Impedance \u00b7 Solartron 1260', 'detector', build_eis),
    'keith':  ('DC Electrical \u00b7 Keithley 2400', 'detector',
               build_keith),
    'spec':   ('Optical Spectrometer \u00b7 USB4000', 'detector',
               build_spec),
    'probe':  ('RH / Temp Probe', 'detector', build_probe),
}

# shorter labels for the (fixed-width) left rail
RAIL_TITLES = {
    'rh':     'RH-200 Humidity',
    'vac':    'Vacuum & Gas Flow',
    'qcm':    'QCM \u00b7 NanoVNA',
    'ellips': 'Ellipsometer \u00b7 M-2000',
    'eis':    'Impedance \u00b7 Solartron',
    'keith':  'DC \u00b7 Keithley 2400',
    'spec':   'Optical \u00b7 USB4000',
    'probe':  'RH / Temp Probe',
}

CARD_ORDER = ['rh', 'vac', 'qcm', 'ellips', 'eis', 'keith', 'spec', 'probe']
