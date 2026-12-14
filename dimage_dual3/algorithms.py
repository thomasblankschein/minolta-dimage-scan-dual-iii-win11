# SPDX-License-Identifier: GPL-2.0-or-later
#
# Pure data routines ported from the SANE avision backend
# (backend/avision.c, GPL-2.0-or-later): calibration (shading) data,
# gamma tables, the motor acceleration table and the SET WINDOW block.
#
# They are kept byte-for-byte compatible with the C code, including
# its quirks, since the C code is what is known to work with the
# Dimage Scan Dual III ("status good" in SANE). tests/ checks them
# against the original C functions.

import math
import struct

import numpy as np

# calibration constants (avision.c)
INVALID_WHITE_SHADING = 0x0000
DEFAULT_WHITE_SHADING = 0xFFF0
MAX_WHITE_SHADING = 0xFFFF
WHITE_MAP_RANGE = 0x4FFF
INVALID_DARK_SHADING = 0xFFFF
DEFAULT_DARK_SHADING = 0x0000


def be16(b, o=0):
    return (b[o] << 8) | b[o + 1]


def be32(b, o=0):
    return (b[o] << 24) | (b[o + 1] << 16) | (b[o + 2] << 8) | b[o + 3]


# ------------------------------------------------------------ calibration

class CalibFormat:
    """get_calib_format (): the 32 bytes of READ 0x60."""

    def __init__(self, raw, color):
        self.raw = bytes(raw)
        r = self.raw
        self.pixel_per_line = be16(r, 0)
        self.bytes_per_channel = r[2]
        self.lines = r[3]
        self.flags = r[4]
        self.ability1 = r[5]
        self.r_gain, self.g_gain, self.b_gain = r[6], r[7], r[8]
        self.r_shading_target = be16(r, 9)
        self.g_shading_target = be16(r, 11)
        self.b_shading_target = be16(r, 13)
        self.r_dark_shading_target = be16(r, 15)
        self.g_dark_shading_target = be16(r, 17)
        self.b_dark_shading_target = be16(r, 19)
        # firmware returns R--RG--GB--B with 3x the line count
        if color or (self.ability1 & 0x08):
            self.channels = 3
            self.lines //= 3
        else:
            self.channels = 1

    @property
    def elements_per_line(self):
        return self.pixel_per_line * self.channels

    @property
    def data_size(self):
        return (self.lines * self.bytes_per_channel * self.pixel_per_line *
                self.channels)

    def __repr__(self):
        return ("CalibFormat(pixels=%d, bytes/ch=%d, lines=%d, channels=%d, "
                "flags=0x%02x, ability1=0x%02x, white=%04x/%04x/%04x, "
                "dark=%04x/%04x/%04x)" % (
                    self.pixel_per_line, self.bytes_per_channel, self.lines,
                    self.channels, self.flags, self.ability1,
                    self.r_shading_target, self.g_shading_target,
                    self.b_shading_target, self.r_dark_shading_target,
                    self.g_dark_shading_target, self.b_dark_shading_target))


def sort_and_average(fmt, data):
    """Per element: drop the lowest third of the line samples, average
    the rest (bubble_sort ()). Returns a bytearray of big-endian 16-bit
    values, as the C code does."""
    epl = fmt.elements_per_line
    lines = fmt.lines
    buf = np.frombuffer(bytes(data), dtype=np.uint8)
    if fmt.bytes_per_channel == 1:
        v = buf[:lines * epl].reshape(lines, epl).astype(np.int64)
        v = (0xFFFF * v) // 255
    else:
        # 16-bit little endian samples
        stride = fmt.bytes_per_channel * epl
        rows = []
        for line in range(lines):
            seg = buf[line * stride: line * stride + 2 * epl]
            rows.append(seg.view("<u2"))
        v = np.array(rows, dtype=np.int64)
    limit = lines // 3
    v.sort(axis=0)
    top = v[limit:]
    k = lines - limit
    if k > 0:
        # sum as doubles in order, like the C loop
        s = np.zeros(epl, dtype=np.float64)
        for row in top:
            s += row
        avg = np.floor(s / k)
    else:
        avg = np.zeros(epl)
    avg = avg.astype(np.uint16)
    return bytearray(avg.astype(">u2").tobytes())


def compute_dark_shading_data(fmt, max_shading_target, data):
    """In place on the big-endian average data; reads it as little
    endian like the C code (quirk kept)."""
    map_value = DEFAULT_DARK_SHADING
    if max_shading_target != INVALID_DARK_SHADING:
        map_value = (max_shading_target << 8) & 0xFFFF
    rgb = [fmt.r_dark_shading_target, fmt.g_dark_shading_target,
           fmt.b_dark_shading_target]
    for i in range(fmt.channels):
        if rgb[i] == INVALID_DARK_SHADING:
            rgb[i] = map_value
    if fmt.channels == 1:
        rgb = [rgb[1]] * 3
    for i in range(fmt.elements_per_line):
        tmp = data[2 * i] | (data[2 * i + 1] << 8)      # get_double_le
        m = rgb[i % 3]
        val = tmp - m if tmp > m else 0
        data[2 * i] = (val >> 8) & 0xFF                 # set_double (BE)
        data[2 * i + 1] = val & 0xFF


def compute_white_shading_data(fmt, max_shading_target, data):
    """In place: big-endian averages in, little-endian gains out."""
    inquiry_mst = DEFAULT_WHITE_SHADING
    if max_shading_target != INVALID_WHITE_SHADING:
        inquiry_mst = (max_shading_target << 4) & 0xFFFF
    mst = [fmt.r_shading_target, fmt.g_shading_target, fmt.b_shading_target]
    for i in range(3):
        if mst[i] == INVALID_WHITE_SHADING:
            mst[i] = inquiry_mst
        elif mst[i] < 0x110:
            mst[i] = ((mst[i] & 0xFF) << 8) | (mst[i] >> 8)
        if mst[i] < DEFAULT_WHITE_SHADING // 2:
            mst[i] = DEFAULT_WHITE_SHADING
    if fmt.channels == 1:
        mst = [mst[1]] * 3
    for i in range(fmt.elements_per_line):
        tmp = (data[2 * i] << 8) | data[2 * i + 1]
        if tmp == INVALID_WHITE_SHADING:
            tmp = DEFAULT_WHITE_SHADING
        result = int(mst[i % 3] * WHITE_MAP_RANGE / (tmp + 0.5))
        if result > MAX_WHITE_SHADING:
            result = WHITE_MAP_RANGE
        result &= 0xFFFF
        data[2 * i] = result & 0xFF
        data[2 * i + 1] = (result >> 8) & 0xFF


def calibration_payload(fmt, max_shading_target, dark_raw, white_raw):
    """normal_calibration () without the I/O: from the raw dark (READ
    0x66, may be None) and white (READ 0x61/0x62) data to the bytes of
    SEND 0x82. Returns (payload, dark_avg, white_avg)."""
    dark_avg = None
    if fmt.ability1 & 0x04 and dark_raw is not None:
        dark_avg = sort_and_average(fmt, dark_raw)
        compute_dark_shading_data(fmt, max_shading_target, dark_avg)
    white_avg = sort_and_average(fmt, white_raw)
    if dark_avg is not None:
        # C: uint8_t arrays, so this subtracts the first
        # elements_per_line *bytes* (quirk kept)
        for i in range(fmt.elements_per_line):
            white_avg[i] = (white_avg[i] - dark_avg[i]) & 0xFF
    compute_white_shading_data(fmt, max_shading_target, white_avg)
    # set_calib_data (): dark merge into the low 6 bits
    if fmt.ability1 & 0x04 and dark_avg is not None:
        for i in range(fmt.elements_per_line):
            w = white_avg[2 * i] | (white_avg[2 * i + 1] << 8)
            d = dark_avg[2 * i] | (dark_avg[2 * i + 1] << 8)
            w = (w & 0xFFC0) | ((d >> 10) & 0x3F)
            white_avg[2 * i] = w & 0xFF
            white_avg[2 * i + 1] = w >> 8
    return bytes(white_avg[:fmt.elements_per_line * 2]), dark_avg, white_avg


# ------------------------------------------------------------ gamma

def default_gamma_table(gamma=2.22):
    """sane_open (): 256 entries, truncated like the C int cast."""
    if gamma == 1.0:
        return [j for j in range(256)]
    inv = 1.0 / gamma
    return [int(math.pow(j / 255.0, inv) * 255) for j in range(256)]


def brightness_contrast_func(brightness, contrast, value):
    if brightness < 0.0:
        value = value * (1.0 + brightness)
    else:
        value = value + ((1.0 - value) * brightness)
    nvalue = 1.0 - value if value > 0.5 else value
    if nvalue < 0.0:
        nvalue = 0.0
    if contrast < 0.0:
        nvalue = 0.5 * math.pow(nvalue * 2.0, 1.0 + contrast)
    else:
        power = 127 if contrast == 1.0 else 1.0 / (1.0 - contrast)
        nvalue = 0.5 * math.pow(2.0 * nvalue, power)
    return 1.0 - nvalue if value > 0.5 else nvalue


def gamma_table_sizes(asic_type):
    """(raw size, table size) per ASIC, send_gamma ()."""
    if asic_type in (0, 1):            # Cx, C1
        return 4096, 2048
    if asic_type == 5:                 # C5
        return 256, 256
    if asic_type == 128:               # OA980
        return 4096, 4096
    if asic_type == 129:               # OA982
        return 256, 256
    return 512, 512


def gamma_payload(table, asic_type, brightness=0.0, contrast=0.0,
                  invert=False):
    """One channel of SEND 0x81. table: 256 ints 0..255; brightness and
    contrast in -1..1 (SANE option / 100)."""
    raw_size, size = gamma_table_sizes(asic_type)
    values = size // 256
    out = bytearray(raw_size)
    i = 0
    for j in range(256):
        v1 = float(table[j])
        v2 = v1 if j == 255 else float(table[j + 1])
        v1 /= 255
        v2 /= 255
        v1 = brightness_contrast_func(brightness, contrast, v1) * 255
        v2 = brightness_contrast_func(brightness, contrast, v2) * 255
        if invert:
            v1 = max(0.0, 255 - v1)
            v2 = max(0.0, 255 - v2)
        for k in range(values):
            out[i] = int((v1 * (values - k) + v2 * k) / values) & 0xFF
            i += 1
    if i < raw_size:
        last = out[i - 1]
        for n in range(i, raw_size):
            out[n] = last
    return bytes(out)


# ------------------------------------------------------------ acceleration

class AccelInfo:
    def __init__(self, raw):
        r = bytes(raw)
        self.raw = r
        self.total_steps = be16(r, 0)
        self.stable_steps = be16(r, 2)
        self.table_units = be32(r, 4)
        self.base_units = be32(r, 8)
        self.start_speed = be16(r, 12)
        self.target_speed = be16(r, 14)
        self.ability = r[16]
        self.table_count = r[17]

    def __repr__(self):
        return ("AccelInfo(total=%d, stable=%d, table_units=%d, "
                "base_units=%d, start=%d, target=%d, ability=%d, tables=%d)"
                % (self.total_steps, self.stable_steps, self.table_units,
                   self.base_units, self.start_speed, self.target_speed,
                   self.ability, self.table_count))


def acceleration_table(info):
    """send_acceleration_table (): one table, as sent. Uses 32-bit
    floats like the C code. Raises ValueError where C returns INVAL."""
    if (info.target_speed > info.start_speed or info.target_speed == 0 or
            info.total_steps <= info.stable_steps):
        raise ValueError("acceleration table does not look right: %r" % info)
    if info.ability != 0:
        raise ValueError("acceleration ability non-zero: %r" % info)
    f32 = np.float32
    total = info.total_steps
    table = bytearray(total + 1000)
    low_lim = f32(0.001)
    up_lim = f32(1.0)
    accel_steps = (total - info.stable_steps + 1) & 0xFFFF
    target = f32(info.target_speed)
    while f32(up_lim - low_lim) > 0.0001:
        mid = f32(f32(up_lim + low_lim) / f32(2))
        now_count = info.start_speed
        i = 0
        now_count_f = f32(now_count)
        _put(table, i, info.start_speed & 0xFF)
        i += 1
        while now_count != info.target_speed:
            now_count_f = f32(now_count_f - f32(f32(now_count_f - target) *
                                                mid))
            now_count = int(float(now_count_f) + 0.5) & 0xFFFF
            _put(table, i, now_count & 0xFF)
            i = (i + 1) & 0xFFFF
        if i == accel_steps:
            break
        if i > accel_steps:
            low_lim = mid
        else:
            up_lim = mid
    for i in range(accel_steps, total):
        table[i] = table[i - 1]
    table_total = sum(table[:total])
    if (table_total * info.table_units) % info.base_units == 0:
        add_count = 0
    else:
        add_count = ((info.base_units -
                      ((table_total * info.table_units) % info.base_units))
                     // info.table_units)
    if add_count > 255:
        add_count = 255
    i = 0
    while i < total - 1 and add_count > 0:
        temp = 255 - table[i]
        temp = add_count if temp > add_count else temp
        table[i] = (table[i] + temp) & 0xFF
        add_count -= temp
        i += 1
    for i in range(total):
        table[i] = (table[i] - 1) & 0xFF
    return bytes(table[:total])


def _put(buf, i, v):
    if i >= len(buf):
        buf.extend(bytes(i - len(buf) + 1024))
    buf[i] = v


# ------------------------------------------------------------ set window

FILTER_NONE = 0x00
FILTER_GREEN = 0x10
FILTER_RGB = 0x20

# image_comp, bits per channel
MODES = {
    "lineart": (0, 1),
    "gray": (2, 8),
    "gray12": (2, 12),
    "gray16": (2, 16),
    "color": (5, 8),
    "color12": (5, 12),
    "color16": (5, 16),
}


def window_block(p):
    """The SET WINDOW parameter list (set_window ()). p is a dict:
    new_protocol, hw_xres, hw_yres, tlx, tly, hw_pixels_per_line,
    hw_bytes_per_line, hw_lines, line_difference, mode, film,
    exposure (r, g, b), multisample, transparent, quality_scan,
    quality_calib, background_lines (or None), asic_type, optical_res.
    Returns (cdb, data)."""
    base_dpi_abs = 1200
    base_dpi_rel = 1200
    if p["asic_type"] == 5:  # C5
        base_dpi_rel = p["hw_xres"] - p["hw_xres"] % 300
        if base_dpi_rel > p["optical_res"]:
            base_dpi_rel = p["optical_res"]
        elif p["hw_xres"] <= 150:
            base_dpi_rel = 150

    paralen = 7
    if not p["new_protocol"]:
        paralen += 2
    else:
        paralen += 14 - 1
    transferlen = 8 + 42 + paralen

    w = bytearray(8 + 42 + 22)
    struct.pack_into(">H", w, 6, 42 + paralen)          # desclen
    w[8] = 0                                            # winid
    struct.pack_into(">HH", w, 10, p["hw_xres"], p["hw_yres"])

    line_count = p["hw_lines"] + 2 * p["line_difference"]
    ulx = p["tlx"] * base_dpi_abs // p["hw_xres"]
    uly = p["tly"] * base_dpi_abs // p["hw_yres"]
    width = p["hw_pixels_per_line"] * base_dpi_rel // p["hw_xres"] + 1
    length = line_count * base_dpi_rel // p["hw_yres"] + 1
    struct.pack_into(">IIII", w, 14, ulx, uly, width, length)

    bytes_per_line = p["hw_bytes_per_line"]
    A = 50  # start of the Avision part
    struct.pack_into(">HH", w, A + 3, bytes_per_line & 0xFFFF,
                     line_count & 0xFFFF)
    bitset1 = 0x40                    # use our line width and count
    bitset2 = 0
    bitset3 = 0
    if p["new_protocol"]:
        w[A + 17] = (bytes_per_line >> 16) & 0xFF        # line_width_msb
        w[A + 18] = (line_count >> 16) & 0xFF            # line_count_msb
    if p.get("background_lines") is not None:
        w[A + 19] = p["background_lines"] & 0xFF
    if p.get("quality_scan", True):
        bitset2 |= 0x10
    if not p.get("quality_calib", True):
        bitset2 |= 0x08
    if p.get("transparent"):
        bitset2 |= 0x80
    if p["film"]:
        w[A + 8] = 100                                   # ir_exposure_time
        r, g, b = p["exposure"]
        struct.pack_into(">HHH", w, A + 9, r, g, b)
        if p.get("multisample"):
            bitset3 |= 0x02
    w[A + 7] = bitset2
    w[A + 15] = bitset3

    w[37] = 3                         # padding_and_bitset
    w[48] = 0xFF                      # vendor specific
    w[49] = paralen
    w[31] = 128                       # threshold
    w[30] = 128                       # brightness
    w[32] = 128                       # contrast
    w[A + 1] = 0xFF                   # highlight
    w[A + 2] = 0x00                   # shadow

    comp, bpc = MODES[p["mode"]]
    w[33] = comp
    w[34] = bpc
    if comp == 5:
        bitset1 |= FILTER_RGB
    else:
        bitset1 |= FILTER_NONE
    w[A] = bitset1

    cdb = bytearray(10)
    cdb[0] = 0x24
    cdb[6:9] = transferlen.to_bytes(3, "big")
    return bytes(cdb), bytes(w[:transferlen])
