# SPDX-License-Identifier: GPL-2.0-or-later
"""End-to-end runs against the simulated scanner (no hardware)."""
import struct

import numpy as np
import pytest

from dimage_dual3 import algorithms as alg
from dimage_dual3.scanner import DualIII, ScanSettings
from dimage_dual3.simulator import SimulatedScanner
from dimage_dual3.transport import ScannerError


def open_sim(**kw):
    sim = SimulatedScanner(**kw)
    s = DualIII(sim)
    s.open()
    return s, sim


def test_open_and_calibrate():
    s, sim = open_sim()
    assert s.inq.model == "FS-V3"
    assert s.inq.optical_res == 2820
    assert s.inq.modes() == ["gray", "gray16", "color", "color16"]
    assert s.default_mode() == "color"
    s.calibrate()
    q, payload = sim.calib_sent
    assert q == 0x12 and len(payload) == 2700 * 3 * 2


@pytest.mark.parametrize("mode,res", [("color16", 300), ("color", 200),
                                      ("gray16", 150), ("gray", 100)])
def test_scan_modes(mode, res):
    s, sim = open_sim()
    s.calibrate()
    img, g = s.scan(ScanSettings(resolution=res, mode=mode, frame=2))
    assert sim.frame == 2
    assert img.shape[0] == g.lines and img.shape[1] == g.pixels_per_line
    assert img.dtype == (np.uint16 if mode.endswith("16") else np.uint8)
    assert (img.ndim == 3) == mode.startswith("color")
    # gamma sent for 3 channels, 512 bytes each (ASIC C6 default)
    assert sorted(sim.gamma_sent) == [0, 1, 2]
    assert all(len(v) == 512 for v in sim.gamma_sent.values())
    assert sim.accel_sent and not sim.reserved   # released at the end
    # the left edge is dark, the right edge bright (gradient chart)
    green = img[..., 1] if img.ndim == 3 else img
    assert green[:, -1].mean() > green[:, 0].mean()


def test_window_bytes():
    s, sim = open_sim()
    st = ScanSettings(resolution=1410, mode="color16", tl_x=1.0, tl_y=2.0,
                      br_x=10.0, br_y=20.0, exposure=(150, 120, 90))
    g = s.compute_parameters(st)
    p = dict(new_protocol=1, hw_xres=g.hw_xres, hw_yres=g.hw_yres,
             tlx=g.tlx, tly=g.tly, hw_pixels_per_line=g.hw_pixels_per_line,
             hw_bytes_per_line=g.hw_bytes_per_line, hw_lines=g.hw_lines,
             line_difference=0, mode="color16", film=True,
             exposure=st.exposure, multisample=False, transparent=False,
             quality_scan=True, quality_calib=True, background_lines=None,
             asic_type=6, optical_res=2820)
    cdb, w = alg.window_block(p)
    assert cdb[0] == 0x24 and int.from_bytes(cdb[6:9], "big") == 70
    assert len(w) == 70
    assert struct.unpack_from(">H", w, 6)[0] == 62          # desclen
    assert struct.unpack_from(">HH", w, 10) == (1410, 1410)
    assert struct.unpack_from(">I", w, 14)[0] == g.tlx * 1200 // 1410
    assert w[33] == 5 and w[34] == 16                       # RGB, 16 bit
    assert w[49] == 20                                      # paralen
    assert w[50] == 0x40 | 0x20                             # bitset1
    assert struct.unpack_from(">H", w, 53)[0] == g.hw_bytes_per_line
    assert struct.unpack_from(">H", w, 55)[0] == g.hw_lines
    assert w[57] == 0x10 and w[58] == 100                   # qscan, IR exp
    assert struct.unpack_from(">HHH", w, 59) == (150, 120, 90)


def test_all_frames_and_eject():
    s, sim = open_sim()
    for f in range(1, 7):
        s.set_frame(f)
        assert sim.frame == f
    with pytest.raises(ScannerError):
        s.set_frame(7)
    s.eject()
    assert sim.holder == 0xFF
    with pytest.raises(ScannerError) as e:
        s.scan(ScanSettings(resolution=100))
    assert e.value.kind == "NO_DOCS"


def test_sense_is_reported():
    # the scanner answers CHECK CONDITION on the focus command
    s, sim = open_sim(fail_status_on=lambda cdb: cdb[0] == 0x2A and
                      cdb[2] == 0x88)
    with pytest.raises(ScannerError) as e:
        s.set_focus(10)
    assert "ILLEGAL REQUEST" in str(e.value)
    # the connection still works afterwards
    s.get_frame_info()


def test_focus_and_autofocus():
    s, sim = open_sim()
    s.calibrate()
    s.move_focus(-30)
    assert sim.focus == -30
    best, scores = s.autofocus(ScanSettings(), coarse=40, fine=10)
    # the simulator is sharpest at +40
    assert abs(best - 40) <= 10
    assert sim.focus == best


def test_colorpack_16bit():
    """software color pack (line difference) also for 16 bit samples"""
    s, sim = open_sim()

    class G:
        pass
    g = G()
    g.color, g.hw_pixels_per_line, g.bytes_per_sample = True, 4, 2
    g.hw_bytes_per_line, g.line_difference = 4 * 3 * 2, 1
    lines = 5
    src = np.arange((lines + 2) * 4 * 3, dtype="<u2").reshape(lines + 2, 4, 3)
    out = s._pack(bytearray(src.tobytes()), lines * g.hw_bytes_per_line, g)
    out = np.frombuffer(out, "<u2").reshape(lines, 4, 3)
    assert (out[..., 0] == src[0:lines, :, 0]).all()
    assert (out[..., 1] == src[1:lines + 1, :, 1]).all()
    assert (out[..., 2] == src[2:lines + 2, :, 2]).all()


def test_busy_after_go_home(monkeypatch):
    """Dual III log: OBJECT POSITION is acknowledged at once, then RELEASE
    UNIT gets BUSY (0x08). The tool must wait, not fail."""
    import dimage_dual3.transport as t
    monkeypatch.setattr(t, "BUSY_DELAY", 0.01)
    s, sim = open_sim(busy_after_move=5)
    img, g = s.scan(ScanSettings(resolution=100, frame=1))
    assert sim.busy_answers >= 5
    assert not sim.reserved          # release unit went through
