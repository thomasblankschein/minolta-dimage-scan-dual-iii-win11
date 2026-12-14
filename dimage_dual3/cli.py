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
        _say("*** Simulator - kein echter Scanner ***")
    else:
        transport = UsbTransport()
    s = DualIII(transport, progress=_say)
    s.open()
    _say("Scanner: %s %s (Firmware %s), %d dpi optisch" % (
        s.inq.vendor, s.inq.model, s.inq.revision, s.inq.optical_res))
    _say("Filmhalter: %s%s" % (
        s.holder_name(),
        "" if s.holder_type == 0xFF else
        ", Bild %d von %d" % (s.current_frame, s.frame_count)))
    if calibrate and not args.no_calibrate:
        if s.holder_type != 0xFF:
            log.warning("Ein Filmhalter steckt im Scanner. SANE kalibriert "
                        "trotzdem; falls die Scans Streifen oder Farbstiche "
                        "zeigen, ohne Filmhalter starten.")
        _say("Kalibrierung ...")
        s.calibrate()
    return s


def parse_area(text):
    parts = [float(v) for v in text.replace(";", ",").split(",")]
    if len(parts) != 4:
        raise argparse.ArgumentTypeError("Bereich: x1,y1,x2,y2 in mm")
    return parts


def build_settings(args, frame=None):
    if args.exposure_rgb:
        exposure = tuple(args.exposure_rgb)
    else:
        exposure = (args.exposure,) * 3
    for e in exposure:
        if not 0 <= e <= 1000:
            raise SystemExit("Belichtung muss zwischen 0 und 1000 liegen")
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
        _say("Filmhalter-Rohdaten: %s" % s.get_frame_info().hex(" "))
        if s.inq.light_control:
            st = s.read(0xA0, 1)[0]
            _say("Lampenstatus: %d" % st)
        _say("Inquiry (hex): %s" % s.inq.raw.hex(" "))


def cmd_calibrate(args):
    args.no_calibrate = False
    s = open_scanner(args, calibrate=True)
    with s:
        _say("Kalibrierung fertig.")


def cmd_frame(args):
    s = open_scanner(args, calibrate=False)
    with s:
        s.set_frame(args.number)
        _say("Bild %d angefahren." % args.number)


def cmd_eject(args):
    s = open_scanner(args, calibrate=False)
    with s:
        s.eject()
        _say("Filmhalter ausgeworfen.")


def cmd_focus(args):
    s = open_scanner(args, calibrate=False)
    with s:
        _say("EXPERIMENTELL: Fokus auf %+d setzen" % args.position)
        s.move_focus(args.position)
        _say("Fokus gesetzt.")


def cmd_scan(args):
    s = open_scanner(args, calibrate=True)
    with s:
        if args.all_frames:
            s.get_frame_info()
            if s.holder_type == 0xFF:
                raise ScannerError("kein Filmhalter eingelegt", "NO_DOCS")
            frames = list(range(1, s.frame_count + 1))
        else:
            frames = [args.frame]
        for index, frame in enumerate(frames, 1):
            st = build_settings(args, frame)
            if frame is not None:
                _say("Bild %d anfahren ..." % frame)
                s.set_frame(frame)
                st.frame = None  # already there
            if args.autofocus:
                _say("EXPERIMENTELL: Autofokus ...")
                best, _ = s.autofocus(st, coarse=args.af_coarse,
                                      fine=args.af_fine)
                _say("Bester Fokus: %+d" % best)
            elif args.focus is not None:
                _say("EXPERIMENTELL: Fokus %+d" % args.focus)
                s.move_focus(args.focus)
            t0 = time.time()
            last = [0.0]

            def progress(done, total):
                if time.time() - last[0] > 1 or done >= total:
                    last[0] = time.time()
                    print("\r  %3d %%  (%d/%d Zeilen)" % (
                        100 * done // max(1, total), done, total),
                        end="", flush=True)
            _say("Scanne%s ..." % ("" if frame is None else
                                   " Bild %d" % frame))
            img, g = s.scan(st, on_lines=progress)
            print()
            path = output_name(args.output, frame, index)
            meta = ("Minolta Dimage Scan Dual III, %d dpi, %s, exposure %s, "
                    "gamma %.2f" % (g.xres, g.mode, "/".join(
                        str(e) for e in st.exposure), st.gamma))
            save_tiff(path, img, g.xres, invert=args.invert,
                      compress=args.compress, meta=meta)
            _say("Gespeichert: %s (%d x %d px, %d bit, %.0f s)" % (
                path, img.shape[1], img.shape[0], g.depth,
                time.time() - t0))


def main(argv=None):
    p = argparse.ArgumentParser(
        prog="dimage-dual3",
        description="Minolta Dimage Scan Dual III unter Windows (WinUSB/"
                    "libusb). Abgeleitet vom SANE-avision-Backend (GPL-2+).")
    p.add_argument("--version", action="version",
                   version="%(prog)s " + __version__)
    p.add_argument("--debug", action="store_true",
                   help="ausführliche Meldungen")
    p.add_argument("--log", metavar="DATEI",
                   help="USB-Mitschnitt und Debug-Log in DATEI schreiben")
    p.add_argument("--simulate", action="store_true",
                   help="ohne Hardware gegen einen simulierten Scanner laufen")
    p.add_argument("--no-calibrate", action="store_true",
                   help="Kalibrierung beim Start überspringen")
    sub = p.add_subparsers(dest="command", required=True)

    sub.add_parser("info", help="Scanner-Daten anzeigen (ohne Kalibrierung)")
    sub.add_parser("calibrate", help="nur kalibrieren (ohne Filmhalter!)")
    f = sub.add_parser("frame", help="Bild N des Filmhalters anfahren")
    f.add_argument("number", type=int)
    sub.add_parser("eject", help="Filmhalter auswerfen")
    fo = sub.add_parser("focus", help="EXPERIMENTELL: Fokus setzen "
                        "(-200..200, Dual-IV-Befehl)")
    fo.add_argument("position", type=int)

    sc = sub.add_parser("scan", help="scannen und als TIFF speichern")
    sc.add_argument("-o", "--output", default="scan-{date}-{frame}.tif",
                    help="Dateiname; Platzhalter {frame}, {n}, {date} "
                         "(Standard: %(default)s)")
    sc.add_argument("-r", "--resolution", type=int,
                    help="dpi (Standard: optische Auflösung, 2820)")
    sc.add_argument("-m", "--mode",
                    choices=["gray", "gray12", "gray16", "color", "color12",
                             "color16"],
                    help="Farbmodus (Standard: color; 16 bit: color16)")
    g = sc.add_mutually_exclusive_group()
    g.add_argument("--frame", type=int, help="Bild N scannen")
    g.add_argument("--all-frames", action="store_true",
                   help="alle Bilder des Halters nacheinander scannen")
    sc.add_argument("--area", type=parse_area, metavar="X1,Y1,X2,Y2",
                    help="Scanbereich in mm (Standard: ganzes Bild)")
    e = sc.add_mutually_exclusive_group()
    e.add_argument("--exposure", type=int, default=100,
                   help="Belichtung in %% (0..1000, Standard 100)")
    e.add_argument("--exposure-rgb", type=int, nargs=3, metavar=("R", "G",
                                                                 "B"),
                   help="Belichtung je Kanal in %% (Erweiterung; SANE "
                        "setzt alle drei gleich)")
    sc.add_argument("--multisample", action="store_true",
                    help="Mehrfachabtastung (Bit wie SANE, ungetestet)")
    sc.add_argument("--gamma", type=float, default=2.22,
                    help="Gamma der Scanner-Tabelle (Standard 2.22 wie "
                         "SANE; 1.0 = linear)")
    sc.add_argument("--brightness", type=float, default=0.0,
                    help="Helligkeit -100..100 (über die Gammatabelle)")
    sc.add_argument("--contrast", type=float, default=0.0,
                    help="Kontrast -100..100 (über die Gammatabelle)")
    sc.add_argument("--invert", action="store_true",
                    help="Bild invertieren (einfache Negativ-Umkehr, "
                         "ohne Maskenkorrektur)")
    sc.add_argument("--preview", action="store_true",
                    help="Preview-Bit setzen (schneller, gröber)")
    sc.add_argument("--fast", action="store_true",
                    help="Quality-Scan-Bit nicht setzen")
    sc.add_argument("--compress", action="store_true",
                    help="TIFF verlustfrei komprimieren (zlib)")
    fg = sc.add_mutually_exclusive_group()
    fg.add_argument("--focus", type=int,
                    help="EXPERIMENTELL: Fokusposition vor dem Scan")
    fg.add_argument("--autofocus", action="store_true",
                    help="EXPERIMENTELL: Autofokus vor dem Scan")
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
            log.error("Siehe README, Abschnitt 'WinUSB-Treiber "
                      "installieren'.")
        return 2
    except KeyboardInterrupt:
        log.error("abgebrochen")
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
