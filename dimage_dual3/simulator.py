# SPDX-License-Identifier: GPL-2.0-or-later
"""A crude simulated Dual III at the USB transport level, for testing the
tool without hardware (--simulate). It is modelled on the protocol as
the SANE avision backend drives it, not on a real device: a scan that
works here proves only that the host side is consistent."""

import struct

import numpy as np

OPTICAL = 2820


def _inquiry():
    r = bytearray(0x60)
    r[0] = 0x06            # scanner
    r[8:16] = b"MINOLTA "
    r[16:32] = b"FS-V3           "
    r[32:36] = b"1.00"
    r[36] = 0x30           # color
    r[39] = 0x04 | 0x03    # new protocol, Avision
    struct.pack_into(">H", r, 44, OPTICAL)
    r[50] = 0x80 | 0x10 | 0x08   # light control, needs calibration, gamma
    r[51] = 0x80                 # exposure control
    r[54] = 4                    # color boundary
    r[55] = 4
    r[60] = 0x40                 # 3 channels
    r[61] = 0x02                 # 16 bit
    struct.pack_into(">H", r, 75, 0x0FFF)   # max shading target
    struct.pack_into(">H", r, 81, 2700)     # x range (1/2820")
    struct.pack_into(">H", r, 83, 4000)     # y range
    struct.pack_into(">H", r, 89, OPTICAL)
    r[91] = 6                    # ASIC C6
    return bytes(r)


class SimulatedScanner:
    def __init__(self, holder=2, frames=6, fail_status_on=None,
                 busy_after_move=1):
        self.inbox = bytearray()       # bytes the host may read (bulk-in)
        self.expect_out = 0            # data-out bytes still expected
        self.pending = None            # command waiting for data-out
        self.holder = holder
        self.frames = frames
        self.frame = 1
        self.light = 0
        self.window = None
        self.scan_data = bytearray()
        self.sense = None
        self.reserved = False
        self.focus = 0
        self.log = []                  # (opcode, datatype, length)
        self.calib_sent = None
        self.gamma_sent = {}
        self.accel_sent = []
        self.fail_status_on = fail_status_on
        # like the real Dual III: OBJECT POSITION is acknowledged at once,
        # then the next commands get BUSY while the holder moves
        self.busy_after_move = busy_after_move
        self.busy = 0
        self.busy_answers = 0

    # transport interface -------------------------------------------------
    def write_bulk(self, data, timeout):
        data = bytes(data)
        if self.expect_out:
            self.pending_data += data
            self.expect_out -= len(data)
            if self.expect_out <= 0:
                self._finish(self.pending, self.pending_data)
            return len(data)
        assert len(data) >= 10, "CDB shorter than 10 bytes"
        cdb = data[:10]
        out_len = self._out_len(cdb)
        if out_len:
            self.pending = cdb
            self.pending_data = b""
            self.expect_out = out_len
        else:
            self._finish(cdb, b"")
        return len(data)

    def read_bulk(self, size, timeout):
        if not self.inbox:
            raise TimeoutError("nothing to read")
        n = min(size, len(self.inbox))
        out = bytes(self.inbox[:n])
        del self.inbox[:n]
        return out

    def read_int(self, size, timeout):
        raise TimeoutError("no interrupt data")

    def close(self):
        pass

    # protocol ------------------------------------------------------------
    def _out_len(self, cdb):
        op = cdb[0]
        if op == 0x24:
            return int.from_bytes(cdb[6:9], "big")
        if op == 0x2A:
            return int.from_bytes(cdb[6:9], "big")
        return 0

    def _status(self, good=True):
        self.inbox.append(0x00 if good else 0x02)

    def _fail(self, key, asc, ascq):
        s = bytearray(22)
        s[0] = 0xF0
        s[2] = key
        s[7] = 14
        s[12] = asc
        s[13] = ascq
        self.sense = bytes(s)
        self._status(False)

    def _finish(self, cdb, data):
        op = cdb[0]
        dtc = cdb[2]
        length = int.from_bytes(cdb[6:9], "big")
        self.log.append((op, dtc, length if op in (0x28, 0x2A) else
                         cdb[4]))
        if self.busy and op != 0x03:
            self.busy -= 1
            self.busy_answers += 1
            self.inbox.append(0x08)
            return
        if op == 0x31:
            self.busy = self.busy_after_move
        if self.fail_status_on and self.fail_status_on(cdb):
            self._fail(0x05, 0x24, 0x00)
            return
        if op == 0x12:
            self.inbox += _inquiry()[:cdb[4]]
        elif op == 0x03:
            self.inbox += self.sense or bytes(22)
            self.sense = None
        elif op in (0x00, 0x16, 0x17, 0x31):
            if op == 0x16:
                self.reserved = True
            if op == 0x17:
                self.reserved = False
        elif op == 0x24:
            self._set_window(data)
        elif op == 0x1B:
            self._start_scan()
        elif op == 0x28:
            r = self._read(dtc, length)
            if r is None:
                self._fail(0x05, 0x24, 0x00)
                return
            self.inbox += r
        elif op == 0x2A:
            if not self._send(cdb, dtc, data):
                self._fail(0x05, 0x26, 0x02)
                return
        else:
            self._fail(0x05, 0x20, 0x00)
            return
        self._status(True)

    def _set_window(self, w):
        xres, yres = struct.unpack_from(">HH", w, 10)
        bpl, lines = struct.unpack_from(">HH", w, 53)
        bpl |= w[67] << 16 if len(w) > 67 else 0
        lines |= w[68] << 16 if len(w) > 68 else 0
        self.window = dict(xres=xres, comp=w[33], bpc=w[34], bpl=bpl,
                           lines=lines, ulx=struct.unpack_from(">I", w, 14)[0],
                           exposure=struct.unpack_from(">HHH", w, 59))

    def _start_scan(self):
        w = self.window
        assert w and self.reserved
        color = w["comp"] == 5
        bps = 2 if w["bpc"] > 8 else 1
        ppl = w["bpl"] // (bps * (3 if color else 1))
        y, x = np.mgrid[0:w["lines"], 0:ppl]
        # a test chart: gradient plus a sharpness pattern depending on focus
        sharp = max(0.0, 1.0 - abs(self.focus - 40) / 120.0)
        base = (x * 255 // max(1, ppl - 1)).astype(np.float64)
        pattern = ((x // 4 + y // 4) % 2) * 60 * sharp
        img = np.clip(base * 0.7 + pattern + self.frame * 5, 0, 255)
        if bps == 2:
            img = (img * 257).astype("<u2")
        else:
            img = img.astype(np.uint8)
        if color:
            img = np.stack([img, img // 2 + img // 4, img // 3], axis=-1)
        self.scan_data = bytearray(img.tobytes())
        assert len(self.scan_data) == w["bpl"] * w["lines"]

    def _read(self, dtc, n):
        if dtc == 0x00:
            out = bytes(self.scan_data[:n])
            del self.scan_data[:n]
            return out
        if dtc == 0x87:
            r = bytearray(8)
            r[0] = self.holder
            r[1] = self.frame
            r[2] = self.frames if self.holder != 0xFF else 0
            return bytes(r[:n])
        if dtc == 0xA0:
            self.light = min(1, self.light + 1)
            return bytes([self.light])[:n]
        if dtc == 0x64:
            return bytes(n)
        if dtc == 0x60:
            r = bytearray(32)
            struct.pack_into(">HBBBB", r, 0, 2700, 2, 3 * 6, 1, 0x04)
            struct.pack_into(">HHH", r, 9, 0xC000, 0xC100, 0xC200)
            struct.pack_into(">HHH", r, 15, 0xFFFF, 0xFFFF, 0xFFFF)
            return bytes(r[:n])
        if dtc in (0x62, 0x66):
            rng = np.random.default_rng(dtc)
            vals = (rng.integers(0xB000, 0xC000, n // 2) if dtc == 0x62
                    else rng.integers(0x0100, 0x0400, n // 2))
            return vals.astype("<u2").tobytes()
        if dtc == 0x6C:
            r = bytearray(24)
            struct.pack_into(">HHIIHHBB", r, 0, 120, 20, 1, 50, 200, 40, 0,
                             1)
            return bytes(r[:n])
        return None

    def _send(self, cdb, dtc, data):
        q = (cdb[4] << 8) | cdb[5]
        if dtc == 0x87:
            if self.holder == 0xFF:
                return False
            f = data[1]
            if f == 0xFF:
                self.holder = 0xFF
                return True
            if not 1 <= f <= self.frames:
                return False
            self.frame = f
            return True
        if dtc == 0xA0:
            self.light = 1
            return True
        if dtc == 0x82:
            self.calib_sent = (q, bytes(data))
            return True
        if dtc == 0x81:
            self.gamma_sent[q] = bytes(data)
            return True
        if dtc == 0x6C:
            self.accel_sent.append((q, bytes(data)))
            return True
        if dtc == 0x83:
            return True
        if dtc == 0x88:
            self.focus = (-1 if data[0] & 0x80 else 1) * data[1]
            return True
        return False
