# Expert mode: source inventory

Checked 2026-12-15. One page for Aiden: [source_checklist.md](source_checklist.md). How to add a document: HANDOFF.md, section 5.

Public references for XRR, NR and QCM were added on 2026-12-15, along with ModalFit's own code. None of them is a procedure for the lab's own instruments.
In the tables below, priority 1 comes from the lab, 2 can be fetched once someone approves the download, 3 is background.

## What exists now

| | Manifest | Source folder | Indexed | State |
|---|---|---|---|---|
| SE | `expert_data/sources/manifest.yaml`, 13 entries | `expert_data/sources/spectroscopic ellipsometry/` | 9 literature, 4 physics and software | Supervised demo. Known wrong answers: HANDOFF.md, section 3 |
| XRR | Same file | `expert_data/sources/xrr/` | 4 literature, 5 refnx (checker) | General questions, supervised. Nothing for the SmartLab XE |
| NR | Same file | `expert_data/sources/nr/`, and the refnx files in `xrr/` | 11 literature, 5 refnx (checker) | General questions, supervised. The lab's beamline is unknown |
| QCM | Same file | `expert_data/sources/qcm/` | 2 literature | Sensor facts and theory, supervised. Nothing for the controller. No mass or thickness |
| ModalFit | `modalfit_chat/expert_manifest.yaml` (tracked) | this repository | 14 entries: XRR 9, NR 7, QCM 7 (some serve several) | Answers marked "ModalFit implementation". The QCM formula is tagged "known defect, unreviewed" |

To add documents: put the files under `expert_data/sources/`, add an entry to `manifest.yaml`, run `python -m agent_core.expert index expert_data/sources`.
Documents that did not change are not embedded again. Both the files and the index stay out of git.

## Public references, accessed 2026-12-15

The XRR, NR and refnx paper rows that are shared appear once. The local manifest holds the same facts for each file.

| Technique | Title | Version | Scope | URL |
|---|---|---|---|---|
| XRR | Rigaku, "What Is X-ray Reflectometry (XRR)?" | No date on the page | Vendor overview of the technique | [rigaku.com](https://rigaku.com/resources/techniques/x-ray-reflectometry-xrr) |
| XRR | Rigaku, SmartLab Studio II brochure | Ver2 in the file name, PDF dated 2017-08-09 | Vendor overview. It describes the software for the **SmartLab SE**, so it is not used for the XE | [PDF](https://rigaku.com/hubfs/2024%20Rigaku%20Global%20Site/Resource%20Hub/Knowledge%20Library/Brochures/BR_23_SmartLab%20Studio%20II%20brochure_en_A4_4064745726_Ver2_low-res.pdf) |
| XRR, NR | Nelson and Prescott, "refnx: neutron and X-ray reflectometry analysis in Python" | J. Appl. Cryst. 52, 193-200 (2019) | Method and the 2019 design of refnx | [PMC6362611](https://pmc.ncbi.nlm.nih.gov/articles/PMC6362611/) |
| XRR, NR | refnx documentation: overview, FAQ, getting started, reflect and dataset API | 0.1.67 in the address; the page heading says 1.0 | How the installed refnx behaves. Checker collection | [readthedocs](https://refnx.readthedocs.io/en/v0.1.67/) |
| NR, XRR | ORSO, specifications for the text reflectivity file | Last modified 2023-06-16 | The `.ort` format, not what a given file contains | [reflectometry.org](https://www.reflectometry.org/advanced_and_expert_level/file_format) |
| NR | Neutron Science Software at ORNL, Reflectometry | No date on the page | Which software belongs to which SNS instrument | [readthedocs](https://neutrons-software-overview.readthedocs.io/en/latest/reflectometry.html) |
| NR | lr_reduction, specular reflectivity reduction workflow | 2.11.0 | Software for SNS BL-4B | [readthedocs](https://lr-reduction.readthedocs.io/latest/user/workflow.html) |
| NR | Magnetism Reflectometer Data Reduction Manual (cover: "QuickNXS Users Manual") | 1.0, 2014-10-29 | Software for SNS BL-4A. Old | [PDF](https://neutrons-user-facilities.ornl.gov/wp-content/uploads/2026/08/doc-magref-bl4a-sns-magnetism-reflectometer-data-reduction-manual.pdf) |
| NR | QuickNXS documentation: overview, reduction, output file | 4.16.0.dev1 | Software for SNS BL-4A, current | [readthedocs](https://reflectivity-ui.readthedocs.io/en/latest/user/index.html) |
| NR | Mantid: MagnetismReflectometryReduction v1, LiquidsReflectometryReduction v1 | 6.16.0 | The algorithms for the two SNS instruments | [BL-4A](https://docs.mantidproject.org/v6.16.0/algorithms/MagnetismReflectometryReduction-v1.html), [BL-4B](https://docs.mantidproject.org/v6.16.0/algorithms/LiquidsReflectometryReduction-v1.html) |
| NR | Mantid: ISIS Reflectometry | 6.16.0 | Reduction at ISIS in the UK, not SNS | [mantidproject.org](https://docs.mantidproject.org/v6.16.0/techniques/ISIS_Reflectometry.html) |
| QCM | Johannsmann, Langhoff, Leppin, "Studying Soft Interfaces with Shear Waves" | Sensors 21, 3490 (2021), CC BY | Theory and applications. The web copy is indexed: the text inside the PDF doubles words on some pages | [PMC8157064](https://pmc.ncbi.nlm.nih.gov/articles/PMC8157064/) |
| QCM | Quartz Pro data sheet QCM5140CrAu120-050-Q | Revised 2014-08-15 | This sensor. See the QCM section | [PDF](https://www.quartzpro.com/dokument/QCM5140CrAu120-050-Q.pdf) |

**Downloaded but not indexed:** the [MAGREF Quick Start Guide](https://neutrons-user-facilities.ornl.gov/wp-content/uploads/2026/08/doc-magref-bl4a-sns-quick-start-guide.pdf)
(4 pages, 2010). It is a flow chart for mounting and laser alignment. Its extracted text mixes the steps of three sample holders, so an answer could give
them in the wrong order. Read the PDF.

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
| Done | refnx documentation (checker collection) | refnx, XRR and NR | 0.1.67, the installed version | [readthedocs](https://refnx.readthedocs.io/en/v0.1.67/), package under BSD licence | **Yes**, indexed |
| 3 | "Integrated Thin Film Analysis Software GlobalFit (Reflectivity Analysis)" | GlobalFit | Rigaku Journal 26(1), 2010, pp. 28-29 | [rigaku.com](https://rigaku.com/journal/winter-2010-volume-26-no-1/28-29) | No. A product note, not a manual |

Not suitable: Yale's "Rigaku SmartLab XRD" procedure (version 1.6, June 2025) covers powder diffraction only, at another lab.

**Result:** general XRR questions can now be answered with a citation. Nothing covers the SmartLab XE, so alignment, slits and scan settings get no answer.
The missing documents are the priority 1 rows.

## NR

Instrument or beamline: **unknown**. Reduction software: **unknown**. No NR file, notebook or log names one. Do not treat any row below as
the lab's own until the beamline is confirmed.

| Pri. | Title | Applies to | Version | Location | Usable copy |
|---|---|---|---|---|---|
| 1 | One reduced file with its column description | The beamline used | Unknown | Aiden | No |
| 1 | Reduction guide for the software that was used | The beamline used | Unknown | Aiden or the beamline scientist | No |
| Done | refnx documentation | Fitting; ModalFit uses refnx | 0.1.67 | See XRR | **Yes**, indexed |
| Done, useful if it was SNS BL-4B | lr_reduction workflow | Liquids Reflectometer | 2.11.0 | See the public references | **Yes**, indexed |
| Done, useful if it was SNS BL-4A | Data reduction manual and QuickNXS documentation | Magnetism Reflectometer | 1.0 and 4.16.0.dev1 | See the public references | **Yes**, indexed |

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
| Done | Johannsmann, Langhoff, Leppin, "Studying Soft Interfaces with Shear Waves: Principles and Applications of the Quartz Crystal Microbalance (QCM)" | QCM in general. Section 4.5.1 covers the Sauerbrey limit | Sensors 21, 3490 (2021) | [PMC8157064](https://pmc.ncbi.nlm.nih.gov/articles/PMC8157064), CC BY | **Yes**, indexed |
| 3 | NanoVNA-H4 guide, only if that is the controller | NanoVNA-H4 | Must match the firmware | The [firmware project](https://github.com/hugen79/NanoVNA-H) links no H4 guide | No |

The normal chat's slab-model estimate (not Expert mode) uses a fixed 17.7 ng/cm²/Hz (`agent_core/tools.py`). Compare it with the sensor's own value when that is known.
