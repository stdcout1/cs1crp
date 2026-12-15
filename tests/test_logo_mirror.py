"""The mask-based mirror classifier in `tools/logo_mirror.py`, pinned offline.

What this file is for
---------------------
The engine's UV repair was verified by handedness: `tests/test_uv_logo.py`
asserts `handed > 0.9` on every logo face. Handedness is a *source*, or offline,
answer -- it reads the FBX. It cannot read a screenshot of the running game, and
it cannot answer the question the operator actually asked: "is the emblem in this
picture mirrored?"

`logo_mirror` answers it from the picture, and this file pins three properties
that make that answer trustworthy:

  * A correct asset classifies UNFLIPPED from both flanks.
  * A **mirrored** asset classifies REFLECTED from both flanks, with the two
    scores exactly swapped. This is the negative control, and it is the whole
    test: a classifier that cannot fail is not a classifier. The mirrored
    bodies are the real pre-repair meshes from
    `out/lane-inspect/fbx/<name>_prerepair.fbx`, i.e. the actual defect, not a
    synthetic one.
  * A degenerate input (noise, a solid block, an empty mask) returns UNCERTAIN
    rather than a coin-flip verdict, and the CLI exit code for UNCERTAIN is
    non-zero -- so `&&` chains and CI gates treat "I don't know" as failure.

The `left`/`right` question is settled here too: the two views render *identical
pixels* for a correct asset, and that is the invariant rather than a bug. A
livery reads correctly for a viewer standing on either flank, so the logo faces
on +X and -X sample their islands with opposite handedness in world space and
project to the same image. The test asserts the views genuinely differ (eye and
screen-right flip) *before* asserting the images agree, so it cannot pass by
accident on a renderer that ignored its view argument.

Nothing here needs Cities2.exe.
"""
from __future__ import annotations

import os
import sys

import numpy as np
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools"))

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
FAMILY = ("GOMP36PH", "GOMP36PHCoach", "GOMP36PHCab", "GOMP36PHBikeCoach")


@pytest.fixture()
def mirror():
    return pytest.importorskip("logo_mirror")


@pytest.fixture()
def uvaudit_mod():
    return pytest.importorskip("uvaudit")


def asset_dir(name: str) -> str:
    return os.path.join(ROOT, "ProjectFiles", name)


def prerepair(name: str) -> str:
    """The same body with its logo UVs reflected -- the real defect, on disk."""
    return os.path.join(ROOT, "out", "lane-inspect", "fbx", f"{name}_prerepair.fbx")


# ---------------------------------------------------------------------------
# The views are distinct, so agreement between them means something


class TestViewsAreDistinct:
    def test_the_two_flanks_put_the_camera_on_opposite_sides(self, mirror):
        import preview as P
        eye_r, right_r, _ = P._basis(*P.VIEWS["right"])
        eye_l, right_l, _ = P._basis(*P.VIEWS["left"])
        assert np.allclose(eye_r, -eye_l), "the two flank eyes are not opposites"
        assert np.allclose(right_r, -right_l), "screen-right does not flip with the flank"

    def test_a_correct_asset_renders_the_same_image_from_both_flanks(self, mirror, uvaudit_mod):
        # This is the invariant, stated so a regression that stops honouring the
        # view argument (and therefore makes the cross-check vacuous) fails here.
        name = "GOMP36PHCoach"
        island = uvaudit_mod.LOGO_ISLANDS[name][0]
        r, _ = mirror.emblem_render(asset_dir(name), name, island, "right")
        left, _ = mirror.emblem_render(asset_dir(name), name, island, "left")
        assert r is not None and left is not None
        assert np.array_equal(r, left)


# ---------------------------------------------------------------------------
# Positive: the committed bodies read correctly


class TestCommittedBodiesAreUnflipped:
    @pytest.mark.parametrize("name", FAMILY)
    @pytest.mark.parametrize("view", ["right", "left"])
    def test_classifies_unflipped(self, mirror, name, view):
        r = mirror.classify_asset(asset_dir(name), name, view)
        assert r["verdict"] == "unflipped", r
        assert r["margin"] >= mirror.MIN_MARGIN
        assert r["ink"] >= mirror.MIN_INK


# ---------------------------------------------------------------------------
# Negative control: the real pre-repair meshes must flip the verdict


@pytest.mark.parametrize("member", FAMILY)
@pytest.mark.parametrize("side", (0, 1), ids=("minus90", "plus90"))
def test_native_cold_load_flanks_and_their_reflections(mirror, uvaudit_mod, member, side):
    """Actual 2048px game renders, cropped without scaling. See LOGO-ACCEPTANCE.md.

    Use the separately reviewed engine artwork, not the observed member as its
    own reference. At 47px the slit-only test quite reasonably abstains.
    """
    from PIL import Image

    with Image.open(os.path.join(ROOT, "tests", "fixtures", "go-cold-flanks.png")) as sheet:
        assert sheet.size == (244, 128)
        x, y = side * 122, FAMILY.index(member) * 32
        w, h = (122, 32) if member == FAMILY[0] else (90, 28)
        rgb = np.asarray(sheet.crop((x, y, x + w, y + h)))
    engine = FAMILY[0]
    template, _ = mirror.template_mask(
        asset_dir(engine), engine, uvaudit_mod.LOGO_ISLANDS[engine][0])
    for image, expected in ((rgb, "unflipped"), (rgb[:, ::-1], "reflected")):
        report = mirror.classify_image(image, template)
        assert report["template_verdict"] == report["verdict"] == expected
        assert report[expected] > 0.90 and not report["disagree"]


class TestNegativeControl:
    @pytest.mark.parametrize("name", FAMILY)
    @pytest.mark.parametrize("view", ["right", "left"])
    def test_prerepair_mesh_classifies_reflected(self, mirror, name, view):
        p = prerepair(name)
        if not os.path.exists(p):
            pytest.skip(f"no pre-repair fixture: {p}")
        r = mirror.classify_asset(asset_dir(name), name, view, fbx=p)
        assert r["verdict"] == "reflected", r

    @pytest.mark.parametrize("name", FAMILY)
    def test_the_negative_control_swaps_the_scores_exactly(self, mirror, name):
        # Not merely "the other verdict": the two correlations trade places, which
        # is what proves the classifier is reading the emblem's direction and not
        # some unrelated difference between the two meshes.
        p = prerepair(name)
        if not os.path.exists(p):
            pytest.skip(f"no pre-repair fixture: {p}")
        good = mirror.classify_asset(asset_dir(name), name, "right")
        bad = mirror.classify_asset(asset_dir(name), name, "right", fbx=p)
        assert good["unflipped"] == pytest.approx(bad["reflected"], abs=1e-9)
        assert good["reflected"] == pytest.approx(bad["unflipped"], abs=1e-9)

    def test_staging_actually_replaces_the_body(self, mirror):
        # The bug this pins, which the negative control itself caught: an earlier
        # version passed `fbx=` to the face selection but let `preview._load` read
        # `<asset_dir>/<name>.fbx`, so the "pre-repair" render silently re-rendered
        # the CURRENT body and every asset "passed". A control that cannot fail.
        name = "GOMP36PHCoach"
        p = prerepair(name)
        if not os.path.exists(p):
            pytest.skip(f"no pre-repair fixture: {p}")
        import uvaudit
        island = uvaudit.LOGO_ISLANDS[name][0]
        with mirror.staged_asset(asset_dir(name), name, p) as staged:
            staged_fbx = os.path.join(staged, f"{name}.fbx")
            assert os.path.exists(staged_fbx)
            assert (os.path.getsize(staged_fbx)
                    == os.path.getsize(p)), "the staged body is not the fixture"


# ---------------------------------------------------------------------------
# Template-free structural orientation -- the arm that survives an atlas flip


class TestStructuralOrientation:
    """Orientation decided from the observation alone, with no reference."""

    @pytest.mark.parametrize("name", FAMILY)
    def test_a_correct_emblem_puts_the_vertical_slot_on_the_left(self, mirror, name):
        r = mirror.classify_asset(asset_dir(name), name, "right")
        st = r["structural"]
        assert st["verdict"] == "unflipped", st
        assert st["score"] > mirror.SLIT_MARGIN, st
        assert st["left"] > 0, "the left lobe should carry the vertical slot (the G)"
        assert st["right"] > 0, "the right lobe should carry the horizontal slot (the O)"

    @pytest.mark.parametrize("name", FAMILY)
    def test_a_prerepair_mesh_swaps_both_lobes(self, mirror, name):
        p = prerepair(name)
        if not os.path.exists(p):
            pytest.skip(f"no pre-repair fixture: {p}")
        st = mirror.classify_asset(asset_dir(name), name, "right", fbx=p)["structural"]
        assert st["verdict"] == "reflected", st
        assert st["left"] < 0 and st["right"] < 0, "both lobes must swap, not just one"

    def test_lobes_do_not_segment_a_single_blob(self, mirror):
        blob = np.zeros((60, 120), dtype=bool)
        blob[10:50, 10:110] = True                  # one bar, no gap between lobes
        assert mirror.lobes(blob) is None
        assert mirror.structural(blob)["verdict"] == "uncertain"

    def test_a_featureless_lobe_is_uncertain(self, mirror):
        m = np.zeros((60, 120), dtype=bool)
        m[10:50, 5:50] = True                       # solid left lobe
        m[10:50, 70:115] = True                     # solid right lobe
        st = mirror.structural(m)
        assert st["verdict"] == "uncertain", st

    def test_slit_scores_measure_the_axis_asked_for(self, mirror):
        # A lobe with a horizontal slot scores high on horz and low on vert. The
        # slot must be wider than the 3 px centre band, which is the same
        # limitation the real emblem is nowhere near -- its slot is a fifth of the
        # lobe -- so this uses a 6 px slot rather than a hairline.
        m = np.ones((40, 40), dtype=bool)
        m[17:23, :] = False                          # horizontal slot across it
        v, h = mirror.slit_scores(m)
        assert h > 0.9 and v < 0.25, (
            f"a horizontal slot should score horz ({h:.2f}) high and vert ({v:.2f}) low")
        m2 = np.ones((40, 40), dtype=bool)
        m2[:, 17:23] = False                         # vertical slot instead
        v2, h2 = mirror.slit_scores(m2)
        assert v2 > 0.9 and h2 < 0.25, (
            f"a vertical slot should score vert ({v2:.2f}) high and horz ({h2:.2f}) low")
        assert (v, h) == pytest.approx((h2, v2)), "the two axes are not symmetric"

    def test_a_slot_narrower_than_the_band_is_missed(self, mirror):
        # The load-bearing limit, and the reason the test above uses a 6 px slot:
        # the score reads a 3 px centre band, so a hairline slot that falls inside
        # it is averaged away and scores zero. Stated as a test so nobody "fixes"
        # the band narrower without re-measuring the real emblem, whose apertures
        # are a large fraction of each lobe.
        m = np.ones((40, 40), dtype=bool)
        m[20:21, :] = False                          # 1 px, inside the 3 px band
        v, _ = mirror.slit_scores(m)
        assert v < 0.1, (
            f"a 1 px slot inside the 3 px band spans 1 of 40 rows ({v:.3f}); it must "
            f"score near zero, not be read as a slot")

    def test_a_long_slot_scores_high_because_the_score_is_a_fraction_of_extent(self, mirror):
        # The other half of the same fact: the score is the FRACTION of the lobe's
        # extent where the centre band is empty, not a boolean. A slot spanning
        # most of the lobe scores near 1; one spanning a sliver scores near 0.
        tall = np.ones((40, 40), dtype=bool)
        tall[5:35, :] = False                        # a slot across 30 of 40 rows
        v, _ = mirror.slit_scores(tall)
        assert v == pytest.approx(30 / 40, abs=0.08), v


class TestAtlasFlipRegression:
    """The false green a whole-asset mean-difference gate let through.

    Measured by the parent on run 20261214-171511: flipping ONLY the logo
    rectangle of `GOMP36PH_BaseColor.png` still exited 0 from
    `iterate.py --baseline ref --require-deployed`, because two small glyphs are
    a fraction of a percent of a full-flank render and the gate averages over the
    whole frame (worst mean 0.418 vs a 0.5 threshold).

    The atlas-template NCC test cannot see it either: flipping the atlas flips the
    template along with the observation, so the two still agree. The template-free
    structural test is the one that catches it, and these tests pin that it does
    -- and that the disagreement is reported rather than silently resolved.
    """

    @pytest.fixture()
    def flipped_atlas(self, tmp_path, monkeypatch):
        import shutil as sh
        from PIL import Image
        import uvaudit
        name = "GOMP36PH"
        src = asset_dir(name)
        dst = tmp_path / name
        dst.mkdir()
        for f in os.listdir(src):
            if f.endswith(".fbx"):
                sh.copy(os.path.join(src, f), str(dst / f))
        island = uvaudit.LOGO_ISLANDS[name][0]
        tex = np.asarray(Image.open(os.path.join(src, f"{name}_BaseColor.png")).convert("RGB"))
        h, w = tex.shape[:2]
        u0, u1, v0, v1 = island
        x0, x1 = int(u0 * w), int(u1 * w)
        y0, y1 = int((1 - v1) * h), int((1 - v0) * h)
        flipped = tex.copy()
        flipped[y0:y1, x0:x1] = tex[y0:y1, x0:x1][:, ::-1]
        Image.fromarray(flipped).save(str(dst / f"{name}_BaseColor.png"))
        return str(dst), name, island, tex, flipped

    def test_the_atlas_template_test_is_actually_blind_to_an_atlas_flip(self, mirror,
                                                                       flipped_atlas):
        # Stated plainly, because it is the reason the structural arm exists: the
        # NCC test says UNFLIPPED on a flipped atlas. If this ever stops being
        # true, the structural arm's justification should be re-examined.
        d, name, island, _, _ = flipped_atlas
        r = mirror.classify_asset(d, name, "right")
        assert r["template_verdict"] == "unflipped", (
            "the atlas-template NCC test was expected to be blind here; if it now "
            "catches the flip, update the rationale in logo_mirror's docstring")

    def test_the_structural_test_catches_the_atlas_flip(self, mirror, flipped_atlas):
        d, name, island, _, _ = flipped_atlas
        r = mirror.classify_asset(d, name, "right")
        assert r["structural"]["verdict"] == "reflected", r["structural"]
        assert r["verdict"] == "reflected"
        assert r["disagree"] is True, "the disagreement must be reported, not hidden"

    def test_a_disagreement_is_a_failing_exit_code(self, mirror, flipped_atlas):
        d, name, island, _, _ = flipped_atlas
        r = mirror.classify_asset(d, name, "right")
        assert mirror._rc(r["verdict"], r["disagree"]) != 0, (
            "an atlas flip that reads 'reflected' must not exit 0")

    def test_the_flipped_atlas_fixture_really_flips_only_the_island(self, mirror,
                                                                   flipped_atlas):
        # Guard against a fixture that flips the whole texture (which would not be
        # the defect under discussion) or flips nothing at all.
        _, _, island, tex, flipped = flipped_atlas
        changed = (tex != flipped).any(axis=2)
        h, w = tex.shape[:2]
        u0, u1, v0, v1 = island
        inside = np.zeros((h, w), dtype=bool)
        inside[int((1 - v1) * h):int((1 - v0) * h), int(u0 * w):int(u1 * w)] = True
        assert changed.any(), "the fixture changed nothing"
        assert not (changed & ~inside).any(), "the fixture changed pixels outside the island"


# ---------------------------------------------------------------------------
# The uncertain arm: refuse a verdict rather than guess


class TestUncertainArm:
    def test_random_noise_is_uncertain(self, mirror, uvaudit_mod):
        t, _ = mirror.template_mask(asset_dir("GOMP36PHCoach"), "GOMP36PHCoach",
                                    uvaudit_mod.LOGO_ISLANDS["GOMP36PHCoach"][0])
        rng = np.random.default_rng(0)
        r = mirror.classify_image(rng.integers(0, 255, (120, 300, 3)).astype(np.uint8), t)
        assert r["verdict"] == "uncertain", r

    def test_a_solid_block_is_uncertain(self, mirror, uvaudit_mod):
        t, _ = mirror.template_mask(asset_dir("GOMP36PHCoach"), "GOMP36PHCoach",
                                    uvaudit_mod.LOGO_ISLANDS["GOMP36PHCoach"][0])
        img = np.full((120, 300, 3), 200, np.uint8)
        img[35:85, 100:200] = [30, 110, 70]          # a green rectangle: no glyph
        r = mirror.classify_image(img, t)
        assert r["verdict"] == "uncertain", r

    def test_an_empty_mask_is_uncertain(self, mirror):
        r = mirror.classify(None, None)
        assert r["verdict"] == "uncertain"
        assert r["unflipped"] is None and r["reflected"] is None

    def test_a_featureless_observation_is_uncertain(self, mirror):
        r = mirror.classify(np.zeros((16, 16)), np.ones((16, 16)))
        assert r["verdict"] == "uncertain"

    def test_uncertain_exit_code_is_not_zero(self, mirror):
        # A gate must treat "I don't know" as failure; `_rc` is what the CLI returns.
        assert mirror._rc("uncertain") != 0
        assert mirror._rc("reflected") != 0
        assert mirror._rc("unflipped") == 0


# ---------------------------------------------------------------------------
# The masks themselves


class TestMasks:
    def test_green_mask_selects_the_livery_and_not_the_body(self, mirror):
        rgb = np.zeros((4, 4, 3), dtype=np.uint8)
        rgb[0, 0] = [40, 110, 60]        # green: taken
        rgb[0, 1] = [200, 200, 200]      # pale band: not green
        rgb[0, 2] = [140, 140, 140]      # grey: not green
        rgb[0, 3] = [120, 118, 119]      # near-grey: not green
        m = mirror.green_mask(rgb)
        assert m[0, 0] and not m[0, 1] and not m[0, 2] and not m[0, 3]

    def test_normalise_pads_square_instead_of_stretching(self, mirror):
        # The emblem is ~2:1. Squeezing it into a square would destroy exactly the
        # left/right difference the comparison relies on, so `normalise` tight-crops
        # to the glyph, pads to a SQUARE, and only then resamples -- the ink keeps
        # its aspect ratio instead of being stretched. Measured on the ink itself:
        # a 20x30 glyph stays 2:3 (within resampling tolerance), not 1:1.
        mask = np.zeros((40, 80), dtype=bool)
        mask[10:30, 5:35] = True                      # a 20-row x 30-col block
        n = mirror.normalise(mask)
        assert n is not None and n.shape == (mirror.GRID, mirror.GRID)
        rows = np.nonzero((n > 0.5).any(axis=1))[0]
        cols = np.nonzero((n > 0.5).any(axis=0))[0]
        aspect = len(rows) / len(cols)
        assert aspect == pytest.approx(20 / 30, abs=0.06), (
            f"ink aspect {aspect:.3f} was stretched; expected ~{20 / 30:.3f}")

    def test_an_asymmetric_glyph_survives_normalisation(self, mirror):
        # The classifier can only orient a glyph that is asymmetric under
        # reflection. This pins that a normalised *glyph* is, so a future change
        # that symmetrises the mask (e.g. by centring on the centroid) fails here
        # rather than turning every verdict into UNCERTAIN in the field.
        mask = np.zeros((40, 80), dtype=bool)
        mask[10:30, 10:20] = True                     # a stem
        mask[10:15, 10:40] = True                     # a top arm, right only
        n = mirror.normalise(mask)
        assert n is not None
        self_corr = mirror.ncc(n, n[:, ::-1].copy())
        assert self_corr < 0.9, f"the glyph is (nearly) reflection-symmetric: {self_corr:.3f}"

    def test_no_light_band_returns_none_not_a_guess(self, mirror):
        night = np.full((40, 60, 3), 12, dtype=np.uint8)
        night[5:10, 5:20] = [20, 60, 34]
        assert mirror.light_band_mask(night) is None
        # ... and the glyph mask still works unscoped, so a tight crop is usable.
        assert mirror.glyph_mask(night) is not None
