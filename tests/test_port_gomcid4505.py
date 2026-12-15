"""The MCI D4505 GO coach port: CS1 workshop 731693229 -> CS2 `GOMCID4505`.

Two layers, like test_port_mp36ph.py:

* Offline (always runs): the asset folder the importer reads, the rig in the FBX,
  the texture set, and the parity of the source dump.
* Live (`CS2_RUN_LIVE=1`, game in the editor with Cs2Bridge): the imported prefab
  is a car clone of Bus03, its mesh carries the tyre rig with the vanilla roles,
  and the port's stats and capacity are applied.

What each test is defending
---------------------------
Every claim below failed silently at least once on a sibling asset:

* an underscore in the name -> `AssetUtils.ParseName` splits it, the folder
  imports as "0 root prefabs" and the import call still returns success;
* a tyre bone on the centreline -> the wheel swings through the body, because
  `ObjectInterpolateSystem.CalculateSteeringRadius` reads the bone's own x;
* a left-handed dump copied into a right-handed OBJ -> the whole livery reads
  backwards, and no render can tell that apart from a flipped texture;
* a LOD1 that keeps the shipped `Cube.001` box -> 0.91 m narrower than the body,
  so the asset visibly shrinks at the LOD switch;
* a re-import -> resets bone roles and stats from the template, i.e. a 150 km/h
  80-seat vanilla bus behind this coach's mesh.
"""
from __future__ import annotations

import json
import os
import re

import pytest

from fbxbin import FbxFile

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
NAME = "GOMCID4505"
ASSET = os.path.join(ROOT, "ProjectFiles", NAME)
TEMPLATE = "Bus03"

# Vanilla Bus03's own wiring, read from a live prefab dump: one SteeringTire per
# front wheel, one RollingTire per rear, all children of the root.
ROLES = {
    f"{NAME}_RootBone": "None",
    f"{NAME}_TireFront_L": "SteeringTire",
    f"{NAME}_TireFront_R": "SteeringTire",
    f"{NAME}_TireRear1_L": "RollingTire",
    f"{NAME}_TireRear1_R": "RollingTire",
    f"{NAME}_TireRear2_L": "RollingTire",
    f"{NAME}_TireRear2_R": "RollingTire",
}

# CS1 VehicleInfo: maxSpeed 20.0 m/s * 3.6, acceleration and braking already m/s^2.
STATS = {"m_MaxSpeed": 72.0, "m_EnergyType": "Fuel", "m_Acceleration": 1.0, "m_Braking": 2.0}
# CS1 BusAI.m_passengerCapacity for this asset (vanilla Bus03 ships 80).
CAPACITY = 50

# CS1 VehicleInfoGen.m_tyres, verbatim, metres: (axle stem, source x, source z). The
# mesh's own wheel islands sit at exactly these centres (worst vertex 0.5145 m from
# the axle axis, against a 0.5355 m limit), so this is the source's geometry, not an
# estimate.
#
# The keys are AXLES, not shipped bone names, on purpose. The source's `_L` is the
# negative-x wheel of the left-handed dump, and the shipped file is that dump with x
# negated -- so the source's `_L` wheel lands on the file's POSITIVE x and must be
# named `_R`. Deriving the name from the final sign (below) is what lets this test
# catch a swapped pair; hardcoding `TireFront_L -> -1.047` would instead bake the
# dump's handedness into the expectation and pass on a mirrored rig.
SOURCE_TYRES = [
    ("TireFront", -1.0473934, 3.1990998),
    ("TireFront", 1.0473945, 3.1990995),
    ("TireRear1", -0.9559321, -5.3740072),
    ("TireRear1", 0.9559302, -5.3740072),
    ("TireRear2", -1.0473951, -6.4556723),
    ("TireRear2", 1.0473928, -6.4556723),
]

# The body is 13.7508 m long in the source, so the 13.75 m target needs no scaling.
SOURCE_LENGTH_M = 13.7508


def _skip_without_asset():
    if not os.path.isdir(ASSET):
        pytest.skip(f"asset folder not present: {ASSET}")


def _settings():
    with open(os.path.join(ASSET, "settings.json"), encoding="utf-8") as fh:
        return json.load(fh)


def _state():
    with open(os.path.join(ROOT, "ports", f"{NAME}.state.json"), encoding="utf-8") as fh:
        return json.load(fh)


def _rig():
    with open(os.path.join(ROOT, "ports", f"{NAME}.rig.json"), encoding="utf-8") as fh:
        return json.load(fh)


def _find_purposemask(node):
    """First `m_PurposeMask` anywhere in an ECS dump, whatever its envelope shape."""
    if isinstance(node, dict):
        if "m_PurposeMask" in node:
            return node["m_PurposeMask"]
        for value in node.values():
            found = _find_purposemask(value)
            if found is not None:
                return found
    elif isinstance(node, list):
        for value in node:
            found = _find_purposemask(value)
            if found is not None:
                return found
    return None


def _fbx(suffix=""):
    return FbxFile.load(os.path.join(ASSET, f"{NAME}{suffix}.fbx"))


def _triangles(fbx):
    total = 0
    for geom in fbx.geometries():
        run = 0
        for i in geom.first("PolygonVertexIndex").props[0]:
            run += 1
            if i < 0:
                total += run - 2
                run = 0
    return total


def _dims_m(fbx):
    """(width, height, length) in metres from the cm-baked FBX."""
    lo, hi = fbx.mesh_bounds()
    return tuple((h - l) / 100.0 for l, h in zip(lo, hi))


def _sx():
    """The x parity the shipped FBX was built with (-1: the dump is left-handed).

    Read from the rig spec rather than assumed, because a test that hardcodes the
    sign it is checking cannot catch the sign being wrong.
    """
    return -1.0 if _rig().get("parity") == "negate_x" else 1.0


def _bone_positions(fbx):
    """bone name -> (x, y, z) in metres, read back from the written nodes."""
    out = {}
    for model in fbx.models():
        n = fbx.obj_name(model)
        if n.startswith(NAME + "_") and n != NAME:
            t = fbx.model_transform(model).get("Lcl Translation", (0, 0, 0))
            out[n] = tuple(v / 100.0 for v in t)
    return out


class TestAssetFolder:
    def test_asset_name_has_no_underscore(self):
        # AssetUtils.ParseName splits on '_'. An underscore inside the name turns the
        # tail into a suffix, the LOD1 texture name then fails ValidateFileName, and
        # the whole folder is skipped as "0 root prefabs" with no error returned.
        assert "_" not in NAME
        assert re.fullmatch(r"[A-Za-z0-9]+", NAME)

    def test_every_file_parses_as_this_asset(self):
        _skip_without_asset()
        for f in os.listdir(ASSET):
            if f == "settings.json":
                continue
            stem = os.path.splitext(f)[0]
            assert stem.split("_")[0] == NAME, f"{f} does not start with {NAME}_"

    def test_texture_set_is_complete(self):
        _skip_without_asset()
        for slot in ("BaseColor", "Normal", "MaskMap", "ControlMask"):
            assert os.path.exists(os.path.join(ASSET, f"{NAME}_{slot}.png")), slot

    def test_lod1_shares_the_main_textures(self):
        # The validator warns prop.lod-textures-unshared when a LOD mesh has neither
        # its own textures nor a sharedAssets slot naming `_LODn_`.
        _skip_without_asset()
        shared = _settings()["sharedAssets"]
        for slot in ("BaseColor", "Normal", "MaskMap", "ControlMask"):
            assert shared[f"{NAME}_LOD1_{slot}.png"] == f"{NAME}_{slot}.png"


class TestRig:
    @pytest.mark.parametrize("fbx", [f"{NAME}.fbx", f"{NAME}_LOD1.fbx"])
    def test_bones_are_prefixed_with_the_asset_name(self, fbx):
        _skip_without_asset()
        f = FbxFile.load(os.path.join(ASSET, fbx))
        assert set(ROLES) <= set(f.bones()), f"{fbx}: missing {set(ROLES) - set(f.bones())}"

    @pytest.mark.parametrize("fbx", [f"{NAME}.fbx", f"{NAME}_LOD1.fbx"])
    def test_every_bone_owns_vertices(self, fbx):
        # A bone with an empty cluster can be dropped by the native FBX importer, and
        # its role goes with it -- a wheel that stops turning for no visible reason.
        _skip_without_asset()
        clusters = FbxFile.load(os.path.join(ASSET, fbx)).skin_clusters()
        assert {c[0] for c in clusters} == set(ROLES)
        assert all(c[1] > 0 for c in clusters), clusters

    def test_lod1_rig_matches_the_main_rig(self):
        # The prefab wires ONE rig for every LOD; a bone set that differs is an error
        # (preflight rig.lod_mismatch) and a role that differs is worse -- silent.
        _skip_without_asset()
        main, lod1 = _fbx(), _fbx("_LOD1")
        assert lod1.bones() == main.bones()
        assert [lod1.model_transform(m) for m in lod1.models()] == \
               [main.model_transform(m) for m in main.models()]

    @pytest.mark.parametrize("suffix", ["", "_LOD1"])
    def test_tyre_bones_sit_on_the_real_wheel_centres(self, suffix):
        """The whole point of the bus rig.

        CS2's steering reads the bone's own x, so a tyre bone left on the centreline
        swings its wheel through the body on a turn. The expected values are the CS1
        tyre table, and the y is allowed a 11 mm offset because the mesh is grounded
        (`ground_to_zero`): the source's tyre bottoms sit 11 mm below its own origin.

        The bone name is derived from the parity-corrected sign, matching what
        `rig_d4505.py` writes: source `_L` (negative x in the left-handed dump) becomes
        the shipped `_R`, because the shipped file negates x. A test that kept the
        source's labels would demand `_L` at +1.047 m -- which is precisely the
        defect this fix removed, so it would pin the bug in place.
        """
        _skip_without_asset()
        got = _bone_positions(_fbx(suffix))
        sx = _sx()
        for stem, x, z in SOURCE_TYRES:
            bone = f"{NAME}_{stem}_{'L' if sx * x < 0 else 'R'}"
            assert bone in got, f"{suffix}: {bone} missing"
            bx, by, bz = got[bone]
            want_x = sx * x
            assert abs(bx - want_x) < 0.005, f"{bone} x {bx:+.4f} != wheel {want_x:+.4f}"
            assert abs(bz - z) < 0.005, f"{bone} z {bz:+.4f} != wheel {z:+.4f}"
            # tyre centre height 0.5035 m + the 0.0112 m grounding = 0.5147 m
            assert abs(by - 0.5147) < 0.005, f"{bone} y {by:.4f} m"
            # Every vertex the bone owns really is that wheel: within the tyre radius
            # (+ eps) of the axle in the YZ plane, and inside the x-slab. This is the
            # rule rig_d4505.py assigns with, re-measured on the shipped FK/weights, so a
            # bone that carries the right name but the wrong vertices fails here.
            f = _fbx(suffix)
            owned = f.cluster_vertex_sets()[bone]
            verts = f.vertices()
            wheel = _rig()["wheel"]
            limit = (wheel["radius"] + wheel["eps"]) * 100.0
            for i in owned:
                vy, vz = verts[i][1], verts[i][2]
                off = ((vy - (by * 100.0)) ** 2 + (vz - (bz * 100.0)) ** 2) ** 0.5
                assert off <= limit, f"{bone} vertex {i} is {off:.1f} cm from the axle"
                assert abs(verts[i][0] - bx * 100.0) <= wheel["xband"] * 100.0, \
                    f"{bone} vertex {i} is outside the wheel slab"

    def test_each_wheel_bone_sits_on_its_own_wheel_midplane(self):
        """The bone's x IS the wheel's midplane, to the millimetre.

        A mis-sided tyre bone is invisible in a render and harmless in a straight
        line; it only shows as a wheel that slides sideways under steering. Measuring
        the owned vertices' x-extent against the bone is the direct check: the axis
        the shader spins the tyre about has to be the axis its geometry is symmetric
        about.
        """
        _skip_without_asset()
        f = _fbx()
        verts, owned, got = f.vertices(), f.cluster_vertex_sets(), _bone_positions(f)
        for stem, _x, _z in SOURCE_TYRES:
            for side in ("L", "R"):
                bone = f"{NAME}_{stem}_{side}"
                if bone not in owned:
                    continue                       # one side per axle pair, both exist
                xs = [verts[i][0] / 100.0 for i in owned[bone]]
                mid = (min(xs) + max(xs)) / 2.0
                assert abs(mid - got[bone][0]) < 0.001, \
                    f"{bone} is at x={got[bone][0]:+.4f} m but its wheel's midplane is {mid:+.4f} m"
                # and the wheel really is outboard, on the side its name claims
                assert (mid < 0) == (side == "L"), f"{bone} midplane {mid:+.4f} m on the wrong side"

    def test_wheelbase_and_gauge_match_the_source(self):
        _skip_without_asset()
        got = _bone_positions(_fbx())
        front = got[f"{NAME}_TireFront_L"][2]
        rear = got[f"{NAME}_TireRear2_L"][2]
        # CS1 VehicleInfoGen.m_wheelBase = 9.65477180480957, m_wheelGauge = 2.094789505004883
        assert abs((front - rear) - 9.6548) < 0.01, "wheelbase must be the source's 9.6548 m"
        # a gauge is a distance, so it is parity-independent -- and that is the point:
        # this one holds whether or not the parity flag is right, which is why the
        # per-bone x above checks the sign separately.
        gauge = abs(got[f"{NAME}_TireFront_R"][0] - got[f"{NAME}_TireFront_L"][0])
        assert abs(gauge - 2.0948) < 0.01, "gauge must be the source's 2.0948 m"
        # left and right must not be swapped: _L is the negative side of the body
        assert got[f"{NAME}_TireFront_L"][0] < 0 < got[f"{NAME}_TireFront_R"][0]


class TestScale:
    def test_fbx_is_cm_baked(self):
        # A metre-baked export is 100x too small after the importer's 0.01 scale.
        _skip_without_asset()
        lo, hi = _fbx().mesh_bounds()
        assert 1300 < hi[2] - lo[2] < 1450, "raw FBX length is ~1375 units (cm) for 13.75 m"

    def test_ground_pivot(self):
        # CS2 places the prefab at the prefab origin; a mesh whose lowest vertex is
        # not 0 floats or sinks by exactly that much (preflight mesh.pivot_ground).
        _skip_without_asset()
        lo, _ = _fbx().mesh_bounds()
        assert abs(lo[1]) < 0.01, f"lowest vertex at y={lo[1]:.3f} raw units"

    def test_length_is_the_source_length(self):
        """13.75 m without scaling.

        The requirement is "keep ~13.75 m", and the source body already is 13.7508 m,
        so any scale factor would be a defect: scaling to hit a round number would
        move the wheels off the tyres that the bones are pinned to.
        """
        _skip_without_asset()
        _, _, length = _dims_m(_fbx())
        assert abs(length - SOURCE_LENGTH_M) / SOURCE_LENGTH_M < 0.005, \
            f"length {length:.4f} m vs the source's {SOURCE_LENGTH_M:.4f} m"

    def test_fits_a_bus_and_not_a_train(self):
        # Sanity envelope for a 45 ft coach: wider than 2.4 m, taller than 3.2 m,
        # longer than 12 m and shorter than 15 m. Vanilla Bus03's mesh is
        # 2.71 x 3.55 x 13.03 m, so this box also rules out a train-sized mistake.
        _skip_without_asset()
        w, h, l = _dims_m(_fbx())
        assert 2.4 < w < 3.6, f"width {w:.3f} m"
        assert 3.2 < h < 3.8, f"height {h:.3f} m"
        assert 12.0 < l < 15.0, f"length {l:.3f} m"

    def test_lod1_keeps_the_main_extent(self):
        # A LOD that changes the extent makes the asset visibly pop at the switch.
        # The package's shipped Cube.001 LOD is 0.91 m narrower than the body, which
        # is why the LOD1 is decimated from the body instead of imported.
        _skip_without_asset()
        lo0, hi0 = _fbx().mesh_bounds()
        lo1, hi1 = _fbx("_LOD1").mesh_bounds()
        for a, b in zip(list(lo0) + list(hi0), list(lo1) + list(hi1)):
            assert abs(a - b) <= 1.0, (lo0, hi0, lo1, hi1)

    def test_lod1_triangle_budget(self):
        _skip_without_asset()
        assert _triangles(_fbx("_LOD1")) < _triangles(_fbx()), "LOD1 must be cheaper"
        # not a fixed count: the budget is a culling target, and pinning the number
        # would fail on any legitimate re-cull. What matters is that the LOD pays.
        assert _triangles(_fbx("_LOD1")) <= _triangles(_fbx()) * 0.6


class TestTextureTemplate:
    def test_settings_has_only_shared_assets(self):
        # A materialTemplate key changes how every slot is bound; the port has no need
        # for one and its presence has silently switched assets to DefaultCutout.
        _skip_without_asset()
        assert set(_settings()) == {"sharedAssets"}

    def test_base_color_is_opaque_rgb_at_1024(self):
        # An alpha channel on the body's BaseColor makes the importer switch the
        # material to DefaultCutout, which punches the paintwork see-through.
        pytest.importorskip("PIL")
        from PIL import Image
        _skip_without_asset()
        with Image.open(os.path.join(ASSET, f"{NAME}_BaseColor.png")) as im:
            assert im.size == (1024, 1024)
            assert im.mode == "RGB", f"BaseColor mode is {im.mode}, want RGB"

    def test_maskmap_blue_is_zero(self):
        # MaskMap.B is unused by CS2's vehicle material; a non-zero value reads as a
        # wrong metallic and preflight fails it (maskmap.blue).
        pytest.importorskip("PIL")
        import numpy as np
        from PIL import Image
        _skip_without_asset()
        with Image.open(os.path.join(ASSET, f"{NAME}_MaskMap.png")) as im:
            b = np.asarray(im.convert("RGBA"))[:, :, 2]
        assert int(b.max()) == 0, f"MaskMap blue max {int(b.max())}"

    def test_emissive_is_black_except_at_the_lamps(self):
        """The emissive map is a mask, so the body must be BLACK, not mid-grey.

        CS1's `_ACIMap` I channel is a response map with a NEUTRAL MIDPOINT: 99.57%
        of this atlas sits at exactly 128, and only 0.14% at a lamp. Copying it
        straight into `_Emissive.png` gives CS2 a map whose brightness is 0.502 over
        99.9% of the surface, so the whole coach glows at half intensity and the
        headlights are lost inside it.

        Measured on the shipped file: the surface-weighted mean emissive value was
        0.502 (nothing is off, nothing is fully on) with 0.000% of the surface
        carrying a lamp pixel. After subtracting the 128 baseline it is 0.009, black
        on 99.82% of the atlas, and the 1440 surviving lamp pixels land on the front
        headlamp faces at z = +5.04..+5.23 m and the rear clusters at z = -8.4 m.

        Verified against vanilla: four shipped CS2 emissive atlases
        (`.cache/Mods/pdx_mods/95823_16/atlases/main/LineBg*_Emissive.png`) are
        0.0% at mid-grey and 12-52% pure black, never a uniform 0.5 field.

        Nothing else in the repo checks this: `preflight.py` has no emissive rule at
        all, and neither renderer samples the map, so this test is the only gate.
        """
        pytest.importorskip("PIL")
        import numpy as np
        from PIL import Image
        _skip_without_asset()
        with Image.open(os.path.join(ASSET, f"{NAME}_Emissive.png")) as im:
            assert im.size == (1024, 1024), im.size
            a = np.asarray(im.convert("RGB"))
        assert np.array_equal(a[..., 0], a[..., 1]) and np.array_equal(a[..., 1], a[..., 2]), \
            "_Emissive must be greyscale (a lamp mask, not coloured art)"
        v = a[..., 0]
        mid = float((np.abs(v.astype(int) - 128) <= 8).mean())
        assert mid < 0.01, (f"{100 * mid:.2f}% of _Emissive is mid-grey: the CS1 neutral "
                            f"baseline was copied instead of subtracted, so the body glows")
        assert float((v <= 8).mean()) > 0.95, "_Emissive must be black away from the lamps"
        lit = v >= 229
        assert 1000 <= int(lit.sum()) <= 4000, f"{int(lit.sum())} lamp pixels; expected ~1440"

    def test_emissive_lamp_pixels_land_on_lamp_faces(self):
        """A lit pixel that no triangle samples is a lamp that never renders.

        The previous check proves the map is mostly black; this one proves the part
        that is not is actually ON the geometry, measured through the same UVs the
        importer and both renderers use.
        """
        pytest.importorskip("PIL")
        import numpy as np
        from PIL import Image
        _skip_without_asset()
        from fbxbin import FbxFile
        fbx = FbxFile.load(os.path.join(ASSET, f"{NAME}.fbx"))
        ca = fbx.corner_arrays(0)
        V, UV, T = ca["verts"], ca["uvs"], ca["tris"]
        with Image.open(os.path.join(ASSET, f"{NAME}_Emissive.png")) as im:
            em = np.asarray(im.convert("L"))
        H, W = em.shape

        # The dump is a flipped DDS, so the sampler reads v inverted -- verified by
        # the fact that this is the frame in which the lamp pixels land on the lamp
        # faces at all (with v unflipped, zero pixels are inside any triangle).
        def uv_at(t, i):
            u, v = UV[t[i]]
            return (u % 1.0, 1.0 - (v % 1.0))

        tris = [(uv_at(t, 0), uv_at(t, 1), uv_at(t, 2)) for t in T]

        def inside(p, a, b, c):
            def s(p1, p2, p3):
                return ((p1[0] - p3[0]) * (p2[1] - p3[1])
                        - (p2[0] - p3[0]) * (p1[1] - p3[1]))
            d1, d2, d3 = s(p, a, b), s(p, b, c), s(p, c, a)
            return not ((d1 < 0 or d2 < 0 or d3 < 0) and (d1 > 0 or d2 > 0 or d3 > 0))

        ys, xs = np.where(em >= 229)
        stranded = [(x, y) for y, x in zip(ys, xs)
                    if not any(inside((x / W, y / H), *tr) for tr in tris)]
        assert not stranded, (f"{len(stranded)} lit pixel(s) land outside every UV island, "
                              f"first at {stranded[0]}")

        # ... and they are on the lamps, not on the roof: the front cluster is at
        # z = +5.04..+5.23 m, the rear clusters at z = -8.4 m. Sampled on a 9x9
        # barycentric grid per triangle, because the lamp islands are a few pixels
        # across and a corner-only sample misses every one of them (measured: the
        # corner sample finds 0 triangles, the grid finds 25).
        def samples(tri, n=9):
            out = []
            for a in range(n):
                for b in range(n - a):
                    wa, wb, wc = (a + 0.5) / n, (b + 0.5) / n, (n - a - b - 1.0) / n
                    u = wa * tri[0][0] + wb * tri[1][0] + wc * tri[2][0]
                    v = wa * tri[0][1] + wb * tri[1][1] + wc * tri[2][1]
                    out.append(int(em[int((v % 1.0) * H) % H, int((u % 1.0) * W) % W]))
            return out

        hit_z = []
        for tri, t in zip(tris, T):
            if max(samples(tri)) >= 229:
                hit_z.extend(V[i][2] / 100.0 for i in t)
        assert hit_z, "no triangle samples a lamp pixel"
        lo, hi = min(hit_z), max(hit_z)
        assert lo < -7.0 and hi > 4.9, (
            f"lamp geometry spans z {lo:.2f}..{hi:.2f} m; expected a front cluster "
            f"near +5.1 and a rear cluster near -8.4")


class TestPortState:
    """ports/GOMCID4505.state.json is the replay file a re-import is repaired from.

    A re-import resets bone roles, stats and capacity from the template
    (docs/PROJECT-MAP.md §5). These tests pin the recorded numbers to the CS1
    source, so the replay cannot drift from the evidence either.
    """

    def test_physics_is_the_cs1_manifest(self):
        fields = _state()["fields"]
        for key, want in STATS.items():
            assert fields[key] == want, f"{key}: {fields[key]} != {want}"
        # 20.0 m/s * 3.6 is the CS1 maxSpeed; if someone re-derives it, prove it here
        assert abs(fields["m_MaxSpeed"] - 20.0 * 3.6) < 1e-9

    def test_capacity_is_the_cs1_busai_value(self):
        # Not the template's 80: the source asset's own BusAI says 50.
        assert _state()["fields"]["PublicTransport.m_PassengerCapacity"] == CAPACITY

    def test_transport_type_is_declared_bus(self):
        # Declared, not inherited. Bus and Train are both legal values of this
        # field, so a silently inherited Bus cannot be told apart from a default in
        # the deployed file -- and a Train-typed bus never leaves the depot.
        assert _state()["fields"]["PublicTransport.m_TransportType"] == "Bus"

    def test_purpose_is_transport_line_not_the_template_evacuation(self):
        # The template's own value is the trap here. Game.Prefabs/PublicTransport.cs:21
        # defaults m_Purposes to TransportLine, but Bus03 OVERRIDES it to Evacuation,
        # and an import inherits the override. TransportVehicleSelectData.cs:391 then
        # drops the prefab from every bus-line selection:
        #   if ((nativeArray20[num6].m_PurposeMask & publicTransportPurpose) == 0) continue;
        # so an undeclared m_Purposes yields a 50-seat evacuation bus that a bus line
        # never picks. Measured on the real import before this fix
        # (asset-lab/20261214-171511/GOMCID4505-post-apply/ecs.json):
        # PublicTransportVehicleData.m_PurposeMask == "Evacuation".
        assert _state()["fields"]["PublicTransport.m_Purposes"] == "TransportLine"
        # and it must stay a name the console accepts -- a bare 1 would import as
        # nothing and read as a pass, the same class of bug as a cast float boolean.
        assert isinstance(_state()["fields"]["PublicTransport.m_Purposes"], str)

    def test_the_template_really_does_ship_evacuation(self):
        """Guard the reason above, not just this asset's value.

        The claim is about Bus03, not about this asset: the whole argument for
        declaring m_Purposes is that the template overrides the class default. If
        the template ever stops overriding it, this test should fail so the note in
        the state file becomes stale rather than silently wrong. Two sources, the
        first is the template member dump and the second the measured result of the
        real import -- both outside the checkout, so skip when neither is present.
        """
        import json
        lab = os.path.join(ROOT, "out", "asset-lab", "20261214-171511")
        members = os.path.join(lab, "before-members", "Bus03.prefab.json")
        post = os.path.join(lab, "GOMCID4505-post-apply", "ecs.json")
        if os.path.exists(members):
            with open(members, encoding="utf-8") as fh:
                comps = json.load(fh)["components"]
            pt = [c for c in comps if c["type"] == "PublicTransport"]
            assert pt, "Bus03 has no PublicTransport component any more"
            assert pt[0]["fields"]["m_Purposes"] == "Evacuation", (
                "Bus03 no longer overrides m_Purposes; the note is stale")
        elif os.path.exists(post):
            with open(post, encoding="utf-8") as fh:
                ecs = json.load(fh)
            mask = _find_purposemask(ecs)
            if mask is None:
                pytest.skip("ecs.json has no PublicTransportVehicleData")
            assert mask == "Evacuation", f"the imported mask is {mask!r}"
        else:
            pytest.skip("no Bus03 template dump or import capture to read")

    def test_the_state_file_matches_the_vehicle_state_contract(self):
        """The replay file must be one `vehicle_state.py preflight` accepts.

        That tool's `KNOWN_TOP_KEYS` is the contract, and it is not a superset: an
        extra key is an ERROR, not a warning, because a misspelt `boneRoles` would
        otherwise apply nothing and read as a pass. This lane's first draft carried
        `_why`/`recordedAt`/`fieldJustification` -- all true, all unknown to the
        tool, so the file failed to load at all. Metadata belongs under `notes` or
        `source`.

        The checker and the ports now ship together. Read the actual contract;
        don't depend on a sibling worktree or a hand-copied list of fields.
        """
        import vehicle_state
        st = _state()
        unknown = set(st) - vehicle_state.KNOWN_TOP_KEYS
        assert not unknown, f"unknown top-level key(s) {sorted(unknown)}"
        assert isinstance(st["source"], dict) and st["source"], "source must be metadata"
        assert isinstance(st["notes"], list) and st["notes"], "notes must explain the values"

    def test_template_and_preset(self):
        st = _state()
        assert st["template"] == TEMPLATE
        assert st["preset"] == "ExistingPrefab"
        assert st["prefabType"] == "CarPrefab"

    def test_bone_roles_match_the_fbx(self):
        roles = _state()["boneRoles"]
        assert set(roles) == set(ROLES)
        for name, role in ROLES.items():
            assert roles[name] == role, f"{name}: {roles[name]} != {role}"

    def test_a_car_declares_no_carriages_at_all(self):
        # m_Carriages exists only on MultipleUnitTrainFrontPrefab. Declaring even an
        # empty list claims a consist this prefab cannot have, and vehicle_state.py
        # rejects it as state.carriages.class on a CarPrefab -- so the key must be
        # absent, not empty.
        assert "carriages" not in _state()

    def test_rig_spec_reproduces_the_shipped_bones(self):
        """The committed rig spec must still describe the committed FBX.

        This is the check that makes a rebuild reproducible: if someone edits the
        spec, the shipped FBX is stale until rig_d4505.py runs again.
        """
        _skip_without_asset()
        got = _bone_positions(_fbx())
        sx = _sx()
        for b in _rig()["bones"]:
            # The spec names bones in SOURCE space; rig_d4505.py re-derives the side
            # suffix from the parity-corrected sign, because the shipped file is the
            # dump with x negated and `_L` means "negative x in the shipped file". So
            # the expected name is the stem plus the sign of `sx * x`, not the spec's
            # own suffix. Checking the spec's suffix instead demands `_L` at +104 cm.
            stem = b["name"][:-2]
            bone = f"{NAME}_{stem}_{'L' if sx * b['x'] < 0 else 'R'}"
            assert bone in got, f"{bone} in the spec but not in the FBX"
            # x is negated by `parity`, and every y is raised by the grounding offset
            assert abs(got[bone][0] - sx * b["x"]) < 0.005, bone
            assert abs(got[bone][2] - b["z"]) < 0.005, bone

    def test_parity_is_declared(self):
        # The dump is a left-handed mesh in a right-handed file. Leaving this to the
        # caller's eye is how the MP36PH shipped an "OG".
        assert _rig()["parity"] == "negate_x"

    def test_shipped_mesh_reads_unmirrored_per_uvaudit(self):
        """The one livery defect a render cannot show: a reflected MODEL.

        A mirrored mesh and a mirrored picture are the same picture, so both flanks
        can render looking right while the whole model is reflected -- which is what
        the MP36PH shipped. `tools/uvaudit.py` measures it camera-independently from
        the UV basis and the face normal, so this reads back the shipped FBX's own
        per-corner arrays rather than trusting the spec's flag.

        Measured on the source dump (C:/Users/dev01/projects/cs1crp-gap/out/recon/
        mci-d4505-go/meshes/Cube_Instance.obj): 311 unmirrored / 1223 mirrored as
        dumped, 1223 / 311 with x negated. The shipped FBX must read the second one.
        """
        _skip_without_asset()
        import uvaudit                    # tests/conftest.py puts tools/ on sys.path
        ca = _fbx().corner_arrays(0)
        res = uvaudit.audit(ca["verts"], ca["uvs"], ca["tris"], ca["normals"])
        assert res["tris"] == 1534, f"audited {res['tris']} triangles"
        assert res["unmirrored"] == 1223, \
            f"{res['unmirrored']} unmirrored / {res['mirrored']} mirrored -- the mesh is reflected"
        assert res["mirrored"] == 311


# --------------------------------------------------------------------------- live


def _bridge_or_skip():
    try:
        from test_bridge import bridge_alive, http_json  # noqa: F401
    except Exception:                                       # pragma: no cover
        pytest.skip("bridge client not importable")
    if not os.environ.get("CS2_RUN_LIVE"):
        pytest.skip("set CS2_RUN_LIVE=1 with the game in a loaded city")
    if not bridge_alive():
        pytest.skip("Cs2Bridge is not answering")
    return http_json


@pytest.mark.skipif(not os.environ.get("CS2_RUN_LIVE"), reason="live prefab check")
class TestLivePrefab:
    def test_prefab_type_and_name(self):
        http_json = _bridge_or_skip()
        d = http_json({}, f"/prefab?name={NAME}")
        assert d["prefabType"] == "CarPrefab", d["prefabType"]

    def test_stats_were_applied(self):
        http_json = _bridge_or_skip()
        f = http_json({}, f"/prefabFields?name={NAME}")
        for key, want in STATS.items():
            assert f[key] == want, f"{key}: {f[key]} != {want}"

    def test_bone_roles_are_the_vanilla_bus_wiring(self):
        http_json = _bridge_or_skip()
        d = http_json({}, f"/prefab?name={NAME}&component=ProceduralAnimationProperties")
        roles = {b["m_Name"]: b["m_Type"] for b in d["m_Bones"]}
        assert roles == ROLES, roles
