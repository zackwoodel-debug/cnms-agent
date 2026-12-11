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
from pathlib import Path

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


def load_xrr_rigaku(filepath):
    """Rigaku .ras -> DataFrame(angle deg, intensity, intensity_err, Q, R)."""
    fp = Path(filepath)
    metadata, data_lines, inside = {}, [], False
    with open(fp, encoding="utf-8", errors="replace") as f:
        for line in f:
            s = line.strip()
            if s == "*RAS_INT_START":
                inside = True
                continue
            if s == "*RAS_INT_END":
                inside = False
                continue
            if inside:
                if s and not s.startswith("*"):
                    data_lines.append(s)
                continue
            if s.startswith("*"):
                kv = s[1:].strip().split(" ", 1)
                if len(kv) == 2:
                    metadata[kv[0].strip()] = kv[1].strip()
    if not data_lines:
        with open(fp, encoding="utf-8", errors="replace") as f:
            for line in f:
                s = line.strip()
                if s and not s.startswith("*"):
                    data_lines.append(s)
    rows = []
    for line in data_lines:
        parts = line.split()
        try:
            row = [float(p) for p in parts[:3]]
            if len(row) == 2:
                row.append(0.0)
            rows.append(row)
        except ValueError:
            continue
    if not rows:
        raise ValueError(f"No numeric XRR data found in {fp.name}")
    df = pd.DataFrame(rows, columns=["angle (deg)", "intensity (counts)",
                                      "intensity_err (counts)"])
    raw_wl = metadata.get("MEAS_COND_WAVELENGTH_1", "1.5406") or "1.5406"
    try:
        wl_A = float(str(raw_wl).split()[0])
    except (ValueError, IndexError):
        wl_A = 1.5406
    theta_rad = np.radians(df["angle (deg)"].values.astype(float) / 2.0)
    df["Q (A^-1)"] = 4.0 * np.pi * np.sin(theta_rad) / wl_A
    I = df["intensity (counts)"].values.astype(float)
    I0 = float(I[0]) if float(I[0]) > 0 else 1.0
    df["R"] = I / I0
    # .ras carries no error column (the 3rd column is the attenuator
    # coefficient, not an uncertainty), so use counting statistics:
    # sigma_I = sqrt(I), floored at one count for empty high-Q bins.
    # Without this XRR chi^2 had no absolute scale at all.
    df["R_err"] = np.sqrt(np.maximum(I, 1.0)) / I0
    return df, metadata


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