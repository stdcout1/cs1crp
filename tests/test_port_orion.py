"""The TTC Orion VII port: CS1 workshop 2520548131 -> CS2 `TTCOrionVII`.

Offline only. Every test here reads the asset folder the importer will read, or
the rig spec, or the state file; none of them needs the game, the bridge or a
build. The one thing this file deliberately does NOT claim is that the prefab
comes up right in a city -- that is a live read-back and belongs to the parent.

Two defects this file exists to keep dead, both of which were live commits:

* the tail destination sign rendering right-to-left, and
* `reflect_rect_uvs` reflecting UV *corners* about a single rect-wide centre,
  which sheared any island a rect bisected.

The second is the interesting one: with the old implementation the *aggregate*
handedness metric (`measure_handedness`) read exactly the same before and after
the "repair", so it could not see the bug at all. These tests therefore pin the
per-island facts the fix depends on rather than a single summary number.
"""
from __future__ import annotations

import json
import os
import re

import pytest

from fbxbin import FbxFile

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
NAME = "TTCOrionVII"
ASSET = os.path.join(ROOT, "ProjectFiles", NAME)
SPEC = os.path.join(ROOT, "ports", f"{NAME}.rig.json")
STATE = os.path.join(ROOT, "ports", f"{NAME}.state.json")
RECON = os.path.join(ROOT, "out/recon/TTCOrionVII/meshes/Group_032.obj")

# The rig, as exported. Roles are what the runtime reads: ObjectInterpolateSystem
# spins a RollingTire by dot(x3,y3)/max(0.01, bone.y) and steers a SteeringTire,
# so the front axle MUST be SteeringTire or the bus cannot turn its wheels.
ROLES = {
    f"{NAME}_RootBone": "None",
    f"{NAME}_TireFront_L": "SteeringTire",
    f"{NAME}_TireFront_R": "SteeringTire",
    f"{NAME}_TireRear_L": "RollingTire",
    f"{NAME}_TireRear_R": "RollingTire",
}

# CS1 VehicleInfo.m_maxSpeed is 20.0 m/s; CS2 wants km/h, so 20 * 3.6 = 72.
STATS = {"m_MaxSpeed": 72.0, "m_EnergyType": "Fuel",
         "m_Acceleration": 1.0, "m_Braking": 2.0}

# The two destination-sign islands in the BODY atlas (512x512), measured on the
# source dump. They are disjoint and each belongs to one end of the bus. Their
# boundaries are load-bearing: the first rect tried (u 0.225..0.495) started
# 0.0258 inside the left one and ended 0.0002 inside the right one, so it
# half-moved both.
SIGN_SPAN_ZPLUS = (0.2528, 0.4912)   # the island whose faces are at FBX z = +593.5
SIGN_SPAN_ZMINUS = (0.0029, 0.2485)  # the island whose faces are at FBX z = -596.9

# z=+ is the nose. The other horizontal band contains the tail lights;
# the small route-number screen at the rear is a *separate*, rotated patch.


def _skip_without_asset():
    if not os.path.isdir(ASSET):
        pytest.skip(f"asset folder not present: {ASSET}")


def _fbx(suffix=""):
    return FbxFile.load(os.path.join(ASSET, f"{NAME}{suffix}.fbx"))


def _spec():
    with open(SPEC, encoding="utf-8") as fh:
        return json.load(fh)


def _state():
    with open(STATE, encoding="utf-8") as fh:
        return json.load(fh)


def _bone_heads_m(fbx):
    """{bone name: (x, y, z)} in metres, from each LimbNode's Lcl Translation.

    The FBX is cm-baked, so the raw translation is centimetres.
    """
    out = {}
    for model in fbx.models("LimbNode"):
        t = fbx.model_transform(model).get("Lcl Translation")
        if t:
            out[fbx.obj_name(model)] = tuple(c / 100.0 for c in t)
    return out


def _sign_corners(fbx, z_cm):
    """(xs, us) for every UV corner of the destination-sign faces at one end.

    The sign band is the strip above y = 245 cm at each end plane, which is where
    the rollsign box sits; nothing else is that high *and* on an end plane.
    """
    ca = fbx.corner_arrays(0)
    verts, uvs, tris = ca["verts"], ca["uvs"], ca["tris"]
    xs, us = [], []
    for tri in tris:
        if all(abs(verts[i][2] - z_cm) < 1.0 for i in tri) and \
                all(verts[i][1] > 245 for i in tri):
            for i in tri:
                xs.append(verts[i][0])
                us.append(uvs[i][0])
    return xs, us


class TestAssetFolder:
    def test_name_has_no_underscore(self):
        # AssetUtils.ParseName splits on '_'; an underscore in the name makes the
        # tail a suffix and the folder imports as 0 root prefabs with no error.
        assert "_" not in NAME
        assert re.fullmatch(r"[A-Za-z0-9]+", NAME)

    def test_every_file_belongs_to_this_asset(self):
        _skip_without_asset()
        for f in os.listdir(ASSET):
            if f == "settings.json":
                continue
            assert os.path.splitext(f)[0].split("_")[0] == NAME, f

    def test_texture_set_is_complete(self):
        # The reduced mesh uses the *main* UVs. Its old 128px maps would
        # override the shared atlas and put wheel art on a side panel.
        _skip_without_asset()
        with open(os.path.join(ASSET, "settings.json")) as f:
            aliases = json.load(f)["sharedAssets"]
        for slot in ("BaseColor", "Normal", "MaskMap", "ControlMask", "Emissive"):
            src, lod = f"{NAME}_{slot}.png", f"{NAME}_LOD1_{slot}.png"
            assert os.path.isfile(os.path.join(ASSET, src))
            assert not os.path.exists(os.path.join(ASSET, lod))
            assert aliases[lod] == src


class TestRig:
    def test_bones_are_prefixed_and_complete(self):
        for suffix in ("", "_LOD1"):
            bones = set(_fbx(suffix).bones())
            assert set(ROLES) <= bones, (suffix, set(ROLES) - bones)

    def test_every_bone_owns_vertices(self):
        # An empty cluster can be dropped by the native importer, and the bone's
        # role (SteeringTire) goes with it. skin_clusters() yields 3-tuples.
        for suffix in ("", "_LOD1"):
            clusters = {name: n for name, n, _rigid in _fbx(suffix).skin_clusters()}
            assert set(clusters) == set(ROLES), suffix
            assert all(v > 0 for v in clusters.values()), clusters

    def test_bone_roles_are_front_steer_rear_roll(self):
        assert _state()["boneRoles"] == ROLES

    def test_tyre_bones_sit_at_axle_height_not_on_the_ground(self):
        # bone.y is the tyre RADIUS in ObjectInterpolateSystem (the spin and the
        # steering-radius atan both divide by it), so a bone left at y=0 would be
        # clamped to the 0.01 floor and spin ~50x too fast.
        heads = _bone_heads_m(_fbx())
        for bone in ("TireFront_L", "TireFront_R", "TireRear_L", "TireRear_R"):
            assert f"{NAME}_{bone}" in heads, bone
            head = heads[f"{NAME}_{bone}"]
            # y is the height, which in the exported FBX file space is the SECOND
            # component (x across, y up, z along the vehicle).
            assert 0.30 < head[1] < 0.70, (bone, head)

    def test_rig_exports_the_source_topology_unchanged(self):
        # 4543 verts / 3375 tris is the CS1 mesh exactly. A rig that merged or
        # split geometry would change these, and it is the evidence that the
        # left-rear-wheel grille is inherited from the source rather than made by
        # the rig. corner_arrays() is per-CORNER, so count unique vertices.
        f = _fbx()
        assert len(f.vertices()) == 4543
        assert len(f.corner_arrays(0)["tris"]) == 3375


class TestDestinationSigns:
    """The tail sign read right-to-left; both signs now read in order.

    Direction here is `corr(x, u)` over one sign's corners: a sign drawn on a face
    normal to -Z is seen from the back, so the two ends want OPPOSITE signs. The
    source dump is the reference for "as authored"; the exported mesh must match it
    on the tail and be flipped on the nose, which is what the rig rect does.
    """

    def test_rear_54_reads_in_the_reviewed_order(self):
        from PIL import Image
        import hashlib
        # Shown left-to-right on the bus by rotating this vertical slot.
        # Neither of the full-width UV bands tests these six corners.
        arr = _fbx().corner_arrays()
        corners = [(x, (1-v)*512) for (x, y, z), (u, v) in zip(arr["verts"], arr["uvs"])
                   if abs(z+597.99) < .02 and 433 < u*512 < 451 and 40 < (1-v)*512 < 74]
        assert len(corners) == 6 and min(corners)[1] < max(corners)[1]
        with Image.open(os.path.join(ASSET, f"{NAME}_BaseColor.png")) as atlas:
            slot = atlas.convert("RGB").crop((433, 40, 451, 74))
            assert hashlib.sha256(slot.tobytes()).hexdigest() == "0a7e1c470e9216951cbd2064dcc610f65f8d27a9c32b982873303019c6c6d47d"

    def test_one_rect_per_sign_island_and_none_bisects(self):
        # ONE rect for both islands was the original bug: a rect that spans the gap
        # bisected the island on the side it started inside and clipped the other
        # by 0.0002, so one end came out right and the other stayed reversed.
        spec = _spec()
        body = next(l for l in spec["lods"] if l["name"] == NAME)
        rects = body["uvFixRects"]
        assert len(rects) == 2, f"want one rect per sign island, got {rects}"
        for span in (SIGN_SPAN_ZPLUS, SIGN_SPAN_ZMINUS):
            holders = [r for r in rects if r[0] <= span[0] and span[1] <= r[1]]
            assert len(holders) == 1, f"island {span} must be wholly inside exactly one rect"
            # ...and no OTHER rect may reach into it.
            for r in rects:
                if r is holders[0]:
                    continue
                assert r[1] <= span[0] or r[0] >= span[1], f"rect {r} overlaps island {span}"


    def test_exported_sign_spans_are_unchanged_by_the_reflection(self):
        # A reflection about the island's own centre keeps the island in its own
        # atlas slot. If a span moves, the reflection used a shared centre (the
        # old bug) and the sign is now sampling somebody else's artwork.
        _skip_without_asset()
        f = _fbx()
        for z, want in ((593.5, SIGN_SPAN_ZPLUS), (-596.9, SIGN_SPAN_ZMINUS)):
            _xs, us = _sign_corners(f, z)
            assert abs(min(us) - want[0]) < 0.002, (z, min(us), want)
            assert abs(max(us) - want[1]) < 0.002, (z, max(us), want)

    def test_the_two_ends_run_opposite_ways(self):
        # MEASURED on the accepted build: corr(x, u) is +1.0000 at the z=+ island
        # and -1.0000 at the z=- island. They are drawn on end faces that look in
        # opposite directions, so opposite signs are what "both read left-to-right"
        # looks like in UV space. Equal signs means one of them is mirrored on screen.
        _skip_without_asset()
        f = _fbx()
        signs = []
        for z in (593.5, -596.9):
            xs, us = _sign_corners(f, z)
            mx, mu = sum(xs) / len(xs), sum(us) / len(us)
            cov = sum((a - mx) * (b - mu) for a, b in zip(xs, us))
            signs.append(1 if cov > 0 else -1)
        assert signs[0] != signs[1], f"both signs run the same way: {signs}"

    def test_both_signs_were_mirrored_in_the_source_and_are_now_flipped(self):
        # Ground truth from the CS1 dump: corr(x, u) is NEGATIVE over the obj
        # z=+5.935 sign faces and POSITIVE over the z=-5.969 ones -- i.e. both ends
        # are mirrored as authored, in opposite senses, which is why one rect was
        # never enough and why one end kept reading backwards after the first fix.
        # After the two rects the export has the opposite sense at both ends.
        if not os.path.exists(RECON):
            pytest.skip("recon dump not present")
        obj_v, obj_vt, obj_f = [], [], []
        with open(RECON, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                t = line.split()
                if not t:
                    continue
                if t[0] == "v":
                    obj_v.append([float(x) for x in t[1:4]])
                elif t[0] == "vt":
                    obj_vt.append([float(x) for x in t[1:3]])
                elif t[0] == "f":
                    obj_f.append([(int(p.split("/")[0]) - 1, int(p.split("/")[1]) - 1) for p in t[1:]])

        def src_corr(z):
            xs, us = [], []
            for face in obj_f:
                pts = [obj_v[i] for i, _j in face]
                if all(abs(p[2] - z) < 0.01 for p in pts) and all(p[1] > 2.45 for p in pts):
                    for i, j in face:
                        xs.append(obj_v[i][0])
                        us.append(obj_vt[j][0])
            assert xs, f"no source sign faces at z={z}"
            mx, mu = sum(xs) / len(xs), sum(us) / len(us)
            return sum((a - mx) * (b - mu) for a, b in zip(xs, us))

        assert src_corr(5.935) < 0, "source z=+ island is not mirrored; this test is stale"
        assert src_corr(-5.969) > 0, "source z=- island is not mirrored; this test is stale"

        _skip_without_asset()
        f = _fbx()
        for z, src in ((593.5, src_corr(5.935)), (-596.9, src_corr(-5.969))):
            xs, us = _sign_corners(f, z)
            mx, mu = sum(xs) / len(xs), sum(us) / len(us)
            cov = sum((a - mx) * (b - mu) for a, b in zip(xs, us))
            assert cov * src < 0, f"sign at z={z} was not flipped (source {src:+.2f}, export {cov:+.0f})"

    def test_the_two_sign_islands_do_not_overlap_in_the_atlas(self):
        # They are side by side in the top strip, z=+ island on the right.
        assert SIGN_SPAN_ZMINUS[1] < SIGN_SPAN_ZPLUS[0], (SIGN_SPAN_ZPLUS, SIGN_SPAN_ZMINUS)


class TestReflectionIsPerIsland:
    """Pins the helper's contract in tools/blender/rig_orion.py, not a Blender run.

    `reflect_rect_uvs` takes a bpy mesh, so the invariants worth pinning are the
    ones that broke: the unit of repair is the UV island, and an island a rect
    bisects is reported rather than half-moved.
    """

    def _func(self):
        path = os.path.join(ROOT, "tools", "blender", "rig_orion.py")
        if not os.path.exists(path):
            pytest.skip("rig helper not present")
        with open(path, encoding="utf-8") as fh:
            return fh.read()

    def test_it_groups_corners_into_islands(self):
        src = self._func()
        assert "def uv_islands(" in src
        assert "def reflect_rect_uvs(" in src

    def test_it_reflects_whole_islands_about_their_own_centre(self):
        body = self._func()
        i = body.index("def reflect_rect_uvs(")
        j = body.index("def measure_handedness(")
        fn = body[i:j]
        # Reflects per island, using a centre computed from that island...
        assert "for isl in inside" in fn
        assert "c = (min(us) + max(us)) / 2.0" in fn
        # ...and never moves a partially covered one.
        assert "partialIslands" in fn
        assert "n_in == len(isl)" in fn

    def test_a_bisected_island_is_reported_not_applied(self):
        body = self._func()
        i = body.index("def reflect_rect_uvs(")
        fn = body[i:]
        # The partial branch must collect, not reflect: the word "inside" only
        # ever appears appended to partialIslands inside that branch.
        branch = fn[fn.index("n_in == len(isl)"):fn.index("for isl in inside")]
        assert "partial.append" in branch
        assert "uv = (" not in branch


class TestStateFile:
    """ports/<Name>.state.json, the replay source the parent applies by hand."""

    def test_required_keys_are_present(self):
        s = _state()
        for key in ("asset", "preset", "template", "prefabType", "fields", "boneRoles"):
            assert key in s, key
        assert s["asset"] == NAME
        assert s["preset"] == "ExistingPrefab"
        # The template must not be the asset itself, or the import clones the port
        # onto itself and there is nothing to override.
        assert s["template"] and s["template"] != NAME

    def test_prefab_type_is_the_bare_class_name(self):
        # PREFAB_FAMILIES keys on the bare name; "Game.Prefabs.CarPrefab" is not
        # in it and vehicle_state.py rejects the file.
        assert re.fullmatch(r"[A-Za-z]+Prefab", _state()["prefabType"])

    def test_physics_comes_from_the_asset_not_the_template(self):
        fields = _state()["fields"]
        for k, v in STATS.items():
            assert fields[k] == v, (k, fields.get(k))
        # 72 km/h, not the template's 150: the CS1 figure is 20 m/s.
        assert fields["m_MaxSpeed"] != 150.0

    def test_public_transport_fields_are_declared(self):
        # A Bus03 clone inherits PublicTransportPurpose.Evacuation, and
        # PublicTransport.cs only emits the transport-line tags when the purpose
        # includes TransportLine -- so a bus clone otherwise never gets a line.
        fields = _state()["fields"]
        assert fields["PublicTransport.m_Purposes"] == "TransportLine"
        assert fields["PublicTransport.m_TransportType"] == "Bus"
        assert fields["PublicTransport.m_PassengerCapacity"] == 40

    def test_no_carriage_list_for_a_rigid_bus(self):
        # A CarPrefab has no VehicleCarriageElement graph; a carriages list here
        # would be copied into a prefab that cannot use it.
        s = _state()
        assert not s.get("carriages")
        assert "m_Carriages" not in s["fields"]

    def test_every_non_schema_key_lives_under_notes(self):
        # vehicle_state.py refuses an unknown top-level key, which is why the
        # prose blocks moved into notes[].
        allowed = {"asset", "preset", "template", "prefabType", "fields",
                   "boneRoles", "carriages", "source", "notes"}
        assert set(_state()) <= allowed, set(_state()) - allowed
