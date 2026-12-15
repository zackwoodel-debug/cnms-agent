# Expert mode: source inventory

Checked 2026-12-15. One page for Aiden: [source_checklist.md](source_checklist.md). How to add a document: HANDOFF.md, section 5.

One document was added on 2026-12-15: the QCM sensor data sheet. "Open" means the publisher lets anyone read it online. We still need a local copy
to index it. Priority 1 comes from the lab, 2 can be fetched once someone approves the download, 3 is background.

## What exists now

| | Manifest | Source folder | Indexed | State |
|---|---|---|---|---|
| SE | `expert_data/sources/manifest.yaml`, 13 entries | `expert_data/sources/spectroscopic ellipsometry/` | 9 literature, 4 physics and software | Supervised demo. Known wrong answers: HANDOFF.md, section 3 |
| QCM | Same file, 1 entry | `expert_data/sources/qcm/` | 1 literature: the sensor data sheet | Facts about the sensor only. Instrument, procedure and analysis: fixture only |
| XRR, NR | None. `examples/expert_manifest.template.yaml` has one XRR and one refnx placeholder | None | 0 | Fixture only: invented texts in `examples/expert_demo/` |

To add documents: put the files under `expert_data/sources/`, add an entry to `manifest.yaml`, run `python -m agent_core.expert index expert_data/sources`.
Documents that did not change are not embedded again. Both the files and the index stay out of git.

## XRR

### Instruments, read from the two scan files

| | Oxide wafer (`.rasx`) | Coated sensor (`.ras`) |
|---|---|---|
| System name in the file | SmartLabXE | SmartLabXE |
| X-ray source | Sealed Cu tube, 40 kV, 45 mA | Rotating Cu anode, 45 kV, 200 mA |
| Detector | HyPix3000(H) | HyPix3000(H) |
| Attachment | XY-4inch | RxRy |
| Goniometer unit version | 8.1.0 | 6.4.0 |
| Instrument ID in the file | Different from the sensor scan | Different from the wafer scan |
| Lab, measurement software, analysis software | **Unknown** | **Unknown** |

These are two instruments, so a manual or procedure for one may not apply to the other.

### Sources

| Pri. | Title | Applies to | Version | Location | Usable copy |
|---|---|---|---|---|---|
| 1 | Lab XRR procedure | One of the two SmartLabs; ask which | Unknown | Aiden | No |
| 1 | Rigaku SmartLab instruction manual (exact title unknown) | SmartLab XE | Unknown | Supplied with the instrument. No public official copy found | No |
| 1 | Manual of the measurement and analysis software (exact title unknown) | Unknown. Rigaku's current XRR Plugin belongs to SmartLab Studio II; GlobalFit is older | Unknown | Supplied with the software | No |
| 1 | Export examples with known settings, and a reference thickness | Both instruments | | Aiden | Two scans; no reference thickness |
| 2 | M. Yasaka, "X-ray thin-film measurement techniques V. X-ray reflectivity measurement" | XRR in general | Rigaku Journal 26(2), 2010 | [rigaku.com](https://www.rigaku.com/journal/summer-2010-volume-26-no-2/01-09), copyright Rigaku. Found by search, not opened | No |
| 2 | refnx documentation (checker collection) | refnx, XRR and NR | 0.1.67, the installed version | [readthedocs](https://refnx.readthedocs.io/en/v0.1.67/), package under BSD licence | No |
| 3 | "Integrated Thin Film Analysis Software GlobalFit (Reflectivity Analysis)" | GlobalFit | Rigaku Journal 26(1), 2010, pp. 28-29 | [rigaku.com](https://rigaku.com/journal/winter-2010-volume-26-no-1/28-29) | No. A product note, not a manual |

Not suitable: Yale's "Rigaku SmartLab XRD" procedure (version 1.6, June 2025) covers powder diffraction only, at another lab.

**Result:** XRR literature stays fixture-only. Asked on 2026-12-15 against the current index, "How do I align a sample for XRR on the
Rigaku SmartLab?" and "How does Kiessig fringe spacing relate to film thickness in XRR?" both got "no indexed source". A supported question with a
citation could not be tested. The missing documents are the priority 1 rows; the Yasaka article would be enough for a first general question.

## NR

Instrument or beamline: **unknown**. Reduction software: **unknown**. No NR file, notebook or log names one. Do not treat any row below as
the lab's own until the beamline is confirmed.

| Pri. | Title | Applies to | Version | Location | Usable copy |
|---|---|---|---|---|---|
| 1 | One reduced file with its column description | The beamline used | Unknown | Aiden | No |
| 1 | Reduction guide for the software that was used | The beamline used | Unknown | Aiden or the beamline scientist | No |
| 2 | refnx documentation | Fitting; ModalFit uses refnx | 0.1.67 | See XRR | No |
| 2, if it was SNS BL-4B | "Liquids Reflectometer Reduction" | Liquids Reflectometer | Not stated on the page | [lr-reduction](https://lr-reduction.readthedocs.io/). The start page does not describe the columns or dQ | No |
| 2, if it was SNS BL-4A | Magnetism Reflectometer Data Reduction Manual | QuickNXS | Not checked | [Linked](https://sns.gov/sites/default/files/Magnetism-Reflectometer-Data-Reduction-Manual.pdf) from the [SNS software overview](https://neutrons-software-overview.readthedocs.io/en/latest/_sources/reflectometry.rst.txt); not opened | No |

That overview names RefRed for BL-4B, while a separate `lr_reduction` package also exists. Ask which one made the file.

## QCM

**Sensor (confirmed by the project owner):** Quartz Pro QCM5140CrAu120-050-Q. From its data sheet:

| Fact | Value | Page |
|---|---|---|
| Cut, shape | AT, plano-plano, bevelled | 1 |
| Frequency | 5.000 MHz nominal, 4.960 MHz centre, ± 10 kHz | 1 |
| Q-value, shunt capacitance | > 100 000, typically 5 pF | 1 |
| Electrodes | Cr/Au on both sides; front 12.0 mm, back 5.0 mm diameter; contacts on one side | 1, 3 |
| Blank diameter | 14.0 mm | 1, 3 |
| Useful overtones | "up to 13th", a vendor statement | 1 |
| Holder | Compatible with Q-Sense | 1, 3 |
| **Au thickness, Cr thickness, roughness, mass sensitivity** | **Not stated: unknown** | none |

Fitting a Q-Sense holder does not mean a Q-Sense instrument was used.

**Controller:** unknown. This project's code drives a NanoVNA-H4, and older code supports a SARK-110. No record shows which one the lab used, or its firmware.
**Acquisition software:** unknown. No QCM sweep is available. The XRR scan of the coated sensor is not QCM data.

| Pri. | Title | Applies to | Version | Location | Usable copy |
|---|---|---|---|---|---|
| 1 | One sweep with its bare-sensor baseline | Controller used | | Aiden | No |
| 1 | Lab QCM procedure | Controller and software used | Unknown | Aiden | No |
| 1 | Manual of the controller and its software | Not known yet | Unknown | Aiden | No |
| Done | "Detailed Specification for QCM Sensor Part # QCM5140CrAu120-050-Q" | This sensor | Issued 2011-03-04, revised 2014-08-15, 3 pages | [quartzpro.com](https://www.quartzpro.com/dokument/QCM5140CrAu120-050-Q.pdf); local copy in `expert_data/sources/qcm/` | **Yes**, indexed |
| 1 | Au and Cr thickness and mass sensitivity of this sensor | This sensor | | Quartz Pro or Aiden | No |
| 2 | Johannsmann, Langhoff, Leppin, "Studying Soft Interfaces with Shear Waves: Principles and Applications of the Quartz Crystal Microbalance (QCM)" | QCM in general. Section 4.5.1 covers the Sauerbrey limit | Sensors 21, 3490 (2021) | [PMC8157064](https://pmc.ncbi.nlm.nih.gov/articles/PMC8157064), CC BY | No |
| 3 | NanoVNA-H4 guide, only if that is the controller | NanoVNA-H4 | Must match the firmware | The [firmware project](https://github.com/hugen79/NanoVNA-H) links no H4 guide | No |

The normal chat's slab-model estimate (not Expert mode) uses a fixed 17.7 ng/cm²/Hz (`agent_core/tools.py`). Compare it with the sensor's own value when that is known.
