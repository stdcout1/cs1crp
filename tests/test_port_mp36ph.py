"""The GO Transit MP36PH port: CS1 workshop 1757945945 -> CS2 `GOMP36PH`.

Two layers, like test_vanilla_train_spec.py:

* Offline (always runs): the asset folder the importer reads. Name shape, the
  rig in the FBX, the texture set. Every one of these failed silently once:
  `GO_MP36PH` imported *nothing* because `AssetUtils.ParseName` split it into
  asset `GO` + suffix `_MP36PH` and rejected `GO_MP36PH_LOD1_ControlMask`.
* Live (`CS2_RUN_LIVE=1`, game in the editor with Cs2Bridge): the imported
  prefab is a train clone of NA_TrainPassengerEngine01, its mesh carries the
  rig with the vanilla bone roles, and the port's stats are applied.
"""
from __future__ import annotations

import json
import os
import re

import pytest

from fbxbin import FbxFile
from test_bridge import bridge_alive, http_json

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
NAME = "GOMP36PH"
ASSET = os.path.join(ROOT, "ProjectFiles", NAME)
TEMPLATE = "NA_TrainPassengerEngine01"

# Roles the runtime reads (vanilla NA engine wiring; see test_vanilla_train_spec).
ROLES = {
    f"{NAME}_RootBone": "None",
    f"{NAME}_BogieFront": "TrainBogie",
    f"{NAME}_BogieRear": "TrainBogie",
    f"{NAME}_WalkwayRear": "VehicleConnection",
}

# Port stats: the CS1 asset's own diesel figures, not the vanilla 320 km/h electric.
# `m_MaxSpeed` is km/h and CS1 stores m/s, so 24.0 * 3.6 = 86.4; acceleration and
# braking are m/s^2 in both games and transfer unchanged. See
# docs/MP36PH-PHYSICS.md for the evidence and tests/test_mp36ph_physics.py for the
# drift check against that table.
STATS = {"m_MaxSpeed": 86.4, "m_EnergyType": "Fuel", "m_Acceleration": 1.0, "m_Braking": 2.0}


def _skip_without_asset():
    if not os.path.isdir(ASSET):
        pytest.skip(f"asset folder not present: {ASSET}")


def _settings():
    with open(os.path.join(ASSET, "settings.json"), encoding="utf-8") as fh:
        return json.load(fh)


def _fbx(suffix=""):
    return FbxFile.load(os.path.join(ASSET, f"{NAME}{suffix}.fbx"))


def _triangles(fbx):
    # PolygonVertexIndex ends every polygon with a negated index; triangulated
    # export means one such entry per triangle, but count by fan to be exact.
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
    # The FBX is cm-baked: raw vertex units are centimetres, the importer's 0.01
    # unit scale makes them metres. bbox -> (width x, height y, length z).
    lo, hi = fbx.mesh_bounds()
    return tuple((h - l) / 100.0 for l, h in zip(lo, hi))


class TestAssetFolder:
    def test_asset_name_has_no_underscore(self):
        # AssetUtils.ParseName splits on '_' (theme_name_L#_WxD_Sub##_LOD#_mat_suffix).
        # An underscore inside the name turns the tail into a suffix and the
        # LOD1 texture name then fails ValidateFileName: the whole folder is
        # skipped with "0 root prefabs" and no error from the import call.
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

    @pytest.mark.parametrize("lod", ["LOD1", "LOD2"])
    def test_lods_share_the_main_textures(self, lod):
        # The validator warns prop.lod-textures-unshared when a LOD mesh has neither
        # its own textures nor a sharedAssets slot naming `_LODn_`.
        _skip_without_asset()
        shared = _settings()["sharedAssets"]
        for slot in ("BaseColor", "Normal", "MaskMap", "ControlMask"):
            assert shared[f"{NAME}_{lod}_{slot}.png"] == f"{NAME}_{slot}.png"

    @pytest.mark.parametrize("fbx", [f"{NAME}.fbx", f"{NAME}_LOD1.fbx", f"{NAME}_LOD2.fbx"])
    def test_rig_bones_are_prefixed_with_the_asset_name(self, fbx):
        _skip_without_asset()
        f = FbxFile.load(os.path.join(ASSET, fbx))
        bones = set(f.bones())
        assert set(ROLES) <= bones, f"{fbx}: missing {set(ROLES) - bones}"


class TestLod2:
    """GOMP36PH_LOD2.fbx is authored by tools/blender/decimate_lod.py from the LOD1."""

    def test_triangle_budget(self):
        # Props.md: LOD2 is silhouette-only, <= 500 tris for very large props;
        # cs2_asset_validate_prop rejects anything outside 10-500.
        _skip_without_asset()
        tris = _triangles(_fbx("_LOD2"))
        assert 10 <= tris <= 500, f"LOD2 has {tris} triangles"
        assert tris < _triangles(_fbx("_LOD1")) < _triangles(_fbx())

    def test_every_bone_still_owns_vertices(self):
        # A bone with an empty cluster can be dropped by the native FBX importer, and
        # the prefab's bone roles (TrainBogie, VehicleConnection) go with it.
        _skip_without_asset()
        clusters = _fbx("_LOD2").skin_clusters()
        assert {c[0] for c in clusters} == set(ROLES)
        assert all(c[1] > 0 for c in clusters), clusters

    def test_rig_matches_lod1(self):
        _skip_without_asset()
        lod1, lod2 = _fbx("_LOD1"), _fbx("_LOD2")
        assert lod2.bones() == lod1.bones()
        assert [lod2.model_transform(m) for m in lod2.models()] == \
               [lod1.model_transform(m) for m in lod1.models()]

    def test_bbox_equals_lod1(self):
        # Same extent as the LOD1 so the prop does not change size at the switch.
        _skip_without_asset()
        lo1, hi1 = _fbx("_LOD1").mesh_bounds()
        lo2, hi2 = _fbx("_LOD2").mesh_bounds()
        for a, b in zip(list(lo1) + list(hi1), list(lo2) + list(hi2)):
            assert abs(a - b) <= 0.5, (lo1, hi1, lo2, hi2)


# Vanilla oracles. The NA engine is the prefab GOMP36PH is cloned from (TEMPLATE);
# its mesh bounds come from a live game dump (scratch/na_mesh.json, "NA_TrainPassengerEngine01
# Mesh" m_Bounds: x +-1.570781, y 0..4.550243, z -9.200106..9.607061). The EU coach is
# COACH_GEOMETRY in test_vanilla_train_spec.py (EU_TrainPassengerCar01 Mesh).
NA_ENGINE_DIMS_M = (3.141562, 4.550243, 18.807167)   # width, height, length
EU_COACH_DIMS_M = (2.778284, 4.489047, 19.997006)


class TestScale:
    """Scale oracle for an ExistingPrefab import: the validator's 1.8 m citizen hint
    does not apply to a train, so compare with the shipped CS2 passenger cars."""

    def test_fbx_is_cm_baked(self):
        # A metre-baked export would be 100x too small after the importer's 0.01 scale.
        _skip_without_asset()
        lo, hi = _fbx().mesh_bounds()
        assert 1700 < hi[2] - lo[2] < 2100, "raw FBX length is ~1881 units (cm) for an 18.8 m loco"

    def test_ground_pivot_and_centred_on_z(self):
        _skip_without_asset()
        lo, hi = _fbx().mesh_bounds()
        assert abs(lo[1]) < 0.01, "main mesh sits on y = 0"
        assert abs(lo[2] + hi[2]) < 1.0, "pivot is mid-length so the bogies sit symmetrically"

    def test_length_matches_vanilla_na_engine(self):
        # Not a fit: conform ran with placement "free" and no scale target, so a match
        # is independent evidence that the CS1 source was authored at true scale.
        _skip_without_asset()
        w, h, l = _dims_m(_fbx())
        nw, nh, nl = NA_ENGINE_DIMS_M
        assert abs(l - nl) / nl < 0.03, f"length {l:.3f} m vs NA engine {nl:.3f} m"
        assert abs(h - nh) / nh < 0.12, f"height {h:.3f} m vs NA engine {nh:.3f} m"
        assert abs(w - nw) / nw < 0.15, f"width {w:.3f} m vs NA engine {nw:.3f} m"

    def test_size_is_within_a_vanilla_coach(self):
        _skip_without_asset()
        w, h, l = _dims_m(_fbx())
        for got, want, axis in zip((w, h, l), EU_COACH_DIMS_M, ("width", "height", "length")):
            assert abs(got - want) / want < 0.10, f"{axis} {got:.3f} m vs EU coach {want:.3f} m"

    def test_bogie_spacing_is_a_railcar_not_a_toy(self):
        # NA engine bogies sit at z=+6.03 m and -6.03 m (live /bones dump); the port's
        # bogie pair sits at +5.80 / -5.76 m.
        _skip_without_asset()
        f = _fbx()
        z = {n: f.model_transform(m).get("Lcl Translation", (0, 0, 0))[2] / 100.0
             for m in f.models() for n in [f.obj_name(m)]}
        spacing = z[f"{NAME}_BogieFront"] - z[f"{NAME}_BogieRear"]
        assert 11.0 < spacing < 12.5, f"bogie spacing {spacing:.2f} m (NA engine: 12.06 m)"


class TestMaterialTemplate:
    """Open question: does a vehicle import need SurfacePostProcessor.materialTemplate?

    No. Colossal.AssetPipeline.SettingsImporter.Expand maps "*" -> "#default.Surface"
    (materialTemplate null) for every non-catalog import, and
    SurfacePostProcessor.Execute does
    `surface.template = settings.materialTemplate ?? GetMaterialTemplate(settings, surface.template)`,
    which resolves a null template to "Default" (or DefaultCutout when the BaseColor
    has alpha <= 128 under any UV-covered texel). A key is only needed to pick a
    non-default shader (DefaultDecal, Windows, ...).
    """

    def test_settings_json_sets_no_surface_override(self):
        _skip_without_asset()
        keys = set(_settings())
        assert keys == {"sharedAssets"}, f"unexpected settings keys {keys}"
        assert "materialTemplate" not in json.dumps(_settings())

    def test_basecolor_has_no_alpha_so_the_default_template_is_opaque(self):
        # SurfacePostProcessor auto-switches to DefaultCutout when the _BaseColorMap has
        # an alpha channel with a texel <= 128 under the mesh UVs. An RGBA port would
        # silently become a cutout material; this one is RGB.
        _skip_without_asset()
        Image = pytest.importorskip("PIL.Image")
        im = Image.open(os.path.join(ASSET, f"{NAME}_BaseColor.png"))
        assert im.mode in ("RGB", "L", "P") and "transparency" not in im.info, im.mode
        assert im.size == (1024, 1024)


@pytest.mark.skipif(os.environ.get("CS2_RUN_LIVE") != "1", reason="set CS2_RUN_LIVE=1 with the editor running")
class TestPortLive:
    @pytest.fixture(autouse=True)
    def _bridge(self):
        if not bridge_alive():
            pytest.skip("Cs2Bridge not reachable")

    def test_prefab_is_a_train_clone(self):
        env = http_json("/prefabs", {"source": "loaded", "filter": NAME})
        assert env["ok"], env.get("error")
        types = {p["name"]: p["prefabType"] for p in env["data"]["prefabs"]}
        assert types.get(NAME) == "MultipleUnitTrainFrontPrefab", types
        assert f"{NAME} Mesh" in types and f"{NAME}_LOD1 Mesh" in types

    @pytest.mark.parametrize("mesh", [f"{NAME} Mesh", f"{NAME}_LOD1 Mesh"])
    def test_bone_roles_match_vanilla_wiring(self, mesh):
        env = http_json("/prefab", {"prefab": mesh, "depth": 5})
        assert env["ok"], env.get("error")
        anim = next(c for c in env["data"]["components"] if c["type"] == "ProceduralAnimationProperties")
        got = {b["name"]: b["m_Type"] for b in anim["fields"]["m_Bones"]}
        assert got == ROLES

    def test_port_stats(self):
        env = http_json("/prefab", {"prefab": NAME, "depth": 2})
        assert env["ok"], env.get("error")
        fields = env["data"]["prefabFields"]
        for k, v in STATS.items():
            assert fields[k] == v, f"{k}={fields[k]!r}, want {v!r}"
