# SPDX-License-Identifier: GPL-2.0-or-later
"""Byte-for-byte comparison of the Python port with the original SANE C
routines (tests/c_reference/avision_reference.c). Needs gcc."""
import os
import shutil
import struct
import subprocess

import numpy as np
import pytest

from dimage_dual3 import algorithms as alg

HERE = os.path.dirname(__file__)
SRC = os.path.join(HERE, "c_reference", "avision_reference.c")


@pytest.fixture(scope="module")
def ref(tmp_path_factory):
    if not shutil.which("gcc"):
        pytest.skip("gcc not available")
    exe = str(tmp_path_factory.mktemp("c") / "ref")
    subprocess.run(["gcc", "-O0", "-w", "-o", exe, SRC, "-lm"], check=True)
    return exe


def run(exe, *args):
    return subprocess.run([exe] + [str(a) for a in args], check=True,
                          capture_output=True).stdout


@pytest.mark.parametrize("seed", range(12))
def test_calibration(ref, tmp_path, seed):
    rng = np.random.default_rng(seed)
    ppl = int(rng.integers(8, 300))
    bpc = 2 if seed % 4 else 1
    lines = int(rng.choice([3, 6, 9, 12, 24]))
    color = seed % 3 != 2
    ability1 = int(rng.choice([0x00, 0x04, 0x04, 0x05]))
    fmt = bytearray(32)
    targets = [int(rng.choice([0, 0x0FF0, 0xC000, 0xFFF0, 0x00C0]))
               for _ in range(3)]
    darks = [int(rng.choice([0xFFFF, 0x0000, 0x0200])) for _ in range(3)]
    struct.pack_into(">HBBBB", fmt, 0, ppl, bpc, lines, 1, ability1)
    struct.pack_into(">HHH", fmt, 9, *targets)
    struct.pack_into(">HHH", fmt, 15, *darks)
    mst = int(rng.choice([0, 0x0FFF, 0xFFFF, 0x00FF]))
    f = alg.CalibFormat(bytes(fmt), color)
    n = f.data_size
    if bpc == 2:
        white = rng.integers(0, 0x10000, n // 2).astype("<u2").tobytes()
        dark = rng.integers(0, 0x2000, n // 2).astype("<u2").tobytes()
    else:
        white = rng.integers(0, 256, n).astype(np.uint8).tobytes()
        dark = rng.integers(0, 40, n).astype(np.uint8).tobytes()
    (tmp_path / "f").write_bytes(bytes(fmt))
    (tmp_path / "w").write_bytes(white)
    (tmp_path / "d").write_bytes(dark)
    expected = run(ref, "calib", tmp_path / "f", tmp_path / "d",
                   tmp_path / "w", mst, int(color))
    got, _, _ = alg.calibration_payload(f, mst, dark, white)
    assert got == expected


@pytest.mark.parametrize("args", [
    (120, 20, 1, 50, 200, 40),
    (300, 60, 1, 1000, 250, 30),
    (64, 8, 3, 64, 255, 100),
    (500, 400, 2, 77, 180, 20),
    (1000, 100, 1, 4096, 240, 12),
])
def test_acceleration(ref, args):
    total, stable, tu, bu, start, target = args
    raw = struct.pack(">HHIIHHBB6x", total, stable, tu, bu, start, target,
                      0, 1)
    expected = run(ref, "accel", *args)
    assert alg.acceleration_table(alg.AccelInfo(raw)) == expected


@pytest.mark.parametrize("raw,size", [(512, 512), (4096, 2048), (256, 256),
                                      (4096, 4096)])
@pytest.mark.parametrize("gamma,b,c", [(2.22, 0, 0), (1.0, 0, 0),
                                       (2.22, 0.3, -0.2), (1.8, -0.5, 0.6),
                                       (2.22, 0, 1.0)])
def test_gamma(ref, raw, size, gamma, b, c):
    asic = {(512, 512): 6, (4096, 2048): 1, (256, 256): 5,
            (4096, 4096): 128}[(raw, size)]
    expected = run(ref, "gamma", raw, size, gamma, b, c, 5, 0)
    table = alg.default_gamma_table(gamma)
    assert alg.gamma_payload(table, asic, b, c) == expected
