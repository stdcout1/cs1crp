"""The TTC T1 subway port: CS1 workshop 1099852581 -> CS2 `TTCT1Subway` + `TTCT1SubwayCar`.

Offline only: everything here reads the files in `ProjectFiles/` and the state in
`ports/`, and none of it needs Blender, a renderer, or the game.

The defect this file exists for: the T1 dump carries a whole-atlas u reversal.
All 2377 triangles of `Object001.obj` report `handedness = -1` from `uvaudit`,
which renders the red car number "5151" back-to-front as "1515" on BOTH flanks --
and every positional check passes, because no vertex was ever wrong. The MP36PH
dump from the same dumper reads a healthy 755/628 mix, so the reversal is a
property of this package, not of the pipeline.

`uvaudit.repair` is the wrong instrument for it: that repair reflects each face
about its own uv box, and this banner is a strip of one- and two-face tiles, so
per-rect repair would mirror every tile in place and leave the tile ORDER
reversed. Instead tools/blender/rig_train.py reflects only the two full-width
logo_bands. These tests read the shipped FBX and also check the wheels, so
a missing band repair and the rejected whole-atlas flip both fail.
"""
from __future__ import annotations

import json
import os
import re

import pytest

import uvaudit
from fbxbin import FbxFile

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
ENGINE = "TTCT1Subway"
CAR = "TTCT1SubwayCar"
ASSETS = (ENGINE, CAR)

#: Measured from the dump, not assumed: the two full-width livery rows that carry
#: the red car number "5151" and the door arrow. Recorded per asset in
#: `ports/<Name>.rig.json` as `logo_bands`.
BANNERS = [(0.0, 1.0, 0.0020, 0.1110), (0.0, 1.0, 0.1138, 0.2244)]

#: Atlas rect of a wheel face. The wheels read correctly at source and must keep
#: their source UVs: a band-scoped repair touches 1335 slots and this asserts
#: that not one of them is a wheel. (The earlier whole-atlas `u' = 1 - u` failed
#: exactly here -- it remaps a narrow island to different atlas art, so the
#: wheels came out as door panels.)
WHEEL_ART = (0.80, 0.94, 0.59, 0.71)

#: Triangles in the shipped main mesh. The shell is 3834 verts / 2653 tris; the
#: uvaudit count is lower because degenerate (zero-UV-determinant) triangles have
#: no handedness to report and are skipped rather than counted as failures.
SHELL_TRIS = 2377


def _folder(name):
    return os.path.join(ROOT, "ProjectFiles", name)


def _state(name):
    path = os.path.join(ROOT, "ports", f"{name}.state.json")
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def _rig(name):
    path = os.path.join(ROOT, "ports", f"{name}.rig.json")
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def _corners(name, filename):
    return FbxFile.load(os.path.join(_folder(name), filename)).corner_arrays()


def _basecolor(name):
    import numpy as np
    from PIL import Image
    path = os.path.join(_folder(name), f"{name}_BaseColor.png")
    return np.asarray(Image.open(path).convert("RGB"), dtype=np.float64)


def _luminance(tex, uv):
    h, w, _ = tex.shape
    row = min(h - 1, max(0, int((1.0 - uv[1]) * h)))   # FBX v is bottom-up
    col = min(w - 1, max(0, int(uv[0] * w)))
    px = tex[row, col]
    return 0.2126 * px[0] + 0.7152 * px[1] + 0.0722 * px[2]


class TestAssetFolder:
    def test_name_shape_has_no_underscore(self):
        # AssetUtils.ParseName splits on '_'; an underscore in the ROOT name turns
        # the tail into a suffix and the import silently produces no prefab.
        for name in ASSETS:
            assert "_" not in name
            assert re.fullmatch(r"[A-Za-z0-9]+", name)

    @pytest.mark.parametrize("name", ASSETS)
    def test_every_file_parses_as_this_asset(self, name):
        folder = _folder(name)
        if not os.path.isdir(folder):
            pytest.skip(f"asset folder not present: {folder}")
        for f in os.listdir(folder):
            if f == "settings.json":
                continue
            assert os.path.splitext(f)[0].split("_")[0] == name, \
                f"{f} does not start with {name}_"

    @pytest.mark.parametrize("name", ASSETS)
    def test_texture_set_is_complete_and_shared_by_the_lod(self, name):
        folder = _folder(name)
        if not os.path.isdir(folder):
            pytest.skip(f"asset folder not present: {folder}")
        for slot in ("BaseColor", "Normal", "MaskMap", "ControlMask"):
            assert os.path.exists(os.path.join(folder, f"{name}_{slot}.png")), slot
        with open(os.path.join(folder, "settings.json"), encoding="utf-8") as fh:
            shared = json.load(fh)["sharedAssets"]
        for slot in ("BaseColor", "Normal", "MaskMap", "ControlMask"):
            assert shared[f"{name}_LOD1_{slot}.png"] == f"{name}_{slot}.png"


class TestLiveryIsNotMirrored:
    """The shipped FBX must not carry the source's whole-atlas u reversal."""

    @pytest.mark.parametrize("name", ASSETS)
    def test_every_banner_triangle_reads_correctly(self, name):
        """Scope: the livery band only, NOT the whole mesh.

        An earlier attempt reflected u across the whole atlas. It fixed the
        numbers and ruined everything else, because on a narrow island
        `u' = 1 - u` is a REMAP to different artwork rather than an in-place
        reflection -- the wheels rendered as door panels and the end panels
        gained a mirrored door and a double arch. The parent rejected it. So the
        shipped mesh is asserted correct on the band, and only on the band.
        """
        folder = _folder(name)
        if not os.path.isdir(folder):
            pytest.skip(f"asset folder not present: {folder}")
        c = _corners(name, f"{name}.fbx")
        a = uvaudit.audit(c["verts"], c["uvs"], c["tris"], c["normals"], BANNERS)
        graded = [d for d in a["logo"] if d["handed"] is not None]
        assert len(graded) == 445, (
            f"{name}: {len(graded)} banner triangles, expected 445 -- the rects went stale")
        wrong = [d for d in graded if d["handed"] < 0]
        assert not wrong, (
            f"{name}: {len(wrong)} of {len(graded)} banner triangles still sample the "
            f"atlas mirrored, so the car number renders back-to-front")

    @pytest.mark.parametrize("name", ASSETS)
    def test_the_wheels_still_sample_dark_tyre_art(self, name):
        """The control for the test above: a band repair must leave the wheels alone.

        Samples the BaseColor atlas at every wheel UV and asserts the tyre is
        dark. This is the check the parent asked for ("verify wheels dark") and
        it is the one that catches the rejected whole-atlas flip: that move sends
        a narrow island to different artwork, so the wheels came out as door
        panels -- measured mean luminance 134.1 instead of the 69.9 a tyre reads
        at source. The threshold sits between the two.
        """
        folder = _folder(name)
        if not os.path.isdir(folder):
            pytest.skip(f"asset folder not present: {folder}")
        c = _corners(name, f"{name}.fbx")
        tex = _basecolor(name)
        u0, u1, v0, v1 = WHEEL_ART
        faces = [f for f in uvaudit.triangles(c["verts"], c["uvs"], c["tris"], c["normals"])
                 if all(u0 <= c["uvs"][s][0] <= u1 and v0 <= c["uvs"][s][1] <= v1
                        for s in c["tris"][f.index])]
        assert len(faces) >= 80, (
            f"{name}: only {len(faces)} faces sample the wheel rect {WHEEL_ART}")
        lum = [_luminance(tex, c["uvs"][s]) for f in faces for s in c["tris"][f.index]]
        mean = sum(lum) / len(lum)
        assert mean < 100, (
            f"{name}: the wheels sample a mean luminance of {mean:.1f}, which is body "
            f"art, not a tyre (source reads 69.9, the rejected whole-atlas flip 134.1)")

    @pytest.mark.parametrize("name", ASSETS)
    def test_banner_glyphs_read_the_right_way_round(self, name):
        """The red car number sits on the two banner rows; both must read correctly.

        Checked via the island rule rather than by eye: on the +X flank screen-right
        is -Z, so du/dz must be negative there and positive on -X. Before the fix
        both flanks had the wrong sign, which is what the parent saw as mirrored red
        glyphs in `scratch/t1/r3/numB.png`.
        """
        folder = _folder(name)
        if not os.path.isdir(folder):
            pytest.skip(f"asset folder not present: {folder}")
        c = _corners(name, f"{name}.fbx")
        faces = uvaudit.logo_faces(c["verts"], c["uvs"], c["tris"], c["normals"], BANNERS)
        assert faces, f"{name}: no faces sample the banner rows -- the rects went stale"
        flanks = [f for f in faces if abs(f.n[0]) > 0.7]
        assert len(flanks) > 200, (
            f"{name}: only {len(flanks)} flank faces on the banners, expected the two "
            f"numbers and the door arrows on both sides")
        graded = 0
        for f in flanks:
            # handedness is the invariant: +1 means the texture reads unmirrored to
            # a viewer outside the surface. A degenerate face (zero UV determinant)
            # has no handedness to state -- 2653 tris minus 2377 graded is that set
            # -- so it is skipped, not treated as a failure.
            h = f.handedness()
            if h is None:
                continue
            graded += 1
            assert h > 0.9, (
                f"{name} face {f.index}: handedness {h} -- the banner samples its "
                f"atlas island mirrored")
            # du/dz states the same fact for a flank face, and is the number that
            # identifies the bug in a diff. Skipped where u does not run along the
            # body (a vertical edge tile legitimately has du/dz == 0).
            du = f.du_along(2)
            if abs(du) < 1.0:
                continue
            want = -1 if f.n[0] > 0 else +1
            assert (du > 0) == (want > 0), (
                f"{name} face {f.index} (normal.x {f.n[0]:+.2f}): du/dz {du:+.1f} has "
                f"the sign that renders the car number mirrored")
        # The loop must have graded something, or it would pass by finding nothing.
        assert graded > 200, f"{name}: only {graded} banner faces had a UV basis"

    @pytest.mark.parametrize("name", ASSETS)
    def test_per_island_repair_is_a_no_op_on_the_shipped_fbx(self, name):
        """`uvaudit.repair` must find nothing left to do.

        A non-zero result means someone tried to fix this defect with the per-rect
        repair: it would mirror every 1-2 face tile in place and leave the banner's
        tile order reversed, which reads as garbled numbers rather than as a clean
        mirror -- worse, and harder to spot.
        """
        folder = _folder(name)
        if not os.path.isdir(folder):
            pytest.skip(f"asset folder not present: {folder}")
        c = _corners(name, f"{name}.fbx")
        res = uvaudit.repair(c["verts"], c["uvs"], c["tris"], c["normals"], BANNERS)
        assert res["count"] == 0, (
            f"{name}: {res['count']} banner faces still mirrored (rects "
            f"{res['rectsFlipped']})")


class TestRig:
    @pytest.mark.parametrize("name", ASSETS)
    def test_bones_are_the_measured_bogies_and_own_vertices(self, name):
        folder = _folder(name)
        if not os.path.isdir(folder):
            pytest.skip(f"asset folder not present: {folder}")
        roles = _state(name)["boneRoles"]
        assert set(roles) == {
            f"{name}_RootBone", f"{name}_BogieFront", f"{name}_BogieRear"}
        assert roles[f"{name}_BogieFront"] == "TrainBogie"
        assert roles[f"{name}_BogieRear"] == "TrainBogie"
        clusters = FbxFile.load(os.path.join(folder, f"{name}.fbx")).skin_clusters()
        assert {c[0] for c in clusters} == set(roles)
        # A bone with an empty cluster can be dropped by the native importer, and
        # the TrainBogie role goes with it -- VehicleInitializeSystem then derives
        # m_BogieOffsets from zero bones.
        assert all(c[1] > 0 for c in clusters), clusters

    @pytest.mark.parametrize("name", ASSETS)
    def test_bogie_bones_sit_at_the_axle_pair_midpoints(self, name):
        """+8.9658 / -8.6795 m, from the four measured wheel axes.

        The wheel axes were found by island shape in the dump (65.3 cm square
        islands at y 0..65.3) at z = -9.2088, -8.1503, +8.4365, +9.4951 m, which
        equals the lead car's own VehicleInfoGen m_tyres z. A bogie centre is the
        midpoint of its axle pair, and the bone y is the axle height 0.3263 m.
        """
        rig = _rig(name)
        assert rig["bogies"]["BogieFront"] == pytest.approx([8.9658, 0.3263], abs=1e-4)
        assert rig["bogies"]["BogieRear"] == pytest.approx([-8.6795, 0.3263], abs=1e-4)

    @pytest.mark.parametrize("name", ASSETS)
    def test_rig_does_not_flip_the_shell(self, name):
        """The cab end is the file's +Z. Measured from the emissive channel.

        `ACIMap.png` (green channel) sample counts: the +Z end carries 2736 lit
        pixels over 55 verts, the -Z end 8 over 30. Both ends have cab art in the
        diffuse atlas, so the diffuse could not decide this and an eyeball reading
        of it contradicted itself -- which is why the flag is pinned to a measured
        value here rather than left to whoever rebuilds the folder.
        """
        assert _rig(name)["flip_front"] is False


class TestState:
    @pytest.mark.parametrize("name", ASSETS)
    def test_state_schema_keys(self, name):
        state = _state(name)
        assert state["asset"] == name
        assert state["preset"] == "ExistingPrefab"
        allowed = {"asset", "preset", "template", "prefabType", "fields",
                   "boneRoles", "carriages", "source", "notes"}
        assert set(state) <= allowed, set(state) - allowed

    def test_engine_and_car_fly_the_same_measured_stats(self):
        """72 km/h / accel 1 / braking 2 are CS1's own numbers, converted once.

        All three main objects in the dump carry m_maxSpeed 20.0 (m/s), and CS2
        reads m_MaxSpeed in km/h, so 20.0 * 3.6 = 72. Acceleration and braking are
        m/s^2 in both games and transfer unchanged. See
        VehicleInitializeSystem.cs:352-370.
        """
        for name in ASSETS:
            f = _state(name)["fields"]
            assert f["m_MaxSpeed"] == 72
            assert f["m_Acceleration"] == 1
            assert f["m_Braking"] == 2
            assert f["m_TrackType"] == "Subway"
            assert f["m_EnergyType"] == "Electricity"

    def test_capacity_is_the_cs1_figure(self):
        """66 is CS1's MetroTrainAI m_passengerCapacity, not vanilla's 120/150.

        Match the source capacity on all six units, including the lead.
        """
        for name in ASSETS:
            assert _state(name)["fields"]["PublicTransport.m_PassengerCapacity"] == 66
            assert _state(name)["fields"]["PublicTransport.m_TransportType"] == "Subway"


class TestConsist:
    def test_five_trailers_in_the_measured_alternation(self):
        """CS1 `TTC T1 Subway Train_Data` m_trailers: Trailer0, 1, 0, 1, 0.

        Each entry is [name, 100, 0], and with the lead car that is six cars. The
        alternation is real, not stylistic: Object001 is the lead shell and
        Object001TTCT1SubwayTrain is exactly that shell rotated 180 deg about Y, so
        CS1's Trailer0 is the reversed car and Trailer1 the default one. One prefab
        plus m_Direction expresses that, instead of shipping a second mirrored copy.
        """
        carriages = _state(ENGINE)["carriages"]
        assert len(carriages) == 5, f"expected 5 trailer entries, got {len(carriages)}"
        assert [c["m_Direction"] for c in carriages] == [
            "Reversed", "Default", "Reversed", "Default", "Reversed"]
        for c in carriages:
            assert c["m_Carriage"] == CAR
            assert (c["m_MinCount"], c["m_MaxCount"]) == (1, 1)

    def test_no_third_party_carriage_and_no_appended_tail_cab(self):
        """m_AddReversedEndCarriage must stay false, and every carriage be ours.

        The engine appends a reversed copy of itself only when the flag is true
        (MultipleUnitTrainFrontPrefab.cs:52-56). The six cars already put a cab at
        each end, so the flag would add a seventh car past the tail cab -- that is
        the bug that made GOMP36PH ride at both ends of its own train.
        """
        state = _state(ENGINE)
        assert state["fields"]["m_AddReversedEndCarriage"] is False
        for c in state["carriages"]:
            assert c["m_Carriage"] in ASSETS, (
                f"carriage names {c['m_Carriage']}, which this port does not ship")

    def test_capacity_and_speed_do_not_inherit_the_rusich_template(self):
        """The template is vanilla, but its numbers must not survive into the port.

        MetroRusichx5 is an 8-car articulated set with a different capacity, and
        copying its consist is the specific mistake the brief warns about.
        """
        state = _state(ENGINE)
        assert state["template"] == "SubwayEngine01"
        assert len(state["carriages"]) != 8
        assert state["fields"]["PublicTransport.m_PassengerCapacity"] != 120
