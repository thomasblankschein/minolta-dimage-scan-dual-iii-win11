# SPDX-License-Identifier: GPL-2.0-or-later
#
# USB transport for the Minolta Dimage Scan Dual III (0686:400d).
#
# Port of avision_cmd () and avision_usb_status () from the SANE avision
# backend (backend/avision.c: Copyright 1999-2015 Rene Rebe, Meino
# Christian Cramer, Jose Paulo Moitinho de Almeida, Mike Kelly and other
# SANE contributors), GPL-2.0-or-later.
#
# Protocol (SCSI over USB, as in the Avision chipsets):
#   1. bulk-OUT: the command block, padded to at least 10 bytes
#   2. optional data phase: bulk-OUT (send) or bulk-IN (read)
#   3. one status byte: bulk-IN, or interrupt-IN on some devices
#      0x00 = good, 0x02 = check condition -> REQUEST SENSE, 0x08 = busy

import logging
import time

log = logging.getLogger("dimage_dual3.usb")
trace = logging.getLogger("dimage_dual3.trace")

VENDOR_ID = 0x0686
PRODUCT_ID = 0x400D

USB_GOOD = 0x00
USB_REQUEST_SENSE = 0x02
USB_BUSY = 0x08

SCSI_TEST_UNIT_READY = 0x00
SCSI_REQUEST_SENSE = 0x03
SCSI_INQUIRY = 0x12

STD_TIMEOUT = 30000          # ms, write and read
STD_STATUS_TIMEOUT = 10000   # ms

BUSY_DELAY = 0.5             # s between resends while busy
BUSY_TIMEOUT = 60            # s

STATUS_UNTESTED, STATUS_BULK, STATUS_INT = 0, 1, 2


# ---------------------------------------------------------------- errors

class ScannerError(Exception):
    """A command failed. kind mirrors the SANE status names."""

    def __init__(self, message, kind="IO_ERROR", sense=None):
        super().__init__(message)
        self.kind = kind
        self.sense = sense


class DeviceBusy(ScannerError):
    def __init__(self, message="device busy"):
        super().__init__(message, "DEVICE_BUSY")


_SENSE_KEYS = {
    0x00: ("ok ?!?", "GOOD"),
    0x02: ("NOT READY", "IO_ERROR"),
    0x03: ("MEDIUM ERROR", "JAMMED"),
    0x04: ("HARDWARE ERROR", "IO_ERROR"),
    0x05: ("ILLEGAL REQUEST", "IO_ERROR"),
    0x06: ("UNIT ATTENTION", "IO_ERROR"),
    0x09: ("VENDOR SPECIFIC", "IO_ERROR"),
    0x0B: ("ABORTED COMMAND", "CANCELLED"),
}

# (asc, ascq) -> (text, status override or None)
_ADDITIONAL_SENSE = {
    (0x00, 0x00): ("No additional sense information", None),
    (0x00, 0x06): ("I/O process terminated", None),
    (0x15, 0x01): ("Mechanical positioning error", None),
    (0x1A, 0x00): ("parameter list length error", None),
    (0x20, 0x00): ("Invalid command", None),
    (0x24, 0x00): ("Invalid field in CDB", None),
    (0x25, 0x00): ("Logical unit not supported", None),
    (0x26, 0x00): ("Invalid field in parameter list", None),
    (0x26, 0x01): ("parameter not supported", None),
    (0x26, 0x02): ("parameter value invalid", None),
    (0x29, 0x00): ("Power-on, reset or bus device reset occurred", None),
    (0x2C, 0x02): ("Invalid combination of window specified", None),
    (0x2F, 0x00): ("Command cleared by another initiator", None),
    (0x3D, 0x00): ("Invalid Bit in Identify Message", None),
    (0x43, 0x00): ("Message error", None),
    (0x44, 0x00): ("Internal target failure", None),
    (0x44, 0x03): ("Write NVRAM Error", None),
    (0x47, 0x00): ("SCSI parity error", None),
    (0x49, 0x00): ("Invalid message error", None),
    (0x60, 0x00): ("Lamp failure", None),
    (0x62, 0x00): ("Scan head positioning error", None),
    # ADF codes from avision.c. The Dual III (fw 1.10) answers TEST UNIT
    # READY with MEDIUM ERROR 0x80/0x02 after a power cycle, so for this
    # film scanner the "ADF cover" is presumably the holder door/slot.
    (0x80, 0x01): ("ADF paper jam", "JAMMED"),
    (0x80, 0x02): ("ADF cover open", "COVER_OPEN"),
    (0x80, 0x03): ("ADF chute empty", "NO_DOCS"),
    (0x80, 0x04): ("ADF paper end", "EOF"),
    (0x80, 0x05): ("Multi-feed (AV220,Kodak)", None),
    (0x80, 0x06): ("ADF prefeeding (OKI only)", None),
    (0x80, 0x07): ("Flatbed cover open (OKI only)", "COVER_OPEN"),
    (0x80, 0x08): ("FW module doesn't match with scanner", None),
    (0x80, 0x09): ("Papers fed from multiple trays (DM272)", None),
    (0x80, 0x0A): ("ADF Paper Start", None),
    (0x80, 0x0B): ("Multiple ADF paper End and Start", None),
    (0x80, 0x0C): ("Multiple ADF paper End", None),
    (0x81, 0x00): ("front door open", "COVER_OPEN"),
    (0x81, 0x01): ("holder cartridge open", "COVER_OPEN"),
    (0x81, 0x02): ("no film inside", "NO_DOCS"),
    (0x81, 0x03): ("initial load fail", None),
    (0x81, 0x04): ("film end", "NO_DOCS"),
    (0x81, 0x05): ("forward feed error", None),
    (0x81, 0x06): ("rewind error", None),
    (0x81, 0x07): ("set unload", None),
    (0x81, 0x08): ("adapter error", None),
    (0xA0, 0x01): ("Filter Positioning Error", None),
    (0x90, 0x00): ("Scanner busy (FW busy)", None),
}


def decode_sense(sense):
    """sense_handler (): returns (kind, human readable text)."""
    sense = bytes(sense) + bytes(max(0, 22 - len(sense)))
    if not sense[0] & 0x80:
        return "IO_ERROR", "sense data not valid: " + sense.hex(" ")
    key = sense[2] & 0x0F
    text, kind = _SENSE_KEYS.get(key, ("unknown sense key 0x%02x" % key,
                                       "IO_ERROR"))
    asc, ascq = sense[12], sense[13]
    atext, override = _ADDITIONAL_SENSE.get(
        (asc, ascq), ("asc 0x%02x ascq 0x%02x" % (asc, ascq), None))
    if override:
        kind = override
    extra = []
    if sense[2] & 0x40:
        extra.append("end of scan")
    if sense[2] & 0x20:
        extra.append("incorrect logical length")
    if key == 0x05 and sense[15] & 0x80:
        where = "command" if sense[15] & 0x40 else "data"
        extra.append("error in %s parameter byte %d" %
                     (where, (sense[16] << 8) | sense[17]))
    msg = "%s: %s" % (text, atext)
    if extra:
        msg += " (" + ", ".join(extra) + ")"
    return kind, msg


# ---------------------------------------------------------------- transport

def _hex(data, limit=32):
    data = bytes(data)
    s = data[:limit].hex(" ")
    if len(data) > limit:
        s += " ... (%d bytes)" % len(data)
    return s


class UsbTransport:
    """pyusb/libusb transport; on Windows the device must be bound to
    WinUSB (see README), on Linux/macOS libusb works directly."""

    def __init__(self, vendor=VENDOR_ID, product=PRODUCT_ID, backend=None):
        import usb.core
        import usb.util
        self._usb = usb
        if backend is None:
            backend = _default_backend()
        dev = usb.core.find(idVendor=vendor, idProduct=product,
                            backend=backend)
        if dev is None:
            raise ScannerError(
                "Scanner %04x:%04x not found. Is it switched on, connected "
                "and bound to WinUSB (Zadig)?" % (vendor, product),
                "NOT_FOUND")
        self.dev = dev
        try:
            if dev.is_kernel_driver_active(0):
                dev.detach_kernel_driver(0)
        except (NotImplementedError, usb.core.USBError):
            pass
        try:
            dev.set_configuration()
        except usb.core.USBError as e:
            # already configured (typical with WinUSB)
            log.debug("set_configuration: %s", e)
        cfg = dev.get_active_configuration()
        intf = cfg[(0, 0)]
        usb.util.claim_interface(dev, intf.bInterfaceNumber)
        self.interface = intf.bInterfaceNumber

        def ep(direction, kind):
            for e in intf:
                if (usb.util.endpoint_direction(e.bEndpointAddress) ==
                        direction and
                        usb.util.endpoint_type(e.bmAttributes) == kind):
                    return e.bEndpointAddress
            return None

        self.ep_out = ep(usb.util.ENDPOINT_OUT, usb.util.ENDPOINT_TYPE_BULK)
        self.ep_in = ep(usb.util.ENDPOINT_IN, usb.util.ENDPOINT_TYPE_BULK)
        self.ep_int = ep(usb.util.ENDPOINT_IN, usb.util.ENDPOINT_TYPE_INTR)
        log.info("USB endpoints: bulk-out 0x%02x, bulk-in 0x%02x, int-in %s",
                 self.ep_out or 0, self.ep_in or 0,
                 "0x%02x" % self.ep_int if self.ep_int else "none")
        if self.ep_out is None or self.ep_in is None:
            raise ScannerError("bulk endpoints not found")

    # raw primitives: return bytes / count, raise TimeoutError on timeout
    def write_bulk(self, data, timeout):
        try:
            return self.dev.write(self.ep_out, bytes(data), timeout=timeout)
        except self._usb.core.USBTimeoutError:
            raise TimeoutError("bulk write timeout")
        except self._usb.core.USBError as e:
            raise OSError("bulk write: %s" % e)

    def read_bulk(self, size, timeout):
        try:
            return bytes(self.dev.read(self.ep_in, size, timeout=timeout))
        except self._usb.core.USBTimeoutError:
            raise TimeoutError("bulk read timeout")
        except self._usb.core.USBError as e:
            raise OSError("bulk read: %s" % e)

    def read_int(self, size, timeout):
        if self.ep_int is None:
            raise OSError("no interrupt endpoint")
        try:
            return bytes(self.dev.read(self.ep_int, size, timeout=timeout))
        except self._usb.core.USBTimeoutError:
            raise TimeoutError("interrupt read timeout")
        except self._usb.core.USBError as e:
            raise OSError("interrupt read: %s" % e)

    def close(self):
        try:
            self._usb.util.release_interface(self.dev, self.interface)
            self._usb.util.dispose_resources(self.dev)
        except Exception:  # noqa - best effort
            pass


def _default_backend():
    """libusb-1.0 from the libusb-package wheel (bundles the DLL on
    Windows), else whatever pyusb finds."""
    try:
        import libusb_package
        return libusb_package.get_libusb1_backend()
    except ImportError:
        return None


class Connection:
    """avision_cmd (): one SCSI command over a raw transport."""

    def __init__(self, transport, force_status=None):
        self.t = transport
        self.usb_status = force_status or STATUS_UNTESTED

    # avision_usb_status ()
    def _read_status(self, retry, timeout):
        data = b""
        err = None
        if self.usb_status in (STATUS_BULK, STATUS_UNTESTED):
            for _ in range(retry):
                try:
                    data = self.t.read_bulk(1, timeout)
                except (TimeoutError, OSError) as e:
                    err = e
                    data = b""
                if data:
                    self.usb_status = STATUS_BULK
                    break
        if not data and self.usb_status in (STATUS_INT, STATUS_UNTESTED):
            for _ in range(retry):
                try:
                    data = self.t.read_int(1, timeout)
                except (TimeoutError, OSError) as e:
                    err = e
                    data = b""
                if data:
                    self.usb_status = STATUS_INT
                    break
        if not data:
            raise ScannerError("no status byte (%s)" % err)
        st = data[0]
        trace.debug("    status 0x%02x", st)
        if st == USB_GOOD:
            return "GOOD"
        if st == USB_REQUEST_SENSE:
            return "SENSE"
        if st == USB_BUSY:
            return "BUSY"
        return "SENSE"  # unknown: SANE treats it like "needs sense"

    def command(self, cdb, data_out=b"", read_len=0):
        """Send cdb; optionally send data_out or read read_len bytes.
        Returns the bytes read (b"" if none). Raises ScannerError."""
        cdb = bytes(cdb)
        if len(cdb) < 10:
            cdb = cdb + bytes(10 - len(cdb))
        write_timeout = read_timeout = STD_TIMEOUT
        status_timeout = STD_STATUS_TIMEOUT
        if cdb[0] == SCSI_INQUIRY:
            read_timeout = status_timeout = 1000
        elif cdb[0] == SCSI_TEST_UNIT_READY:
            read_timeout = status_timeout = 15000

        trace.debug(">>> CDB %s  out=%d in=%d", _hex(cdb, 10),
                    len(data_out), read_len)
        if data_out:
            trace.debug("    data-out %s", _hex(data_out))

        retry = 4
        busy_until = None
        while True:
            retry -= 1
            if retry == 0:
                raise ScannerError("max retry count reached: I/O error")
            # 1st: the command block
            try:
                n = self.t.write_bulk(cdb, write_timeout)
            except (TimeoutError, OSError) as e:
                trace.debug("    cdb write failed: %s - reading status to "
                            "clear the FIFO", e)
                try:
                    st = self._read_status(1, 500)
                except ScannerError:
                    st = None
                if st != "GOOD":
                    raise ScannerError("command write failed: %s" % e)
                continue
            if n != len(cdb):
                continue
            # 2nd: data out
            ok = True
            i = 0
            while i < len(data_out):
                try:
                    i += self.t.write_bulk(data_out[i:], write_timeout)
                except (TimeoutError, OSError) as e:
                    trace.debug("    data write failed: %s", e)
                    ok = False
                    break
            if not ok:
                continue
            # 3rd: data in
            result = bytearray()
            while len(result) < read_len:
                want = read_len - len(result)
                try:
                    chunk = self.t.read_bulk(want, read_timeout)
                except (TimeoutError, OSError) as e:
                    trace.debug("    data read failed: %s", e)
                    chunk = b""
                if len(chunk) == 1 and want > 1:
                    trace.debug("    got 1 byte (0x%02x) - status? resending",
                                chunk[0])
                    ok = False
                    break
                if not chunk:
                    trace.debug("    no data arrived - resending")
                    ok = False
                    break
                result += chunk
            if not ok:
                continue
            if read_len:
                trace.debug("    data-in %s", _hex(result))
            # last: the status byte, needed or the scanner hangs
            try:
                st = self._read_status(1, status_timeout)
            except ScannerError as e:
                trace.debug("    status read failed: %s - resending", e)
                continue
            if st == "BUSY":
                # SANE resends at once. The Dual III answers BUSY while the
                # film holder still moves (e.g. right after OBJECT
                # POSITION), so wait between resends and allow up to
                # BUSY_TIMEOUT seconds; busy answers do not use up the
                # I/O retries.
                now = time.monotonic()
                if busy_until is None:
                    busy_until = now + BUSY_TIMEOUT
                if now >= busy_until:
                    raise DeviceBusy("scanner still busy after %d s" %
                                     BUSY_TIMEOUT)
                trace.debug("    busy - waiting %.1f s, then resending",
                            BUSY_DELAY)
                time.sleep(BUSY_DELAY)
                retry += 1
                continue
            if st == "SENSE":
                self._request_sense(write_timeout, read_timeout,
                                    status_timeout)
            return bytes(result)

    def _request_sense(self, write_timeout, read_timeout, status_timeout):
        cdb = bytes([SCSI_REQUEST_SENSE, 0, 0, 0, 22, 0, 0, 0, 0, 0])
        trace.debug(">>> REQUEST SENSE")
        try:
            self.t.write_bulk(cdb, write_timeout)
        except (TimeoutError, OSError) as e:
            raise ScannerError("request sense failed: %s" % e)
        try:
            sense = self.t.read_bulk(22, read_timeout)
        except (TimeoutError, OSError) as e:
            raise ScannerError("reading sense data failed: %s" % e)
        trace.debug("    sense %s", _hex(sense))
        try:
            self._read_status(1, status_timeout)
        except ScannerError:
            pass
        kind, text = decode_sense(sense)
        if kind == "GOOD":
            return
        log.debug("sense: %s", text)
        raise ScannerError(text, kind, sense)


def sleep(seconds):
    time.sleep(seconds)
