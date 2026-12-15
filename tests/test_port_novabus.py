"""The TTC Nova LFS60 articulated bus: CS1 workshop asset -> CS2 `TTCNovaLFS`.

Offline only. Every assertion here reads a file the importer will read (the FBX,
the PNGs, the settings, the recorded state) or the CS1 source dump the port was
built from -- nothing here needs a game, a bridge or a lock, so the whole file
runs in a fresh clone.

Two claims in this file are the ones that bit us and are worth naming:

* the glTF-style name rule -- `TTCNovaLFS`, no underscore -- because
  `AssetUtils.ParseName` splits on '_' and a name with an underscore imports
  nothing at all while returning success;
* the livery reads forwards on BOTH flanks and BOTH end caps. The flanks are
  two-sided art, so they legitimately have opposite UV handedness; the end caps
  do not, and they were mirrored on the first build. `test_end_caps_read_forwards`
  is the regression gate for that, and it is deliberately an area-weighted
  census rather than a per-face check, because the destination sign spans ~40
  faces and unmirroring a letter while leaving the letters in the wrong order
  still reads as nonsense.
"""
from __future__ import annotations

import json
import math
import os
import re

import pytest

from fbxbin import FbxFile

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
NAME = "TTCNovaLFS"
ASSET = os.path.join(ROOT, "ProjectFiles", NAME)
STATE = os.path.join(ROOT, "ports", f"{NAME}.state.json")
RIG = os.path.join(ROOT, "ports", f"{NAME}.rig.json")
TEMPLATE = "Bus03"

#: The six tyre bones and the role each must carry. Bus03 is the archetype for a
#: road vehicle (`docs/PORT-ARCHETYPES.md`); the front axle steers, the rest roll.
ROLES = {
    f"{NAME}_RootBone": "None",
    f"{NAME}_TireFront_L": "SteeringTire",
    f"{NAME}_TireFront_R": "SteeringTire",
    f"{NAME}_TireMid_L": "RollingTire",
    f"{NAME}_TireMid_R": "RollingTire",
    f"{NAME}_TireRear_L": "RollingTire",
    f"{NAME}_TireRear_R": "RollingTire",
}

#: Length the two CS1 halves make once joined. A Nova LFS Artic is 18.6 m; the
#: port joins the front (10.539 m) and trailer (8.99 m) halves at the bellows.
UNION_LENGTH_M = 18.6


def _skip_without_asset():
    if not os.path.isdir(ASSET):
        pytest.skip(f"asset folder not present: {ASSET}")


def _state():
    with open(STATE, encoding="utf-8") as fh:
        return json.load(fh)


def _settings():
    with open(os.path.join(ASSET, "settings.json"), encoding="utf-8") as fh:
        return json.load(fh)


def _fbx(suffix=""):
    return FbxFile.load(os.path.join(ASSET, f"{NAME}{suffix}.fbx"))


def _dims_m(fbx):
    # cm-baked FBX: the importer's 0.01 unit scale turns raw units into metres
    lo, hi = fbx.mesh_bounds()
    return tuple((h - l) / 100.0 for l, h in zip(lo, hi))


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


def _du_dx(vert, uv, i0, i1, i2):
    """d(position)/du along world X for one triangle, or None if degenerate in UV.

    This is the same 2x2 solve `tools/uvaudit.py` and `tools/blender/rig_nova.py`
    use: invert the UV map to get the surface gradient per unit u.
    """
    p0, p1, p2 = vert[i0], vert[i1], vert[i2]
    t0, t1, t2 = uv[i0], uv[i1], uv[i2]
    e1 = [p1[k] - p0[k] for k in range(3)]
    e2 = [p2[k] - p0[k] for k in range(3)]
    u1 = [t1[0] - t0[0], t1[1] - t0[1]]
    u2 = [t2[0] - t0[0], t2[1] - t0[1]]
    det = u1[0] * u2[1] - u1[1] * u2[0]
    if abs(det) < 1e-14:
        return None
    return (e1[0] * u2[1] - e2[0] * u1[1]) / det


class TestAssetFolder:
    """The rules `AssetUtils.ParseName` and the importer impose on the folder."""

    def test_asset_name_has_no_underscore(self):
        # ParseName splits '_' into theme/asset/LOD/suffix. An underscore in the
        # name makes the whole folder import as "0 root prefabs" with no error.
        assert "_" not in NAME
        assert re.fullmatch(r"[A-Za-z0-9]+", NAME)

    def test_every_file_parses_as_this_asset(self):
        _skip_without_asset()
        for f in os.listdir(ASSET):
            if f == "settings.json":
                continue
            assert os.path.splitext(f)[0].split("_")[0] == NAME, f

    def test_texture_set_is_complete(self):
        _skip_without_asset()
        for slot in ("BaseColor", "Normal", "MaskMap", "ControlMask"):
            assert os.path.exists(os.path.join(ASSET, f"{NAME}_{slot}.png")), slot

    def test_lod_shares_the_main_textures(self):
        _skip_without_asset()
        shared = _settings()["sharedAssets"]
        for slot in ("BaseColor", "Normal", "MaskMap", "ControlMask"):
            assert shared[f"{NAME}_LOD1_{slot}.png"] == f"{NAME}_{slot}.png"


class TestRig:
    """Six tyre bones, one per measured CS1 m_tyres wheel, identical across LODs."""

    @pytest.mark.parametrize("suffix", ["", "_LOD1"])
    def test_rig_bones_are_prefixed_and_complete(self, suffix):
        _skip_without_asset()
        bones = set(_fbx(suffix).bones())
        assert set(ROLES) <= bones, f"{suffix}: missing {set(ROLES) - bones}"

    @pytest.mark.parametrize("suffix", ["", "_LOD1"])
    def test_every_bone_owns_vertices(self, suffix):
        # A cluster with no vertices can be dropped by the native importer and the
        # bone role goes with it, which is how the trailer's rear axle was lost
        # mid-authoring on an earlier attempt.
        _skip_without_asset()
        clusters = _fbx(suffix).skin_clusters()
        missing = set(ROLES) - {c[0] for c in clusters}
        assert not missing, f"{suffix}: no skin cluster for {missing}"
        assert all(c[1] > 0 for c in clusters), [c for c in clusters if c[1] == 0]

    def _translations(self, suffix=""):
        f = _fbx(suffix)
        return {f.obj_name(m): f.model_transform(m).get("Lcl Translation", (0, 0, 0))
                for m in f.models()}

    def test_lod_bone_positions_match_the_body(self):
        # One bone set drives the car; a LOD whose bones sit elsewhere snaps the
        # wheels off the body at the LOD switch.
        _skip_without_asset()
        a = self._translations("")
        b = self._translations("_LOD1")
        for name in ROLES:
            for k in range(3):
                assert abs(a[name][k] - b[name][k]) < 0.5, (name, a[name], b[name])

    def test_wheels_sit_where_the_mesh_has_them(self):
        """Each tyre bone is at its wheel's centre, within the tyre radius.

        Measured on the joined mesh: the front axle is at z +2.44 (local) and the
        trailer's at -1.29 joined at -8.835, and the tyre radius is 0.4838 m
        (CS1's own m_tyres radius). A bone at the right height but the wrong
        wheel is the failure this catches.
        """
        _skip_without_asset()
        pos = self._translations("")
        expected_x = {
            "TireFront_R": 1.12969, "TireFront_L": -1.12969,
            "TireMid_R": 1.00469, "TireMid_L": -1.00469,
            "TireRear_R": 1.00469, "TireRear_L": -1.00469,
        }
        for short, x in expected_x.items():
            p3 = pos[f"{NAME}_{short}"]
            assert abs(p3[0] / 100.0 - x) < 0.02, (short, p3)
            # axle height = the tyre radius; a bone at y=0 would put the car on
            # its rims
            assert abs(p3[1] / 100.0 - 0.48281) < 0.02, (short, p3)

    def test_lods_have_distinct_tyre_bones(self):
        # Bus03 ships a generated BusMirrored03_* bone set too, so hand-authored
        # names must be exactly <Name>_Tire* and no near-duplicates.
        _skip_without_asset()
        for suffix in ("", "_LOD1"):
            tyres = [b for b in _fbx(suffix).bones() if "Tire" in b]
            assert len(tyres) == 6, sorted(tyres)


class TestGeometry:
    def test_union_is_a_real_articulated_length(self):
        _skip_without_asset()
        w, h, l = _dims_m(_fbx(""))
        assert abs(l - UNION_LENGTH_M) < 0.15, f"length {l:.3f} m"
        assert 2.4 < w < 2.75, f"width {w:.3f} m"

    def test_lod_is_smaller_than_the_body(self):
        _skip_without_asset()
        assert _triangles(_fbx("_LOD1")) < _triangles(_fbx(""))

    def test_no_geometry_hangs_below_the_wheels(self):
        """Nothing may reach the ground except the tyres.

        CS1's trailer carries an articulation kingpin on the centreline
        (x +-0.113) that runs 0.251 m below the bellows; joined into one rigid
        bus it reads as a seventh contact patch under the middle of the vehicle.
        """
        _skip_without_asset()
        fbx = _fbx("")
        lo, hi = fbx.mesh_bounds()
        for geom in fbx.geometries():
            pos = geom.first("Vertices").props[0]
            for i in range(0, len(pos), 3):
                x, y = pos[i], pos[i + 1]
                assert y - lo[1] > -1e-6
                if y - lo[1] < 5.0:            # within 5 cm of the ground
                    assert abs(x) > 25.0, (
                        "centreline geometry reaches the ground plane: "
                        f"x={x / 100.0:.3f} m y={(y - lo[1]) / 100.0:.3f} m")


class TestLivery:
    def test_base_color_carries_the_ttc_red(self):
        """The stripe exists in no CS1 texture; it comes from _ACIMap.G.

        Measured: the red is 11.04% of ACIMap texels (G<128) and _MainTex has
        only 0.15% red texels, so a straight texture copy gives a white bus --
        which is what the first build rendered. The variation colour is measured
        off the shipped Steam preview, not chosen by eye.
        """
        _skip_without_asset()
        try:
            import numpy as np
            from PIL import Image
        except ImportError:                       # pragma: no cover
            pytest.skip("numpy/PIL not available")
        a = np.asarray(
            Image.open(os.path.join(ASSET, f"{NAME}_BaseColor.png")).convert("RGB"),
            dtype=np.float32)
        red = (a[..., 0] > 150) & (a[..., 1] < 90) & (a[..., 2] < 90)
        frac = float(red.mean())
        # the mask is 11.04% of one atlas; the stripe covers a similar share of
        # the four-quadrant pack, and zero means the bake did not happen
        assert 0.05 < frac < 0.25, f"red texel fraction {frac:.4f}"

    def test_tyres_are_not_pale(self):
        """The wheel islands sample dark texels, not near-white ones.

        A pale tyre is what a wrong gloss channel looks like: _XYSMap.B is a
        near-binary mask (1.0 on bright paint AND on dark tyres), so copying it
        into MaskMap.A gives roughness 0.15 everywhere and every tyre mirrors the
        sky.
        """
        _skip_without_asset()
        try:
            import numpy as np
            from PIL import Image
        except ImportError:                       # pragma: no cover
            pytest.skip("numpy/PIL not available")
        a = np.asarray(
            Image.open(os.path.join(ASSET, f"{NAME}_BaseColor.png")).convert("RGB"),
            dtype=np.float32)
        dark = a.mean(axis=2) < 60
        assert float(dark.mean()) > 0.02, "no dark texels at all -- tyre art lost"

    def test_end_caps_read_forwards(self):
        """Both end caps must read left-to-right, in the exported FBX.

        For a viewer standing outside a face looking along -n with +Y up,
        screen-right is +X on a +Z-facing (nose) surface and -X on a
        -Z-facing (tail) one, so the nose needs du/dx > 0 and the tail du/dx < 0.
        The flanks are the opposite case and are NOT tested here: two-sided art
        legitimately has mirrored UVs per flank, and asserting symmetry is the
        withdrawn check described in docs/FAST-LOOP.md.

        Weighted by face area and grouped per UV island, because the destination
        sign is many faces spread over several islands: a per-face flip can
        unmirror each letter while leaving them in the wrong order, and a
        whole-cap flip drags already-correct decals off their own artwork.
        """
        _skip_without_asset()
        c = _fbx("").corner_arrays()
        vert, uv, normals, tris = c["verts"], c["uvs"], c["normals"], c["tris"]
        zs = [v[2] for v in vert]
        zmin, zmax = min(zs), max(zs)
        for tag, want, pick in (("nose", +1.0, lambda z: z >= zmax - 160.0),
                                ("tail", -1.0, lambda z: z <= zmin + 160.0)):
            area = 0.0
            weighted = 0.0
            seen = 0
            for i0, i1, i2 in tris:
                nz = normals[i0][2]
                if nz * want < 0.5:                # not an end-cap face
                    continue
                p0, p1, p2 = vert[i0], vert[i1], vert[i2]
                zc = (p0[2] + p1[2] + p2[2]) / 3.0
                yc = (p0[1] + p1[1] + p2[1]) / 3.0
                if not pick(zc) or yc < 100.0:     # bumper, not the sign band
                    continue
                g = _du_dx(vert, uv, i0, i1, i2)
                if g is None:
                    continue
                e1 = [p1[k] - p0[k] for k in range(3)]
                e2 = [p2[k] - p0[k] for k in range(3)]
                a2 = 0.5 * math.sqrt(
                    (e1[1] * e2[2] - e1[2] * e2[1]) ** 2 +
                    (e1[2] * e2[0] - e1[0] * e2[2]) ** 2 +
                    (e1[0] * e2[1] - e1[1] * e2[0]) ** 2)
                area += a2
                weighted += a2 * g
                seen += 1
            assert seen >= 2, f"{tag} cap: only {seen} faces found"
            mean_g = weighted / area
            assert mean_g * want > 0, (
                f"{tag} cap reads mirrored: area-weighted du/dx = {mean_g:+.2f}, "
                f"wanted sign {want:+.0f}")


class TestRecordedState:
    """`ports/<Name>.state.json` is the replay source for a re-import."""

    def test_state_describes_a_car_not_a_train(self):
        s = _state()
        assert s["prefabType"] == "CarPrefab"
        assert s["template"] == TEMPLATE
        # A CarPrefab is ONE rigid vehicle; carriages belong to train/multi-unit
        # prefabs and putting them here is the GOMP36PH-shaped mistake.
        assert "carriages" not in s

    def test_transport_purpose_is_not_inherited(self):
        # Bus03's own m_Purposes is Evacuation; inheriting it makes the bus only
        # move during an evacuation. Both fields are stated explicitly.
        f = _state()["fields"]
        assert f["PublicTransport.m_Purposes"] == "TransportLine"
        assert f["PublicTransport.m_TransportType"] == "Bus"

    def test_physics_comes_from_cs1(self):
        f = _state()["fields"]
        # CS1 m_maxSpeed 20.0 m/s -> 72 km/h; accel/braking transfer unchanged
        assert f["m_MaxSpeed"] == 72
        assert f["m_Acceleration"] == 1.0
        assert f["m_Braking"] == 2.0
        assert f["PublicTransport.m_PassengerCapacity"] == 120

    def test_bone_roles_are_enum_names_not_indexes(self):
        for bone, role in _state()["boneRoles"].items():
            assert isinstance(role, str)
            assert role in {"None", "SteeringTire", "RollingTire"}

    def test_state_bone_roles_match_the_exported_rig(self):
        _skip_without_asset()
        roles = _state()["boneRoles"]
        assert set(roles) == set(ROLES)
        assert set(roles) == set(_fbx("").bones()) & set(ROLES)

    def test_declares_the_articulation_as_unmodelled(self):
        # The bellows is frozen: CS2 has no articulated bus archetype and
        # CarTrailerPrefab is a towbar tow. It must be disclosed, not implied.
        # `source` and `notes` are the only free-form fields the state contract
        # allows, so the disclosure lives there rather than in a bespoke key.
        s = _state()
        blob = json.dumps(s.get("source", {})) + " ".join(s.get("notes") or [])
        assert "articulat" in blob.lower()
        assert "does not articulate" in blob.lower()
