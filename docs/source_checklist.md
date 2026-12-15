# Source checklist for Aiden

Expert mode answers only from documents we give it. Today it has ellipsometry (SE) documents, public references for XRR, NR
and QCM, and ModalFit's own code. It has nothing about the lab's own instruments. Details and links: [source_inventory.md](source_inventory.md). Please do not send passwords or licence keys.

## What we have

- **SE:** 13 indexed documents, including the CompleteEASE 6.54 manual. Enough for the demo.
- **XRR:** two real scans (an oxide wafer and a coated QCM sensor), two Rigaku overviews, and the refnx paper and documentation. No SmartLab XE manual or procedure.
- **NR:** the ORSO file format, and public software documentation for SNS and ISIS beamlines. No measurement.
- **QCM:** the sensor's data sheet and one review article. No measurement. The XRR scan of the sensor is not QCM data.

## What we need, most important first

**XRR**
- [ ] The lab's procedure for an XRR measurement: alignment, slits, scan settings, and how the data are exported
- [ ] The SmartLab XE manual and the analysis software manual that came with the instrument. The brochure we have is for the SmartLab SE
- [ ] Proof of the oxide wafer's thickness: certificate or ellipsometry result

**QCM**
- [ ] One sweep of a coated sensor and the sweep of the same sensor before coating
- [ ] The lab's QCM procedure, and the manual of the QCM controller and its software
- [ ] A decision on ModalFit's QCM formula, which is wrong today (HANDOFF.md, section 6)
- [ ] The sensor's Au and Cr thickness and its mass sensitivity (ng/cm²/Hz), with where the number comes from. The data sheet gives neither

**NR**
- [ ] One reduced data file, with what each column means
- [ ] The beamline's data reduction guide, for the version that was used

## What we need you to confirm

| Question | What we know now | Your answer |
|---|---|---|
| Which lab owns each SmartLab? | The two scans come from **two different** SmartLab XE instruments. The wafer scan used a sealed Cu tube (40 kV, 45 mA). The sensor scan used a rotating Cu anode (45 kV, 200 mA). | |
| Measurement and analysis software, with versions? | Not recorded in either file | |
| Was any other correction applied to the intensities, such as for the attenuator? | Both files say background and dead-time correction were on | |
| Which NR beamline, and which reduction software and version? | Unknown | |
| Is dQ in the NR file sigma or FWHM? | Unknown. ModalFit assumes FWHM | |
| What drives the QCM, with which software and version? | Our software is written for a NanoVNA-H4. We don't know what the lab really uses. | |
| Are QCM shifts raw, or divided by the overtone? | Unknown | |
| Are we allowed to keep a local copy of each manual? | Copies stay on one computer and are never put on GitHub | |

A procedure must name the lab in its title. Without that, Expert mode will not use it for questions about "our" instrument.
