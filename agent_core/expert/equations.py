"""Reviewed equation records: one per calculation the checker can run. Data only; nothing here is executed.

The code is written by hand in checks.py and se.py. tests/test_expert.py runs every test_case.
Page numbers were read from the PDF page images, not from extracted text.
"""
_FUJIWARA = "Fujiwara, Spectroscopic Ellipsometry: Principles and Applications (2007)"
_REVIEW = "transcribed and compared with the page image by Claude Code on 2026-12-15; not yet reviewed by a person"

# human_review: None until a person has checked the source, equation, units, conventions and where it applies.
# Then write who and when: "Name, 2026-12-20". Until then every result that uses the record says it is provisional.
RECORDS = {
    "specular_q": {
        "formula": "Q = 4 pi sin(theta) / lambda",
        "source": "Standard definition, as given in the Expert mode specification; no indexed document page yet",
        "inputs": {"angle_deg": "degrees", "convention": "theta or 2theta", "wavelength_angstrom": "angstrom"},
        "conventions": "theta is measured from the surface; Q in 1/angstrom",
        "assumptions": ["specular, elastic reflection", "Q outside the sample"],
        "test_case": {"inputs": {"angle_deg": 2, "convention": "2theta", "wavelength_angstrom": 1.5406},
                      "expected": {"q_inv_angstrom": 0.14235584}, "tolerance": 1e-8},
        "reviewed": "test value supplied by the project owner",
        "human_review": None},
    "qcm_overtone_normalization": {
        "formula": "normalized shift = raw shift / n",
        "source": "Definition of the overtone-normalized shift; no indexed document page yet",
        "inputs": {"delta_f_hz": "Hz", "overtone": "odd integer n"},
        "conventions": "a raw shift is divided by n, a normalized one is used as it is",
        "assumptions": ["no mass is calculated"],
        "test_case": {"inputs": {"delta_f_hz": -75, "delta_f_kind": "raw", "overtone": 3, "baseline": "bare crystal",
                                 "medium": "air", "film": "rigid", "dissipation": "stated", "calibration": "17.7 ng/cm2/Hz, test sheet"},
                      "expected": {"normalized_shift_hz": -25}, "tolerance": 1e-12},
        "reviewed": "definition only",
        "human_review": None},
    "sauerbrey_limit": {
        "formula": "delta f / n proportional to -(film mass per unit area), for a very thin film; delta Gamma about 0",
        "source": "Johannsmann, Langhoff, Leppin, Sensors 21, 3490 (2021), section 4.5.1, Eq. (42); the film need not be like the quartz: "
                  "section 1, text with Figure 2",
        "inputs": {"question": "asks what the relation assumes"},
        "conventions": "a rule, not a calculation",
        "assumptions": ["very thin film", "not sheared to any appreciable extent by its own inertia", "a dry film; a layer in liquid needs section 4.6"],
        "test_case": None,
        "reviewed": "compared with the article text by Claude Code on 2026-12-15; not yet reviewed by a person",
        "human_review": None},
    "psi_delta": {
        "formula": "rho = r_p / r_s; Psi = atan|rho|; Delta = arg(rho) for rho = tan(Psi) exp(+i Delta), "
                   "-arg(rho) for rho = tan(Psi) exp(-i Delta)",
        "source": f"{_FUJIWARA}, Eqs. (4.1), (4.4) to (4.6), PDF page 96 (printed 83); sign for n + ik, PDF page 97 (printed 84)",
        "inputs": {"r_p": "complex amplitude, no unit", "r_s": "complex amplitude, no unit", "rho_convention": "+i or -i"},
        "conventions": "exp(+i Delta) goes with N = n - ik, exp(-i Delta) with N = n + ik. Output: 0 <= Psi <= 90, 0 <= Delta < 360 degrees",
        "assumptions": ["isotropic sample (no p-s conversion)", "r_p and r_s use the same time and sign convention"],
        "test_case": {"inputs": {"r_p": "0.5i", "r_s": "1", "rho_convention": "+i"},
                      "expected": {"psi_deg": 26.56505118, "delta_deg": 90.0}, "tolerance": 1e-7},
        "reviewed": _REVIEW,
        "human_review": None},
    "nk_convention": {
        "formula": "optics: N = n - ik with rho = tan(Psi) exp(+i Delta); physics: N = n + ik with rho = tan(Psi) exp(-i Delta)",
        "source": f"{_FUJIWARA}, Table A2.1, PDF page 359; PDF pages 96 and 97 (printed 83 and 84)",
        "inputs": {"question": "asks about n + ik or n - ik"},
        "conventions": "k >= 0 for absorption in both",
        "assumptions": ["the source's own pairing; some authors keep exp(+i Delta) with n + ik, which reverses the sign of Delta"],
        "test_case": None,
        "reviewed": _REVIEW,
        "human_review": None},
    "se_forward": {
        "formula": "r_012 = (r_01 + r_12 exp(-2i beta)) / (1 + r_01 r_12 exp(-2i beta)) for p and s; beta = 2 pi d N_1 cos(theta_1) / lambda; "
                   "r_p = (N_t cos_i - N_i cos_t) / (N_t cos_i + N_i cos_t); r_s = (N_i cos_i - N_t cos_t) / (N_i cos_i + N_t cos_t); "
                   "N_0 sin(theta_0) = N_1 sin(theta_1) = N_2 sin(theta_2)",
        "source": f"{_FUJIWARA}, Eqs. (2.57), (2.61), PDF page 49 (printed 35); Eqs. (2.83), (2.86), (2.89), PDF page 60 (printed 46); "
                  "beta, PDF page 61 (printed 47)",
        "inputs": {"wavelength_nm": "nm", "aoi_deg": "degrees from the surface normal", "ambient_n": "-", "film_n": "-", "film_k": "-",
                   "film_thickness_nm": "nm", "substrate_n": "-", "substrate_k": "-"},
        "conventions": "N = n - ik with k >= 0 for absorption, rho = tan(Psi) exp(+i Delta); 0 <= Delta < 360 degrees",
        "assumptions": ["one isotropic, homogeneous film", "flat, sharp interfaces", "semi-infinite, isotropic substrate",
                        "transparent ambient", "coherent, monochromatic, parallel beam"],
        # half-wave film: exp(-2i beta) = 1, so the answer is the bare substrate, worked out by hand from Eqs. (2.57), (2.61):
        # cos_t = 0.90139, r_p = 0.0986/1.9014 = 0.05186, r_s = -1.30278/2.30278 = -0.56574, Psi = atan(0.09167)
        "test_case": {"inputs": {"wavelength_nm": 632.8, "aoi_deg": 60, "ambient_n": 1, "film_n": 1.5, "film_k": 0,
                                 "film_thickness_nm": 632.8 / (2 * 1.5 * (1 - (0.75 / 1.5 ** 2)) ** 0.5), "substrate_n": 2, "substrate_k": 0},
                      "expected": {"psi_deg": 5.238, "delta_deg": 180.0}, "tolerance": 0.001},
        "reviewed": _REVIEW,
        "human_review": None},
    "cauchy_transparency": {
        "formula": "n(lambda) = A + B/lambda^2 + C/lambda^4 + ..., k = 0",
        "source": f"{_FUJIWARA}, Eq. (5.17), PDF page 183 (printed 170)",
        "inputs": {"question": "what is said about absorption"},
        "conventions": "a rule, not a calculation",
        "assumptions": ["the film does not absorb anywhere in the fitted range"],
        "test_case": None,
        "reviewed": _REVIEW,
        "human_review": None},
}

CHECKS = {"qcm_sauerbrey_conditions": "qcm_overtone_normalization"}      # check name -> record, where they differ


def review_note(check):
    """Whether a person reviewed the equation behind a check. Separate from the check's own result."""
    record = RECORDS.get(CHECKS.get(check, check))
    if record is None:
        return None
    if record["human_review"]:
        return f"Equation record reviewed by {record['human_review']}."
    return "Provisional: this equation record has not been reviewed by a person yet."
