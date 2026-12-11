# -*- coding: utf-8 -*-
"""
ce_convert.py - read J.A. Woollam CompleteEASE data files (.SE static,
.iSE in-situ) without CompleteEASE, and convert them to text.

    python ce_convert.py FILE.SE              -> FILE.dat (CompleteEASE format)
    python ce_convert.py FILE.iSE             -> FILE.dat + FILE_dynamic.csv
    python ce_convert.py FILE.iSE --split     -> also FILE_t0001.dat, ... one
                                                 CompleteEASE-format .dat per
                                                 in-situ spectrum
    python ce_convert.py *.SE -o converted/   (several files, output folder)

From Python (e.g. ModalFit):
    import ce_convert
    d = ce_convert.read_ce('sample.SE')
    d['data']          # DataFrame: wavelength_nm, angle_deg, psi, delta,
                       #   psi_err, delta_err, dpol, dpol_err, ur, ur_err
                       #   (+ time_s for .iSE)
    ce_convert.convert('sample.SE')   # writes sample.dat, returns paths

FILE FORMAT (reverse-engineered, CompleteEASE 6.75b, M-2000)
  Whole file XOR-obfuscated with the repeating key b'>K4N'; after
  decoding, numbers are big-endian.
    uint32 L + L bytes   header text "EllipsometerType=.., CompleteEASE=.., ..."
    uint32 x4            (?, kind, n_wavelengths, n)
                           kind 1 = static (.SE):  n = number of angles
                           kind 0 = in-situ (.iSE): n = number of spectra
    float32[n_wl]        wavelengths, Angstrom
    .SE : float32[n]     angles, deg
    .iSE: float32[n]     times, s; then float32 angle, deg
    float32[...][n_wl][8] records: psi, psi_err, delta, delta_err,
                                   uR, uR_err, dPolE, dPolE_err
    .iSE only: dynamic-parameter channels (MSE, thickness, RH, ...) and
               the session log.
  Verified: .SE decoded here reproduces CompleteEASE's own .dat export of
  the same file byte-for-byte (260608_PS-QCM_1).

  Not yet verified (no sample): multi-angle .SE files. The record order
  for n_angles > 1 is unknown, so those files raise CeFormatError rather
  than risk silently mis-assigning angles.
"""

import os
import re
import sys
import struct
import argparse
import numpy as np
import pandas as pd

KEY = b'>K4N'
FIELDS = ['psi', 'psi_err', 'delta', 'delta_err',
          'ur', 'ur_err', 'dpol', 'dpol_err']
# CompleteEASE writes a different EllipsometerType code in the .dat
# header than in the binary file (observed: 14 in .SE -> 4 in .dat).
# Unlisted codes are written unchanged.
DAT_TYPE_CODE = {'14': '4'}


class CeFormatError(ValueError):
    pass


# --------------------------------------------------------------- reading

def decode(raw):
    """Undo the XOR obfuscation."""
    buf = np.frombuffer(raw, dtype=np.uint8)
    key = np.resize(np.frombuffer(KEY, dtype=np.uint8), len(buf))
    return (buf ^ key).tobytes()


class _Buf:
    def __init__(self, b):
        self.b, self.o = b, 0

    def _take(self, n, what):
        if self.o + n > len(self.b):
            raise CeFormatError('file ends while reading %s' % what)
        s = self.b[self.o:self.o + n]
        self.o += n
        return s

    def u32(self, what):
        return struct.unpack('>I', self._take(4, what))[0]

    def u16(self, what):
        return struct.unpack('>H', self._take(2, what))[0]

    def text(self, n, what):
        return self._take(n, what).decode('latin-1')

    def f32(self, n, what):
        return np.frombuffer(self._take(4 * n, what), '>f4').astype(float)


def parse_header(text):
    out = {}
    for part in text.split(','):
        if '=' in part:
            k, v = part.split('=', 1)
            out[k.strip()] = v.strip()
    return out


def read_ce(path):
    """Read a .SE or .iSE file. Returns a dict:
      kind        'static' or 'insitu'
      header_text raw header string; header: parsed dict
      wavelength  nm (np.array); angles: deg (np.array)
      time        s (np.array, in-situ only, else None)
      data        DataFrame, one row per point
      dynamic     DataFrame of dynamic parameters vs time (in-situ) or None
      log         CompleteEASE session log (in-situ) or ''"""
    with open(path, 'rb') as f:
        r = _Buf(decode(f.read()))

    hlen = r.u32('header length')
    if not 0 < hlen < 10000:
        raise CeFormatError('%s: not a CompleteEASE .SE/.iSE file (bad '
                            'header length %d)' % (path, hlen))
    htext = r.text(hlen, 'header')
    if 'CompleteEASE' not in htext:
        raise CeFormatError('%s: header does not mention CompleteEASE'
                            % path)
    _c0, kind, n_wl, n = [r.u32('counts') for _ in range(4)]
    wl = r.f32(n_wl, 'wavelengths') / 10.0

    if kind == 1:
        angles = r.f32(n, 'angles')
        times = None
        if n != 1:
            raise CeFormatError(
                '%s has %d angles; multi-angle files are not verified yet '
                '(record order unknown). Send one with its CompleteEASE '
                '.dat export to add support.' % (path, n))
        n_spec = 1
    elif kind == 0:
        times = r.f32(n, 'times')
        angles = r.f32(1, 'angle')
        n_spec = n
    else:
        raise CeFormatError('%s: unknown data kind %d' % (path, kind))

    if not (np.all(np.diff(wl) > 0) and np.all((angles > 0) & (angles < 90))):
        raise CeFormatError('%s: wavelength/angle block does not look '
                            'valid - unsupported file variant' % path)

    rec = r.f32(n_spec * n_wl * 8, 'data').reshape(n_spec * n_wl, 8)
    data = pd.DataFrame(rec, columns=FIELDS)
    data.insert(0, 'angle_deg', angles[0])
    data.insert(0, 'wavelength_nm', np.tile(wl, n_spec))
    if times is not None:
        data.insert(0, 'time_s', np.repeat(times, n_wl))

    dynamic, log = None, ''
    if kind == 0:
        dynamic, log = _read_insitu_tail(r)

    return {'kind': 'static' if kind == 1 else 'insitu',
            'header_text': htext, 'header': parse_header(htext),
            'wavelength': wl, 'angles': angles, 'time': times,
            'data': data, 'dynamic': dynamic, 'log': log}


def _read_insitu_tail(r):
    n_ch = r.u32('channel count')
    if n_ch > 1000:
        raise CeFormatError('implausible dynamic-parameter count %d' % n_ch)
    chans = []
    for _ in range(n_ch):
        name = r.text(r.u16('name length'), 'channel name')
        cnt = r.u32('channel length')
        r.text(r.u16('format length'), 'channel format')
        chans.append((name, cnt))
    r.u32('separator')
    cols = {}
    for name, cnt in chans:
        pairs = r.f32(2 * cnt, name).reshape(cnt, 2)
        cols[name] = pd.Series(pairs[:, 1], index=pairs[:, 0])
    dyn = pd.DataFrame(cols)
    dyn.index.name = 'time_s'
    try:
        log = r.text(r.u16('log length'), 'log').replace('\r\n', '\n')
    except CeFormatError:
        log = ''
    return dyn.reset_index(), log.strip()


def start_datetime(header):
    """'Measurement Start Time' (MM/DD/YYYY-hh:mm:ss) as a Timestamp."""
    m = re.match(r'(\d+)/(\d+)/(\d+)-(\d+):(\d+):(\d+)',
                 header.get('Measurement Start Time', ''))
    if not m:
        return None
    mo, dd, yy, hh, mi, ss = map(int, m.groups())
    return pd.Timestamp(yy, mo, dd, hh, mi, ss)


# --------------------------------------------------------------- writing

def _dat_header(header_text):
    h = re.sub(r'EllipsometerType=(\d+)',
               lambda m: 'EllipsometerType='
               + DAT_TYPE_CODE.get(m.group(1), m.group(1)), header_text)
    return 'VASEmethod[%s]' % h


def write_ce_dat(path, header_text, block):
    """Write one spectrum (DataFrame rows for a single time/angle set) in
    CompleteEASE's .dat export format: UTF-8 BOM, CRLF line endings,
    per wavelength one Psi/Delta line, then dPolE and uR lines."""
    lines = ['', _dat_header(header_text), 'nm']
    for row in block.itertuples(index=False):
        wa = '%.3f\t%.3f' % (row.wavelength_nm, row.angle_deg)
        lines.append('%s\t%.4f\t%.4f\t%.4f\t%.4f'
                     % (wa, row.psi, row.delta, row.psi_err, row.delta_err))
        lines.append('dPolE\t%s\t%.4f\t%.4f' % (wa, row.dpol, row.dpol_err))
        lines.append('uR\t%s\t%.4f\t%.4f' % (wa, row.ur, row.ur_err))
    with open(path, 'w', encoding='utf-8-sig', newline='') as f:
        f.write('\r\n'.join(lines) + '\r\n')


def convert(path, out_dir=None, split=False):
    """Convert one .SE / .iSE file. Returns the list of files written.
      .SE  -> <name>.dat in CompleteEASE export format
      .iSE -> <name>.dat (tab-separated table with a time_s column and a
              '#' comment header), <name>_dynamic.csv, and with split=True
              one CompleteEASE-format <name>_tNNNN.dat per spectrum."""
    d = read_ce(path)
    base = os.path.splitext(os.path.basename(path))[0]
    out_dir = out_dir or os.path.dirname(os.path.abspath(path))
    os.makedirs(out_dir, exist_ok=True)
    stem = os.path.join(out_dir, base)
    written = []

    if d['kind'] == 'static':
        write_ce_dat(stem + '.dat', d['header_text'], d['data'])
        return [stem + '.dat']

    with open(stem + '.dat', 'w', newline='\n') as f:
        f.write('# source: %s\n' % os.path.basename(path))
        for k, v in d['header'].items():
            f.write('# %s: %s\n' % (k, v))
        for ln in d['log'].split('\n'):
            if ln:
                f.write('# log: %s\n' % ln)
        d['data'].to_csv(f, sep='\t', index=False, float_format='%.6g')
    d['dynamic'].to_csv(stem + '_dynamic.csv', index=False,
                        float_format='%.6g')
    written += [stem + '.dat', stem + '_dynamic.csv']

    if split:
        for i, (t, block) in enumerate(d['data'].groupby('time_s', sort=True)):
            p = '%s_t%04d.dat' % (stem, i + 1)
            write_ce_dat(p, d['header_text'] + 'Time=%.3f, ' % t, block)
            written.append(p)
    return written


def main(argv=None):
    ap = argparse.ArgumentParser(
        description='Convert CompleteEASE .SE/.iSE files to text.')
    ap.add_argument('files', nargs='+')
    ap.add_argument('-o', '--out-dir', default=None)
    ap.add_argument('--split', action='store_true',
                    help='.iSE: also write one CompleteEASE-format .dat '
                         'per spectrum')
    a = ap.parse_args(argv)
    bad = 0
    for p in a.files:
        try:
            out = convert(p, a.out_dir, a.split)
            print('%s -> %s%s' % (p, out[0], ' (+%d more)' % (len(out) - 1)
                                  if len(out) > 1 else ''))
        except (CeFormatError, OSError) as e:
            print('SKIPPED %s: %s' % (p, e))
            bad += 1
    return 1 if bad else 0


if __name__ == '__main__':
    sys.exit(main())
