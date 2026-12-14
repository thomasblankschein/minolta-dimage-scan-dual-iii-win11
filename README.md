# dimage-dual3: Minolta Dimage Scan Dual III on Windows 11

A scanning tool for the **Minolta Dimage Scan Dual III** film scanner
(USB ID `0686:400d`, SCSI ID `MINOLTA FS-V3`) on Windows 11 x64.
It is a Python port of the Dual III path of the SANE `avision` backend
(`backend/avision.c`, GPL-2.0-or-later).

It is **not a kernel driver**. Windows binds the scanner to Microsoft's
built-in **WinUSB** driver, and the tool talks to the device directly
through libusb, just as SANE does on Linux.

> **Status: untested on real hardware.** The protocol comes from the SANE
> backend, which lists the Dual III as "good". The data routines
> (calibration, gamma table, motor acceleration table, SET WINDOW block)
> are tested byte for byte against the original C code. The whole flow runs
> against a simulated scanner. Whether the real scanner answers the same
> way will only show with the test procedure below.

## Features

| Feature | Source | Status |
|---|---|---|
| Detection, initialization, lamp | SANE (`attach`, `sane_open`, `wait_4_light`) | ported |
| Calibration (dark/white shading) at start | SANE (`normal_calibration`) | ported, checked against C |
| Frame selection (film strip 1–6, slides 1–4) | SANE (`set_frame`) | ported |
| Eject the film holder | SANE (`set_frame(0xff)`), fallback `OBJECT POSITION 0x00` | ported; SANE does not enable it as an option for the Dual III |
| Exposure 0–1000 % | SANE (window field) | ported; separate per-channel values are an extension |
| 8/16-bit color or grayscale scans, any dpi up to 2820, scan area | SANE (`set_window`, `reader_process`) | ported |
| Gamma, brightness, contrast | SANE (`send_gamma`) | ported, checked against C |
| Save as TIFF (16 bit, with dpi) | new | tested (simulator) |
| Scan all frames of a holder in a row | new | tested (simulator) |
| Manual focus, autofocus | Dual IV command `SEND 0x88` from SANE | **experimental**, SANE supports it on the Dual IV only |
| Multi-sampling | SANE window bit | untested |

Not included: infrared/ICE (the Dual III has none), a TWAIN/WIA driver, a
graphical user interface, negative conversion with orange mask correction
(`--invert` is only a simple inversion).

## Installation on Windows 11

### 1. Install the WinUSB driver (once, with Zadig)

1. Connect and switch on the scanner, **without a film holder**.
2. Download Zadig from the official site <https://zadig.akeo.ie> and run it.
3. Tick **Options → List All Devices**.
4. Pick the scanner in the list. It is called "Dimage Scan Dual III" or
   similar; what counts is the **USB ID `0686 400D`**.
5. Select **WinUSB** as the target driver and click **Install Driver** (or
   **Replace Driver**).

The scanner then shows up in Device Manager under "Universal Serial Bus
devices". The original Minolta software no longer works with the device.
To undo: Device Manager, right-click the device, **Uninstall device** with
"Delete the driver", then reconnect the scanner.

`driver/dimage_dual3_winusb.inf` is the same binding as an INF file, for
those who sign driver packages themselves. Unsigned, Windows 11 x64 refuses
it; Zadig takes care of signing automatically.

### 2. Install the tool

1. Install Python 3.9 or newer from
   <https://www.python.org/downloads/windows/> (tick "Add python.exe to
   PATH" during setup).
2. Clone or unpack this repository anywhere, e.g. `C:\dimage-dual3`.
3. Double-click `windows\install.bat`. It creates its own environment
   `.venv` and installs `pyusb`, `libusb-package` (ships `libusb-1.0.dll`),
   `numpy` and `tifffile`.

Then run it from a command prompt in that folder:

```
windows\dimage-dual3.bat --help
```

## Usage

```
windows\dimage-dual3.bat info
windows\dimage-dual3.bat scan --frame 1 -o frame1.tif
windows\dimage-dual3.bat scan --frame 3 -r 2820 -m color16 --gamma 1.0 -o frame3.tif
windows\dimage-dual3.bat scan --all-frames -m color16 -o strip-{frame}.tif
windows\dimage-dual3.bat scan --frame 2 --exposure 150 -o bright.tif
windows\dimage-dual3.bat scan --frame 2 --area 2,2,22,34 -r 1410 -o crop.tif
windows\dimage-dual3.bat frame 4
windows\dimage-dual3.bat eject
```

Main `scan` options:

* `-r/--resolution`: dpi, default is the optical resolution (2820).
* `-m/--mode`: `color` (8 bit), `color16`, `gray`, `gray16`, depending on
  what the scanner reports (`info` shows the list).
* `--frame N` or `--all-frames`.
* `--exposure P` (0–1000 %, default 100) or `--exposure-rgb R G B`.
* `--gamma`: default 2.22 as in SANE; for further processing of negatives,
  `--gamma 1.0` (linear) with `-m color16` is usually better.
* `--invert`: simple inversion for negatives.
* `--compress`: lossless TIFF compression.
* `--focus N` / `--autofocus`: **experimental**, see below.

The tool calibrates at every start, like SANE (`--no-calibrate` skips it).
An inserted film holder causes a warning; if scans show stripes or color
casts, start without the holder and insert it only after "Calibrating ..."
has finished.

Global options go **before** the command:
`--log file.txt` records the complete USB trace,
`--debug` shows more messages, `--simulate` runs without hardware.

## Test procedure for the first run

Use `--log` at every step and keep the log if something goes wrong.

1. **Without scanner**: `windows\dimage-dual3.bat --simulate scan --frame 2 -r 300 -o sim.tif`
   must produce a TIFF file with a test chart. Then the Python side is fine.
2. **Detection** (scanner on, no holder, WinUSB installed):
   `windows\dimage-dual3.bat --log 1-info.txt info`.
   Expected: `MINOLTA FS-V3`, 2820 dpi, film holder "empty".
   On "not found": check the Zadig step.
3. **Calibration**: `windows\dimage-dual3.bat --log 2-calib.txt calibrate`.
   The scanner should audibly work and return without an error.
4. **Film holder**: insert the strip holder, then
   `windows\dimage-dual3.bat --log 3-info.txt --no-calibrate info`.
   Expected: "Film holder (35mm strip), frame 1 of 6".
   Then `... --no-calibrate frame 3` and `info` again: it must report
   frame 3. The holder does not move yet; the scanner goes there at the
   next scan.
5. **Preview scan**: `windows\dimage-dual3.bat --log 4-scan.txt scan --frame 1 -r 300 -o test300.tif`.
   Check the image: correct orientation, no stripes, plausible colors.
6. **Full scan**: `... scan --frame 1 -m color16 -o test-full.tif`
   (2820 dpi, 16 bit, takes a few minutes, file about 60 MB).
7. **Exposure**: two scans with `--exposure 70` and `--exposure 200`
   must differ clearly in brightness.
8. **Eject**: `... --no-calibrate eject`.
9. **Experimental, last**: `... --no-calibrate focus 0`, then
   `... --no-calibrate focus 60`. If the scanner answers "ILLEGAL REQUEST",
   the Dual III does not know the focus command and the focus features stay
   off. Otherwise `scan --frame 1 -r 300 --autofocus -o af.tif`
   (takes several minutes, about 30 small test scans).

If a step hangs: Ctrl+C, switch the scanner off and on again.

## Known risks

* The Dual III is only described by SANE; according to another analysis
  (hjr555/minolta-scanner-driver) Minolta's Windows software uploads a
  firmware into RAM at start. SANE does not do that for the Dual III and
  still reports "good". If the scanner does not react to scan commands,
  that is the first lead; the logs of steps 2–5 will show it.
* Eject and focus are not enabled for the Dual III in SANE.
* SANE quirks in the calibration are kept on purpose (e.g. the byte-wise
  subtraction of the dark values), because exactly this code works with
  the device.

## Layout

```
dimage_dual3/transport.py   USB transport (avision_cmd, status, REQUEST SENSE)
dimage_dual3/algorithms.py  calibration, gamma, motor table, SET WINDOW
dimage_dual3/scanner.py     device flow (open, calibrate, frames, scan, focus)
dimage_dual3/cli.py         command line, TIFF output
dimage_dual3/simulator.py   simulated scanner for tests
tests/                      pytest; test_against_c.py compares with the C original
driver/                     WinUSB INF
windows/                    install.bat, dimage-dual3.bat
```

Tests: `python -m pytest tests` (the C comparison needs `gcc`).

## Possible next steps

* A small graphical interface with preview and frame selection.
* A standalone `.exe` (PyInstaller), so no Python install is needed.
* A TWAIN or WIA driver, so Photoshop, GIMP and others can scan directly.
  That is considerably more work (a WIA minidriver in C++ with a signed
  package); it makes sense only once this tool works on the hardware.

## License

This program is licensed under the **GNU General Public License, version 2
or (at your option) any later version** (GPL-2.0-or-later); the full text
is in [`LICENSE`](LICENSE). This license is required because the code is
derived from `backend/avision.c` of SANE
(Copyright 1999–2015 René Rebe, Meino Christian Cramer, Jose Paulo
Moitinho de Almeida, Mike Kelly and other SANE contributors). The SANE
linking exception does not apply to this standalone program.
