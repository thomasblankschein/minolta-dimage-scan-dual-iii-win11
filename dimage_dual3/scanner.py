# SPDX-License-Identifier: GPL-2.0-or-later
#
# Minolta Dimage Scan Dual III - device logic.
#
# Port of the film scanner path of the SANE avision backend
# (backend/avision.c: attach (), sane_open (), sane_start (),
# reader_process (), set_frame (), ...), GPL-2.0-or-later.
# The Dual III is listed there as
#   { "MINOLTA", "FS-V3", 0x0686, 0x400d, "Minolta",
#     "Dimage Scan Dual III",
#     AV_FILMSCANNER | AV_ONE_CALIB_CMD | AV_ACCEL_TABLE }   status="good"
#
# Focus and autofocus are NOT part of the SANE Dual III support. They use
# the Dual IV focus command (SEND 0x88) and are marked experimental.

import logging
import math
import time

import numpy as np

from . import algorithms as alg
from .transport import Connection, ScannerError, DeviceBusy

log = logging.getLogger("dimage_dual3")

MM_PER_INCH = 25.4

# SCSI opcodes
TEST_UNIT_READY = 0x00
MEDIA_CHECK = 0x08
INQUIRY = 0x12
RESERVE_UNIT = 0x16
RELEASE_UNIT = 0x17
SCAN = 0x1B
SET_WINDOW = 0x24
READ = 0x28
SEND = 0x2A
OBJECT_POSITION = 0x31

OP_REJECT_PAPER = 0x00
OP_GO_HOME = 0x02

# READ/SEND data type codes
DT_IMAGE = 0x00
DT_CALIB_FORMAT = 0x60
DT_CALIB_GRAY = 0x61
DT_CALIB_COLOR = 0x62
DT_CALIB_DARK = 0x66
DT_ACCESSORIES = 0x64
DT_ACCEL = 0x6C
DT_GAMMA = 0x81
DT_CALIB_SEND = 0x82
DT_FILM_HOLDER = 0x87
DT_FOCUS = 0x88
DT_LIGHT = 0xA0

INQUIRY_SIZE_V1 = 0x60

HOLDER_NAMES = {1: "APS", 2: "Film holder (35mm strip)", 3: "Slide holder",
                0xFF: "empty"}

LIGHT_STATUS = ["off", "on", "warming up", "needs warm up test",
                "light check error", "backlight on"]


def _rw_cdb(opc, dtc, dq, length):
    cdb = bytearray(10)
    cdb[0] = opc
    cdb[2] = dtc
    cdb[4] = (dq >> 8) & 0xFF
    cdb[5] = dq & 0xFF
    cdb[6:9] = length.to_bytes(3, "big")
    return bytes(cdb)


def _bit(v, n):
    return (v >> n) & 1


class Inquiry:
    """attach (): the parts of the 0x60 byte inquiry that matter here."""

    def __init__(self, r):
        r = bytes(r)
        self.raw = r
        self.vendor = r[8:16].decode("ascii", "replace").rstrip()
        self.model = r[16:32].decode("ascii", "replace").rstrip()
        self.revision = r[32:36].decode("ascii", "replace").rstrip()
        self.new_protocol = _bit(r[39], 2)
        self.asic_type = r[91]
        self.needs_calibration = _bit(r[50], 4)
        self.keeps_window = _bit(r[50], 1)
        self.needs_gamma = _bit(r[50], 3)
        self.keeps_gamma = _bit(r[50], 2)
        self.matrix_3x3 = _bit(r[51], 1)
        self.needs_software_colorpack = _bit(r[50], 5)
        self.needs_line_pack = _bit(r[94], 6)
        self.light_detect = _bit(r[93], 2)
        self.light_control = _bit(r[50], 7)
        self.detect_accessories = _bit(r[93], 7)
        # film scanner (AV_FILMSCANNER): exposure control honored
        self.exposure_control = _bit(r[51], 7)
        self.max_shading_target = (r[75] << 8) | r[76]
        self.color_boundary = r[54] or 8
        self.gray_boundary = r[55] or 8
        self.line_difference = r[53]
        if self.asic_type in (3, 5):      # C2, C5
            self.line_difference //= 2
        elif self.asic_type == 7:         # C7
            self.line_difference *= 2
        if self.new_protocol:
            self.optical_res = (r[89] << 8) | r[90]
            self.max_res = (r[44] << 8) | r[45]
        else:
            self.optical_res = r[37] * 100
            self.max_res = r[38] * 100
        if self.optical_res > self.max_res:
            self.max_res = self.optical_res
        if self.optical_res == 0:
            self.optical_res = 600
        if self.max_res == 0:
            self.max_res = 1200
        if _bit(r[60], 6):
            self.channels = 3
        elif _bit(r[60], 7):
            self.channels = 1
        elif (r[36] >> 4) & 7:
            self.channels = 3
        else:
            self.channels = 1
        bpc = 8
        for bit, val in ((1, 16), (2, 12), (3, 10), (4, 8), (5, 6), (6, 4),
                         (7, 1)):
            if _bit(r[61], bit):
                bpc = val
                break
        self.bits_per_channel = bpc
        self.no_gray_modes = _bit(r[93], 5)
        # film scanner: ranges in 1/optical_res inch
        base = self.optical_res

        def rng(o, pad):
            return ((r[o] << 8) | r[o + 1]) * MM_PER_INCH / base + pad
        self.x_range_normal = rng(81, .1)
        self.y_range_normal = rng(83, 0)
        self.x_range_transparent = rng(77, .1)
        self.y_range_transparent = rng(79, 0)
        self.background_raster = _bit(r[95], 2)
        if self.asic_type > 7 and self.asic_type < 128:
            self.read_stripe_size = 16
        elif self.asic_type >= 5:
            self.read_stripe_size = 32
        else:
            self.read_stripe_size = 8
        self.data_dq = 0x0A0D if self.new_protocol else 0

    def modes(self):
        """additional_probe (): the color modes on offer."""
        m = []
        if not self.no_gray_modes:
            if self.bits_per_channel >= 8:
                m.append("gray")
            if self.bits_per_channel == 12:
                m.append("gray12")
            if self.bits_per_channel >= 16:
                m.append("gray16")
        if self.channels > 1:
            m.append("color")
            if self.bits_per_channel == 12:
                m.append("color12")
            if self.bits_per_channel >= 16:
                m.append("color16")
        return m

    def summary(self):
        return [
            "Vendor/model/rev : %s / %s / %s" % (self.vendor, self.model,
                                                 self.revision),
            "ASIC type        : %d, new protocol: %d" % (self.asic_type,
                                                         self.new_protocol),
            "Resolution       : optical %d dpi, max %d dpi" % (
                self.optical_res, self.max_res),
            "Channels / bits  : %d / %d" % (self.channels,
                                            self.bits_per_channel),
            "Modes            : %s" % ", ".join(self.modes()),
            "Scan area        : %.2f x %.2f mm" % (self.x_range_normal,
                                                   self.y_range_normal),
            "Needs calibration: %d, needs gamma: %d, keeps gamma: %d, "
            "keeps window: %d" % (self.needs_calibration, self.needs_gamma,
                                  self.keeps_gamma, self.keeps_window),
            "Exposure control : %d, light control: %d, 3x3 matrix: %d" % (
                self.exposure_control, self.light_control, self.matrix_3x3),
            "Colorpack / linepack: %d (line diff %d) / %d" % (
                self.needs_software_colorpack, self.line_difference,
                self.needs_line_pack),
            "Max shading target: 0x%04x, stripe %d lines" % (
                self.max_shading_target, self.read_stripe_size),
        ]


class ScanSettings:
    def __init__(self, resolution=None, mode=None, tl_x=0.0, tl_y=0.0,
                 br_x=None, br_y=None, exposure=(100, 100, 100),
                 multisample=False, quality_scan=True, preview=False,
                 gamma=2.22, brightness=0.0, contrast=0.0, frame=None):
        self.resolution = resolution
        self.mode = mode
        self.tl_x, self.tl_y, self.br_x, self.br_y = tl_x, tl_y, br_x, br_y
        self.exposure = tuple(exposure)
        self.multisample = multisample
        self.quality_scan = quality_scan
        self.preview = preview
        self.gamma = gamma
        self.brightness = brightness
        self.contrast = contrast
        self.frame = frame


class Geometry:
    """compute_parameters () result (avdimen + params)."""
    pass


class DualIII:
    """One open scanner. Use as a context manager."""

    def __init__(self, transport, progress=None):
        self.con = Connection(transport)
        self.transport = transport
        self.progress = progress or (lambda *a: None)
        self.inq = None
        self.holder_type = 0xFF
        self.current_frame = 0
        self.frame_count = 1
        self.calibrated = False
        self.cancelled = False

    # ------------------------------------------------------------ basics

    def cmd(self, cdb, data_out=b"", read_len=0):
        return self.con.command(cdb, data_out, read_len)

    def read(self, dtc, length, dq=None):
        if dq is None:
            dq = self.inq.data_dq if self.inq else 0
        data = self.cmd(_rw_cdb(READ, dtc, dq, length), read_len=length)
        if len(data) != length:
            raise ScannerError("short read: datatype 0x%02x %d of %d bytes" %
                               (dtc, len(data), length))
        return data

    def send(self, dtc, payload, dq=None):
        if dq is None:
            dq = self.inq.data_dq if self.inq else 0
        self.cmd(_rw_cdb(SEND, dtc, dq, len(payload)), data_out=payload)

    def inquiry(self, length=INQUIRY_SIZE_V1):
        cdb = bytes([INQUIRY, 0, 0, 0, length, 0])
        last = None
        for _ in range(2):
            try:
                data = self.cmd(cdb, read_len=length)
                if len(data) == length:
                    return data
            except ScannerError as e:
                last = e
                log.debug("inquiry failed: %s", e)
        raise last or ScannerError("inquiry failed")

    def test_unit_ready(self):
        self.cmd(bytes(6))

    def wait_ready(self, delay=1.0, tries=10):
        last = None
        for _ in range(tries):
            try:
                self.test_unit_ready()
                time.sleep(delay)
                return
            except ScannerError as e:
                last = e
                log.debug("wait_ready: %s", e)
                time.sleep(delay)
        # Extension: report the last sense text, not only "not ready".
        if last is not None:
            raise ScannerError("scanner did not become ready: %s" % last,
                               last.kind, last.sense)
        raise ScannerError("scanner did not become ready", "IO_ERROR")

    def wait_for_light(self):
        """wait_4_light (): read the lamp status, switch it on, up to 90s."""
        for _ in range(90):
            if self.cancelled:
                raise ScannerError("cancelled", "CANCELLED")
            st = self.read(DT_LIGHT, 1)[0]
            log.debug("light status %d (%s)", st,
                      LIGHT_STATUS[st] if st < 6 else "reserved")
            if st in (1, 5):
                return
            self.progress("Lamp warming up ...")
            self.send(DT_LIGHT, b"\x01")
            time.sleep(1)
        raise DeviceBusy("lamp did not come on within 90 s")

    def reserve_unit(self):
        self.cmd(bytes([RESERVE_UNIT, 0, 0, 0, 0, 0]))

    def release_unit(self, kind=0):
        self.cmd(bytes([RELEASE_UNIT, 0, 0, 0, 0, kind]))

    def object_position(self, position):
        cdb = bytearray(10)
        cdb[0] = OBJECT_POSITION
        cdb[1] = position
        self.cmd(cdb)

    def go_home(self, wait=True):
        """OBJECT POSITION go home. The Dual III acknowledges at once and
        then moves the holder; with wait, poll TEST UNIT READY until the
        move is done (as SANE does for the Dual IV), so the next command
        is not sent into a busy scanner."""
        self.object_position(OP_GO_HOME)
        if wait:
            self.wait_ready(0.5, tries=60)

    # ------------------------------------------------------------ open

    def open(self):
        """attach () + sane_open (): identify, wait, probe, calibrate."""
        raw = self.inquiry()
        inq = Inquiry(raw)
        log.info("Inquiry: %s %s %s", inq.vendor, inq.model, inq.revision)
        if inq.vendor != "MINOLTA" or inq.model != "FS-V3":
            log.warning("unexpected device %r %r - this tool is written for "
                        "the Dimage Scan Dual III (MINOLTA FS-V3)",
                        inq.vendor, inq.model)
        self.inq = inq
        # sane_open (): wake-up inquiry, then wait until ready
        self.inquiry()
        self.wait_ready(1)
        self.additional_probe()
        return self

    def additional_probe(self):
        self.light_box = False
        if self.inq.detect_accessories:
            try:
                acc = self.read(DT_ACCESSORIES, 8)
                self.light_box = acc[1] == 1
            except ScannerError as e:
                log.warning("accessories info failed: %s", e)
        self.get_frame_info()

    # ------------------------------------------------------------ film holder

    def get_frame_info(self):
        r = self.read(DT_FILM_HOLDER, 8)
        self.holder_type = r[0]
        self.current_frame = r[1]
        self.frame_count = r[2] if r[0] != 0xFF else 1
        log.debug("frame info %s: holder %s, frame %d of %d", r.hex(" "),
                  HOLDER_NAMES.get(r[0], "unknown (%d)" % r[0]), r[1], r[2])
        return r

    def holder_name(self):
        return HOLDER_NAMES.get(self.holder_type,
                                "unknown (0x%02x)" % self.holder_type)

    def set_frame(self, frame):
        """set_frame (): frame 1..n, 0xff = eject/rewind."""
        self.get_frame_info()
        if self.holder_type == 0xFF:
            raise ScannerError("no film holder inserted", "NO_DOCS")
        if frame != 0xFF and not 1 <= frame <= self.frame_count:
            raise ScannerError("frame %d out of range 1..%d" %
                               (frame, self.frame_count), "INVAL")
        data = bytearray(8)
        data[0] = self.holder_type
        data[1] = frame
        self.send(DT_FILM_HOLDER, bytes(data))
        if frame != 0xFF:
            self.current_frame = frame

    def eject(self):
        """Eject the holder: frame 0xff as in set_frame (); falls back to
        OBJECT POSITION 'reject paper' (0x00) if the scanner refuses."""
        try:
            self.set_frame(0xFF)
        except ScannerError as e:
            if e.kind == "NO_DOCS":
                raise
            log.warning("eject via frame 0xff failed (%s), trying OBJECT "
                        "POSITION 0x00", e)
            self.object_position(OP_REJECT_PAPER)

    # ------------------------------------------------------------ geometry

    def default_mode(self):
        """last mode, one down if > 8 bit (additional_probe ())."""
        modes = self.inq.modes()
        if not modes:
            return "color"
        i = len(modes) - 1
        if self.inq.bits_per_channel > 8 and i > 0:
            i -= 1
        return modes[i]

    def compute_parameters(self, st):
        inq = self.inq
        mode = st.mode or self.default_mode()
        color = mode.startswith("color")
        res = st.resolution or inq.optical_res
        g = Geometry()
        g.mode = mode
        g.color = color
        g.xres = g.yres = g.hw_xres = g.hw_yres = res
        boundary = inq.color_boundary if color else inq.gray_boundary
        x_max = inq.x_range_normal
        y_max = inq.y_range_normal
        br_x = x_max if st.br_x is None else st.br_x
        br_y = y_max if st.br_y is None else st.br_y
        g.tlx = int(res * st.tl_x / MM_PER_INCH)
        g.tly = int(res * st.tl_y / MM_PER_INCH)
        g.brx = int(res * br_x / MM_PER_INCH)
        g.bry = int(res * br_y / MM_PER_INCH)
        if color and inq.needs_software_colorpack and inq.line_difference:
            g.line_difference = inq.line_difference * res // inq.optical_res
            g.bry += 2 * g.line_difference
            ymaxpx = int(y_max * res / MM_PER_INCH)
            if g.bry + 2 * g.line_difference > ymaxpx:
                g.bry = ymaxpx - 2 * g.line_difference
        else:
            g.line_difference = 0
        g.hw_pixels_per_line = g.brx - g.tlx
        g.hw_pixels_per_line -= g.hw_pixels_per_line % boundary
        g.hw_lines = g.bry - g.tly - 2 * g.line_difference
        if g.hw_pixels_per_line <= 0 or g.hw_lines <= 0:
            raise ScannerError("empty scan area", "INVAL")
        g.pixels_per_line = g.hw_pixels_per_line
        g.lines = g.hw_lines
        g.depth = 16 if mode.endswith(("12", "16")) else 8
        g.samples = 3 if color else 1
        g.bytes_per_sample = 2 if g.depth == 16 else 1
        g.hw_bytes_per_line = (g.hw_pixels_per_line * g.samples *
                               g.bytes_per_sample)
        return g

    def set_window(self, st, g):
        inq = self.inq
        p = dict(new_protocol=inq.new_protocol, hw_xres=g.hw_xres,
                 hw_yres=g.hw_yres, tlx=g.tlx, tly=g.tly,
                 hw_pixels_per_line=g.hw_pixels_per_line,
                 hw_bytes_per_line=g.hw_bytes_per_line, hw_lines=g.hw_lines,
                 line_difference=g.line_difference, mode=g.mode, film=True,
                 exposure=st.exposure if inq.exposure_control
                 else (100, 100, 100),
                 multisample=st.multisample and inq.exposure_control,
                 transparent=False, quality_scan=st.quality_scan,
                 quality_calib=True,
                 background_lines=0 if inq.background_raster else None,
                 asic_type=inq.asic_type, optical_res=inq.optical_res)
        cdb, data = alg.window_block(p)
        self.cmd(cdb, data_out=data)

    # ------------------------------------------------------------ calibration

    def calibrate(self):
        """sane_open () for film scanners: full optical resolution window
        in the default mode, normal_calibration (), go home. SANE does
        this at every open; it must be done without film inserted."""
        st = ScanSettings(resolution=self.inq.optical_res)
        g = self.compute_parameters(st)
        self.set_window(st, g)
        self.normal_calibration(g.color)
        try:
            self.go_home()
        except ScannerError as e:
            log.warning("go home after calibration failed: %s", e)
        self.calibrated = True

    def normal_calibration(self, color):
        fmt = alg.CalibFormat(self.read(DT_CALIB_FORMAT, 32), color)
        log.info("calibration format: %r", fmt)
        if fmt.flags != 1:
            log.info("scanner says no calibration needed - skipped")
            return
        size = fmt.data_size
        dark = None
        if fmt.ability1 & 0x04:
            self.progress("Calibration: dark values ...")
            dark = self.read(DT_CALIB_DARK, size)
        self.progress("Calibration: white values ...")
        white = self.read(DT_CALIB_COLOR if fmt.channels > 1
                          else DT_CALIB_GRAY, size)
        payload, _, _ = alg.calibration_payload(
            fmt, self.inq.max_shading_target, dark, white)
        q = 0x12 if fmt.channels > 1 else 0x11
        # AV_ONE_CALIB_CMD: all channels in one SEND
        self.cmd(_rw_cdb(SEND, DT_CALIB_SEND, q, len(payload)),
                 data_out=payload)

    # ------------------------------------------------------------ gamma etc.

    def send_gamma(self, st, g):
        table = alg.default_gamma_table(st.gamma)
        for color in range(3):
            payload = alg.gamma_payload(table, self.inq.asic_type,
                                        st.brightness, st.contrast)
            self.cmd(_rw_cdb(SEND, DT_GAMMA, color, len(payload)),
                     data_out=payload)

    def send_3x3_matrix(self):
        m = bytearray()
        for v in (1, 0, 0, 0, 1, 0, 0, 0, 1):
            m += ((v & 3) << 10).to_bytes(2, "big")
        cdb = _rw_cdb(SEND, 0x83, 0, len(m))
        self.cmd(cdb, data_out=bytes(m))

    def send_acceleration_tables(self):
        table = 0
        while True:
            info = alg.AccelInfo(self.read(DT_ACCEL, 24))
            log.debug("acceleration info: %r", info)
            if info.table_count == 0:
                return
            data = alg.acceleration_table(info)
            self.cmd(_rw_cdb(SEND, DT_ACCEL, table, len(data)),
                     data_out=data)
            table += 1
            if table >= info.table_count:
                return

    def start_scan(self, st):
        cdb = bytearray(10)
        cdb[0] = SCAN
        cdb[4] = 1
        if st.preview and self.inq.asic_type != 7:
            cdb[5] |= 0x40
        if st.quality_scan:
            cdb[5] |= 0x80
        self.cmd(cdb)

    def read_data(self, n):
        cdb = _rw_cdb(READ, DT_IMAGE, self.inq.data_dq, n)
        return self.cmd(cdb, read_len=n)

    # ------------------------------------------------------------ scan

    def prepare(self, st):
        """sane_start () up to the reader."""
        inq = self.inq
        if st.frame is not None:
            self.set_frame(st.frame)
        else:
            self.get_frame_info()
        if self.holder_type == 0xFF:
            if inq.new_protocol:
                try:
                    self.go_home()
                except ScannerError:
                    pass
            raise ScannerError("no film holder inserted", "NO_DOCS")
        if inq.light_control:
            self.wait_for_light()
        g = self.compute_parameters(st)
        self.set_window(st, g)
        if inq.light_control:
            self.wait_for_light()
        # film scanners: no calibration here (done at open)
        if inq.matrix_3x3 and inq.asic_type >= 6:
            self.send_3x3_matrix()
        self.send_gamma(st, g)
        return g

    def scan(self, st, on_lines=None):
        """Scan with settings st. Returns a numpy array (lines, pixels[, 3])
        of uint8 or uint16. on_lines(done, total) reports progress."""
        self.cancelled = False
        g = self.prepare(st)
        log.info("scan: %d dpi, %s, %d x %d px, window tl=(%d,%d)",
                 g.xres, g.mode, g.pixels_per_line, g.lines, g.tlx, g.tly)
        self.reserve_unit()
        try:
            self.start_scan(st)
            self.send_acceleration_tables()
            img = self._read_image(g, on_lines)
        finally:
            self._end_scan()
        return img, g

    def _end_scan(self):
        """reader_process () cleanup: go home (new protocol film scanner),
        wait until the move is done, release unit."""
        if self.inq.new_protocol:
            try:
                self.go_home()
            except ScannerError as e:
                log.warning("go home failed: %s", e)
        try:
            self.release_unit(0)
        except ScannerError as e:
            log.warning("release unit failed: %s", e)

    def _read_image(self, g, on_lines=None):
        bpl = g.hw_bytes_per_line
        ld = g.line_difference
        lines_per_stripe = self.inq.read_stripe_size + 2 * ld
        stripe_size = bpl * lines_per_stripe
        max_read = 0x100000
        total = bpl * (g.hw_lines + 2 * ld)
        out_lines = []
        stripe = bytearray()
        done = 0
        eof = False
        while done < total and not eof:
            while done < total and len(stripe) < stripe_size:
                n = stripe_size - len(stripe)
                if n > max_read:
                    n = max_read - max_read % bpl
                n = min(n, total - done)
                if self.cancelled:
                    raise ScannerError("cancelled", "CANCELLED")
                try:
                    chunk = self.read_data(n)
                except ScannerError as e:
                    if e.sense is not None and e.sense[2] & 0x40:
                        log.info("end of scan reported by scanner")
                        eof = True
                        break
                    raise
                if not chunk:
                    eof = True
                    break
                stripe += chunk
                done += len(chunk)
            useful = len(stripe)
            if g.color:
                useful -= 2 * ld * bpl
            useful -= useful % bpl
            if useful <= 0:
                if eof or done >= total:
                    break
                continue
            out_lines.append(self._pack(stripe, useful, g))
            del stripe[:useful]
            if on_lines:
                on_lines(sum(len(b) for b in out_lines) // bpl, g.lines)
        data = b"".join(out_lines)
        have = len(data) // bpl
        if have < g.lines:
            log.warning("scanner delivered %d of %d lines, padding", have,
                        g.lines)
            data += bytes(bpl) * (g.lines - have)
        return self._to_array(data[:bpl * g.lines], g)

    def _pack(self, stripe, useful, g):
        """software color pack / line pack (reader_process ())."""
        bpl = g.hw_bytes_per_line
        bps = g.bytes_per_sample
        ppl = g.hw_pixels_per_line
        if not g.color:
            return bytes(stripe[:useful])
        dt = np.uint8 if bps == 1 else np.dtype("<u2")
        nlines = useful // bpl
        if g.line_difference > 0:
            ld = g.line_difference
            src = np.frombuffer(bytes(stripe[:(nlines + 2 * ld) * bpl]),
                                dtype=dt).reshape(nlines + 2 * ld, ppl, 3)
            out = np.empty((nlines, ppl, 3), dtype=dt)
            out[..., 0] = src[0:nlines, :, 0]
            out[..., 1] = src[ld:ld + nlines, :, 1]
            out[..., 2] = src[2 * ld:2 * ld + nlines, :, 2]
            return out.tobytes()
        if self.inq.needs_line_pack:
            src = np.frombuffer(bytes(stripe[:useful]), dtype=dt).reshape(
                nlines, 3, ppl)
            return np.ascontiguousarray(src.transpose(0, 2, 1)).tobytes()
        return bytes(stripe[:useful])

    def _to_array(self, data, g):
        if g.depth == 16:
            a = np.frombuffer(data, dtype="<u2").astype(np.uint16)
            if g.mode.endswith("12"):
                a = np.minimum(a.astype(np.uint32) * 16,
                               0xFFFF).astype(np.uint16)
        else:
            a = np.frombuffer(data, dtype=np.uint8)
        shape = (g.lines, g.pixels_per_line) + ((3,) if g.color else ())
        return a.reshape(shape)

    # ------------------------------------------------------------ focus

    def set_focus(self, position):
        """EXPERIMENTAL on the Dual III: SEND 0x88 as for the Dual IV
        (film_set_focus ()): byte 0 sign (0x80 = negative), byte 1
        magnitude. Note: SANE sends this one with qualifier 0."""
        if not -255 <= position <= 255:
            raise ScannerError("focus position out of range", "INVAL")
        data = bytearray(8)
        data[0] = 0x80 if position < 0 else 0
        data[1] = abs(position)
        self.cmd(_rw_cdb(SEND, DT_FOCUS, 0, 8), data_out=bytes(data))
        self.focus_position = position

    def move_focus(self, position, slack=50):
        """film_move_focus (): approach from below."""
        self.set_focus(max(-255, position - slack))
        self.set_focus(position)

    def focus_score(self, st, center_mm, size_px=256, lines=32):
        """Scan a small patch at the frame center at optical resolution,
        16-bit color if offered, and return a sharpness score: the sum
        of absolute differences of neighbouring green samples, along and
        across the lines (the Dual IV method uses the same measure on
        one line)."""
        inq = self.inq
        res = inq.optical_res
        mode = "color16" if "color16" in inq.modes() else (
            "color12" if "color12" in inq.modes() else "color")
        cx, cy = center_mm
        half_w = size_px / 2 * MM_PER_INCH / res
        half_h = lines / 2 * MM_PER_INCH / res
        pst = ScanSettings(resolution=res, mode=mode,
                           tl_x=max(0.0, cx - half_w),
                           tl_y=max(0.0, cy - half_h),
                           br_x=cx + half_w, br_y=cy + half_h,
                           exposure=st.exposure, gamma=1.0,
                           quality_scan=st.quality_scan)
        img, _ = self.scan(pst)
        green = img[..., 1].astype(np.float64)
        return float(np.abs(np.diff(green, axis=1)).sum() +
                     np.abs(np.diff(green, axis=0)).sum())

    def autofocus(self, st, fmin=-200, fmax=200, coarse=20, fine=4,
                  center_mm=None):
        """EXPERIMENTAL: host autofocus with small test scans at each
        focus position: coarse sweep, then fine sweep around the best.
        Moves always come from below, as the vendor does on the Dual IV.
        Returns the best position, which is left set."""
        if center_mm is None:
            center_mm = (self.inq.x_range_normal / 2,
                         self.inq.y_range_normal / 2)
        scores = {}

        def probe(pos):
            if pos not in scores:
                if self.cancelled:
                    raise ScannerError("cancelled", "CANCELLED")
                self.set_focus(pos)
                scores[pos] = self.focus_score(st, center_mm)
                self.progress("Focus %+d: sharpness %.0f" % (pos, scores[pos]))
            return scores[pos]

        self.set_focus(max(-255, fmin - 50))
        for pos in range(fmin, fmax + 1, coarse):
            probe(pos)
        best = max(scores, key=scores.get)
        lo = max(fmin, best - coarse)
        hi = min(fmax, best + coarse)
        self.set_focus(max(-255, lo - 50))
        for pos in range(lo, hi + 1, fine):
            probe(pos)
        # the scores are noisy: best sum of three neighbours
        cands = sorted(p for p in scores if lo <= p <= hi)
        best_sum, best = -1, cands[0]
        for i, p in enumerate(cands):
            s = (scores[cands[max(0, i - 1)]] + scores[p] +
                 scores[cands[min(len(cands) - 1, i + 1)]])
            if s > best_sum:
                best_sum, best = s, p
        self.move_focus(best)
        return best, scores

    # ------------------------------------------------------------ close

    def close(self):
        try:
            self.transport.close()
        except Exception:  # noqa
            pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
