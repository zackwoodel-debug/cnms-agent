"""
loaders.py
==========
Experimental data file loaders for SE, XRR, QCM, SPR, and NR.
Adapted from fitter_debug.py.

SE accepts either a J.A. Woollam .dat export or the raw CompleteEASE
binaries (.SE static, .iSE in-situ), which are decoded by ce_convert.py and
written back out as a CompleteEASE-format .dat beside the upload -- so what
gets fitted is exactly what CompleteEASE's own export would have produced.
"""

import re
import zipfile
from pathlib import Path
from xml.etree import ElementTree

import numpy as np
import pandas as pd


def load_se_jaw(filepath):
    """JA Woollam VASE .dat -> DataFrame(wavelength nm, aoi deg, psi deg, delta deg, errs)."""
    fp = Path(filepath)
    data = pd.read_csv(fp, delimiter="\t", skiprows=lambda x: x % 3 != 0,
                       names=["wavelength (nm)", "aoi (deg)", "psi (deg)",
                               "delta (deg)", "psi_err (deg)", "delta_err (deg)"])
    return data, {}


CE_EXTS = (".se", ".ise")


def load_se_completeease(filepath, spectrum=-1):
    """CompleteEASE .SE / .iSE -> (DataFrame like load_se_jaw, meta).

    The decoded spectrum is also written as a CompleteEASE-format .dat
    into <upload dir>/converted/ (meta["converted_dat"]) so the user can
    download exactly what was fitted.

    .iSE files hold one spectrum per time point; `spectrum` picks which
    (Python-style index, default -1 = the last, i.e. the final film state).
    Their dynamic-parameter table is written beside it as
    <name>_dynamic.csv.
    """
    import ce_convert as CE

    fp = Path(filepath)
    try:
        d = CE.read_ce(str(fp))
    except CE.CeFormatError as exc:        # don't leak server paths to the UI
        raise ValueError(str(exc).replace(str(fp), fp.name)) from None
    # Sibling of the upload/pull directory, never inside it: DataFed pulls
    # pick "the newest entry" in the technique directory, and a converted/
    # subfolder there would be mistaken for a pulled file on re-fetch.
    out_dir = fp.parent.with_name(fp.parent.name + "_converted")
    out_dir.mkdir(parents=True, exist_ok=True)
    data = d["data"]
    meta = {
        "source_format": "CompleteEASE " + (".iSE (in-situ)" if d["kind"] == "insitu" else ".SE"),
        "source_file": fp.name,
        "kind": d["kind"],
        "angle_deg": float(d["angles"][0]),
        "header": {k: d["header"][k] for k in
                   ("EllipsometerType", "CompleteEASE", "Measurement Start Time")
                   if k in d["header"]},
    }

    if d["kind"] == "insitu":
        times = np.unique(data["time_s"].to_numpy())
        n_spec = len(times)
        try:
            idx = int(spectrum)
        except (TypeError, ValueError):
            idx = -1
        if not -n_spec <= idx < n_spec:
            raise ValueError(f"{fp.name}: spectrum index {idx} out of range "
                             f"(file has {n_spec} spectra)")
        t = float(times[idx])
        block = data[data["time_s"] == t]
        dat_path = out_dir / f"{fp.stem}_t{(idx % n_spec) + 1:04d}.dat"
        CE.write_ce_dat(str(dat_path), d["header_text"] + "Time=%.3f, " % t, block)
        if d["dynamic"] is not None:
            d["dynamic"].to_csv(out_dir / f"{fp.stem}_dynamic.csv", index=False,
                                float_format="%.6g")
        meta.update({"n_spectra": n_spec, "spectrum_index": idx % n_spec,
                     "time_s": t})
    else:
        block = data
        dat_path = out_dir / f"{fp.stem}.dat"
        CE.write_ce_dat(str(dat_path), d["header_text"], block)

    df = pd.DataFrame({
        "wavelength (nm)": block["wavelength_nm"].to_numpy(dtype=float),
        "aoi (deg)": block["angle_deg"].to_numpy(dtype=float),
        "psi (deg)": block["psi"].to_numpy(dtype=float),
        "delta (deg)": block["delta"].to_numpy(dtype=float),
        "psi_err (deg)": block["psi_err"].to_numpy(dtype=float),
        "delta_err (deg)": block["delta_err"].to_numpy(dtype=float),
    })
    meta["converted_dat"] = str(dat_path)
    return df, meta


def _rigaku_frame(name, scans):
    """[(header, rows)] -> DataFrame(angle deg = 2theta, intensity, attenuator, Q, R[, R_err]) and metadata.

    Uses the one coupled 2theta/omega scan in the file. Axis, units and wavelength must be recorded
    in the file: nothing is assumed, because a wrong guess only shows up later as a wrong thickness."""
    axes = [h.get("MEAS_SCAN_AXIS_X") for h, _ in scans]
    specular = [i for i, axis in enumerate(axes) if axis in ("TwoThetaOmega", "TwoThetaTheta")]
    if len(specular) != 1:
        raise ValueError(f"{name}: need one scan on a coupled 2theta/omega axis, found {len(specular)} specular scans. "
                         f"Scan axis recorded in the file: {', '.join(str(a) for a in axes) or 'none'}.")
    header, rows = scans[specular[0]]
    if header.get("MEAS_SCAN_UNIT_X") != "deg":
        raise ValueError(f"{name}: angle unit must be deg, the file records {header.get('MEAS_SCAN_UNIT_X')!r}.")
    wave, unit = header.get("MEAS_COND_XG_WAVE_TYPE") or "", header.get("HW_XG_WAVE_LENGTH_UNIT")
    try:
        wl_A = float(header.get("HW_XG_WAVE_LENGTH_ALPHA1"))
    except (TypeError, ValueError):
        wl_A = 0.0
    if not (0 < wl_A < 100) or unit != "Angstrom" or not wave.startswith("Ka"):
        raise ValueError(f"{name}: no usable K-alpha wavelength in angstroms in the file "
                         f"(line {wave or 'not recorded'}, unit {unit or 'not recorded'}).")
    if not rows:
        raise ValueError(f"No numeric XRR data found in {name}")
    df = pd.DataFrame(rows, columns=["angle (deg)", "intensity", "attenuator"]).astype(float)
    if not (df["attenuator"] == 1).all():
        raise ValueError(f"{name}: the attenuator column is not 1 everywhere. This loader does not apply attenuator "
                         "corrections; export corrected data.")
    df["Q (A^-1)"] = 4.0 * np.pi * np.sin(np.radians(df["angle (deg)"] / 2.0)) / wl_A
    I = df["intensity"].to_numpy()
    I0 = float(I[0]) if float(I[0]) > 0 else 1.0
    df["R"] = I / I0
    counts = header.get("MEAS_SCAN_UNIT_Y") == "counts"
    if counts:
        # The file has no error column: sigma_I = sqrt(I), floored at one count for empty high-Q bins.
        # Without this XRR chi^2 had no absolute scale at all.
        df["R_err"] = np.sqrt(np.maximum(I, 1.0)) / I0
    return df, {**header, "wavelength_A": wl_A, "wavelength_source": f"K-alpha1 as recorded (line type {wave})",
                "scan_axis": header["MEAS_SCAN_AXIS_X"], "intensity_unit": header.get("MEAS_SCAN_UNIT_Y") or "not recorded",
                "R_err_source": "estimated as sqrt(counts); the file records no uncertainty" if counts
                else "none: the file records no uncertainty and the intensity unit is not counts"}


def load_xrr_rigaku(filepath):
    """Rigaku .ras text file."""
    fp = Path(filepath)
    header, rows, scans, inside = {}, [], [], False
    for line in fp.read_text(encoding="utf-8", errors="replace").splitlines():
        s = line.strip()
        if s == "*RAS_HEADER_START":
            header = {}
        elif s == "*RAS_INT_START":
            inside, rows = True, []
        elif s == "*RAS_INT_END":
            inside = False
            scans.append((header, rows))
        elif inside and s:
            rows.append([float(x) for x in s.split()])
        elif s.startswith("*"):
            key, _, value = s[1:].partition(" ")
            header[key] = value.strip().strip('"')
    return _rigaku_frame(fp.name, scans)


_RASX_MAX_BYTES = 50_000_000


def load_xrr_rasx(filepath):
    """Rigaku .rasx: a ZIP with DataN/ProfileN.txt and DataN/MesurementConditionsN.xml (spelled that way) per scan."""
    fp = Path(filepath)
    scans = []
    try:
        with zipfile.ZipFile(fp) as z:
            if sum(i.file_size for i in z.infolist()) > _RASX_MAX_BYTES:
                raise ValueError(f"{fp.name}: the RASX archive is too large when unpacked.")
            for name in sorted(n for n in z.namelist() if re.fullmatch(r"Data\d+/Profile\d+\.txt", n)):
                xml = z.read(re.sub(r"Profile(\d+)\.txt$", r"MesurementConditions\1.xml", name))
                if b"<!DOCTYPE" in xml:
                    raise ValueError(f"{fp.name}: DOCTYPE is not allowed in RASX metadata.")
                root = ElementTree.fromstring(xml)
                header = {(p.findtext("string") or "").lstrip("*"): p[-1].text or "" for p in root.iterfind("RASHeader/Pair")}
                for key, path in (("MEAS_SCAN_AXIS_X", "ScanInformation/AxisName"), ("MEAS_SCAN_UNIT_X", "ScanInformation/PositionUnit"),
                                  ("MEAS_SCAN_UNIT_Y", "ScanInformation/IntensityUnit"),
                                  ("MEAS_COND_XG_WAVE_TYPE", "HWConfigurations/XrayGenerator/WaveType"),
                                  ("HW_XG_WAVE_LENGTH_ALPHA1", "HWConfigurations/XrayGenerator/WavelengthKalpha1"),
                                  ("FILE_SAMPLE", "GeneralInformation/SampleName")):
                    header[key] = root.findtext(path)
                rows = [[float(x) for x in l.split()] for l in z.read(name).decode("utf-8-sig").splitlines() if l.strip()]
                scans.append((header, rows))
    except (zipfile.BadZipFile, KeyError, ElementTree.ParseError) as e:
        raise ValueError(f"{fp.name}: not a readable RASX file ({e}).") from e
    return _rigaku_frame(fp.name, scans)


def load_xrr_generic(filepath):
    """Generic whitespace/comma Q,R,[dR] text file (also used for already-reduced XRR)."""
    fp = Path(filepath)
    df = pd.read_csv(fp, comment="#", sep=r"\s+|,", engine="python", header=None)
    if df.shape[1] < 2:
        raise ValueError(f"XRR data file '{fp.name}': need >= 2 columns (Q, R).")
    Q = df.iloc[:, 0].to_numpy(dtype=float)
    R = df.iloc[:, 1].to_numpy(dtype=float)
    R_err = df.iloc[:, 2].to_numpy(dtype=float) if df.shape[1] >= 3 else None
    # 4th column: Q resolution. FWHM vs 1-sigma is set per technique in
    # the settings ("dQ column is 1-sigma") -- ORSO / refl1d use sigma.
    dQ = df.iloc[:, 3].to_numpy(dtype=float) if df.shape[1] >= 4 else None
    order = np.argsort(Q)
    Q, R = Q[order], R[order]
    out = pd.DataFrame({"Q (A^-1)": Q, "R": R})
    if R_err is not None:
        out["R_err"] = R_err[order]
    if dQ is not None:
        out["dQ"] = dQ[order]
    return out, {}


def load_qcm_imes_folder(folderpath):
    """IMES folder of per-overtone CSVs -> {n-key: DataFrame}."""
    fp = Path(folderpath)
    csvfiles = sorted(fp.glob("*.csv"))
    if not csvfiles:
        raise FileNotFoundError(f"No CSV files in {fp}")
    data = {}
    for fp2 in csvfiles:
        df_raw = pd.read_csv(fp2, delimiter=",", header=0)
        df_raw = df_raw.dropna(axis=1, how="all")
        if df_raw.shape[1] < 3:
            continue
        col_map = {df_raw.columns[0]: "frequency (Hz)",
                   df_raw.columns[1]: "Rs (Ohm)",
                   df_raw.columns[2]: "Xs (Ohm)"}
        df = df_raw.rename(columns=col_map)[["frequency (Hz)", "Rs (Ohm)", "Xs (Ohm)"]].copy()
        df = df.apply(pd.to_numeric, errors="coerce").dropna().reset_index(drop=True)
        match = re.search(r"(n\d+)$", fp2.stem)
        if not match:
            continue
        data[match.group(1)] = df
    if not data:
        raise ValueError(f"No valid IMES overtone CSVs found in {fp}")
    return data, None


def load_qcm_single_csv(filepath):
    """Single CSV: frequency, Rs, Xs columns -> wraps as {'n1': df}."""
    fp = Path(filepath)
    df_raw = pd.read_csv(fp, delimiter=",", header=0)
    df_raw = df_raw.dropna(axis=1, how="all")
    if df_raw.shape[1] < 3:
        raise ValueError(f"QCM file '{fp.name}' needs >= 3 columns (freq, Rs, Xs).")
    col_map = {df_raw.columns[0]: "frequency (Hz)",
               df_raw.columns[1]: "Rs (Ohm)",
               df_raw.columns[2]: "Xs (Ohm)"}
    df = df_raw.rename(columns=col_map)[["frequency (Hz)", "Rs (Ohm)", "Xs (Ohm)"]].copy()
    df = df.apply(pd.to_numeric, errors="coerce").dropna().reset_index(drop=True)
    match = re.search(r"(n\d+)", fp.stem)
    key = match.group(1) if match else "n1"
    return {key: df}, None


def load_nr_generic(filepath):
    """Generic whitespace/comma Q, R, [dR] text file for NR (ORSO-like reduced data)."""
    fp = Path(filepath)
    df = pd.read_csv(fp, comment="#", sep=r"\s+|,", engine="python", header=None)
    if df.shape[1] < 2:
        raise ValueError(f"NR data file '{fp.name}': need >= 2 columns (Q, R).")
    Q = df.iloc[:, 0].to_numpy(dtype=float)
    R = df.iloc[:, 1].to_numpy(dtype=float)
    R_err = df.iloc[:, 2].to_numpy(dtype=float) if df.shape[1] >= 3 else None
    # 4th column: Q resolution. FWHM vs 1-sigma is set per technique in
    # the settings ("dQ column is 1-sigma") -- ORSO / refl1d use sigma.
    dQ = df.iloc[:, 3].to_numpy(dtype=float) if df.shape[1] >= 4 else None
    order = np.argsort(Q)
    Q, R = Q[order], R[order]
    out = pd.DataFrame({"Q (A^-1)": Q, "R": R})
    if R_err is not None:
        out["R_err"] = R_err[order]
    if dQ is not None:
        out["dQ"] = dQ[order]
    return out, {}


def load_spr_generic(filepath):
    """Generic whitespace/comma angle(deg), R, [dR] text file for SPR."""
    fp = Path(filepath)
    df = pd.read_csv(fp, comment="#", sep=r"\s+|,", engine="python", header=None)
    if df.shape[1] < 2:
        raise ValueError(f"SPR data file '{fp.name}': need >= 2 columns (angle_deg, R).")
    aoi = df.iloc[:, 0].to_numpy(dtype=float)
    R = df.iloc[:, 1].to_numpy(dtype=float)
    R_err = df.iloc[:, 2].to_numpy(dtype=float) if df.shape[1] >= 3 else None
    order = np.argsort(aoi)
    aoi, R = aoi[order], R[order]
    if R_err is not None:
        R_err = R_err[order]
    out = pd.DataFrame({"angle (deg)": aoi, "R": R})
    if R_err is not None:
        out["R_err"] = R_err
    return out, {}


LOADERS_BY_EXT = {
    ".dat": load_se_jaw,
    ".ras": load_xrr_rigaku,
    ".rasx": load_xrr_rasx,
}


def sniff_and_load(filepath, technique, se_spectrum=-1):
    """Pick the right loader given a technique hint and the file extension."""
    fp = Path(filepath)
    ext = fp.suffix.lower()
    if technique == "SE":
        if ext in CE_EXTS:
            return load_se_completeease(fp, spectrum=se_spectrum)
        return load_se_jaw(fp)
    if technique == "XRR":
        with open(fp, "rb") as f:
            start = f.read(4)
        # the content decides, so a renamed file still loads
        if start == b"*RAS":
            return load_xrr_rigaku(fp)
        if start == b"PK\x03\x04" or ext == ".rasx":
            return load_xrr_rasx(fp)
        if ext == ".ras":
            return load_xrr_rigaku(fp)
        return load_xrr_generic(fp)
    if technique == "NR":
        return load_nr_generic(fp)
    if technique == "SPR":
        return load_spr_generic(fp)
    if technique == "QCM":
        if fp.is_dir():
            return load_qcm_imes_folder(fp)
        return load_qcm_single_csv(fp)
    raise ValueError(f"Unknown technique: {technique}")