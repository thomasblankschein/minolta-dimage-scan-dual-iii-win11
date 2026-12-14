# SPDX-License-Identifier: GPL-2.0-or-later
"""dimage-dual3: scan with the Minolta Dimage Scan Dual III on Windows,
Linux or macOS through libusb. Derived from the SANE avision backend."""

import argparse
import datetime
import logging
import os
import sys
import time

import numpy as np

from . import __version__
from .scanner import DualIII, ScanSettings, HOLDER_NAMES
from .transport import ScannerError, UsbTransport

log = logging.getLogger("dimage_dual3")


def _say(msg):
    print(msg, flush=True)


def setup_logging(args):
    level = logging.DEBUG if args.debug else logging.INFO
    handlers = [logging.StreamHandler(sys.stderr)]
    handlers[0].setLevel(level)
    logfile = args.log
    if logfile:
        fh = logging.FileHandler(logfile, mode="w", encoding="utf-8")
        fh.setLevel(logging.DEBUG)
        fh.setFormatter(logging.Formatter(
            "%(asctime)s.%(msecs)03d %(name)s %(message)s", "%H:%M:%S"))
        handlers.append(fh)
    root = logging.getLogger()
    root.setLevel(logging.DEBUG)
    for h in handlers:
        root.addHandler(h)
    handlers[0].setFormatter(logging.Formatter("%(levelname)s: %(message)s"))
    # the USB trace only goes to the log file
    logging.getLogger("dimage_dual3.trace").propagate = bool(logfile)
    if logfile:
        handlers[0].addFilter(
            lambda r: not r.name.startswith("dimage_dual3.trace"))


def open_scanner(args, calibrate=True):
    if args.simulate:
        from .simulator import SimulatedScanner
        transport = SimulatedScanner()
        _say("*** Simulator - no real scanner ***")
    else:
        transport = UsbTransport()
    s = DualIII(transport, progress=_say)
    s.open()
    _say("Scanner: %s %s (firmware %s), %d dpi optical" % (
        s.inq.vendor, s.inq.model, s.inq.revision, s.inq.optical_res))
    _say("Film holder: %s%s" % (
        s.holder_name(),
        "" if s.holder_type == 0xFF else
        ", frame %d of %d" % (s.current_frame, s.frame_count)))
    if calibrate and not args.no_calibrate:
        if s.holder_type != 0xFF:
            log.warning("A film holder is inserted. SANE calibrates "
                        "anyway; if scans show stripes or color casts, "
                        "start without the film holder.")
        _say("Calibrating ...")
        s.calibrate()
    return s


def parse_area(text):
    parts = [float(v) for v in text.replace(";", ",").split(",")]
    if len(parts) != 4:
        raise argparse.ArgumentTypeError("area: x1,y1,x2,y2 in mm")
    return parts


def build_settings(args, frame=None):
    if args.exposure_rgb:
        exposure = tuple(args.exposure_rgb)
    else:
        exposure = (args.exposure,) * 3
    for e in exposure:
        if not 0 <= e <= 1000:
            raise SystemExit("exposure must be between 0 and 1000")
    st = ScanSettings(resolution=args.resolution, mode=args.mode,
                      exposure=exposure, multisample=args.multisample,
                      quality_scan=not args.fast, preview=args.preview,
                      gamma=args.gamma, brightness=args.brightness / 100.0,
                      contrast=args.contrast / 100.0, frame=frame)
    if args.area:
        st.tl_x, st.tl_y, st.br_x, st.br_y = args.area
    return st


def save_tiff(path, img, dpi, invert=False, compress=False, meta=""):
    import tifffile
    if invert:
        img = (np.iinfo(img.dtype).max - img).astype(img.dtype)
    photometric = "rgb" if img.ndim == 3 else "minisblack"
    tifffile.imwrite(path, img, photometric=photometric,
                     resolution=(dpi, dpi), resolutionunit="INCH",
                     compression="zlib" if compress else None,
                     software="dimage-dual3 %s" % __version__,
                     description=meta, metadata=None)


def output_name(pattern, frame, index):
    now = datetime.datetime.now()
    name = pattern.replace("{frame}", "%d" % (frame or 0))
    name = name.replace("{n}", "%03d" % index)
    name = name.replace("{date}", now.strftime("%Y%m%d-%H%M%S"))
    if not os.path.splitext(name)[1]:
        name += ".tif"
    return name


# ---------------------------------------------------------------- commands

def cmd_info(args):
    s = open_scanner(args, calibrate=False)
    with s:
        for line in s.inq.summary():
            _say(line)
        _say("Film holder raw data: %s" % s.get_frame_info().hex(" "))
        if s.inq.light_control:
            st = s.read(0xA0, 1)[0]
            _say("Lamp status: %d" % st)
        _say("Inquiry (hex): %s" % s.inq.raw.hex(" "))


def cmd_calibrate(args):
    args.no_calibrate = False
    s = open_scanner(args, calibrate=True)
    with s:
        _say("Calibration done.")


def cmd_frame(args):
    s = open_scanner(args, calibrate=False)
    with s:
        s.set_frame(args.number)
        _say("Frame %d selected. The scanner moves there at the next scan." %
             args.number)


def cmd_eject(args):
    s = open_scanner(args, calibrate=False)
    with s:
        s.eject()
        _say("Film holder ejected.")


def cmd_focus(args):
    s = open_scanner(args, calibrate=False)
    with s:
        _say("EXPERIMENTAL: setting focus to %+d" % args.position)
        s.move_focus(args.position)
        _say("Focus set.")


def cmd_scan(args):
    s = open_scanner(args, calibrate=True)
    with s:
        if args.all_frames:
            s.get_frame_info()
            if s.holder_type == 0xFF:
                raise ScannerError("no film holder inserted", "NO_DOCS")
            frames = list(range(1, s.frame_count + 1))
        else:
            frames = [args.frame]
        for index, frame in enumerate(frames, 1):
            st = build_settings(args, frame)
            if frame is not None:
                _say("Selecting frame %d ..." % frame)
                s.set_frame(frame)
                st.frame = None  # already there
            if args.autofocus:
                _say("EXPERIMENTAL: autofocus ...")
                best, _ = s.autofocus(st, coarse=args.af_coarse,
                                      fine=args.af_fine)
                _say("Best focus: %+d" % best)
            elif args.focus is not None:
                _say("EXPERIMENTAL: focus %+d" % args.focus)
                s.move_focus(args.focus)
            t0 = time.time()
            last = [0.0]

            def progress(done, total):
                if time.time() - last[0] > 1 or done >= total:
                    last[0] = time.time()
                    print("\r  %3d %%  (%d/%d lines)" % (
                        100 * done // max(1, total), done, total),
                        end="", flush=True)
            _say("Scanning%s ..." % ("" if frame is None else
                                     " frame %d" % frame))
            img, g = s.scan(st, on_lines=progress)
            print()
            path = output_name(args.output, frame, index)
            meta = ("Minolta Dimage Scan Dual III, %d dpi, %s, exposure %s, "
                    "gamma %.2f" % (g.xres, g.mode, "/".join(
                        str(e) for e in st.exposure), st.gamma))
            save_tiff(path, img, g.xres, invert=args.invert,
                      compress=args.compress, meta=meta)
            _say("Saved: %s (%d x %d px, %d bit, %.0f s)" % (
                path, img.shape[1], img.shape[0], g.depth,
                time.time() - t0))


def main(argv=None):
    p = argparse.ArgumentParser(
        prog="dimage-dual3",
        description="Minolta Dimage Scan Dual III on Windows (WinUSB/"
                    "libusb). Derived from the SANE avision backend (GPL-2+).")
    p.add_argument("--version", action="version",
                   version="%(prog)s " + __version__)
    p.add_argument("--debug", action="store_true",
                   help="verbose messages")
    p.add_argument("--log", metavar="FILE",
                   help="write a USB trace and debug log to FILE")
    p.add_argument("--simulate", action="store_true",
                   help="run against a simulated scanner, without hardware")
    p.add_argument("--no-calibrate", action="store_true",
                   help="skip the calibration at start")
    sub = p.add_subparsers(dest="command", required=True)

    sub.add_parser("info", help="show scanner data (no calibration)")
    sub.add_parser("calibrate", help="calibrate only (without film holder!)")
    f = sub.add_parser("frame", help="move the film holder to frame N")
    f.add_argument("number", type=int)
    sub.add_parser("eject", help="eject the film holder")
    fo = sub.add_parser("focus", help="EXPERIMENTAL: set the focus "
                        "(-200..200, Dual IV command)")
    fo.add_argument("position", type=int)

    sc = sub.add_parser("scan", help="scan and save as TIFF")
    sc.add_argument("-o", "--output", default="scan-{date}-{frame}.tif",
                    help="file name; placeholders {frame}, {n}, {date} "
                         "(default: %(default)s)")
    sc.add_argument("-r", "--resolution", type=int,
                    help="dpi (default: optical resolution, 2820)")
    sc.add_argument("-m", "--mode",
                    choices=["gray", "gray12", "gray16", "color", "color12",
                             "color16"],
                    help="color mode (default: color; 16 bit: color16)")
    g = sc.add_mutually_exclusive_group()
    g.add_argument("--frame", type=int, help="scan frame N")
    g.add_argument("--all-frames", action="store_true",
                   help="scan all frames of the holder one after the other")
    sc.add_argument("--area", type=parse_area, metavar="X1,Y1,X2,Y2",
                    help="scan area in mm (default: whole frame)")
    e = sc.add_mutually_exclusive_group()
    e.add_argument("--exposure", type=int, default=100,
                   help="exposure in %% (0..1000, default 100)")
    e.add_argument("--exposure-rgb", type=int, nargs=3, metavar=("R", "G",
                                                                 "B"),
                   help="exposure per channel in %% (extension; SANE "
                        "sets all three the same)")
    sc.add_argument("--multisample", action="store_true",
                    help="multi-sampling (bit as in SANE, untested)")
    sc.add_argument("--gamma", type=float, default=2.22,
                    help="gamma of the scanner table (default 2.22 as "
                         "in SANE; 1.0 = linear)")
    sc.add_argument("--brightness", type=float, default=0.0,
                    help="brightness -100..100 (via the gamma table)")
    sc.add_argument("--contrast", type=float, default=0.0,
                    help="contrast -100..100 (via the gamma table)")
    sc.add_argument("--invert", action="store_true",
                    help="invert the image (simple negative inversion, "
                         "no orange mask correction)")
    sc.add_argument("--preview", action="store_true",
                    help="set the preview bit (faster, coarser)")
    sc.add_argument("--fast", action="store_true",
                    help="do not set the quality scan bit")
    sc.add_argument("--compress", action="store_true",
                    help="compress the TIFF losslessly (zlib)")
    fg = sc.add_mutually_exclusive_group()
    fg.add_argument("--focus", type=int,
                    help="EXPERIMENTAL: focus position before the scan")
    fg.add_argument("--autofocus", action="store_true",
                    help="EXPERIMENTAL: autofocus before the scan")
    sc.add_argument("--af-coarse", type=int, default=20,
                    help=argparse.SUPPRESS)
    sc.add_argument("--af-fine", type=int, default=4,
                    help=argparse.SUPPRESS)

    args = p.parse_args(argv)
    setup_logging(args)
    log.debug("dimage-dual3 %s, Python %s, %s", __version__,
              sys.version.split()[0], sys.platform)
    try:
        {"info": cmd_info, "calibrate": cmd_calibrate, "frame": cmd_frame,
         "eject": cmd_eject, "focus": cmd_focus,
         "scan": cmd_scan}[args.command](args)
    except ScannerError as e:
        log.error("%s [%s]", e, e.kind)
        if e.kind == "NOT_FOUND":
            log.error("See README, section 'Install the WinUSB "
                      "driver'.")
        elif e.kind == "COVER_OPEN":
            log.error("Check the film holder: push it fully in or take it "
                      "out, close the door, then power-cycle the scanner.")
        return 2
    except KeyboardInterrupt:
        log.error("cancelled")
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
