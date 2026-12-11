# -*- coding: utf-8 -*-
"""
app -- the MultiMULES main window (tkinter).

This is the tkinter port of ``IMES.py``.  The instrument logic is the
*unchanged* ``imes_libs`` package: every widget the instrument modules
expect lives on ``self.ui`` as a qt_shim model with the same name it had
in the old Qt Designer .ui file, and the settings dictionaries handed to
the modules are copied from IMES.py.  What changed is purely the shell:

* PyQt main window  ->  tkinter window with a ModalFit-style layout
  (left technique rail, centre grid of draggable technique cards,
  shared output log at the bottom);
* QTimer main loop  ->  ``root.after`` main loop;
* pyqtgraph pop-ups ->  matplotlib plots embedded in each card.

Instrument modules are imported individually and guarded, so a missing
driver package (seabreeze, pymeasure, nidaqmx, ...) disables one card
instead of the whole program.
"""

import os
import sys
import time
import configparser
from threading import Thread
from types import SimpleNamespace

import numpy as np
import pandas as pd

import tkinter as tk
from tkinter import ttk, filedialog

from . import qt_shim
from . import tk_views as v
from .tk_views import PALETTE, FONT_SM, LivePlot
from .cards import (Card, CardGrid, CARD_SPECS, CARD_ORDER,
                    RAIL_TITLES)

# qt_shim.install() has been called by the launcher; import imes_libs now.
_LIB_NAMES = ('ops', 'rh200', 'vac', 'eis', 'spec', 'keith',
              'woollam', 'rhmeter', 'filexfer')


def _import_libs():
    libs, errors = {}, {}
    for name in _LIB_NAMES + ('nanovna',):
        key = 'sark' if name == 'nanovna' else name
        try:
            try:
                mod = __import__('imes_libs.%s' % name, fromlist=[name])
            except ImportError:
                mod = __import__(name)
            libs[key] = mod
        except Exception as exc:                 # missing driver package etc.
            libs[key] = None
            errors[key] = exc
    return libs, errors


LAYOUT_FILE = os.path.join(os.path.expanduser('~'), '.multimules_layout.ini')
LOGO_FILE = 'MultiMULES_logo.png'

# Default place for data files: ../data/<YYYYMMDD> relative to the folder
# holding MultiMULES.py, i.e. Instrumentation/data/20260101. One folder per
# day, created on first use, so a run never has to begin with a file dialog.
# MULES_DATA_ROOT overrides the ../data part.
DATA_ROOT = os.environ.get('MULES_DATA_ROOT') or os.path.normpath(
    os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                 '..', 'data'))


def default_data_dir(when=None):
    """Today's data folder (not created)."""
    return os.path.join(DATA_ROOT, time.strftime('%Y%m%d', time.localtime(when)))


class App(object):

    # =====================================================================
    # construction
    # =====================================================================

    def __init__(self, root):
        self.root = root
        root.title('MultiMULES \u2014 MultiModal Unified Laboratory '
                   'Equipment System')
        root.geometry('1500x920')
        root.minsize(1100, 700)
        v.init_style(root)

        self.libs, self.lib_errors = _import_libs()
        for key, err in self.lib_errors.items():
            print('MultiMULES: %s module unavailable: %r' % (key, err))

        # state flags (as in IMES.__init__)
        self.eis_busy = False
        self.sark_busy = False
        self.keith_busy = False
        self.spec_busy = False
        self.ellips_busy = False
        self.rhmeter_dev = None
        self.rh_task_dict = None
        self.rh_seq_running = False
        self.vac_seq_running = False
        self._probe_last_read = 0.0

        self.timer = qt_shim.QTimer()
        self.start_time = time.time()
        self.start_date = time.strftime('%Y-%m-%d_%H-%M_')
        self.save_file_dir = None

        # master dataframe to hold all data (verbatim from IMES.py)
        self.df = pd.DataFrame(
            columns=['date', 'time', 'pressure', 'pressure_setpoint',
                     'mfc1', 'mfc2', 'rh', 'rh_setpoint',
                     'temp', 'bias', 'current', 'max_iv_current',
                     'max_cv_current', 'cv_area', 'low_freq_z',
                     'note', 'save'],
            data=np.full((100000, 17), '', dtype=str))
        self.df_i = 0

        self.iv_df = pd.DataFrame()
        self.cv_df = pd.DataFrame()
        self.bs_df = pd.DataFrame()
        self.eis_df = pd.DataFrame()
        self.optical_df = pd.DataFrame()
        self.qcm_data = {str(i): pd.DataFrame() for i in range(1, 19, 2)}
        self.qcm_data['params'] = pd.DataFrame(
            data=np.full((10000, 19), ''),
            columns=['time', 'f_1', 'f_3', 'f_5', 'f_7', 'f_9',
                     'f_11', 'f_13', 'f_15', 'f_17',
                     'd_1', 'd_3', 'd_5', 'd_7', 'd_9',
                     'd_11', 'd_13', 'd_15', 'd_17'])

        self._build_models()
        self._build_dicts()
        self._build_graphs()
        self._build_window()
        self._wire_checkboxes()
        self._load_layout()

        if int(pd.__version__.split('.')[0]) >= 3:
            self.ui.output_box.append(
                'WARNING: pandas >= 3 detected. The instrument modules '
                'use chained assignment, which pandas 3 ignores; install '
                'pandas < 3 (pip install "pandas<3") so data logging '
                'works.')
        self.ui.output_box.append('Welcome to MultiMULES.')
        self.ui.output_box.append(
            'Toggle techniques in the left rail; drag a card by its '
            'header to reposition it.')

        root.protocol('WM_DELETE_WINDOW', self.quit_app)
        root.after(300, self._startup_save_dir)
        root.after(int(self.timer.interval), self.main_loop)

    # ---------------------------------------------------------------------
    # models: one qt_shim widget per old .ui object name
    # ---------------------------------------------------------------------

    def _build_models(self):
        Q = qt_shim
        ui = SimpleNamespace()

        def add(name, widget):
            widget.setObjectName(name)
            setattr(ui, name, widget)
            return widget

        # ---- global / ops ------------------------------------------------
        add('output_box', Q.QTextBrowser())
        add('sample_name', Q.QLineEdit('sample'))
        add('save_data_now', Q.QCheckBox(False))
        add('set_main_loop_delay', Q.QSpinBox(1000, 100, 60000, 100))
        add('main_loop_counter_display', Q.QLabel('0'))
        add('rows_of_saved_data', Q.QLabel('0'))
        add('export_settings_at_seq', Q.QCheckBox(True))
        add('create_report_on_quit', Q.QCheckBox(False))

        # ---- vacuum / flow -------------------------------------------------
        add('mks_on', Q.QCheckBox())
        add('mks_address', Q.QLineEdit('COM3'))
        add('pressure_display', Q.QLabel())
        add('pressure_mode', Q.QCheckBox(True))
        add('valve_mode', Q.QCheckBox(False))
        add('set_pressure', Q.QDoubleSpinBox(760.0, 1e-4, 1000.0, 1.0))
        add('set_valve_pos', Q.QDoubleSpinBox(50.0, 0.0, 100.0, 1.0))
        add('valve_pos_display', Q.QLabel())
        add('gas1', Q.QComboBox(['N2', 'Ar', 'O2', 'CO2', 'H2', 'air',
                                 'He']))
        add('gas2', Q.QComboBox(['N2', 'Ar', 'O2', 'CO2', 'H2', 'air',
                                 'He']))
        add('mfc1_on', Q.QCheckBox())
        add('mfc2_on', Q.QCheckBox())
        add('mfc1_address', Q.QLineEdit('COM16'))
        add('mfc2_address', Q.QLineEdit('COM17'))
        add('mfc1_sp', Q.QDoubleSpinBox(0.0, 0.0, 500.0, 1.0))
        add('mfc2_sp', Q.QDoubleSpinBox(0.0, 0.0, 500.0, 1.0))
        add('mfc3_sp', Q.QDoubleSpinBox(0.0, 0.0, 500.0, 1.0))
        add('mfc1_display', Q.QLabel())
        add('mfc2_display', Q.QLabel())
        add('mfc3_display', Q.QLabel())
        add('turbo_on', Q.QCheckBox())
        add('turbo_address', Q.QLineEdit('COM8'))
        add('run_turbo', Q.QCheckBox())
        add('turbo_auto_on', Q.QCheckBox())
        add('turbo_speed', Q.QLabel())
        add('vac_table', Q.QTableWidget(30, 4, [
            'Hold (min)', 'Press (Torr)', 'MFC1 (sccm)', 'MFC2 (sccm)']))
        add('run_vac_seq', Q.QPushButton('Run sequence'))
        add('stop_vac_seq', Q.QPushButton('Stop'))
        add('vac_seq_step', Q.QLabel())
        add('tot_vac_seq_time', Q.QLabel())
        add('elapsed_vac_seq_time', Q.QLabel())
        add('vac_seq_end_time_display', Q.QLabel())
        add('menu_vacuum', Q.QLabel())               # enable-state only

        # ---- RH-200 -----------------------------------------------------
        add('rh200_on', Q.QCheckBox())
        add('rh_display', Q.QLabel())
        add('set_rh', Q.QDoubleSpinBox(2.0, 0.0, 100.0, 1.0))
        add('rh_to_add', Q.QDoubleSpinBox(20.0, 0.0, 100.0, 5.0))
        add('rh_table', Q.QTableWidget(30, 2, ['Hold (min)',
                                               'Setpoint (%)']))
        add('run_rh_seq', Q.QPushButton('Run sequence'))
        add('rh_seq_step', Q.QLabel())
        add('tot_rh_seq_time', Q.QLabel())
        add('elapsed_rh_seq_time', Q.QLabel())
        add('seq_end_time_display', Q.QLabel())
        add('menu_rh', Q.QLabel())

        # ---- EIS ----------------------------------------------------------
        freqs = ['1,000,000', '100,000', '10,000', '1,000', '100', '10',
                 '1', '0.1', '0.01']
        add('eis_on', Q.QCheckBox())
        add('solartron_address', Q.QLineEdit('4'))
        add('start_eis_freq', Q.QComboBox(freqs, 0))
        add('end_eis_freq', Q.QComboBox(freqs, 6))
        add('eis_points', Q.QSpinBox(50, 5, 500, 5))
        add('eis_averaging', Q.QSpinBox(1, 1, 20))
        add('ac_bias', Q.QDoubleSpinBox(0.1, 0.001, 3.0, 0.01))
        add('dc_offset', Q.QDoubleSpinBox(0.0, -10.0, 10.0, 0.1))
        add('pause_after_eis', Q.QSpinBox(0, 0, 3600, 1))
        add('actual_eis_z', Q.QLabel())
        add('actual_eis_freq', Q.QLabel())
        add('actual_eis_phase', Q.QLabel())
        add('eis_time', Q.QLabel())
        add('eis_rh_seq', Q.QCheckBox())
        add('eis_vac_seq', Q.QCheckBox())

        # ---- Keithley ------------------------------------------------------
        add('keithley_on', Q.QCheckBox())
        add('keith_address', Q.QLineEdit('24'))
        add('set_bias', Q.QDoubleSpinBox(1.0, -20.0, 20.0, 0.1))
        add('max_bias', Q.QDoubleSpinBox(1.0, -20.0, 20.0, 0.1))
        add('voltage_steps', Q.QSpinBox(20, 2, 500))
        add('cv_sweep_rates', Q.QLineEdit('0.1, 0.5, 1'))
        add('set_keith_pause', Q.QSpinBox(0, 0, 3600, 1))
        add('measure_current_now', Q.QCheckBox())
        add('actual_bias', Q.QLabel())
        add('current_display', Q.QLabel())
        add('measure_iv_now', Q.QPushButton('I-V'))
        add('measure_cv_now', Q.QPushButton('C-V'))
        add('measure_bias_seq_now', Q.QPushButton('Bias seq'))
        add('bias_seq_table', Q.QTableWidget(30, 2, ['Hold (min)',
                                                     'Bias (V)']))
        for name in ('iv_rh_seq', 'cv_rh_seq', 'bs_rh_seq',
                     'iv_vac_seq', 'cv_vac_seq', 'bs_vac_seq'):
            add(name, Q.QCheckBox())
        add('electrical_box', Q.QLabel())
        add('menu_electrical', Q.QLabel())

        # ---- QCM / NanoVNA -------------------------------------------------
        add('sark_on', Q.QCheckBox())
        add('set_f0', Q.QSpinBox(5, 1, 20))
        add('set_band_points', Q.QSpinBox(1001, 51, 3001, 50))
        add('set_qcm_averaging', Q.QSpinBox(1, 1, 10))
        add('dynamic_bc', Q.QCheckBox(True))
        add('sec_per_band', Q.QLabel())
        add('actual_frequency', Q.QLabel())
        add('qcm_rs', Q.QLabel())
        add('qcm_xs', Q.QLabel())
        add('find_resonances', Q.QPushButton('Find resonances'))
        add('measure_bands', Q.QPushButton('Measure bands'))
        add('qcm_box', Q.QLabel())
        add('qcm_rh_seq', Q.QCheckBox())
        # Blank = find the NanoVNA on this machine by USB id. Otherwise a
        # device path, or a bridge URL when the VNA is plugged into
        # someone else's machine (imes_libs/filexfer.py --serve-serial).
        add('qcm_device', Q.QLineEdit(os.environ.get('NANOVNA_PORT', '')))
        add('qcm_vac_seq', Q.QCheckBox())
        harmonics = ['1', '3', '5', '7', '9', '11', '13', '15', '17']
        ui.bc_fields, ui.bw_fields = {}, {}
        ui.n_on_fields, ui.f0_displays = {}, {}
        for n in harmonics:
            f0_hz = int(n) * 5000000
            ui.bc_fields[n] = add('bc_n%s' % n,
                                  Q.QSpinBox(f0_hz, 0, 10**9, 1000))
            ui.bw_fields[n] = add('bw_n%s' % n,
                                  Q.QSpinBox(5000 * (int(n) + 1) // 2,
                                             100, 10**7, 1000))
            ui.n_on_fields[n] = add('n%s_on' % n,
                                    Q.QCheckBox(n in ('1', '3', '5')))
            ui.f0_displays[n] = add('realf0_n%s' % n, Q.QLabel())

        # ---- ellipsometer ---------------------------------------------------
        default_host = ''
        if self.libs.get('woollam') is not None:
            default_host = getattr(self.libs['woollam'], 'ELLIPS_HOST', '')
        add('ellips_on', Q.QCheckBox())
        add('ellips_host', Q.QLineEdit(default_host or '192.168.1.10'))
        add('ellips_savepath', Q.QLineEdit(''))
        add('ellips_status', Q.QLabel())
        add('ellips_thickness', Q.QLabel())
        add('ellips_mse', Q.QLabel())
        add('ellips_seq_progress', Q.QLabel())
        add('ellips_with_qcm', Q.QCheckBox(True))
        add('ellips_interval', Q.QSpinBox(60, 1, 86400))
        add('ellips_duration', Q.QSpinBox(60, 1, 100000))
        add('ellips_rh_seq', Q.QCheckBox())
        # file transfer from the CompleteEASE PC (imes_libs/filexfer.py)
        xfer = self.libs.get('filexfer')
        add('ellips_xfer_port', Q.QSpinBox(
            getattr(xfer, 'XFER_PORT', 4455) if xfer else 4455, 1, 65535))
        add('ellips_xfer_dir', Q.QLineEdit(''))
        add('ellips_xfer_patterns', Q.QLineEdit(
            getattr(xfer, 'DEFAULT_PATTERNS', '*.SE;*.iSE;*.dat')
            if xfer else '*.SE;*.iSE;*.dat'))
        add('ellips_xfer_token', Q.QLineEdit(''))
        add('ellips_xfer_subdir', Q.QLineEdit(''))
        add('ellips_xfer_auto', Q.QCheckBox(True))
        add('ellips_xfer_delete', Q.QCheckBox(False))
        add('ellips_xfer_status', Q.QLabel('idle'))
        add('ellips_xfer_dest', Q.QLabel(''))

        # ---- spectrometer --------------------------------------------------
        add('spec_on', Q.QCheckBox())
        add('spec_int_time', Q.QSpinBox(100, 4, 60000, 10))
        add('set_spec_pause', Q.QSpinBox(1, 0, 3600, 1))
        add('max_intensity', Q.QLabel())
        add('wavelength_at_max', Q.QLabel())
        add('get_opt_spectrum', Q.QPushButton('Acquire'))
        add('optical_box', Q.QLabel())
        add('optical_rh_seq', Q.QCheckBox())
        add('optical_vac_seq', Q.QCheckBox())

        # ---- RH / temp probe -------------------------------------------------
        add('rhmeter_on', Q.QCheckBox())
        add('rhmeter_port', Q.QLineEdit('COM7'))
        add('probe_rh_display', Q.QLabel())
        add('probe_temp_display', Q.QLabel())

        self.ui = ui

    # ---------------------------------------------------------------------
    # settings dictionaries (ported verbatim from IMES.py where possible)
    # ---------------------------------------------------------------------

    def _build_dicts(self):
        ui = self.ui

        self.ops_dict = {
            'app': ui,
            'elapsed_time': 0,
            'timer': self.timer,
            'gas1': ui.gas1,
            'gas2': ui.gas2,
            'app_settings': None,
            'start_time': self.start_time,
            'start_date': self.start_date,
            'output_box': ui.output_box,
            'sample_name': ui.sample_name,
            'save_file_dir': self.save_file_dir,
            'save_data_now': ui.save_data_now,
            'rows_of_saved_data': ui.rows_of_saved_data,
            'set_main_loop_delay': ui.set_main_loop_delay,
            'main_loop_counter_display': ui.main_loop_counter_display}

        self.vac_dict = {
            'mks_dev': None, 'mfc1_dev': None, 'mfc2_dev': None,
            'mfc3_dev': None, 'turbo_dev': None,
            'gas1': ui.gas1, 'gas2': ui.gas2,
            'mks_on': ui.mks_on,
            'current_pressure': None,
            'mfc1_on': ui.mfc1_on, 'mfc2_on': ui.mfc2_on,
            'mfc1_sp': ui.mfc1_sp, 'mfc2_sp': ui.mfc2_sp,
            'mfc3_sp': ui.mfc3_sp,
            'turbo_on': ui.turbo_on, 'run_turbo': ui.run_turbo,
            'vac_table': ui.vac_table,
            'output_box': ui.output_box,
            'valve_mode': ui.valve_mode,
            'turbo_speed': ui.turbo_speed,
            'menu_vacuum': ui.menu_vacuum,
            'mks_address': ui.mks_address,
            'run_vac_seq': ui.run_vac_seq,
            'mfc1_address': ui.mfc1_address,
            'mfc2_address': ui.mfc2_address,
            'vac_seq_step': ui.vac_seq_step,
            'set_pressure': ui.set_pressure,
            'mfc1_display': ui.mfc1_display,
            'mfc2_display': ui.mfc2_display,
            'mfc3_display': ui.mfc3_display,
            'stop_vac_seq': ui.stop_vac_seq,
            'set_valve_pos': ui.set_valve_pos,
            'save_data_now': ui.save_data_now,
            'pressure_mode': ui.pressure_mode,
            'turbo_auto_on': ui.turbo_auto_on,
            'turbo_address': ui.turbo_address,
            'vac_seq_running': self.vac_seq_running,
            'pressure_display': ui.pressure_display,
            'tot_vac_seq_time': ui.tot_vac_seq_time,
            'valve_pos_display': ui.valve_pos_display,
            'elapsed_vac_seq_time': ui.elapsed_vac_seq_time,
            'vac_seq_end_time_display': ui.vac_seq_end_time_display}

        self.rh_dict = {
            'current_rh': None,
            'set_rh': ui.set_rh,
            'menu_rh': ui.menu_rh,
            'rh_table': ui.rh_table,
            'rh200_on': ui.rh200_on,
            'rh_to_add': ui.rh_to_add,
            'output_box': ui.output_box,
            'rh_display': ui.rh_display,
            'run_rh_seq': ui.run_rh_seq,
            'rh_task_dict': self.rh_task_dict,
            'rh_seq_step': ui.rh_seq_step,
            'rh_seq_running': self.rh_seq_running,
            'save_data_now': ui.save_data_now,
            'tot_rh_seq_time': ui.tot_rh_seq_time,
            'elapsed_rh_seq_time': ui.elapsed_rh_seq_time,
            'seq_end_time_display': ui.seq_end_time_display}

        self.eis_dict = {
            'eis_dev': None, 'new_data': None,
            'eis_df': self.eis_df,
            'eis_on': ui.eis_on,
            'eis_busy': self.eis_busy,
            'ac_bias': ui.ac_bias,
            'eis_time': ui.eis_time,
            'start_date': self.start_date,
            'dc_offset': ui.dc_offset,
            'end_freq': ui.end_eis_freq,
            'output_box': ui.output_box,
            'eis_points': ui.eis_points,
            'eis_rh_seq': ui.eis_rh_seq,
            'actual_z': ui.actual_eis_z,
            'eis_vac_seq': ui.eis_vac_seq,
            'averaging': ui.eis_averaging,
            'save_file_dir': self.save_file_dir,
            'start_freq': ui.start_eis_freq,
            'actual_freq': ui.actual_eis_freq,
            'actual_phase': ui.actual_eis_phase,
            'pause_after_eis': ui.pause_after_eis,
            'solartron_address': ui.solartron_address}

        self.spec_dict = {
            'new_data': None, 'spec_dev': None, 'spec_busy': False,
            'smoothing': None, 'spec_smoothing': None,
            'spec_on': ui.spec_on,
            'optical_df': self.optical_df,
            'start_date': self.start_date,
            'output_box': ui.output_box,
            'optical_box': ui.optical_box,
            'save_file_dir': self.save_file_dir,
            'spec_int_time': ui.spec_int_time,
            'max_intensity': ui.max_intensity,
            'set_spec_pause': ui.set_spec_pause,
            'measure_button': ui.get_opt_spectrum,
            'wavelength_at_max': ui.wavelength_at_max}

        self.keith_dict = {
            'new_data': None, 'keith_dev': None,
            'iv_df': self.iv_df, 'cv_df': self.cv_df, 'bs_df': self.bs_df,
            'keith_seq_running': False,
            'set_bias': ui.set_bias,
            'max_bias': ui.max_bias,
            'keith_busy': self.keith_busy,
            'start_date': self.start_date,
            'iv_rh_seq': ui.iv_rh_seq,
            'cv_rh_seq': ui.cv_rh_seq,
            'bs_rh_seq': ui.bs_rh_seq,
            'iv_vac_seq': ui.iv_vac_seq,
            'cv_vac_seq': ui.cv_vac_seq,
            'bs_vac_seq': ui.bs_vac_seq,
            'output_box': ui.output_box,
            'actual_bias': ui.actual_bias,
            'keithley_on': ui.keithley_on,
            'save_file_dir': self.save_file_dir,
            'voltage_steps': ui.voltage_steps,
            'keith_address': ui.keith_address,
            'cv_sweep_rates': ui.cv_sweep_rates,
            'measure_iv_now': ui.measure_iv_now,
            'measure_cv_now': ui.measure_cv_now,
            'bias_seq_table': ui.bias_seq_table,
            'electrical_box': ui.electrical_box,
            'current_display': ui.current_display,
            'menu_electrical': ui.menu_electrical,
            'pause_after_cycle': ui.set_keith_pause,
            'measure_current_now': ui.measure_current_now,
            'measure_bias_seq_now': ui.measure_bias_seq_now}

        self.sark_dict = {
            'new_data': None, 'sark_dev': None, 'nth_qcm_loop': 0,
            'qcm_rs': ui.qcm_rs, 'qcm_xs': ui.qcm_xs,
            'set_f0': ui.set_f0,
            'qcm_data': self.qcm_data,
            'sark_on': ui.sark_on,
            'qcm_device': ui.qcm_device,
            'qcm_box': ui.qcm_box,
            'sark_busy': self.sark_busy,
            'start_date': self.start_date,
            'sample_name': ui.sample_name,
            'dynamic_bc': ui.dynamic_bc,
            'output_box': ui.output_box,
            'save_file_dir': self.save_file_dir,
            'sec_per_band': ui.sec_per_band,
            'measure_bands': ui.measure_bands,
            'find_resonances': ui.find_resonances,
            'set_band_points': ui.set_band_points,
            'actual_frequency': ui.actual_frequency,
            'set_qcm_averaging': ui.set_qcm_averaging,
            'bc_fields': ui.bc_fields,
            'bw_fields': ui.bw_fields,
            'n_on_fields': ui.n_on_fields,
            'f0_displays': ui.f0_displays}

        self.ell_dict = {
            'ellips_dev': None,
            'ellips_reporter': None,
            'ellips_busy': self.ellips_busy,
            'ellips_on': ui.ellips_on,
            'ellips_host': ui.ellips_host,
            'ellips_savepath': ui.ellips_savepath,
            'ellips_status': ui.ellips_status,
            'ellips_thickness': ui.ellips_thickness,
            'ellips_mse': ui.ellips_mse,
            'ellips_with_qcm': ui.ellips_with_qcm,
            'ellips_interval': ui.ellips_interval,
            'ellips_duration': ui.ellips_duration,
            'ellips_seq_progress': ui.ellips_seq_progress,
            'ellips_xfer_port': ui.ellips_xfer_port,
            'ellips_xfer_dir': ui.ellips_xfer_dir,
            'ellips_xfer_patterns': ui.ellips_xfer_patterns,
            'ellips_xfer_token': ui.ellips_xfer_token,
            'ellips_xfer_subdir': ui.ellips_xfer_subdir,
            'ellips_xfer_auto': ui.ellips_xfer_auto,
            'ellips_xfer_delete': ui.ellips_xfer_delete,
            'ellips_xfer_status': ui.ellips_xfer_status,
            'seq_running': False,
            'seq_count': 0,
            'output_box': ui.output_box,
            'sample_name': ui.sample_name,
            'start_date': self.start_date,
            'save_file_dir': self.save_file_dir,
            'watch_parms': []}

        # cross-links used by nanovna.py for correlated measurements
        self.sark_dict['ellips_dict'] = self.ell_dict
        self.sark_dict['rh_dict'] = self.rh_dict

    def _build_graphs(self):
        self.press_graph = LivePlot('Pressure', 'Time (min)',
                                    'Press. (Torr)')
        self.qcm_graph = LivePlot('QCM', 'Freq. (MHz)', 'G (mS)',
                                  xmax=1000)
        self.qcm_fit_graph = LivePlot('QCM fitting', 'Freq. (MHz)',
                                      'G (mS)', xmax=1000)
        self.rh_graph = LivePlot('RH', 'Time (min)', 'RH (%)')
        self.eis_graph = LivePlot('EIS', 'Frequency (Hz)', 'Z (Ohm)')
        self.keith_graph_cv = LivePlot('Keithley', 'Voltage (V)',
                                       'Current (A)')
        self.spec_graph = LivePlot('Optical spectrum', 'Wavelength (nm)',
                                   'Intensity (counts)')
        self.graphs = {
            'pressure': self.press_graph, 'qcm': self.qcm_graph,
            'qcm_fit': self.qcm_fit_graph, 'rh': self.rh_graph,
            'eis': self.eis_graph, 'keith': self.keith_graph_cv,
            'spec': self.spec_graph}

    # ---------------------------------------------------------------------
    # window layout: header / rail / card grid / log
    # ---------------------------------------------------------------------

    def _build_window(self):
        root = self.root

        # ---- header with logo + branding -----------------------------------
        header = tk.Frame(root, bg=PALETTE['rail'])
        header.pack(fill='x')
        self._logo_img = self._load_logo(46)
        if self._logo_img is not None:
            tk.Label(header, image=self._logo_img, bg=PALETTE['rail']
                     ).pack(side='left', padx=(12, 8), pady=6)
        tk.Label(header, text='MultiMULES', bg=PALETTE['rail'],
                 fg='#ffffff', font=('Segoe UI', 16, 'bold')
                 ).pack(side='left', pady=6)
        tk.Label(header,
                 text='  MultiModal Unified Laboratory Equipment System',
                 bg=PALETTE['rail'], fg=PALETTE['rail_dim'],
                 font=('Segoe UI', 10)).pack(side='left', pady=6)
        self.clock_lbl = tk.Label(header, text='', bg=PALETTE['rail'],
                                  fg=PALETTE['rail_dim'], font=FONT_SM)
        self.clock_lbl.pack(side='right', padx=12)

        self._build_menubar()

        # ---- main split: rail | (cards over log) ------------------------------
        main = tk.Frame(root, bg=PALETTE['bg'])
        main.pack(fill='both', expand=True)

        rail = tk.Frame(main, bg=PALETTE['rail'], width=250)
        rail.pack(side='left', fill='y')
        rail.pack_propagate(False)
        self._build_rail(rail)

        right = tk.Frame(main, bg=PALETTE['bg'])
        right.pack(side='left', fill='both', expand=True)

        self.card_grid = CardGrid(right, self)
        self.card_grid.pack(fill='both', expand=True)

        logf = tk.Frame(right, bg=PALETTE['bg'])
        logf.pack(fill='x')
        tk.Label(logf, text='OUTPUT LOG', bg=PALETTE['bg'],
                 fg=PALETTE['dim'], font=('Segoe UI', 8, 'bold')
                 ).pack(anchor='w', padx=10)
        v.attach_log(logf, self.ui.output_box, height=7
                     ).pack(fill='x', padx=8, pady=(0, 8))

        self.cards = {}                                  # key -> Card

    def _load_logo(self, height):
        path = os.path.join(os.path.dirname(os.path.dirname(
            os.path.abspath(__file__))), LOGO_FILE)
        if not os.path.exists(path):
            path = LOGO_FILE
        try:
            from PIL import Image, ImageTk
            img = Image.open(path)
            w = int(img.width * height / img.height)
            return ImageTk.PhotoImage(img.resize((w, height)))
        except Exception:
            try:
                img = tk.PhotoImage(file=path)
                factor = max(1, img.height() // height)
                return img.subsample(factor, factor)
            except Exception:
                return None

    def _build_rail(self, rail):
        def head(text):
            tk.Label(rail, text=text, bg=PALETTE['rail'],
                     fg=PALETTE['rail_dim'],
                     font=('Segoe UI', 8, 'bold')
                     ).pack(anchor='w', padx=14, pady=(12, 2))

        head('TECHNIQUES \u2014 DRIVERS')
        self.rail_vars = {}
        for key in CARD_ORDER:
            title, cat, _ = CARD_SPECS[key]
            if cat != 'driver':
                continue
            self._rail_toggle(rail, key, RAIL_TITLES.get(key, title))
        head('TECHNIQUES \u2014 DETECTORS')
        for key in CARD_ORDER:
            title, cat, _ = CARD_SPECS[key]
            if cat != 'detector':
                continue
            self._rail_toggle(rail, key, RAIL_TITLES.get(key, title))

        head('EXPERIMENT')
        gf = tk.Frame(rail, bg=PALETTE['rail'])
        gf.pack(fill='x', padx=14)

        tk.Label(gf, text='Sample name', bg=PALETTE['rail'],
                 fg=PALETTE['rail_fg'], font=FONT_SM).pack(anchor='w')
        v.attach_entry(gf, self.ui.sample_name, width=24
                       ).pack(anchor='w', pady=(0, 6))

        ttk.Button(gf, text='Set save directory\u2026',
                   command=self.set_file_save_directory,
                   style='Small.TButton').pack(anchor='w')
        self.save_dir_lbl = tk.Label(gf, text='(not set)',
                                     bg=PALETTE['rail'],
                                     fg=PALETTE['rail_dim'], font=FONT_SM,
                                     wraplength=210, justify='left')
        self.save_dir_lbl.pack(anchor='w', pady=(2, 6))

        v.attach_checkbox(gf, self.ui.save_data_now,
                          'Save data continuously',
                          style='Rail.TCheckbutton').pack(anchor='w')

        r = tk.Frame(gf, bg=PALETTE['rail'])
        r.pack(anchor='w', pady=(6, 0))
        tk.Label(r, text='Loop delay (ms)', bg=PALETTE['rail'],
                 fg=PALETTE['rail_fg'], font=FONT_SM).pack(side='left')
        v.attach_spin(r, self.ui.set_main_loop_delay, width=6
                      ).pack(side='left', padx=6)

        r = tk.Frame(gf, bg=PALETTE['rail'])
        r.pack(anchor='w', pady=(6, 0))
        tk.Label(r, text='Loop #', bg=PALETTE['rail'], width=10,
                 anchor='w', fg=PALETTE['rail_fg'], font=FONT_SM
                 ).pack(side='left')
        v.attach_display(r, self.ui.main_loop_counter_display, width=8
                         ).pack(side='left', padx=4)
        r = tk.Frame(gf, bg=PALETTE['rail'])
        r.pack(anchor='w', pady=(4, 0))
        tk.Label(r, text='Saved rows', bg=PALETTE['rail'], width=10,
                 anchor='w', fg=PALETTE['rail_fg'], font=FONT_SM
                 ).pack(side='left')
        v.attach_display(r, self.ui.rows_of_saved_data, width=8
                         ).pack(side='left', padx=4)

        style = ttk.Style(self.root)
        style.configure('Rail.TCheckbutton', background=PALETTE['rail'],
                        foreground=PALETTE['rail_fg'], font=FONT_SM)
        style.map('Rail.TCheckbutton',
                  background=[('active', PALETTE['rail'])],
                  foreground=[('active', PALETTE['rail_fg'])])

    def _rail_toggle(self, rail, key, title):
        var = tk.BooleanVar(master=rail, value=False)
        self.rail_vars[key] = var
        cb = ttk.Checkbutton(
            rail, text=title, variable=var, style='Rail.TCheckbutton',
            command=lambda k=key, vv=var:
                (self.show_card(k) if vv.get() else self.hide_card(k)))
        cb.pack(anchor='w', padx=14, pady=1)

    def _build_menubar(self):
        menubar = tk.Menu(self.root)
        filem = tk.Menu(menubar, tearoff=0)
        filem.add_command(label='Set file save directory\u2026',
                          command=self.set_file_save_directory)
        filem.add_command(label='View file save directory',
                          command=self.view_file_save_dir)
        filem.add_command(label='View app start time',
                          command=self.view_app_starttime)
        filem.add_separator()
        filem.add_command(label='List connected devices',
                          command=self.list_devices)
        filem.add_command(label='Export settings',
                          command=self.export_settings)
        filem.add_command(label='Import settings\u2026',
                          command=self.import_settings)
        self._exp_var = tk.BooleanVar(
            master=self.root, value=self.ui.export_settings_at_seq.isChecked())
        filem.add_checkbutton(
            label='Export settings at sequence start',
            variable=self._exp_var,
            command=lambda: self.ui.export_settings_at_seq._user_set(
                self._exp_var.get()))
        filem.add_separator()
        filem.add_command(label='Create Origin report',
                          command=self.create_report)
        self._rep_var = tk.BooleanVar(
            master=self.root, value=self.ui.create_report_on_quit.isChecked())
        filem.add_checkbutton(
            label='Create report on quit', variable=self._rep_var,
            command=lambda: self.ui.create_report_on_quit._user_set(
                self._rep_var.get()))
        filem.add_separator()
        filem.add_command(label='Quit', command=self.quit_app)
        menubar.add_cascade(label='File', menu=filem)

        modm = tk.Menu(menubar, tearoff=0)
        for key in CARD_ORDER:
            title, cat, _ = CARD_SPECS[key]
            modm.add_command(
                label='Show %s' % title,
                command=lambda k=key: self.show_card(k))
        menubar.add_cascade(label='Modules', menu=modm)
        self.root.config(menu=menubar)

    # ---------------------------------------------------------------------
    # card management (add / remove / persist layout)
    # ---------------------------------------------------------------------

    def show_card(self, key, save=True):
        if key in self.cards:
            return
        title, cat, builder = CARD_SPECS[key]
        card = Card(self.card_grid, key, title, cat)
        ctx = SimpleNamespace(ui=self.ui, act=self.actions,
                              graphs=self.graphs, libs=self.libs,
                              lib_errors=self.lib_errors)
        builder(card.body, ctx)
        self.cards[key] = card
        self.card_grid.add_card(card)
        self.rail_vars[key].set(True)
        if save:
            self.save_layout()

    def hide_card(self, key):
        card = self.cards.pop(key, None)
        if card is None:
            return
        # detach embedded graphs so they can re-attach on next show
        for g in self.graphs.values():
            if g._widget is not None and str(g._widget).startswith(str(card)):
                g.detach()
        self.card_grid.remove_card(card)
        self.rail_vars[key].set(False)
        self.save_layout()

    def save_layout(self):
        cp = configparser.ConfigParser()
        order = [c.key for c in self.card_grid.cards]
        cp['layout'] = {'cards': ','.join(order)}
        try:
            with open(LAYOUT_FILE, 'w') as fh:
                cp.write(fh)
        except OSError:
            pass

    def _load_layout(self):
        default = ['rh', 'qcm', 'ellips']
        order = default
        try:
            cp = configparser.ConfigParser()
            cp.read(LAYOUT_FILE)
            raw = cp.get('layout', 'cards', fallback=None)
            if raw is not None:
                order = [k for k in raw.split(',') if k in CARD_SPECS]
        except configparser.Error:
            pass
        for key in order:
            self.show_card(key, save=False)

    # =====================================================================
    # actions exposed to cards (ported from IMES.py methods)
    # =====================================================================

    @property
    def actions(self):
        if not hasattr(self, '_actions'):
            self._actions = {
                # RH
                'add_rh_step': self.add_rh_step,
                'clear_rh_seq': self.clear_rh_seq,
                'import_rh_seq': self.import_rh_seq,
                'export_rh_seq': self.export_rh_seq,
                'run_rh_seq': self.run_rh_seq,
                'stop_rh_seq': self.stop_rh_seq,
                'plot_rh_seq': self.plot_rh_seq,
                'plot_rh_now': self.plot_rh,
                # vacuum
                'run_vac_seq': self.run_vac_seq,
                'stop_vac_seq': self.stop_vac_seq,
                'plot_vac_seq': self.plot_vac_seq,
                'clear_vac_seq': self.clear_vac_seq,
                'import_vac_seq': self.import_vac_seq,
                'export_vac_seq': self.export_vac_seq,
                'plot_pressure': self.plot_pressure,
                # QCM
                'find_resonances': self.find_resonances,
                'measure_bands': self.measure_bands,
                'plot_deltaf': self.plot_deltaf,
                'plot_deltad': self.plot_deltad,
                'plot_qcm_spectra': self.plot_qcm_spectra,
                'clear_qcm_data': self.clear_qcm_data,
                # ellipsometer
                'ellips_start_insitu': self.ellips_start_insitu,
                'ellips_stop_insitu': self.ellips_stop_insitu,
                'ellips_measure_point': self.ellips_measure_point,
                'ellips_run_sequence': self.ellips_run_sequence,
                'ellips_stop_sequence': self.ellips_stop_sequence,
                'ellips_fetch_files': self.ellips_fetch_files,
                'ellips_test_agent': self.ellips_test_agent,
                'ellips_open_data_dir': self.view_file_save_dir,
                # EIS
                'measure_eis': self.measure_eis,
                'preview_eis_freqs': self.preview_eis_freqs,
                'plot_z': self.plot_z,
                'plot_phase': self.plot_phase,
                'plot_nyquist': self.plot_nyquist,
                'plot_low_freq_z': self.plot_low_freq_z,
                'clear_ac_data': self.clear_ac_data,
                # Keithley
                'measure_iv': self.measure_iv,
                'measure_cv': self.measure_cv,
                'measure_bias_seq': self.measure_bias_seq,
                'preview_bias_seq': self.plot_bias_seq,
                'preview_iv_biases': self.print_iv_biases,
                'preview_cv_biases': self.print_cv_biases,
                'view_iv_data': self.view_iv_data,
                'view_cv_data': self.view_cv_data,
                'view_bs_data': self.view_bs_data,
                'iv_max_vs_time': self.iv_max_vs_time,
                'cv_max_vs_time': self.cv_max_vs_time,
                'cv_area_vs_time': self.cv_area_vs_time,
                'plot_current': self.plot_current,
                'clear_dc_data': self.clear_dc_data,
                # optical
                'get_opt_spectrum': self.get_optical_spectrum,
                'plot_opt_spectra': self.plot_optical_spectra,
                'clear_optical_data': self.clear_optical_data,
                # probe
                'read_probe': self.read_probe,
            }
        return self._actions

    def _wire_checkboxes(self):
        ui = self.ui
        ui.eis_on.connect_changed(self.eis_checked)
        ui.mks_on.connect_changed(self.mks_checked)
        ui.sark_on.connect_changed(self.sark_checked)
        ui.spec_on.connect_changed(self.spec_checked)
        ui.mfc1_on.connect_changed(self.mfc1_checked)
        ui.mfc2_on.connect_changed(self.mfc2_checked)
        ui.turbo_on.connect_changed(self.turbo_checked)
        ui.rh200_on.connect_changed(self.rh200_checked)
        ui.keithley_on.connect_changed(self.keithley_checked)
        ui.ellips_on.connect_changed(self.ellips_checked)
        ui.rhmeter_on.connect_changed(self.rhmeter_checked)

    # ---------------------------------------------------------------------
    # main loop (port of IMES.main_loop, driven by root.after)
    # ---------------------------------------------------------------------

    def main_loop(self):
        try:
            qt_shim.process_ui_queue()
            self.clock_lbl.configure(text=time.strftime('%H:%M:%S'))
            if self.save_file_dir is not None:
                self._main_loop_body()
        except Exception as exc:
            self.ui.output_box.append('Main-loop error: %r' % (exc,))
        finally:
            delay = int(self.ui.set_main_loop_delay.value())
            self.timer.interval = delay
            self.root.after(delay, self.main_loop)

    def _main_loop_body(self):
        ops, woollam = self.libs.get('ops'), self.libs.get('woollam')

        # set and measure RH
        self.set_rh()
        if self.rh_dict['rh200_on'].isChecked():
            if self.rh_dict['current_rh'] is not None:
                self.rh_graph.append_data([
                    self.ops_dict['elapsed_time'],
                    self.rh_dict['current_rh']])
                self.rh_graph.show()

        # control and measure vacuum chamber pressure
        self.vac_main()
        if self.vac_dict['mks_on'].isChecked():
            if self.vac_dict['current_pressure'] is not None:
                self.press_graph.append_data([
                    self.ops_dict['elapsed_time'],
                    self.vac_dict['current_pressure']])
                self.press_graph.show()

        # measure and plot electrical current
        if self.ui.keithley_on.isChecked():
            if self.ui.measure_current_now.isChecked():
                self.measure_current()
            if self.keith_dict['keith_busy']:
                if self.keith_dict['new_data'] is not None:
                    self.keith_graph_cv.add_data(self.keith_dict['new_data'])
                    self.keith_graph_cv.show()

        # show EIS plot
        if self.eis_dict['eis_on'].isChecked():
            if self.eis_dict['eis_busy']:
                if self.eis_dict['new_data'] is not None:
                    self.eis_graph.add_data(self.eis_dict['new_data'])
                    self.eis_graph.show()

        # show QCM plot
        if self.sark_dict['sark_on'].isChecked():
            if self.sark_dict['sark_busy']:
                if self.sark_dict['new_data'] is not None:
                    self.qcm_graph.xmax = len(self.sark_dict['new_data'])
                    self.qcm_graph.add_data(
                        self.sark_dict['new_data'],
                        xrange=self.sark_dict.get('band_range'))
                    self.qcm_graph.show()
            if self.sark_dict.get('new_fit_data') is not None:
                fit_data = self.sark_dict['new_fit_data']
                self.sark_dict['new_fit_data'] = None
                self.qcm_fit_graph.xmax = len(fit_data)
                self.qcm_fit_graph.add_data(fit_data)
                self.qcm_fit_graph.show()

        # show optical spectrometer plot
        if self.spec_dict['spec_on'].isChecked():
            if self.spec_dict['new_data'] is not None:
                self.spec_graph.xmax = len(self.spec_dict['new_data'])
                self.spec_graph.add_data(self.spec_dict['new_data'])
                self.spec_graph.show()

        # RH / temp probe polling (every 3 s minimum, per device manual)
        self._poll_probe()

        # push current RH into the CompleteEASE in-situ data file
        if (woollam is not None
                and self.ell_dict['ellips_on'].isChecked()
                and self.ell_dict['ellips_dev'] is not None
                and self.rh_dict['current_rh'] is not None):
            woollam.push_parm(self.ell_dict, 'RH',
                              '%.2f' % self.rh_dict['current_rh'])

        # ---- vacuum sequence hooks ----------------------------------------
        if self.vac_dict['vac_seq_running']:
            self.keith_vac_seq()
            self.eis_vac_seq()
            if self.ui.qcm_vac_seq.isChecked():
                if not self.sark_dict['sark_busy']:
                    self.measure_bands()
            if self.ui.optical_vac_seq.isChecked():
                if not self.spec_dict['spec_busy']:
                    self.optical_vac_seq()

        # ---- RH sequence hooks --------------------------------------------
        if self.rh_dict['rh_seq_running']:
            self.keith_rh_seq()
            self.eis_rh_seq()
            if self.ui.qcm_rh_seq.isChecked():
                if not self.sark_dict['sark_busy']:
                    self.measure_bands()
            if self.ui.optical_rh_seq.isChecked():
                if not self.spec_dict['spec_busy']:
                    self.optical_rh_seq()
            self.ellips_rh_seq()

        # update fields, normal operations, and saving
        if ops is not None:
            self.df, self.df_i = ops.main_loop_update(
                self.ops_dict, self.df, self.df_i)

    # ---------------------------------------------------------------------
    # ops / file handling
    # ---------------------------------------------------------------------

    def _startup_save_dir(self):
        """Use today's default data folder so the main loop can start
        immediately; File > Set file save directory still overrides it."""
        path = default_data_dir()
        try:
            if not os.path.isdir(path):
                os.makedirs(path)
            self._apply_save_dir(path)
            self.ui.output_box.append(
                'Data files go to today\u2019s folder: %s' % path)
            self.ui.output_box.append(
                'Change it with File > Set file save directory.')
        except OSError as exc:
            self.ui.output_box.append(
                'Could not create the default data folder %s (%s).' %
                (path, exc))
            self.ui.output_box.append('Select a directory for saving data '
                                      'files.')
            self.set_file_save_directory()

    def set_file_save_directory(self):
        path = filedialog.askdirectory(
            title='Create or select directory for data files.')
        if not path:
            self.ui.output_box.append(
                'No save directory set; instruments idle until one is '
                'chosen (File > Set file save directory).')
            return
        self._apply_save_dir(str(path))
        self.ui.output_box.append('Save file directory set to:')
        self.ui.output_box.append(self.save_file_dir)

    def _apply_save_dir(self, path):
        """Point every instrument dict (and the transfer destination
        readout) at one local folder."""
        self.save_file_dir = path
        for d in (self.ops_dict, self.eis_dict, self.spec_dict,
                  self.keith_dict, self.sark_dict, self.ell_dict):
            d['save_file_dir'] = self.save_file_dir
        self.save_dir_lbl.configure(text=self.save_file_dir)
        self.ui.ellips_xfer_dest.setText(self.save_file_dir)

    def list_devices(self):
        if self.libs.get('ops'):
            self.libs['ops'].list_devices(self.ops_dict)

    def create_report(self):
        if self.libs.get('ops'):
            Thread(target=self.libs['ops'].create_report,
                   args=(self.ops_dict,)).start()

    def view_file_save_dir(self):
        if self.libs.get('ops'):
            self.libs['ops'].view_file_save_dir(
                {'output_box': self.ui.output_box,
                 'save_file_dir': self.save_file_dir})

    def view_app_starttime(self):
        if self.libs.get('ops'):
            self.libs['ops'].view_app_starttime(self.ops_dict)

    def export_settings(self):
        if self.libs.get('ops') and self.save_file_dir:
            self.libs['ops'].export_settings(self.ops_dict)

    def import_settings(self):
        if not self.libs.get('ops'):
            return
        path = filedialog.askopenfilename(
            title='Select experiment settings file',
            filetypes=[('INI files', '*.ini'), ('All files', '*')])
        if path:
            self.libs['ops'].import_settings(self.ops_dict, path)

    def quit_app(self):
        self.ui.measure_current_now.setChecked(False)

        def _safe(fn, label):
            try:
                fn()
            except Exception as e:
                print('Error closing %s: %s' % (label, e))

        libs = self.libs
        if self.ui.keithley_on.isChecked() and libs.get('keith'):
            _safe(lambda: libs['keith'].close(self.keith_dict['keith_dev']),
                  'Keithley')
        if self.ui.sark_on.isChecked() and libs.get('sark'):
            _safe(lambda: libs['sark'].sark_close(self.sark_dict['sark_dev']),
                  'NanoVNA')
        if self.ell_dict['ellips_on'].isChecked() and libs.get('woollam'):
            _safe(lambda: libs['woollam'].ell_close(
                self.ell_dict['ellips_dev']), 'Ellipsometer')
        if self.ui.rhmeter_on.isChecked() and libs.get('rhmeter'):
            _safe(lambda: libs['rhmeter'].close(self.rhmeter_dev),
                  'RH meter')
        if self.rh_dict.get('rh_task_dict') and libs.get('rh200'):
            _safe(lambda: libs['rh200'].close(self.rh_dict['rh_task_dict']),
                  'RH-200')
        if self.ui.eis_on.isChecked():
            _safe(lambda: self.eis_dict['eis_dev'].close(), 'EIS')
        if self.ui.mks_on.isChecked():
            _safe(lambda: self.vac_dict['mks_dev'].close(), 'MKS')
        if self.ui.mfc1_on.isChecked():
            _safe(lambda: self.vac_dict['mfc1_dev'].close(), 'MFC-1')
        if self.ui.mfc2_on.isChecked():
            _safe(lambda: self.vac_dict['mfc2_dev'].close(), 'MFC-2')
        if self.ui.turbo_on.isChecked():
            _safe(lambda: self.vac_dict['turbo_dev'].close(), 'Turbo')

        if self.ui.create_report_on_quit.isChecked():
            try:
                self.create_report()
            except NameError:
                print('ERROR CREATING ORIGIN REPORT')

        import matplotlib.pyplot as plt
        plt.close('all')
        self.root.destroy()
        sys.exit()

    # ---------------------------------------------------------------------
    # vacuum
    # ---------------------------------------------------------------------

    def mfc1_checked(self):
        if self.libs.get('vac'):
            self.libs['vac'].mfc1_checked(self.vac_dict)

    def mfc2_checked(self):
        if self.libs.get('vac'):
            self.libs['vac'].mfc2_checked(self.vac_dict)

    def turbo_checked(self):
        if self.libs.get('vac'):
            self.libs['vac'].turbo_checked(self.vac_dict)

    def mks_checked(self):
        if self.libs.get('vac'):
            self.libs['vac'].mks_checked(self.vac_dict)

    def vac_main(self):
        if self.libs.get('vac'):
            Thread(target=self.libs['vac'].vac_main,
                   args=(self.vac_dict, self.df, self.df_i)).start()

    def stop_vac_seq(self):
        self.vac_dict['vac_seq_running'] = False

    def run_vac_seq(self):
        if not self.libs.get('vac'):
            return
        Thread(target=self.libs['vac'].run_vac_seq,
               args=(self.vac_dict,)).start()
        if self.ui.export_settings_at_seq.isChecked():
            self.export_settings()

    def import_vac_seq(self):
        if not self.libs.get('vac'):
            return
        seq_name = filedialog.askopenfilename(
            title='Select vacuum sequence file',
            filetypes=[('CSV files', '*.csv'), ('All files', '*')])
        if seq_name:
            self.libs['vac'].import_vac_seq(self.vac_dict, seq_name)

    def export_vac_seq(self):
        if not self.libs.get('vac'):
            return
        seq_name = filedialog.asksaveasfilename(
            title='Export vacuum sequence file', defaultextension='.csv',
            filetypes=[('CSV files', '*.csv')])
        if seq_name:
            self.libs['vac'].export_vac_seq(self.vac_dict, seq_name)

    def clear_vac_seq(self):
        if self.libs.get('vac'):
            self.libs['vac'].clear_vac_seq(self.vac_dict)

    def plot_vac_seq(self):
        if self.libs.get('vac'):
            self.libs['vac'].plot_vac_seq(self.vac_dict)

    def plot_pressure(self):
        if self.libs.get('vac'):
            self.libs['vac'].plot_pressure(self.df, self.df_i)

    # ---------------------------------------------------------------------
    # EIS
    # ---------------------------------------------------------------------

    def eis_checked(self):
        if self.libs.get('eis'):
            self.libs['eis'].eis_checked(self.eis_dict)

    def preview_eis_freqs(self):
        if self.libs.get('eis'):
            self.libs['eis'].preview_eis_freqs(self.eis_dict)

    def plot_phase(self):
        if self.libs.get('eis'):
            self.libs['eis'].plot_phase(self.eis_dict)

    def plot_z(self):
        if self.libs.get('eis'):
            self.libs['eis'].plot_z(self.eis_dict)

    def plot_nyquist(self):
        if self.libs.get('eis'):
            self.libs['eis'].plot_nyquist(self.eis_dict)

    def measure_eis(self):
        if self.libs.get('eis'):
            Thread(target=self.libs['eis'].measure_eis,
                   args=(self.eis_dict, self.df, self.df_i)).start()

    def eis_rh_seq(self):
        if not self.libs.get('eis'):
            return
        if self.ui.eis_on.isChecked():
            if self.eis_dict['eis_rh_seq'].isChecked():
                if not self.eis_dict['eis_busy']:
                    Thread(target=self.libs['eis'].eis_rh_seq,
                           args=(self.eis_dict, self.df, self.df_i)).start()

    def eis_vac_seq(self):
        if not self.libs.get('eis'):
            return
        if self.ui.eis_on.isChecked():
            if self.eis_dict['eis_vac_seq'].isChecked():
                if not self.eis_dict['eis_busy']:
                    Thread(target=self.libs['eis'].eis_rh_seq,
                           args=(self.eis_dict, self.df, self.df_i)).start()

    def plot_low_freq_z(self):
        if self.libs.get('eis'):
            self.libs['eis'].plot_low_freq_z(self.eis_dict, self.df,
                                             self.df_i)

    def clear_ac_data(self):
        self.eis_dict['eis_df'] = pd.DataFrame()

    # ---------------------------------------------------------------------
    # QCM
    # ---------------------------------------------------------------------

    def sark_checked(self):
        if self.libs.get('sark'):
            self.libs['sark'].checked(self.sark_dict)

    def find_resonances(self):
        if self.libs.get('sark'):
            Thread(target=self.libs['sark'].find_resonances,
                   args=(self.sark_dict,)).start()

    def measure_bands(self):
        if self.libs.get('sark'):
            Thread(target=self.libs['sark'].measure_bands,
                   args=(self.sark_dict,)).start()

    def plot_deltaf(self):
        if self.libs.get('sark'):
            self.libs['sark'].plot_deltaf(self.sark_dict)

    def plot_deltad(self):
        if self.libs.get('sark'):
            self.libs['sark'].plot_deltad(self.sark_dict)

    def plot_qcm_spectra(self):
        if self.libs.get('sark'):
            self.libs['sark'].plot_qcm_spectra(self.sark_dict)

    def clear_qcm_data(self):
        self.sark_dict['nth_qcm_loop'] = 0
        self.sark_dict['qcm_data'] = {
            str(i): pd.DataFrame() for i in range(1, 19, 2)}
        self.sark_dict['qcm_data']['params'] = pd.DataFrame(
            data=np.full((10000, 19), ''),
            columns=['time', 'f_1', 'f_3', 'f_5', 'f_7', 'f_9',
                     'f_11', 'f_13', 'f_15', 'f_17',
                     'd_1', 'd_3', 'd_5', 'd_7', 'd_9',
                     'd_11', 'd_13', 'd_15', 'd_17'])

    # ---------------------------------------------------------------------
    # ellipsometer
    # ---------------------------------------------------------------------

    def ellips_checked(self):
        if self.libs.get('woollam'):
            self.libs['woollam'].checked(self.ell_dict)

    def ellips_start_insitu(self):
        if self.libs.get('woollam'):
            Thread(target=self.libs['woollam'].start_insitu,
                   args=(self.ell_dict,)).start()

    def ellips_stop_insitu(self):
        """Stop the acquisition, then (if auto-fetch is on) pull the files
        CompleteEASE just finished writing. The fetch runs after StopAcq
        returns, never during acquisition: the agent refuses a file whose
        size changes while it is being read, and a half-written .iSE is
        not something to copy anyway."""
        if not self.libs.get('woollam'):
            return

        def _stop_then_fetch():
            self.libs['woollam'].stop_insitu(self.ell_dict)
            self._auto_fetch('acquisition stopped')
        Thread(target=_stop_then_fetch).start()

    def _auto_fetch(self, why):
        xfer = self.libs.get('filexfer')
        if xfer is None or not self.ui.ellips_xfer_auto.isChecked():
            return
        self.ui.output_box.append(
            'Auto-fetching ellipsometry files (%s)\u2026' % why)
        xfer.fetch_ellips_files(self.ell_dict, quiet=True)

    def ellips_fetch_files(self):
        if self.libs.get('filexfer'):
            Thread(target=self.libs['filexfer'].fetch_ellips_files,
                   args=(self.ell_dict,)).start()

    def ellips_test_agent(self):
        if self.libs.get('filexfer'):
            Thread(target=self.libs['filexfer'].test_connection,
                   args=(self.ell_dict,)).start()

    def ellips_measure_point(self):
        if self.libs.get('woollam'):
            Thread(target=self.libs['woollam'].measure_point,
                   args=(self.ell_dict,)).start()

    def ellips_rh_seq(self):
        # correlated QCM + ellipsometry during an RH sequence, throttled
        # by ellips_interval (independent of RH step durations)
        woollam = self.libs.get('woollam')
        sark = self.libs.get('sark')
        if woollam is None:
            return
        if not self.ui.ellips_rh_seq.isChecked():
            return
        if self.ell_dict.get('ellips_dev') is None:
            return
        if (self.sark_dict.get('sark_busy')
                or self.ell_dict.get('ellips_busy')):
            return

        interval_s = float(self.ui.ellips_interval.value())
        last = self.ell_dict.get('_rh_seq_last_meas', 0.0)
        if time.time() - last < interval_s:
            return
        self.ell_dict['_rh_seq_last_meas'] = time.time()

        def _run():
            extra = {}
            run_results = self.sark_dict.get('_last_run_results', {})
            for hn, (f0, D) in sorted(run_results.items()):
                extra['f_%d' % hn] = '%.1f' % float(f0)
                extra['d_%d' % hn] = '%.4g' % float(D)
            if self.rh_dict.get('current_rh') is not None:
                extra['rh'] = '%.2f' % self.rh_dict['current_rh']
            self.sark_dict['_suppress_ellips_correlation'] = True
            if self.sark_dict.get('sark_dev') is not None and sark:
                ell_thread = Thread(
                    target=woollam.measure_point,
                    kwargs={'ell_dict': self.ell_dict, 'extra': extra})
                ell_thread.start()
                sark.measure_bands(self.sark_dict)
                ell_thread.join(timeout=interval_s)
            else:
                woollam.measure_point(self.ell_dict, extra=extra)
        Thread(target=_run).start()

    def ellips_run_sequence(self):
        if not self.libs.get('woollam'):
            return
        interval_s = int(self.ell_dict['ellips_interval'].value())
        duration_min = int(self.ell_dict['ellips_duration'].value())
        def _sequence_then_fetch():
            self.libs['woollam'].run_correlated_sequence(
                self.ell_dict, self.sark_dict, interval_s, duration_min)
            self._auto_fetch('sequence complete')
        Thread(target=_sequence_then_fetch).start()

    def ellips_stop_sequence(self):
        if self.libs.get('woollam'):
            self.libs['woollam'].stop_correlated_sequence(self.ell_dict)

    # ---------------------------------------------------------------------
    # Keithley
    # ---------------------------------------------------------------------

    def keithley_checked(self):
        if self.libs.get('keith'):
            self.libs['keith'].checked(self.keith_dict)

    def measure_current(self):
        if self.libs.get('keith'):
            self.libs['keith'].get_current_continuously(
                self.keith_dict, self.df, self.df_i)

    def print_iv_biases(self):
        if self.libs.get('keith'):
            self.libs['keith'].print_iv_biases(self.keith_dict)

    def print_cv_biases(self):
        if self.libs.get('keith'):
            self.libs['keith'].print_cv_biases(self.keith_dict)

    def measure_iv(self):
        if self.libs.get('keith'):
            Thread(target=self.libs['keith'].measure_iv,
                   args=(self.keith_dict, self.df, self.df_i,)).start()

    def measure_cv(self):
        if self.libs.get('keith'):
            Thread(target=self.libs['keith'].measure_multi_cv,
                   args=(self.keith_dict, self.df, self.df_i,)).start()

    def plot_bias_seq(self):
        if self.libs.get('keith'):
            self.libs['keith'].plot_bias_seq(self.keith_dict)

    def measure_bias_seq(self):
        if self.libs.get('keith'):
            Thread(target=self.libs['keith'].measure_bias_seq,
                   args=(self.keith_dict, self.df, self.df_i,)).start()

    def keith_rh_seq(self):
        if not self.libs.get('keith'):
            return
        if self.ui.keithley_on.isChecked():
            if not self.keith_dict['keith_busy']:
                Thread(target=self.libs['keith'].keith_rh_seq,
                       args=(self.keith_dict, self.df, self.df_i,)).start()

    def keith_vac_seq(self):
        if not self.libs.get('keith'):
            return
        if self.ui.keithley_on.isChecked():
            if not self.keith_dict['keith_busy']:
                Thread(target=self.libs['keith'].keith_vac_seq,
                       args=(self.keith_dict, self.df, self.df_i,)).start()

    def view_iv_data(self):
        if self.libs.get('keith'):
            self.libs['keith'].view_iv_data(self.keith_dict)

    def view_cv_data(self):
        if self.libs.get('keith'):
            self.libs['keith'].view_cv_data(self.keith_dict)

    def plot_current(self):
        if self.libs.get('keith'):
            self.libs['keith'].plot_current(self.df)

    def view_bs_data(self):
        if self.libs.get('keith'):
            self.libs['keith'].view_bs_data(self.keith_dict)

    def iv_max_vs_time(self):
        if self.libs.get('keith'):
            self.libs['keith'].iv_max_vs_time(self.keith_dict, self.df,
                                              self.df_i)

    def cv_max_vs_time(self):
        if self.libs.get('keith'):
            self.libs['keith'].cv_max_vs_time(self.keith_dict, self.df,
                                              self.df_i)

    def cv_area_vs_time(self):
        if self.libs.get('keith'):
            self.libs['keith'].cv_area_vs_time(self.keith_dict, self.df,
                                               self.df_i)

    def clear_dc_data(self):
        self.keith_dict['iv_df'] = pd.DataFrame()
        self.keith_dict['cv_df'] = pd.DataFrame()
        self.keith_dict['bs_df'] = pd.DataFrame()

    # ---------------------------------------------------------------------
    # RH-200
    # ---------------------------------------------------------------------

    def set_rh(self):
        if not self.libs.get('rh200'):
            return
        if self.ui.rh200_on.isChecked():
            Thread(target=self.libs['rh200'].set_rh,
                   args=(self.rh_dict, self.df, self.df_i,)).start()

    def rh200_checked(self):
        if self.libs.get('rh200'):
            self.libs['rh200'].checked(self.rh_dict)

    def import_rh_seq(self):
        if not self.libs.get('rh200'):
            return
        seq_name = filedialog.askopenfilename(
            title='Select RH sequence file',
            filetypes=[('CSV files', '*.csv'), ('All files', '*')])
        if seq_name:
            self.libs['rh200'].import_rh_seq(self.rh_dict, seq_name)

    def export_rh_seq(self):
        if not self.libs.get('rh200'):
            return
        seq_name = filedialog.asksaveasfilename(
            title='Export RH sequence file', defaultextension='.csv',
            filetypes=[('CSV files', '*.csv')])
        if seq_name:
            self.libs['rh200'].export_rh_seq(self.rh_dict, seq_name)

    def clear_rh_seq(self):
        if self.libs.get('rh200'):
            self.libs['rh200'].clear_rh_seq(self.rh_dict)

    def plot_rh_seq(self):
        if self.libs.get('rh200'):
            self.libs['rh200'].plot_rh_seq(self.rh_dict)

    def plot_rh(self):
        if self.libs.get('rh200'):
            self.libs['rh200'].plot_rh(self.df, self.df_i)

    def stop_rh_seq(self):
        self.rh_dict['rh_seq_running'] = False

    def run_rh_seq(self):
        if not self.libs.get('rh200'):
            return
        Thread(target=self.libs['rh200'].run_rh_seq,
               args=(self.rh_dict,)).start()
        if self.ui.export_settings_at_seq.isChecked():
            self.export_settings()

    def add_rh_step(self):
        if self.libs.get('rh200'):
            self.libs['rh200'].add_rh_step(self.rh_dict)

    # ---------------------------------------------------------------------
    # optical spectrometer
    # ---------------------------------------------------------------------

    def spec_checked(self):
        if self.libs.get('spec'):
            self.libs['spec'].spec_checked(self.spec_dict)

    def get_optical_spectrum(self):
        if self.libs.get('spec'):
            Thread(target=self.libs['spec'].get_spec,
                   args=(self.spec_dict,)).start()

    def optical_rh_seq(self):
        if self.libs.get('spec'):
            Thread(target=self.libs['spec'].optical_rh_seq,
                   args=(self.spec_dict,)).start()

    def optical_vac_seq(self):
        if self.libs.get('spec'):
            Thread(target=self.libs['spec'].optical_rh_seq,
                   args=(self.spec_dict,)).start()

    def plot_optical_spectra(self):
        if self.libs.get('spec'):
            self.libs['spec'].plot_optical_spectra(self.spec_dict)

    def clear_optical_data(self):
        self.spec_dict['optical_df'] = pd.DataFrame()

    # ---------------------------------------------------------------------
    # RH / temp probe (Sper Scientific 800021)
    # ---------------------------------------------------------------------

    def rhmeter_checked(self):
        lib = self.libs.get('rhmeter')
        if lib is None:
            return
        if self.ui.rhmeter_on.isChecked():
            try:
                self.rhmeter_dev = lib.initialize(
                    self.ui.rhmeter_port.text())
                self.ui.output_box.append('RH/temp probe connected.')
            except Exception as exc:
                self.ui.output_box.append('RH/temp probe error: %r' % exc)
                self.ui.rhmeter_on.setChecked(False)
        else:
            if self.rhmeter_dev is not None:
                try:
                    lib.close(self.rhmeter_dev)
                except Exception:
                    pass
                self.rhmeter_dev = None
                self.ui.output_box.append('RH/temp probe disconnected.')

    def read_probe(self):
        lib = self.libs.get('rhmeter')
        if lib is None or self.rhmeter_dev is None:
            self.ui.output_box.append('RH/temp probe is not connected.')
            return

        def _read():
            try:
                rh, temp = lib.read(self.rhmeter_dev)
                self.ui.probe_rh_display.setText('%.1f' % rh)
                self.ui.probe_temp_display.setText('%.1f' % temp)
                self.df['temp'].iloc[self.df_i] = str(temp)
            except Exception as exc:
                self.ui.output_box.append('Probe read error: %r' % exc)
        Thread(target=_read).start()

    def _poll_probe(self):
        # read the probe at most every 3 s (device buffering limit)
        if (self.ui.rhmeter_on.isChecked()
                and self.rhmeter_dev is not None
                and time.time() - self._probe_last_read > 3.0):
            self._probe_last_read = time.time()
            self.read_probe()


def run():
    root = tk.Tk()
    App(root)
    root.mainloop()
