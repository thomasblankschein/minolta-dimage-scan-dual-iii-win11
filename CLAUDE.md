# CLAUDE.md — handover notes for dimage-dual3

Context for a new Claude Code session working on this repository. Read this
first; README.md is the user-facing documentation.

## What this is

A user-mode scanning tool for the **Minolta Dimage Scan Dual III**
(USB `0686:400d`, SCSI inquiry `MINOLTA FS-V3`, firmware seen on the
owner's unit: `1.10`) on **Windows 11 x64**. It is a Python port of the
Dual III film-scanner path of the SANE `avision` backend
(`backend/avision.c` / `avision.h`, gitlab.com/sane-project/backends,
master as of 2026-12-13). No kernel driver: the device is bound to
Microsoft's WinUSB with **Zadig**, and the tool talks to it through
pyusb + libusb-1.0 (`libusb-package` ships the DLL on Windows).

Owner: Thomas (GitHub `thomasblankschein`). He writes German; the repo
(code, comments, output, docs) is **English only** — keep it that way.
His checkout: `D:\minolta\minolta-dimage-scan-dual-iii-win11`, run from
PowerShell via `windows\dimage-dual3.bat ...` (uses `.venv` created by
`windows\install.bat`).

## License (do not change)

GPL-2.0-or-later (`LICENSE` = unmodified GPL-2 text). Mandatory because
the code is a derivative of `avision.c` ("GPL v2 or later"). The SANE
linking exception does not cover this standalone program. Every source
file carries `SPDX-License-Identifier: GPL-2.0-or-later`. Do not copy code
from hjr555/minolta-scanner-driver (MIT, but contains Minolta binaries and
unverified claims) without checking; treat it as a hint source only.

## Layout

```
dimage_dual3/transport.py   USB transport: avision_cmd() / avision_usb_status()
                            port, sense decoding, BUSY handling, trace log
dimage_dual3/algorithms.py  pure data routines, byte-exact with C:
                            calibration (sort_and_average, dark/white shading,
                            dark merge), gamma table, acceleration table
                            (float32 like C), SET WINDOW block builder
dimage_dual3/scanner.py     device flow: Inquiry parsing (attach), open,
                            calibrate, frame/eject, set_window, gamma,
                            accel tables, scan/read loop, color/line pack,
                            experimental focus/autofocus
dimage_dual3/cli.py         argparse CLI (info, calibrate, frame, eject,
                            focus, scan), TIFF output via tifffile
dimage_dual3/simulator.py   fake Dual III at transport level (--simulate)
tests/test_against_c.py     compiles tests/c_reference/avision_reference.c
                            (verbatim SANE routines) and compares bytes
tests/test_simulator.py     end-to-end flows against the simulator
driver/dimage_dual3_winusb.inf  WinUSB INF (needs signing; Zadig is the
                            supported path)
windows/install.bat         finds Python (py -3 / python / python3, runs
                            each so the Store alias is skipped), makes .venv
windows/dimage-dual3.bat    runs the tool from .venv
```

## Protocol (from avision.c)

USB transport per command: bulk-OUT CDB (padded to 10 bytes) → optional
bulk data phase (OUT for SEND/SET WINDOW, IN for READ) → **1 status byte**
on bulk-IN (fallback interrupt-IN; the owner's unit has bulk-out 0x01,
bulk-in 0x83, int-in 0x82). Status 0x00 good, 0x02 → REQUEST SENSE
(0x03, 22 bytes), 0x08 busy. A 1-byte answer where data was expected is a
status → resend. Timeouts: 30 s data, 10 s status, 1 s for INQUIRY.

READ (0x28) / SEND (0x2A) CDB: `[op, 0, datatype, 0, qual_hi, qual_lo,
len24, 0]`; qualifier = `data_dq` = 0x0A0D on new-protocol devices (Dual
III is new protocol), except: gamma/calib/accel use the channel/table
index, focus 0x88 uses 0.

Datatypes used: 0x00 image, 0x60 calib format (32 B), 0x61/0x62 white
calib, 0x66 dark calib, 0x64 accessories, 0x6C accel info (24 B) / table,
0x81 gamma (per channel), 0x82 calib send (qual 0x12 color, one command —
AV_ONE_CALIB_CMD), 0x83 3x3 matrix, 0x87 film holder (8 B: holder type,
frame, frame count; SEND frame 0xFF = eject), 0x88 focus, 0xA0 lamp.

SANE device entry for the Dual III:
`AV_FILMSCANNER | AV_ONE_CALIB_CMD | AV_ACCEL_TABLE`, status "good";
`film_features` = 0 (all the AV_FILM_* behaviour is Dual IV only).

### Command sequence

Open (`DualIII.open`, = attach + sane_open): INQUIRY 0x60 ×2 → TEST UNIT
READY loop → accessories (if inquiry bit) → READ 0x87 frame info.

Calibrate (SANE does it at every open for film scanners): SET WINDOW at
optical res (2820) in default mode → READ 0x60 → if `flags != 1` skip
(**the real unit reports flags=0x02, so host calibration is skipped**,
exactly as SANE would) → else dark 0x66, white 0x62, SEND 0x82 → GO HOME.

Scan (`prepare` + `scan`): [SEND 0x87 frame] / READ 0x87 → lamp wait
(READ/SEND 0xA0) → SET WINDOW (0x24, 70-byte parameter list, offsets
verified against the C struct) → lamp wait → [3x3 matrix if inquiry bit
and ASIC ≥ C6] → SEND 0x81 gamma ×3 → RESERVE UNIT → SCAN (0x1B,
quality bit) → READ 0x6C + SEND 0x6C accel table(s) → READ 0x00 in
stripes (read_stripe_size lines, ≤1 MiB) → OBJECT POSITION go home
(0x31 02) → wait until ready → RELEASE UNIT (0x17).

16-bit samples arrive little-endian; "12-bit" modes are scaled ×16 (SANE).
Exposure: window bytes 59..64 (R,G,B), 0..1000, only if inquiry bit
51.7. Default gamma 2.22 like SANE (`--gamma 1.0` = linear).

SANE quirks deliberately kept (they are what works): dark data read as LE
from BE-stored averages, byte-wise white−dark subtraction over the first
`elements_per_line` bytes, the float32 accel-table bisection. Do not
"fix" these without hardware evidence.

## Experimental / not from SANE for the Dual III

* **Focus**: SEND 0x88, 8 bytes `[0x80 if negative, |pos|, 0...]`, range
  −200..200, approach from below (−50). This is the **Dual IV** command
  (`film_set_focus`); unverified on the Dual III (hjr555 claims 0x88
  exists there too). Not yet tried on hardware.
* **Autofocus**: our own host-side sweep — a small 256 px × 32 line
  16-bit scan at the frame centre per position, score = sum of |Δgreen|
  in x and y, coarse step 20, fine step 4 ±20, best of 3-neighbour sums.
  The Dual IV's in-scan probe windows (bitset3 0x88, auto_focus=3) are
  not used. Slow (~30 mini scans).
* **Eject** via SEND 0x87 frame 0xFF (fallback OBJECT POSITION 0x00);
  SANE only enables eject for the Dual IV. Not yet tried on hardware.
* `--exposure-rgb`, `--multisample`: window bits exist, untested.

## Hardware test results so far (2026-12-14, owner's unit, fw 1.10)

README test procedure, steps 1–4 passed:
1. simulator OK; 2. `info` OK (MINOLTA FS-V3, 2820 dpi); 3. calibrate OK;
4. holder detected ("Film holder (35mm strip)", 6 frames).

* **Frame selection**: `frame 3` does not move the holder, but `info`
  then reports frame 3 → the scanner stores the frame and moves there at
  the next scan. CLI message changed to "Frame N selected".
* **Calibration format** from the unit: pixels=2688, bytes/ch=1,
  lines=30, channels=3, flags=0x02, ability1=0x1f, white targets 0x00ff,
  dark 0x0000 → host calibration skipped (firmware calibrates itself).
* **Scan 300 dpi, color, frame 1** (log `4-scan.txt`): all 428 lines of
  284 px read fine (27264-byte reads ≈ 0.22 s each). Then: GO HOME
  acknowledged at once (status 0x00 within 2 ms), RELEASE UNIT 2 ms later
  got 0x08 BUSY, the three immediate resends also BUSY →
  "release unit failed: max retry count reached". The user heard an
  unpleasant noise at the end.
* **Fix (commit 9b5edb1)**: BUSY now waits 0.5 s between resends, up to
  60 s, without consuming I/O retries; `go_home()` polls TEST UNIT READY
  until the move finishes before anything else is sent. Simulator now
  answers BUSY after OBJECT POSITION; test `test_busy_after_go_home`.
* **After a power cycle** (later the same day) INQUIRY worked but TEST
  UNIT READY kept failing: status 0x02, sense `f0 00 43 ... 80 02` =
  MEDIUM ERROR + EOM bit, ASC 0x80/0x02, which avision.c names "ADF cover
  open" (SANE_STATUS_COVER_OPEN). The tool printed only "scanner did not
  become ready". The owner checked the film holder and power-cycled the
  scanner again, and `info` then worked ("Film holder: empty"). So on the Dual
  III this code means a holder/door problem. Sense table now has all
  avision.c 0x80 codes; `wait_ready` reports the last sense; the CLI
  prints a holder hint for COVER_OPEN.
* **Holder rejected** (same day, ~09:45): without a holder the unit is
  ready (TUR good, READ 0x87 = `ff 80 02 42 ...`, lamp 1). Any holder
  pushed in (35 mm strip holder empty or with film, slide holder, every
  orientation) is pulled in and pushed partly out again; the LED blinks and
  TUR answers 0x80/0x02 "cover open" with holder type still 0xFF. In the
  morning the same strip holder was accepted (`02 06 06 ...`). Only
  read-only commands were sent while this happened, so it looks like a
  scanner-side (mechanics/sensor) problem, possibly linked to the noise at
  the end of the first scan. Nothing visible in the slot; the unit also
  rejects every holder with **USB unplugged** (power only, after a full
  power disconnect), so this is a hardware fault independent of the host.
  Open question: whether the GO HOME + RELEASE-while-busy at the end of
  the first scan played a part (no evidence either way). Hardware tests
  from README step 5 on are blocked until the unit accepts a holder
  again (repair/cleaning, or a second unit).
* The owner remembers that under Windows XP with Minolta's driver the
  LED blinked until the host connected, and only then was a holder pulled
  in. So `calibrate` was run (no holder, 10:43; log `2b-calib.txt`): the
  calibration format now says **flags=0x01** (morning: 0x02), so for the
  first time the host calibration path ran: READ 0x66 dark data (241920
  bytes) timed out twice (30 s each). Meanwhile the unit made the loud
  noise again and the LED blinked **5× fast, pause, 5× fast**; the run
  was stopped. Reading: the unit's own power-on init/calibration now
  fails (LED blinks after power-on, flags changed 0x02 → 0x01), and any
  mechanical move makes the noise → mechanics (carriage/holder drive)
  most likely. The 5-blink pattern is presumably a firmware error code
  (meaning unknown). Do not keep sending moving commands to this unit.
* Retry at 10:54 after the owner found the transport motor moving
  freely (log `2c-calib.txt`): unit ready, SET WINDOW ok, calibration
  format again flags=0x01 (raw `0a 80 01 5a 01 1f ...`), READ 0x66 got no
  data. The owner switched the unit off after ~18 s. Right after the next
  power-on the LED already shows the 5-blink code although TUR is good →
  the unit's own power-on self test fails with no host involved.
* Third try at 10:58 (log `2d-calib.txt`, owner did not switch off):
  same flags=0x01; READ 0x66 timed out 3× 30 s, no data, no status.
  Afterwards the unit no longer accepted any CDB (bulk-OUT write timeout
  on INQUIRY) → firmware hung, power cycle needed. The owner reports three
  motors: holder transport (coarse), carriage during scan (fine), and
  focus (moves the scan unit); the transport motor moves freely by hand.
  The noise comes from the **carriage (fine) motor running against its
  end stop** → its home/limit sensor is presumably not seen (dirty or bent
  flag, loose connector, failed photo interrupter). Not a host problem.
* Fourth try at 12:33 (log `2e-calib.txt`): same pattern (flags=0x01,
  READ 0x66 timeout 30 s); 15 s into the resend a pipe error, then the
  device vanished from USB ("No such device") because the owner switched
  the scanner off (no self-reset).
* Further tries 12:36–12:48 and 17:25–17:29 (logs `2f`–`2x-calib.txt`): identical every
  time (flags=0x01, READ 0x66 never delivers data; run ends when the
  scanner is switched off). Killing the host process while READ 0x66 is
  pending leaves the firmware stuck: the next INQUIRY times out
  (`2h-calib.txt`) until the scanner is power-cycled.
* Opened unit (12:50): the carriage motor is a **Mitsumi M42SP-4NP**
  stepper (42 mm can-stack, label "6Ω", 4 wires → bipolar, two coils). It **vibrates instead of
  turning**. Revised reading: the noise is the stepper stalling, not
  necessarily an end stop; typical causes are one open phase (coil,
  wire, connector), a failed driver stage on the board, or mechanics too
  stiff for the motor. Next: measure the coil resistances, run the motor
  unloaded.
* The motor got **extremely hot while standing still** (scanner powered,
  no host command running). Points to a constant DC current through a
  coil: shorted driver stage on the board (most likely) or shorted
  winding. Owner told to keep the scanner unpowered.
* Possible replacement: Mitsumi datasheet M42SP-5/-5K (alldatasheet
  1246823): 24 V, constant-current bipolar, 7.5°/step, 6.3/6.2 Ω/phase,
  800/850 mA peak, flange holes 2× Ø3.5 at 49.5 mm, R21 body. Electrically
  close to the -4NP label (6 Ω); mechanical fit (shaft, pinion, height)
  and the -4NP step angle still to be checked on the original.
  Current-production candidate: **NMB PM42L-048-HHC9** (DigiKey datasheet):
  24 V bipolar constant current, 600 mA, 7 Ω, 7.5°, Ø42, flange 2× Ø3.5
  at 49.5 mm, shaft Ø3 × 12 mm, body 22.2 mm, 300 mm fly leads (no
  connector) — same mounting pattern as the M42SP-5.

## Open points (next steps)

1. **Retest** the scan with the fix:
   `windows\dimage-dual3.bat --log 4b-scan.txt scan --frame 1 -r 300 -o test300.tif`
   → check the log: busy waits, release OK; ask whether the noise is gone.
2. **Check `test300.tif`** (frame 1? orientation? stripes? colors?) —
   the owner has not reported on the image yet. Orientation/mirroring of
   film scans has not been verified at all.
3. Continue README steps 6–9: full 2820 dpi 16-bit scan, exposure 70 vs
   200, eject, then focus 0 / 60 (ILLEGAL REQUEST ⇒ Dual III lacks 0x88;
   then disable focus features), autofocus.
4. **Noise** at the end of the scan: unexplained; maybe RELEASE during the
   home move. Watch whether it persists after the fix.
5. **Calibration with a holder inserted**: SANE calibrates at open
   regardless; the tool warns. With flags=0x02 nothing is sent anyway, but
   confirm scans look right when started with a holder inserted.
6. Possibly: firmware upload. hjr555 says Minolta's driver uploads
   DS_Dual3.BIN; SANE does not, and scanning works without it so far —
   likely not needed.
7. Later ideas: small GUI with preview, PyInstaller .exe, TWAIN/WIA driver
   (big effort; only after the CLI is solid on hardware).

## Testing

* `python -m pytest tests` — 48 tests; `test_against_c.py` needs `gcc`
  (skipped otherwise; on Windows usually skipped). Re-run after any change
  to `algorithms.py`.
* `windows\dimage-dual3.bat --simulate scan --frame 2 -r 300 -o sim.tif`
  — full flow without hardware.
* On hardware always use `--log FILE` (global option, before the command):
  it records every CDB, data excerpt, status and sense with timestamps.
  Ask the owner for the log file when something fails.
* The hardware logs named in this file (`1-info.txt` … `4b-scan.txt`,
  2026-12-14) are kept in `logs/`.
* If the scanner hangs: Ctrl+C, power-cycle the scanner.

## Conventions

* Commit as the owner's noreply identity is fine; English commit messages
  that explain the hardware evidence behind a change.
* Keep the port faithful to avision.c; mark deviations and extensions in
  comments and the README feature table.
