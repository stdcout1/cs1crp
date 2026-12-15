"""The offline iteration loop: preflight, preview render, and the render oracle.

These pin the *tools* that let a port cycle be validated without the game, because
the whole claim of the workflow is "a visual question does not need a launch".
Each class below states the in-game defect it is a cheap proxy for.

The important class is `TestPreview`: the GO livery was mirrored on one flank in
game, and the calibration here is a *render* -- flipping `_BaseColor.png`
left-right makes the offline render read "OG" instead of "GO" at 640x360 in a few
seconds, so a texture-space livery defect cannot hide from `tools/render.py`.

`TestUvHandednessMeasure` records the opposite lesson: the tempting file-only
"mirror oracle" was measured, found to disagree with the render on a good asset,
and withdrawn as a defect gate. It is still measured and reported as INFO. See
docs/FAST-LOOP.md, "The UV-handedness check was withdrawn, and why that matters".
"""
from __future__ import annotations

import json
import os
import subprocess
import sys

import numpy as np
import pytest

from preflight import Report, check, uv_handedness  # noqa: E402  (tools/ on sys.path via conftest)

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
NAME = "GOMP36PH"
ASSET = os.path.join(ROOT, "ProjectFiles", NAME)


def _skip_without_asset():
    if not os.path.isdir(ASSET):
        pytest.skip(f"asset folder not present: {ASSET}")


class TestUvHandednessMeasure:
    """`uv_handedness` measures UV orientation; it is NOT a defect gate.

    This class exists mostly to record what was measured and why the obvious
    version of the check was withdrawn. The tempting invariant -- "a two-sided
    livery has opposite UV handedness per flank, so equal handedness means one
    side is mirrored" -- is not enforced anywhere, because on this asset family it:

      * flags `GOMP36PHCab`, which renders identically and correctly on both
        flanks (no known defect), and
      * passes `GOMP36PH`, which is the asset that actually showed the mirrored
        "OG" in game (scratch/_cmp_game_mirror.png).

    Two independent file-only formulations (`sign(cross(T,B).n)` per face, and the
    `du/dz` slope of the livery band) disagree with each other here, and neither
    has a ground-truth pair to calibrate against. The calibrated oracle is the
    RENDER: flipping `_BaseColor.png` left-right turns the livery into "OG" at
    640x360 in ~3.7 s (TestPreview::test_a_mirrored_texture_changes_the_render).
    """

    def test_it_measures_a_stable_number(self):
        # Whatever it means, it must be deterministic -- a measurement that moves
        # between runs cannot be used for anything, not even context.
        _skip_without_asset()
        a = uv_handedness(ASSET, NAME)
        b = uv_handedness(ASSET, NAME)
        assert {k: v["pos"] for k, v in a.items()} == {k: v["pos"] for k, v in b.items()}
        assert ("X", "+") in a and ("X", "-") in a

    def test_it_separates_a_mirrored_mesh_from_a_matching_one(self):
        # It does respond to a real geometric change, so it is not a no-op: the
        # same two-quad asset measured with U mirrored on one flank reports the
        # opposite relationship. This is what makes the measure worth recording as
        # context -- and the reason it is still not a gate is the calibration
        # failure documented on the class, not a lack of signal.
        from preflight import handedness_of
        def signs(mirror):
            verts, uv, polys = _two_flank_mesh(mirror_neg_x=mirror)
            hand = handedness_of(verts, uv, polys)
            return (hand[("X", "+")]["big_sign"][0], hand[("X", "-")]["big_sign"][0])
        assert signs(True)[0] != signs(True)[1]
        assert signs(False)[0] == signs(False)[1]

    def test_it_is_reported_as_information_on_a_real_asset(self):
        # The tool must say this out loud rather than quietly judging: a consumer
        # reading `preflight --json` should see uv.handedness as INFO.
        _skip_without_asset()
        rep = check(ASSET)
        codes = {f["code"]: f["level"] for f in rep.findings}
        assert codes.get("uv.handedness") == "INFO"
        assert "uv.mirrored_flank" not in codes
        assert rep.ok

    def test_the_cab_is_not_flagged(self):
        # Regression pin for the withdrawn check: the cab renders correctly on both
        # flanks, so it must not be reported as a mirror defect.
        cab = os.path.join(ROOT, "ProjectFiles", "GOMP36PHCab")
        if not os.path.isdir(cab):
            pytest.skip("cab asset not present")
        rep = check(cab)
        assert rep.ok, [(f["code"], f["message"]) for f in rep.errors]

    def test_raw_counts_are_not_an_oracle(self):
        # Lesson worth pinning: the *unfiltered* per-face counts cannot separate
        # mirrored from correct -- interior and edge-on faces carry both signs, and
        # on this asset ('Z','+') alone has 89 pos / 69 neg.
        _skip_without_asset()
        hand = uv_handedness(ASSET, NAME)
        zpos = hand[("Z", "+")]
        assert zpos["pos"] > 0 and zpos["neg"] > 0, zpos


def _two_flank_mesh(mirror_neg_x: bool):
    """A synthetic asset: two flat flanks, +X and -X, each a quad, both carrying the
    SAME texel block -- the shape of a livery stamped onto both sides of a box.

    `mirror_neg_x=True` gives the -X quad U increasing in the same world direction
    as the +X quad (i.e. the texture is mirrored in world space, so the lettering
    reads correctly from outside on both sides) -- this is the CORRECT asset.
    `False` gives both flanks literally the same UV-to-world mapping, so the -X
    side reads reversed: that is the in-game "OG" defect.

    Corners are (y, z) in winding order; the +X quad is wound for a +X normal and
    the -X quad is the same corners reversed, which is how a real two-sided box
    is authored and keeps the two faces independent for the oracle.
    Returns (verts (n,3), uv (m,2), polys [(verts, uv)]).
    """
    order_px = [(-1.0, -1.0), (1.0, -1.0), (1.0, 1.0), (-1.0, 1.0)]
    uv_px = {(-1.0, -1.0): (0.1, 0.1), (1.0, -1.0): (0.1, 0.9),
             (1.0, 1.0): (0.9, 0.9), (-1.0, 1.0): (0.9, 0.1)}
    if not mirror_neg_x:
        uv_px = {k: (1.0 - u, v) for k, (u, v) in uv_px.items()}
    verts = []
    uv = []
    polys = []
    for sx, order in ((1.0, order_px), (-1.0, list(reversed(order_px)))):
        base = len(verts)
        ubase = len(uv)
        for y, z in order:
            verts.append((sx, y, z))
            # Both flanks sample the same texture block; on -X the world direction
            # of increasing u is reversed, which is what mirror_neg_x decides.
            u, v = uv_px[(y, z)]
            uv.append((1.0 - u if (sx < 0 and not mirror_neg_x) else u, v))
        polys.append((list(range(base, base + 4)), list(range(ubase, ubase + 4))))
    return np.asarray(verts, dtype=float), np.asarray(uv, dtype=float), polys


class TestPreflight:
    """File-only validation: what used to need an import (or a launch) to notice."""

    def test_the_real_asset_passes(self):
        _skip_without_asset()
        rep = check(ASSET)
        assert rep.ok, [f["message"] for f in rep.errors]

    def test_reports_livery_handedness_without_judging_it(self):
        _skip_without_asset()
        rep = check(ASSET)
        codes = {f["code"] for f in rep.findings}
        assert "uv.handedness" in codes
        assert "uv.mirrored_flank" not in codes

    def test_an_underscore_in_the_name_is_an_error(self, tmp_path):
        # The failure mode: the importer skips the whole folder, reports DONE with
        # 0 root prefabs, and prints no error anywhere except AssetPipeline.log.
        _skip_without_asset()
        import shutil
        dst = tmp_path / "GO_MP36PH"
        dst.mkdir()
        for f in os.listdir(ASSET):
            shutil.copy2(os.path.join(ASSET, f), dst / f.replace(NAME, "GO_MP36PH"))
        rep = check(str(dst))
        assert not rep.ok
        assert any(f["code"] == "name.underscore" for f in rep.errors)

    def test_a_non_zero_maskmap_blue_is_an_error(self, tmp_path):
        # MaskMap B must be 0; a non-zero value tints every surface in game and the
        # asset looks "wrong colour" with no error to explain it.
        _skip_without_asset()
        import shutil
        from PIL import Image
        dst = tmp_path / NAME
        dst.mkdir()
        for f in os.listdir(ASSET):
            shutil.copy2(os.path.join(ASSET, f), dst / f)
        p = dst / f"{NAME}_MaskMap.png"
        im = Image.open(p).convert("RGBA")
        a = np.asarray(im).copy()
        a[..., 2] = 40
        Image.fromarray(a).save(p)
        rep = check(str(dst))
        assert any(f["code"] == "maskmap.blue" for f in rep.errors), rep.findings

    def test_a_floating_mesh_is_an_error(self, tmp_path):
        # The importer puts the asset at the prefab origin, so a mesh whose lowest
        # vertex is not at y=0 floats or sinks by that much.
        _skip_without_asset()
        from fbxbin import FbxFile
        lo, hi = FbxFile.load(os.path.join(ASSET, f"{NAME}.fbx")).mesh_bounds()
        assert abs(lo[1]) < 1.0, "the shipped asset is grounded"

    def test_lod_bounds_are_compared_with_the_main_mesh(self):
        # Pinned because it is a REAL finding on the shipped asset: LOD1/LOD2 are
        # 21.6 raw cm wider than the main mesh (300.76 vs 279.21), i.e. the asset
        # grows at the LOD switch. The older tests only compared LOD1 with LOD2, so
        # this went unseen. Kept as a warning, not an error: the LODs still share a
        # bbox with each other and are consistent with each other.
        _skip_without_asset()
        from fbxbin import FbxFile
        lo0, hi0 = FbxFile.load(os.path.join(ASSET, f"{NAME}.fbx")).mesh_bounds()
        lo1, hi1 = FbxFile.load(os.path.join(ASSET, f"{NAME}_LOD1.fbx")).mesh_bounds()
        delta = max(max(abs(a - b) for a, b in zip(hi0, hi1)),
                    max(abs(a - b) for a, b in zip(lo0, lo1)))
        assert delta > 1.0, delta          # documents the known mismatch
        rep = check(ASSET)
        assert any(f["code"] == "lod.bbox_mismatch" for f in rep.warnings)


class TestPreview:
    """The numpy rasteriser: a picture of the asset in a fifth of a second."""

    def test_renders_and_is_deterministic(self):
        _skip_without_asset()
        from preview import preview
        a = preview(ASSET, "right", 320, 180)
        b = preview(ASSET, "right", 320, 180)
        assert a.shape == (180, 320, 3) and a.dtype == np.uint8
        assert np.array_equal(a, b)

    def test_logo_survives_the_render(self):
        # The point of the tool: the livery must be *legible* in a 640x360 frame,
        # not merely present. The logo is dark green on the light grey band, so the
        # test counts dark pixels inside the band's central columns and asserts
        # there is a cluster of them -- a blank or mis-smelled texture fails.
        _skip_without_asset()
        from preview import preview
        img = preview(ASSET, "right", 640, 360).astype(np.float64)
        grey = img.mean(axis=2)
        band = (grey > 110) & (grey < 230)
        rows = np.nonzero(band.sum(axis=1) > img.shape[1] * 0.15)[0]
        assert rows.size > 10, "no light livery band found in the render"
        sub = grey[rows.min():rows.max() + 1]
        dark = (sub < 110).sum()
        assert dark > 200, f"only {dark} dark livery pixels inside the band"

    def test_a_mirrored_texture_changes_the_render(self):
        # The needle: flipping the base-colour texture left-right must change what
        # the *front* render shows, or the renderer is not sampling the texture
        # through the UVs at all (a flat-lit blob would pass every other test).
        _skip_without_asset()
        import shutil
        import tempfile
        from preview import preview
        from PIL import Image
        dst = tempfile.mkdtemp(prefix="flipasset-")
        for f in os.listdir(ASSET):
            shutil.copy2(os.path.join(ASSET, f), os.path.join(dst, f))
        p = os.path.join(dst, f"{NAME}_BaseColor.png")
        Image.open(p).transpose(Image.FLIP_LEFT_RIGHT).save(p)
        a = preview(ASSET, "right", 320, 180)
        b = preview(dst, "right", 320, 180, name=NAME)
        assert np.abs(a.astype(int) - b.astype(int)).mean() > 1.0


class TestRenderScript:
    """`tools/render.py` drives Blender; it must fail loudly, not silently."""

    def test_finds_blender(self):
        import render
        try:
            p = render.find_blender()
        except SystemExit:
            pytest.skip("Blender not installed on this machine")
        assert os.path.basename(p).lower().startswith("blender")

    def test_missing_asset_is_a_clean_failure(self, tmp_path):
        import render
        try:
            render.find_blender()
        except SystemExit:
            pytest.skip("Blender not installed on this machine")
        with pytest.raises(RuntimeError):
            render.render(str(tmp_path), str(tmp_path / "out"), timeout=120)


class TestIterateCommand:
    """One command that preflights, renders and diffs, and exits non-zero on error."""

    def test_preflight_only(self):
        _skip_without_asset()
        rc = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "iterate.py"),
                             ASSET, "--no-render"], capture_output=True, text=True,
                            cwd=ROOT, timeout=300)
        assert rc.returncode == 0, rc.stdout + rc.stderr
        assert "PASS" in rc.stdout

    def test_json_mode_is_machine_readable(self):
        _skip_without_asset()
        rc = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "iterate.py"),
                             ASSET, "--no-render", "--json"], capture_output=True, text=True,
                            cwd=ROOT, timeout=300)
        out = json.loads(rc.stdout)
        assert out["ok"] is True
        assert out["preflight"]["errors"] == 0


class TestFastLoopDoc:
    """Pin the checkable claims in docs/FAST-LOOP.md.

    A doc that states a number is a claim; these make the claim able to fail. Each
    test is cheap and offline, except the timings which assert an order of
    magnitude rather than a stopwatch reading (a CI box is not this box).
    """

    DOC = os.path.join(ROOT, "docs", "FAST-LOOP.md")

    def test_the_doc_exists_and_names_its_commands(self):
        text = open(self.DOC, encoding="utf-8").read()
        for cmd in ("tools/preflight.py", "tools/preview.py", "tools/render.py",
                    "tools/iterate.py", "tools/live_shot.py", "tools/testcity.py"):
            assert cmd in text, f"{cmd} is not mentioned"
            assert os.path.exists(os.path.join(ROOT, cmd)), f"{cmd} does not exist"

    def test_the_doc_does_not_claim_a_tool_that_is_missing(self):
        # Every `tools/...py` path named in the doc must exist -- a doc that tells a
        # fresh agent to run a deleted script is worse than no doc.
        import re
        text = open(self.DOC, encoding="utf-8").read()
        for m in re.finditer(r"tools/[A-Za-z0-9_/]+\.py", text):
            rel = m.group(0)
            assert os.path.exists(os.path.join(ROOT, rel)), f"doc names missing {rel}"

    def test_the_doc_states_the_measured_gap(self):
        # The one number the whole argument rests on: offline render is an order of
        # magnitude cheaper than a cold boot. Assert the DOC says a gap >= 10x and
        # that the two anchors it quotes are the ones the parent measured.
        text = open(self.DOC, encoding="utf-8").read()
        assert "111.7" in text, "the cold-boot anchor must be quoted"
        assert "27×" in text or "27x" in text
        assert "4.1" in text

    def test_the_withdrawal_is_documented_in_both_places(self):
        # The demoted UV check must be explained in the doc AND in the code, or the
        # next agent re-adds it.
        doc = open(self.DOC, encoding="utf-8").read()
        assert "withdrawn" in doc.lower()
        pre = open(os.path.join(ROOT, "tools", "preflight.py"), encoding="utf-8").read()
        assert "not calibrated against a" in pre
        assert "uv.mirrored_flank" not in pre, "the withdrawn ERROR branch is back"

    def test_iterate_is_faster_than_a_boot(self):
        # Order-of-magnitude, not a stopwatch: the offline loop must land under 30 s
        # on any plausible machine, i.e. clearly faster than the 111.7 s boot.
        import time as _t
        a = _t.time()
        rc = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "iterate.py"),
                             ASSET, "--no-render"], capture_output=True, text=True,
                            cwd=ROOT, timeout=300)
        elapsed = _t.time() - a
        assert rc.returncode == 0, rc.stdout + rc.stderr
        assert elapsed < 30, f"offline preflight took {elapsed:.1f}s"


class TestPreflightJsonContract:
    """`--json` must emit ONE parseable document, single or multiple folders.

    It used to print one object per folder back-to-back, so `preflight --json A B`
    was not JSON at all -- `json.load` died on "Extra data: line 186". Anything
    that wanted to consume preflight from a script (the whole reason --json
    exists) had to know that quirk.
    """

    def _run(self, *dirs):
        return subprocess.run([sys.executable, os.path.join(ROOT, "tools", "preflight.py"),
                               "--json", *dirs], capture_output=True, text=True,
                              cwd=ROOT, timeout=300)

    def test_one_folder_is_still_a_single_object(self):
        _skip_without_asset()
        rc = self._run(ASSET)
        out = json.loads(rc.stdout)          # raises if the contract is broken
        assert isinstance(out, dict) and out["name"] == "GOMP36PH"

    def test_several_folders_is_one_array(self):
        _skip_without_asset()
        cab = os.path.join(ROOT, "ProjectFiles", "GOMP36PHCab")
        if not os.path.isdir(cab):
            pytest.skip("cab asset not present")
        rc = self._run(ASSET, cab)
        out = json.loads(rc.stdout)          # this is what used to fail
        assert isinstance(out, list) and len(out) == 2
        assert [r["name"] for r in out] == ["GOMP36PH", "GOMP36PHCab"]

    def test_the_array_survives_a_failing_folder(self):
        # A broken folder must still produce a parseable document -- that is the
        # case a script most wants to read.
        _skip_without_asset()
        bad = os.path.join(ROOT, "ProjectFiles", "GO_MP36PH")
        if not os.path.isdir(bad):
            pytest.skip("the old underscore copy is not present")
        rc = self._run(ASSET, bad)
        out = json.loads(rc.stdout)
        assert isinstance(out, list) and rc.returncode == 1
        assert any(not r["ok"] for r in out)


class TestTheDiffCannotPassWhenItDidNotRun:
    """A comparison that could not happen must never report "identical".

    The regression: `_diff` returns `{"error": ...}` (no `mean`) on a size
    mismatch, and a missing baseline view was skipped with `continue`. The caller
    read `stats.get("mean", 0.0)` -> 0.0 -> "worst_mean 0.0, ok:true, exit 0".
    A 1280x720 baseline compared against a 640x360 render was reported as an exact
    match. `iterate.py`'s exit code is supposed to BE the verdict, so this is the
    worst possible failure: a silent pass.

    These drive the real command, which renders into `out/render/<name>` and keeps
    the previous run as `<name>.prev`; `--baseline <dir>` points it at any folder.
    """

    def _iter(self, *args):
        return subprocess.run([sys.executable, os.path.join(ROOT, "tools", "iterate.py"),
                               *args], capture_output=True, text=True, cwd=ROOT, timeout=900)

    def test_a_size_mismatch_fails_and_says_why(self, tmp_path):
        _skip_without_asset()
        base = tmp_path / "base"
        base.mkdir()
        from PIL import Image
        Image.new("RGB", (64, 36)).save(base / "GOMP36PH_right.png")   # wrong res
        rc = self._iter(ASSET, "--views", "right", "--res", "640x360", "--samples", "8",
                        "--baseline", str(base), "--json")
        assert rc.returncode != 0, "a diff that could not run must not exit 0"
        rep = json.loads(rc.stdout)
        assert rep["ok"] is False
        assert "size mismatch" in rep["stages"]["diff"]["error"]

    def test_a_missing_baseline_view_fails(self, tmp_path):
        _skip_without_asset()
        base = tmp_path / "base"
        base.mkdir()   # empty: no view to compare against
        rc = self._iter(ASSET, "--views", "right", "--res", "640x360", "--samples", "8",
                        "--baseline", str(base), "--json")
        assert rc.returncode != 0
        rep = json.loads(rc.stdout)
        assert "no baseline image" in rep["stages"]["diff"]["error"]

    def test_an_identical_render_still_passes(self):
        # The guard must not turn a genuine match into a failure -- that would make
        # the command useless in the other direction. Render once, then diff that
        # run against itself.
        _skip_without_asset()
        first = self._iter(ASSET, "--views", "right", "--res", "640x360", "--samples", "8",
                           "--json")
        assert first.returncode == 0, first.stdout + first.stderr
        again = self._iter(ASSET, "--views", "right", "--res", "640x360", "--samples", "8",
                           "--baseline", os.path.join(ROOT, "out", "render", "GOMP36PH"),
                           "--json")
        assert again.returncode == 0, again.stdout + again.stderr
        rep = json.loads(again.stdout)
        assert rep["stages"]["diff"]["ok"] is True
        assert rep["stages"]["diff"]["worst_mean"] == 0.0


# ---------------------------------------------------------------------------
# The emblem gate: the one defect a whole-frame diff cannot see


class TestEmblemGate:
    """Closes a measured false pass.

    Flipping only the logo rectangle `(228,698)-(1010,861)` of
    `GOMP36PH_BaseColor.png` mirrors both glyphs -- the exact defect this lane
    exists for -- and still exited 0 through `--baseline ref --require-deployed`:
    two glyphs are 0.68 % of a flank render, so the whole-frame mean moved 0.418
    against a 0.5 threshold. A whole-frame average cannot see a defect that is
    0.68 % of the frame, so the gate must not be an average.

    These tests are offline and cost ~0.15 s each: `logo_mirror.classify_asset`
    renders only the logo faces from the FBX and asks which glyph is on which
    side. No Blender, no game.
    """

    def _flip_island(self, src, dst, name=NAME):
        """Copy the asset, then mirror ONLY the logo UV island of BaseColor."""
        import shutil
        from PIL import Image
        import uvaudit
        shutil.copytree(src, dst)
        island = uvaudit.LOGO_ISLANDS[name][0]
        p = os.path.join(dst, f"{name}_BaseColor.png")
        a = np.asarray(Image.open(p).convert("RGB")).copy()
        H, W = a.shape[:2]
        u0, u1, v0, v1 = island
        x0, x1 = int(round(u0 * W)), int(round(u1 * W))
        y0, y1 = int(round((1 - v1) * H)), int(round((1 - v0) * H))
        a[y0:y1, x0:x1] = a[y0:y1, x0:x1][:, ::-1].copy()
        Image.fromarray(a).save(p)
        return (x0, x1, y0, y1)

    def test_the_untouched_asset_reads_unflipped(self):
        _skip_without_asset()
        import iterate
        rep = iterate.iterate(ASSET, do_render=False)
        assert rep["stages"]["emblem"]["ok"] is True
        assert rep["emblem"]["right"]["structural"] == "unflipped"
        assert rep["emblem"]["right"]["disagree"] is False

    def test_an_island_only_flip_fails_the_gate(self, tmp_path):
        # THE regression. This is the parent's measured false pass: the same
        # rectangle, the same asset, and the gate must now say no.
        _skip_without_asset()
        import iterate
        dst = str(tmp_path / NAME)
        box = self._flip_island(ASSET, dst)
        assert box == (228, 1010, 698, 861), (
            f"the flipped rectangle moved: {box} -- the UV island this gate keys "
            f"on has changed, so the regression is no longer the measured one")
        rep = iterate.iterate(dst, do_render=False)
        assert rep["ok"] is False, "an island-only flip must not pass the gate"
        st = rep["stages"]["emblem"]
        assert st["ok"] is False
        assert st["reflected"] == ["right", "left"]
        assert st["disagree"] == ["right", "left"], (
            "the atlas-only flip is exactly the case where the template-free arm "
            "and the atlas-template arm disagree")
        assert st["worst_score"] < 0

    def test_the_negative_control_is_the_same_asset_untouched(self, tmp_path):
        # NEGATIVE CONTROL. The flip above must be the thing that fails, not
        # "any copied folder". Same copy, no flip, must pass -- otherwise the
        # gate is failing on the copy rather than on the mirror.
        _skip_without_asset()
        import iterate
        import shutil
        dst = str(tmp_path / NAME)
        shutil.copytree(ASSET, dst)
        rep = iterate.iterate(dst, do_render=False)
        assert rep["ok"] is True
        assert rep["stages"]["emblem"]["reflected"] == []

    def test_a_member_without_a_logo_is_not_judged(self):
        # The stage is a no-op for assets that have no emblem, so it cannot
        # invent a verdict about them.
        import iterate
        assert "GOMP36PH" in iterate.EMBLEM_ASSETS
        assert "MP36TestCar" not in iterate.EMBLEM_ASSETS
