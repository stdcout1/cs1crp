"""The emissive conversion must not copy a CS1 neutral baseline into a lamp mask.

CS1's `_ACIMap` I channel is a *response* map with a neutral midpoint: on this
pack the body sits at exactly 128 and only the lamps leave it. CS2 reads an
emissive map's RGB as brightness, so `128/255 = 0.502` over 99.9% of the surface
means the whole vehicle glows at half power and the headlights vanish inside it.
Measured on the shipped `GOMCID4505_Emissive.png`: surface-weighted mean
brightness 0.5064, 25 of 1534 triangles carrying anything lamp-bright.

`tocs2.emissive_from_aci(..., subtract_neutral=True)` fixes it, and the default
stays the unchanged copy so every existing caller is byte-identical to before.
This file pins both halves of that, on synthetic atlases, with no Blender, no
game and no network.
"""
from __future__ import annotations

import os

import numpy as np
from pathlib import Path
import pytest

Image = pytest.importorskip("PIL.Image")
import tocs2  # noqa: E402  (after the PIL skip: tocs2 imports PIL eagerly)


# --------------------------------------------------------------------- fixtures

def _acimap(tmp_path, grey, name="ACIMap.png"):
    """A CS1 `_ACIMap`: R=alpha, G=constant, B=I (the emissive channel)."""
    a = np.asarray(grey, dtype=np.uint8)
    h, w = a.shape
    rgba = np.zeros((h, w, 4), dtype=np.uint8)
    rgba[..., 1] = 255
    rgba[..., 2] = a
    rgba[..., 3] = 255
    p = tmp_path / name
    Image.fromarray(rgba, "RGBA").save(p)
    return p


def _neutral_with_lamps(size=(64, 64), lamp=255, lamp_px=8):
    """The defect shape: a 128 plateau everywhere, a few lamp pixels."""
    a = np.full(size, 128, dtype=np.uint8)
    a[:2, :lamp_px] = lamp
    return a


def _proper_mask(size=(64, 64), lamp_px=8):
    """What a correct emissive mask looks like: black body, a few lamps."""
    a = np.zeros(size, dtype=np.uint8)
    a[:2, :lamp_px] = 255
    return a


# ------------------------------------------------------------------ detection

class TestNeutralPlateau:
    def test_finds_the_mid_grey_plateau(self):
        assert tocs2.neutral_plateau(_neutral_with_lamps()) == 128

    def test_a_proper_mask_has_no_plateau(self):
        # Mostly black with a few lamps is already correct; rescaling it would
        # invent glow on the body.
        assert tocs2.neutral_plateau(_proper_mask()) is None

    def test_a_uniform_extreme_is_not_a_plateau(self):
        # All-black and all-white are real art, not a neutral midpoint. The band
        # is 64..191 precisely so an extreme cannot be mistaken for a baseline.
        assert tocs2.neutral_plateau(np.zeros((64, 64), np.uint8)) is None
        assert tocs2.neutral_plateau(np.full((64, 64), 255, np.uint8)) is None

    def test_the_near_neighbours_of_the_plateau_count_as_the_same_value(self):
        # A real plateau is not one exact byte: mci-d4505-go has 99.57% at 128
        # plus 0.055% at 127/129, the antialiased lamp edge straddles it.
        a = _neutral_with_lamps()
        a[4:, :] = 127
        assert tocs2.neutral_plateau(a) is not None

    def test_a_plateau_covering_less_than_the_threshold_is_not_corrected(self):
        # Two populations, no gap: the four CS1 packages that carry a plateau sit
        # at 89.8-99.6%, the two that do not are at 0%. Half-and-half is neither,
        # so the detector declines rather than guessing.
        a = np.zeros((64, 64), np.uint8)
        a[:48, :] = 128          # 75%, under the 80% threshold
        a[48:52, :] = 255
        assert tocs2.neutral_plateau(a) is None


# ---------------------------------------------------------------- conversion

class TestEmissiveConversion:
    def test_no_lamp_writes_no_map(self, tmp_path):
        # An all-black _Emissive still costs a texture slot and a draw; the
        # caller is told to skip it rather than shipping a dead one.
        src = _acimap(tmp_path, np.zeros((64, 64), np.uint8))
        out = tmp_path / "Emissive.png"
        assert tocs2.emissive_from_aci(src, out, subtract_neutral=True) is None
        assert not out.exists()

    def test_the_default_is_the_unchanged_copy(self, tmp_path):
        # Legacy behaviour, byte for byte: every existing caller gets what it
        # always got, and only subtract_neutral=True changes the picture.
        src = _acimap(tmp_path, _neutral_with_lamps())
        out = tmp_path / "Emissive.png"
        rep = tocs2.emissive_from_aci(src, out)
        assert "corrected" not in rep and "plateau" not in rep
        got = np.asarray(Image.open(out).convert("RGB"))[..., 0]
        assert np.array_equal(got, _neutral_with_lamps()), "the default altered the map"
        assert rep["litFraction"] == pytest.approx(16 / (64 * 64), abs=1e-4)  # 2 rows x 8 px

    def test_the_correction_blacks_the_body_and_keeps_the_lamps(self, tmp_path):
        src = _acimap(tmp_path, _neutral_with_lamps())
        out = tmp_path / "Emissive.png"
        rep = tocs2.emissive_from_aci(src, out, subtract_neutral=True)
        assert rep["plateau"] == 128 and rep["corrected"] is True
        got = np.asarray(Image.open(out).convert("L"))
        assert int(got[10:, :].max()) == 0, "the 128 body did not become black"
        assert int(got[:2, :8].min()) == 255, "the lamp pixels were dimmed"  # 2 rows x 8
        assert int((got >= 229).sum()) == 16, "lamp pixels were lost or duplicated"

    def test_the_correction_does_not_touch_a_proper_mask(self, tmp_path):
        # A caller asking for correction on an already-correct map gets it back
        # unchanged, and the report says so — the detector is measured, not assumed.
        src = _acimap(tmp_path, _proper_mask())
        out = tmp_path / "Emissive.png"
        rep = tocs2.emissive_from_aci(src, out, subtract_neutral=True)
        assert rep["plateau"] is None and "corrected" not in rep
        got = np.asarray(Image.open(out).convert("L"))
        assert np.array_equal(got, _proper_mask()), "a correct mask was rescaled anyway"

    def test_the_output_is_greyscale(self, tmp_path):
        src = _acimap(tmp_path, _neutral_with_lamps())
        out = tmp_path / "Emissive.png"
        tocs2.emissive_from_aci(src, out, subtract_neutral=True)
        a = np.asarray(Image.open(out).convert("RGB"))
        assert np.array_equal(a[..., 0], a[..., 1]) and np.array_equal(a[..., 1], a[..., 2])

    def test_the_level_above_the_plateau_stays_almost_black(self, tmp_path):
        # 129 is one step above the neutral. After subtracting the baseline it
        # must be 2/255, not 0.5 — that is the difference between a lamp and a body.
        a = np.full((64, 64), 128, np.uint8)
        a[0, 0] = 255
        a[1, 1] = 129
        src = _acimap(tmp_path, a)
        out = tmp_path / "Emissive.png"
        tocs2.emissive_from_aci(src, out, subtract_neutral=True)
        got = np.asarray(Image.open(out).convert("L"))
        assert int(got[1, 1]) <= 3, f"129 became {int(got[1, 1])}, want near-black"
        assert int(got[0, 0]) == 255

    def test_monotonic_above_the_plateau(self, tmp_path):
        # Ordering must survive: a brighter source pixel can never come out darker.
        a = np.full((64, 16), 128, np.uint8)
        a[0, :] = [129, 140, 160, 180, 200, 220, 240, 255,
                   255, 240, 150, 150, 130, 128, 128, 255]
        src = _acimap(tmp_path, a)
        out = tmp_path / "Emissive.png"
        tocs2.emissive_from_aci(src, out, subtract_neutral=True)
        got = np.asarray(Image.open(out).convert("L"))[0][:8].tolist()
        assert got == sorted(got), f"not monotonic: {got}"
        assert got[0] < 8 and got[-1] == 255


class TestConvertTextureSet:
    def _inputs(self, tmp_path, grey):
        size = (64, 64)
        main = tmp_path / "MainTex.png"
        Image.fromarray(np.full((64, 64, 3), 120, np.uint8), "RGB").save(main)
        xys = tmp_path / "XYSMap.png"
        x = np.zeros((64, 64, 4), np.uint8)
        x[..., 0] = 128
        x[..., 1] = 128
        x[..., 2] = 100
        x[..., 3] = 255
        Image.fromarray(x, "RGBA").save(xys)
        return main, xys, _acimap(tmp_path, grey)

    def test_opt_in_by_default(self, tmp_path):
        main, xys, aci = self._inputs(tmp_path, _neutral_with_lamps())
        out = tmp_path / "out"
        rep = tocs2.convert_texture_set(main, xys, aci, out, "T")
        em = rep["maps"]["Emissive"]
        assert "corrected" not in em, "convert_texture_set corrected without being asked"
        got = np.asarray(Image.open(out / "T_Emissive.png").convert("L"))
        assert int((got == 128).sum()) > 3000, "the plateau is not in the default output"

    def test_the_flag_reaches_the_writer(self, tmp_path):
        main, xys, aci = self._inputs(tmp_path, _neutral_with_lamps())
        out = tmp_path / "out"
        rep = tocs2.convert_texture_set(main, xys, aci, out, "T",
                                        subtract_neutral_emissive=True)
        em = rep["maps"]["Emissive"]
        assert em["corrected"] is True and em["plateau"] == 128
        got = np.asarray(Image.open(out / "T_Emissive.png").convert("L"))
        assert int((got == 0).sum()) > 3000 and int((got >= 229).sum()) == 16


# ------------------------------------------------------------- the real dump

RECON = Path(__file__).resolve().parents[1] / "out/recon/mci-d4505-go/textures/ACIMap.png"


@pytest.mark.skipif(not os.path.exists(RECON), reason="CS1 recon dump not present")
class TestTheRealDump:
    def test_the_measured_plateau_is_128_over_most_of_the_atlas(self):
        from PIL import Image as I
        a = np.asarray(I.open(RECON).convert("RGBA"))[..., 2]
        assert tocs2.neutral_plateau(a) == 128
        assert float((a == 128).mean()) > 0.95, "the 99.57% measurement moved"

    def test_correcting_it_leaves_black_and_lamps(self, tmp_path):
        from PIL import Image as I
        out = tmp_path / "Emissive.png"
        rep = tocs2.emissive_from_aci(Path(RECON), out, subtract_neutral=True)
        assert rep["corrected"] is True
        got = np.asarray(I.open(out).convert("L"))
        assert float((got <= 8).mean()) > 0.99, "the body is not black after correction"
        assert 1000 <= int((got >= 229).sum()) <= 4000
        # no half-on field survives: the defect's signature is a big mass at 0.5
        assert float((np.abs(got.astype(int) - 128) <= 8).mean()) < 0.01
