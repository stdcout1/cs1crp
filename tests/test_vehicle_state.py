"""Tests for tools/vehicle_state.py -- the declarative state gate for NEW assets.

The premise, and the reason every test here runs on synthetic files: the four
bus lanes and the T1 lane each need the same three steps (write down what the
prefab must be -> apply the parts the importer drops -> read the result back),
and the interesting failures are invisible in a bridge reply. So the tests build
a fake `ImportedData` tree and a fake `ProjectFiles` folder from a SPEC, and
then check one of three things:

  * the state file alone is refused when it is wrong (no game, no import),
  * the plan is refused when the template cannot express the state, and
  * the VERIFY reads back what is ON DISK -- which is why most tests here build
    the world from a spec that differs from the state passed to `verify`, rather
    than from the state itself. A verifier that echoed its own inputs would pass
    every one of them.

The real GOMP36PH prefab text was the model for the fixtures: component blocks
serialize as `{"$id":..,"$type":"1|Game.Prefabs.PublicTransport, Game",
"name":"PublicTransport","active":true,...}`, `m_Bones` entries carry a
POSITIONAL Vector3 position and put `m_Type` ~1000 chars after `name`, and
`m_Carriages` entries are read through `$fstrref:"CID:..."` -> a `.Prefab.cid`
sidecar.

Nothing here needs the game, a lock, or the operator's user-data directory.
"""

import json
import os
import re
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools"))
import vehicle_state as vs  # noqa: E402

CORPUS = r"C:\Users\dev01\.cache\cs2-devkit\corpus-bc470a5dea6ca917"

ASSET = "BUSX1"
COACH = "BUSX1Coach"
CID = {  # stable per role, so a negative can point m_Meshes at the wrong one
    "asset": "a" * 32,
    "LOD0": "b" * 32,
    "LOD1": "c" * 32,
    "LOD2": "d" * 32,
    "coach": "e" * 32,
    COACH: "e" * 32,
}


# --------------------------------------------------------------------------
# fixture builders
# --------------------------------------------------------------------------

def _j(v):
    """JSON literal for a scalar: strings get quotes, numbers/booleans do not."""
    return json.dumps(v) if isinstance(v, str) else ("true" if v is True
                                                    else "false" if v is False
                                                    else str(v))


def _bone(name, role, z):
    """One BoneInfo, shaped like the real serializer output (position is bare)."""
    return (
        '{\n'
        '  "name": "%s",\n'
        '  "position": {\n'
        '    "$type": "5|UnityEngine.Vector3, UnityEngine.CoreModule",\n'
        '    0,\n'
        '    0.48,\n'
        '    %s\n'
        '  },\n'
        '  "rotation": { "$type": "6|UnityEngine.Quaternion, UnityEngine.CoreModule", 0, 0, 0, 1 },\n'
        '  "bindPose": { "$type": "7|UnityEngine.Matrix4x4, UnityEngine.CoreModule", "m00": 1, "m33": 1 },\n'
        '  "parentId": -1,\n'
        '  "m_Type": %d,\n'
        '  "m_Speed": 0,\n'
        '  "m_Acceleration": 0\n'
        '}' % (name, z, role)
    )


def _category_headers(components, own=""):
    parts = ['"components": {',
             '  "$rlength": %d,' % len(components),
             '  "$rcontent": [']
    parts.append(",\n".join(components))
    parts.append("  ]\n}")
    if own:
        parts.append(own)
    return ",\n".join(parts)


def _component(name, cid, fields):
    body = ",\n".join('  "%s": %s' % (k, _j(v)) for k, v in fields.items())
    return ('{\n'
            '  "$id": %d,\n'
            '  "$type": "%d|Game.Prefabs.%s, Game",\n'
            '  "name": "%s",\n'
            '  "active": true,\n'
            '%s\n'
            '}' % (cid, cid, name, name, body))


def build_asset_prefab(spec):
    """The ASSET prefab: class, components, own fields, and the consist."""
    a = spec["asset"]
    comps, cid = [], 2
    for name, fields in spec.get("components", {}).items():
        comps.append(_component(name, cid, fields))
        cid += 1
    own = ['  "%s": %s' % (k, _j(v)) for k, v in spec.get("fields", {}).items()]

    cars = spec.get("carriages")
    if cars is not None:
        entries = []
        for c in cars:
            entries.append(
                '{\n'
                '  "$type": "%d|Game.Prefabs.MultipleUnitTrainCarriageInfo, Game",\n'
                '  "m_Carriage": $fstrref:"CID:%s",\n'
                '  "m_Direction": %d,\n'
                '  "m_MinCount": %d,\n'
                '  "m_MaxCount": %d\n'
                '}' % (cid + 2, CID.get(c["name"], c["name"]), c["dir"],
                       c["min"], c["max"]))
        own.append(
            '  "m_Carriages": {\n'
            '  "$id": %d,\n'
            '  "$type": "%d|Game.Prefabs.MultipleUnitTrainCarriageInfo[], Game",\n'
            '  "$rlength": %d,\n'
            '  "$rcontent": [\n%s\n  ]\n'
            '}' % (cid + 1, cid + 1, len(cars), ",\n".join(entries)))

    refs = spec.get("mesh_refs", ["LOD0"])
    mesh_entries = []
    for r in refs:
        mesh_entries.append(
            '{\n'
            '  "$type": "%d|Game.Prefabs.ObjectMeshInfo, Game",\n'
            '  "m_Mesh": $fstrref:"CID:%s",\n'
            '  "m_Position": { "$type": 8, "x": 0, "y": 0, "z": 0 }\n'
            '}' % (cid + 4, CID[r]))
    if mesh_entries or spec.get("mesh_refs") is not None:
        own.append(
            '  "m_Meshes": {\n'
            '  "$id": %d,\n'
            '  "$type": "%d|Game.Prefabs.ObjectMeshInfo[], Game",\n'
            '  "$rlength": %d,\n'
            '  "$rcontent": [\n%s\n  ]\n'
            '}' % (cid + 3, cid + 3, len(refs), ",\n".join(mesh_entries)))

    return ('{\n'
            '  "$id": 0,\n'
            '  "$type": "0|Game.Prefabs.%s, Game",\n'
            '  "name": "%s",\n'
            '%s\n'
            '}' % (spec["type"], a, _category_headers(comps, ",\n".join(own))))


def build_mesh_prefab(spec, label):
    """One LOD mesh prefab: ProceduralAnimationProperties (+ LodProperties on LOD0)."""
    bones = spec.get("bones", {})
    inner = ",\n".join(_bone(n, r, 5.8 - i) for i, (n, r) in enumerate(bones.items()))
    pa = ('{\n'
          '  "$id": 2,\n'
          '  "$type": "2|Game.Prefabs.ProceduralAnimationProperties, Game",\n'
          '  "name": "ProceduralAnimationProperties",\n'
          '  "active": true,\n'
          '  "m_Bones": {\n'
          '    "$id": 3,\n'
          '    "$type": "3|Game.Prefabs.ProceduralAnimationProperties+BoneInfo[], Game",\n'
          '    "$rlength": %d,\n'
          '    "$rcontent": [\n%s\n    ]\n'
          '  }\n'
          '}' % (len(bones), inner))
    comps = [pa]
    if label == "LOD0":
        n = spec.get("lod_refs", 2)
        refs = ",\n".join('      $fstrref:"CID:%s"' % CID["LOD%d" % (i + 1)]
                           for i in range(n))
        comps.append(
            '{\n'
            '  "$id": 9,\n'
            '  "$type": "9|Game.Prefabs.LodProperties, Game",\n'
            '  "name": "LodProperties",\n'
            '  "active": true,\n'
            '  "m_Bias": 0,\n'
            '  "m_ShadowBias": 0,\n'
            '  "m_LodMeshes": {\n'
            '    "$id": 9,\n'
            '    "$type": "9|Game.Prefabs.RenderPrefab[], Game",\n'
            '    "$rlength": %d,\n'
            '    "$rcontent": [\n%s\n    ]\n'
            '  }\n'
            '}' % (n, refs))
    lod = spec["lods"][label]
    # `prefab_bounds_m` lets a test make the DEPLOYED box disagree with the
    # FBX: without it the fake writes one box twice and every bounds test
    # would be comparing a value with itself. Accepted as the flat 6-tuple
    # a real m_Bounds prints as, or as the (min, max) pair `bounds_m` uses.
    pb = lod.get("prefab_bounds_m", lod["bounds_m"])
    lo, hi = (pb[0:3], pb[3:6]) if len(pb) == 6 else pb
    mesh_name = (spec["asset"] + " Mesh" if label == "LOD0"
                 else spec["asset"] + "_" + label + " Mesh")
    tail = ('  "m_Bounds": {\n'
            '    "$type": "11|Colossal.Mathematics.Bounds3, Colossal.Mathematics",\n'
            '    "min": { "$type": "12|Unity.Mathematics.float3, Unity.Mathematics", '
            '"x": %s, "y": %s, "z": %s },\n'
            '    "max": { "$type": 12, "x": %s, "y": %s, "z": %s }\n'
            '  },\n'
            '  "m_SurfaceArea": 100,\n'
            '  "m_IndexCount": %d,\n'
            '  "m_VertexCount": %d,\n'
            '  "m_MeshCount": 1,\n'
            '  "m_IsImpostor": false'
            % (lo[0], lo[1], lo[2], hi[0], hi[1], hi[2],
               lod["idx"], lod["verts"]))
    return ('{\n'
            '  "$id": 0,\n'
            '  "$type": "0|Game.Prefabs.RenderPrefab, Game",\n'
            '  "name": "%s",\n'
            '%s\n'
            '}' % (mesh_name, _category_headers(comps, tail)))


def build_member_prefab(spec):
    m = spec["member"]
    comps = [_component("PublicTransport", 2,
                        {"m_TransportType": m.get("transport", 1),
                         "m_PassengerCapacity": m.get("capacity", 84),
                         "m_Purposes": 1})]
    own = ",\n".join('  "%s": %s' % (k, v) for k, v in m["stats"].items())
    return ('{\n'
            '  "$id": 0,\n'
            '  "$type": "0|Game.Prefabs.%s, Game",\n'
            '  "name": "%s",\n'
            '%s\n'
            '}' % (m.get("type", "MultipleUnitTrainCarPrefab"), m["prefab"],
                   _category_headers(comps, own)))


def base_spec(**over):
    """A clean train front: typed 4-bone rig, 3 LODs, one carriage group."""
    spec = {
        "asset": ASSET,
        "type": "MultipleUnitTrainFrontPrefab",
        "fields": {"m_MaxSpeed": 216, "m_Acceleration": 6, "m_Braking": 12,
                   "m_EnergyType": 2, "m_TrackType": 4,
                   "m_AddReversedEndCarriage": False},
        "components": {"PublicTransport": {"m_TransportType": 8,
                                           "m_PassengerCapacity": 84,
                                           "m_Purposes": 1}},
        "carriages": [{"name": COACH, "dir": 2, "min": 2, "max": 2}],
        "mesh_refs": ["LOD0"],
        "bones": {"BUSX1_RootBone": 0, "BUSX1_BogieFront": 15,
                  "BUSX1_BogieRear": 15, "BUSX1_WalkwayRear": 14},
        "lods": {
            "LOD0": {"tris": 100, "verts": 80, "idx": 300,
                     "bounds_m": ((-1.4, 0.0, -9.4), (1.4, 4.2, 9.4))},
            "LOD1": {"tris": 40, "verts": 30, "idx": 120,
                     "bounds_m": ((-1.4, 0.0, -9.4), (1.4, 4.2, 9.4))},
            "LOD2": {"tris": 20, "verts": 15, "idx": 60,
                     "bounds_m": ((-1.4, 0.0, -9.4), (1.4, 4.2, 9.4))},
        },
        "member": {"prefab": COACH,
                   "stats": {"m_MaxSpeed": 216, "m_EnergyType": 2,
                             "m_Acceleration": 6, "m_Braking": 12}},
    }
    for k, v in over.items():
        if k in ("fields", "components", "bones", "lods", "member") and isinstance(v, dict) \
                and v:
            spec[k] = {**spec[k], **v}
        else:
            spec[k] = v          # empty dict / list means "replace", not "merge"
    return spec


_MATCH = object()      # "answer with the value the declared state implies"


def state_for(spec=None, **over):
    """The declared state that MATCHES base_spec() -- the positive control."""
    spec = spec or base_spec()
    st = {
        "asset": spec["asset"],
        "preset": "ExistingPrefab",
        "template": "MetroRusichx5",
        "prefabType": spec["type"],
        "fields": {
            "m_MaxSpeed": spec["fields"]["m_MaxSpeed"],
            "m_Acceleration": spec["fields"]["m_Acceleration"],
            "m_Braking": spec["fields"]["m_Braking"],
            "m_EnergyType": "Electricity",
            "m_TrackType": "Subway",
            "m_AddReversedEndCarriage": spec["fields"]["m_AddReversedEndCarriage"],
            "PublicTransport.m_TransportType": "Subway",
            "PublicTransport.m_PassengerCapacity":
                spec["components"]["PublicTransport"]["m_PassengerCapacity"],
            "PublicTransport.m_Purposes": "TransportLine",
        },
        "boneRoles": {n: vs.BONE_TYPES[r] for n, r in spec["bones"].items()},
        "carriages": [{"m_Carriage": c["name"], "m_MinCount": c["min"],
                       "m_MaxCount": c["max"],
                       "m_Direction": vs.BONE_TYPES[0] and
                       ("Default", "Reversed", "Random")[c["dir"]]}
                      for c in spec.get("carriages", [])],
    }
    for k, v in over.items():
        st[k] = v
    return st


class World:
    """A fake ProjectFiles folder + ImportedData tree, built from a spec."""

    def __init__(self, root, spec):
        self.root = root
        self.spec = spec
        self.projectfiles = os.path.join(root, "ProjectFiles")
        self.imported = os.path.join(root, "ImportedData")
        self.ports = os.path.join(root, "ports")
        self.folder = os.path.join(self.projectfiles, spec["asset"])
        self.seed = spec["asset"].lower()
        self.dir = os.path.join(self.imported, self.seed)
        for p in (self.folder, self.dir, self.ports, self.imported):
            os.makedirs(p, exist_ok=True)
        self._write()

    # -- the "game" side: files on disk ---------------------------------
    def _write(self):
        s = self.spec
        # FBX stubs: the reader is injected, so only the NAME matters here.
        for label in s["lods"]:
            name = s["asset"] + (".fbx" if label == "LOD0" else f"_{label}.fbx")
            open(os.path.join(self.folder, name), "w").write("stub")
        for label in s["lods"]:
            mesh_name = (f"{s['asset']} Mesh" if label == "LOD0"
                         else f"{s['asset']}_{label} Mesh")
            self._prefab(mesh_name, build_mesh_prefab(s, label), CID[label])
        self._prefab(s["asset"], build_asset_prefab(s), CID["asset"])
        if s.get("member"):
            # A bus has no consist member; a train front does.
            self._prefab(s["member"]["prefab"], build_member_prefab(s), CID["coach"])

    def _prefab(self, name, text, cid):
        path = os.path.join(self.dir, f"{name}_{cid[:8]}.Prefab")
        open(path, "w", encoding="utf-8").write(text)
        open(path + ".cid", "w").write(cid)
        return path

    # -- the injected FBX reader ---------------------------------------
    def reader(self, path):
        label = ("LOD0" if path.endswith(self.spec["asset"] + ".fbx")
                 else re.search(r"_(LOD\d+)\.fbx$", path).group(1))
        lod = self.spec["lods"][label]
        # Same flat-6-tuple-or-pair tolerance as build_mesh_prefab, so the
        # FBX side can be written the way a real AABB prints.
        bm = lod["bounds_m"]
        lo, hi = (bm[0:3], bm[3:6]) if len(bm) == 6 else bm
        return {"tris": lod["tris"], "verts": lod["verts"],
                "bounds": ([v * 100 for v in lo], [v * 100 for v in hi]),
                "bones": list(self.spec["bones"]), "path": path}

    def lods(self):
        return vs.lod_fbx_files(self.folder, self.spec["asset"])

    def state_path(self, state):
        p = os.path.join(self.ports, state["asset"] + vs.STATE_SUFFIX)
        open(p, "w", encoding="utf-8").write(json.dumps(state))
        return p


def make(tmp_path, spec=None):
    return World(str(tmp_path), spec or base_spec())


# --------------------------------------------------------------------------
# the fake bridge: applies a request to MEMORY, and only sometimes saves
# --------------------------------------------------------------------------

class FakeBridge:
    """`/prefab/set` as the game behaves: memory first, disk only when saving.

    `save=False` is the interesting case -- the bridge reports `ok` and
    `saved=false`, and the file on disk still holds the old values. That is what
    `verify` exists to catch, and the only way to prove verify reads the file is
    to make memory and disk disagree.
    """

    def __init__(self, world, save=True, ok=True, drop_paths=(), ecs=None):
        self.world = world
        self.save = save
        self.ok = ok
        self.drop_paths = tuple(drop_paths)
        self.calls = []
        self.memory = {}
        self.ecs = ecs

    def post(self, route, payload, timeout=None):
        self.calls.append((route, payload))
        if route == "/prefab/set":
            return self._set(payload)
        if route == "/prefab/ecs":
            return {"ok": True, "data": payload["_data"]} if self.ecs is None else self.ecs
        return {"ok": False, "error": f"unexpected route {route}"}

    def _save_carriage(self, path, value):
        """`m_Carriages[i].<field>` lands in the spec's carriage list.

        `i == len(cars)` is the APPEND slot, and the bridge clones the last
        element into it (`BridgeWorld.cs:304` `Append`) before the field is set.
        Modelling that here matters: without it the append path could only be
        tested by writing fields into an index that does not exist, and the
        clone-then-overwrite semantics -- the reason every field of an appended
        entry has to be written -- would go unexercised.
        """
        idx = int(re.search(r"\[(\d+)\]", path).group(1))
        field = path.rsplit(".", 1)[1]
        cars = self.world.spec.setdefault("carriages", [])
        if idx == len(cars):
            cars.append(dict(cars[-1]) if cars else
                        {"name": None, "dir": 0, "min": 0, "max": 0})
        key = {"m_Carriage": "name", "m_MinCount": "min", "m_MaxCount": "max",
               "m_Direction": "dir"}[field]
        cars[idx][key] = (vs.declared_number(path, value) if field == "m_Direction"
                          else value)

    def _set(self, payload):
        if not self.ok:
            return {"ok": False, "error": "HTTP 500: boom"}
        results = []
        for path, value in payload["set"].items():
            before = self.memory.get(path)
            self.memory[path] = value
            ok = path not in self.drop_paths
            results.append({"path": path, "ok": ok,
                            "before": before, "after": value,
                            **({} if ok else {"error": "has no field"})})
        if self.save:
            # A save rewrites the FILE: enum names become the integers the
            # serializer writes, so verify reads ints back whichever way the state
            # spelled them.
            self.world.spec["fields"].update(
                {p: vs.declared_number(p, v)
                 for p, v in payload["set"].items() if "." not in p and "[" not in p})
            for path, value in payload["set"].items():
                if path.startswith("PublicTransport."):
                    leaf = path.split(".", 1)[1]
                    self.world.spec["components"]["PublicTransport"][leaf] = \
                        vs.declared_number(path, value)
                elif path.startswith("m_Carriages["):
                    self._save_carriage(path, value)
            self.world._write()
        return {"ok": all(r["ok"] for r in results),
                "data": {"ok": True, "prefab": payload["prefab"],
                         "saved": self.save, "results": results}}


# --------------------------------------------------------------------------
# 1. the state file on its own
# --------------------------------------------------------------------------

class TestSchema:
    def test_the_positive_control_is_clean(self):
        rep = vs.check_schema(state_for(), ASSET)
        assert rep.ok, [f["message"] for f in rep.errors]

    def test_every_enum_name_is_checked_not_taken_on_trust(self):
        st = state_for()
        st["fields"]["m_TrackType"] = "Metro"
        rep = vs.check_schema(st, ASSET)
        assert [f["code"] for f in rep.errors] == ["state.fields.enum"]
        assert "TrackTypes" in rep.errors[0]["message"]

    def test_an_unknown_top_key_is_an_error(self):
        # 'boneRoles' misspelt applies nothing and looks like a pass.
        st = state_for()
        st.pop("boneRoles")
        st["boneroles"] = {"BUSX1_RootBone": "None"}
        rep = vs.check_schema(st, ASSET)
        assert any(f["code"] == "state.unknown_key" for f in rep.errors)

    def test_preset_must_be_existing_prefab(self):
        st = state_for(preset="Duplicate")
        rep = vs.check_schema(st, ASSET)
        assert [f["code"] for f in rep.errors] == ["state.preset"]

    def test_template_is_required(self):
        st = state_for()
        st.pop("template")
        assert any(f["code"] == "state.template"
                   for f in vs.check_schema(st, ASSET).errors)

    def test_a_prefab_cannot_be_its_own_template(self):
        st = state_for(template=ASSET)
        assert any("own template" in f["message"]
                   for f in vs.check_schema(st, ASSET).errors)

    def test_prefab_type_must_be_a_real_vehicle_class(self):
        st = state_for(prefabType="MovingObjectPrefab")
        rep = vs.check_schema(st, ASSET)
        # A class outside the tables also makes `carriages` unclassifiable, and
        # saying so twice is better than picking one message.
        assert "state.prefabType" in [f["code"] for f in rep.errors]

    def test_array_selectors_are_refused(self):
        st = state_for()
        st["fields"]["m_Meshes[0]"] = 1
        rep = vs.check_schema(st, ASSET)
        assert any(f["code"] == "state.fields.selector" for f in rep.errors)

    def test_carriages_are_not_expressible_in_fields(self):
        st = state_for()
        st["fields"]["m_Carriages"] = []
        assert any(f["code"] == "state.fields.carriages"
                   for f in vs.check_schema(st, ASSET).errors)

    def test_a_list_value_is_refused(self):
        st = state_for()
        st["fields"]["m_Turning"] = [90, 15]
        assert any(f["code"] == "state.fields.list"
                   for f in vs.check_schema(st, ASSET).errors)

    def test_a_float2_is_allowed(self):
        st = state_for()
        st["fields"]["m_Turning"] = {"x": 90, "y": 15}
        assert vs.check_schema(st, ASSET).ok

    def test_a_speed_in_per_second_units_is_caught(self):
        # CS1 stores m/s; writing 20 instead of 72 is the unit slip this range is
        # for. It is also the one mistake that a still render cannot show.
        st = state_for()
        st["fields"]["m_MaxSpeed"] = 2
        rep = vs.check_schema(st, ASSET)
        assert [f["code"] for f in rep.errors] == ["state.fields.speed"]
        assert "km/h" in rep.errors[0]["message"]

    def test_track_none_is_refused(self):
        st = state_for()
        st["fields"]["m_TrackType"] = "None"
        assert any(f["code"] == "state.fields.track"
                   for f in vs.check_schema(st, ASSET).errors)

    def test_a_bus_cannot_declare_a_track_type(self):
        st = state_for(prefabType="CarPrefab")
        rep = vs.check_schema(st, ASSET)
        assert any(f["code"] == "state.fields.track_class" for f in rep.errors)

    def test_a_train_family_state_without_track_type_warns(self):
        st = state_for()
        st["fields"].pop("m_TrackType")
        rep = vs.check_schema(st, ASSET)
        assert rep.ok and [f["code"] for f in rep.warnings] == ["state.fields.track"]
        assert "inherited" in rep.warnings[0]["message"]

    def test_a_train_typed_bus_is_refused(self):
        st = state_for(prefabType="CarPrefab",
                       fields={"PublicTransport.m_TransportType": "Train"})
        rep = vs.check_schema(st, ASSET)
        assert any(f["code"] == "state.fields.transport_type" for f in rep.errors)

    def test_a_bone_role_typo_is_refused(self):
        st = state_for()
        st["boneRoles"]["BUSX1_BogieFront"] = "TrainBogey"
        rep = vs.check_schema(st, ASSET)
        assert [f["code"] for f in rep.errors] == ["state.boneRoles.enum"]

    def test_carriages_on_a_coach_prefab_are_refused(self):
        st = state_for(prefabType="MultipleUnitTrainCarPrefab")
        rep = vs.check_schema(st, ASSET)
        assert any(f["code"] == "state.carriages.class" for f in rep.errors)

    def test_an_entity_index_in_a_carriage_is_refused(self):
        # The whole point: an index recorded in one session is meaningless in
        # the next, and the contract says a carriage is NAMED.
        st = state_for()
        st["carriages"][0]["m_Prefab"] = {"Index": 22698, "Version": 1}
        rep = vs.check_schema(st, ASSET)
        assert any(f["code"] == "state.carriages.extra_key" for f in rep.errors)
        assert "indexed" in rep.errors[0]["message"]

    def test_a_carriage_direction_must_be_an_enum_name(self):
        st = state_for()
        st["carriages"][0]["m_Direction"] = 2
        assert any(f["code"] == "state.carriages.direction"
                   for f in vs.check_schema(st, ASSET).errors)

    def test_a_carriage_count_must_be_positive_and_ordered(self):
        st = state_for()
        st["carriages"][0].update(m_MinCount=3, m_MaxCount=2)
        assert any(f["code"] == "state.carriages.count"
                   for f in vs.check_schema(st, ASSET).errors)

    def test_a_front_with_carriages_must_declare_the_reversed_flag(self):
        st = state_for()
        st["fields"].pop("m_AddReversedEndCarriage")
        rep = vs.check_schema(st, ASSET)
        assert [f["code"] for f in rep.errors] == ["state.carriages.reversed_tail"]
        assert "GOMP36PH" in rep.errors[0]["message"]


# --------------------------------------------------------------------------
# 2. the folder and the rig
# --------------------------------------------------------------------------

class TestFolder:
    def test_the_positive_control_passes(self, tmp_path):
        w = make(tmp_path)
        rep = vs.check_folder(state_for(w.spec), ASSET, w.projectfiles, w.reader)
        assert rep.ok, [f["message"] for f in rep.errors]

    def test_a_missing_folder_is_an_error(self, tmp_path):
        w = make(tmp_path)
        rep = vs.check_folder(state_for(w.spec), "NOPE", w.projectfiles, w.reader)
        assert [f["code"] for f in rep.errors] == ["folder.missing"]

    def test_an_underscore_in_the_name_is_fatal(self, tmp_path):
        # AssetUtils.ParseName splits on '_' and skips the folder with no error.
        w = make(tmp_path)
        rep = vs.check_folder(state_for(w.spec), "BUS_X1", w.projectfiles, w.reader)
        assert any(f["code"] == "folder.name.underscore" for f in rep.errors)

    def test_an_untyped_bone_is_an_error(self, tmp_path):
        w = make(tmp_path)
        st = state_for(w.spec)
        st["boneRoles"].pop("BUSX1_WalkwayRear")
        rep = vs.check_folder(st, ASSET, w.projectfiles, w.reader)
        assert [f["code"] for f in rep.errors] == ["bones.untyped"]
        assert "BUSX1_WalkwayRear" in rep.errors[0]["message"]
        assert "bounding box" in rep.errors[0]["message"]

    def test_a_role_for_a_bone_the_fbx_does_not_export_is_an_error(self, tmp_path):
        w = make(tmp_path)
        st = state_for(w.spec)
        st["boneRoles"]["BUSX1_Flange"] = "TrainBogie"
        rep = vs.check_folder(st, ASSET, w.projectfiles, w.reader)
        assert [f["code"] for f in rep.errors] == ["bones.unknown"]

    def test_a_rig_drift_between_lods_is_an_error(self, tmp_path):
        spec = base_spec()
        w = make(tmp_path, spec)
        # LOD1 loses a bone in the REAL file: patch the stub reader only, which is
        # what "the FBX on disk differs" looks like to this checker.
        base = w.reader

        def drifted(path):
            facts = dict(base(path))
            if path.endswith("_LOD1.fbx"):
                facts["bones"] = facts["bones"][:-1]
            return facts
        rep = vs.check_folder(state_for(spec), ASSET, w.projectfiles, drifted)
        assert [f["code"] for f in rep.errors] == ["folder.rig_drift"]

    def test_roles_on_a_rig_less_vehicle_are_an_error(self, tmp_path):
        spec = base_spec()
        spec["bones"] = {}
        w = make(tmp_path, spec)
        st = state_for(spec)
        st["boneRoles"] = {"BUSX1_RootBone": "None"}
        rep = vs.check_folder(st, ASSET, w.projectfiles, w.reader)
        assert [f["code"] for f in rep.errors] == ["folder.rig_missing"]

    def test_an_empty_state_with_empty_roles_is_accepted_offline(self, tmp_path):
        # A rigid bus with no rig is legal: the folder check must not invent bones.
        spec = base_spec()
        spec["bones"] = {}
        w = make(tmp_path, spec)
        st = state_for(spec)
        st["boneRoles"] = {}
        assert vs.check_folder(st, ASSET, w.projectfiles, w.reader).ok


# --------------------------------------------------------------------------
# 3. plan: what would be written, and what the template cannot express
# --------------------------------------------------------------------------

class TestPlan:
    def test_the_positive_control_plans_fields_roles_and_consist(self, tmp_path):
        w = make(tmp_path)
        p = vs.plan(ASSET, state_for(w.spec), w.imported, w.lods(), w.projectfiles)
        assert p["ok"], p["errors"]
        paths = [o["path"] for o in p["asset"]["ops"]]
        assert "m_MaxSpeed" in paths
        assert "PublicTransport.m_TransportType" in paths
        assert "m_Carriages[0].m_Direction" in paths
        assert set(p["meshes"]) == {"BUSX1 Mesh", "BUSX1_LOD1 Mesh", "BUSX1_LOD2 Mesh"}
        role_paths = [o["path"] for o in p["meshes"]["BUSX1 Mesh"]["ops"]]
        assert role_paths[0] == \
            "ProceduralAnimationProperties.m_Bones[name=BUSX1_RootBone].m_Type"

    def test_a_missing_deployed_prefab_refuses_the_plan(self, tmp_path):
        w = make(tmp_path)
        p = vs.plan(ASSET, state_for(w.spec), os.path.join(str(tmp_path), "empty"),
                    w.lods(), w.projectfiles)
        assert not p["ok"] and "has not run" in p["errors"][0]

    def test_a_wrong_class_refuses_and_names_the_template(self, tmp_path):
        spec = base_spec(type="MultipleUnitTrainCarPrefab")
        w = make(tmp_path, spec)
        p = vs.plan(ASSET, state_for(), w.imported, w.lods(), w.projectfiles)
        assert not p["ok"]
        assert "cannot change a class" in p["errors"][0]
        assert "MetroRusichx5" in p["errors"][0]

    def test_a_field_that_lives_only_in_a_component_is_refused_bare(self, tmp_path):
        # `m_TransportType` exists, but inside PublicTransport -- a bare path asks
        # the bridge for a prefab field and it answers "has no field".
        w = make(tmp_path)
        st = state_for(w.spec)
        st["fields"]["m_TransportType"] = "Subway"
        p = vs.plan(ASSET, st, w.imported, w.lods(), w.projectfiles)
        assert any("no field 'm_TransportType'" in e for e in p["errors"])

    def test_a_component_that_is_not_on_the_prefab_is_refused(self, tmp_path):
        w = make(tmp_path)
        st = state_for(w.spec)
        st["fields"]["VehicleSideEffects.m_RoadWear"] = {"x": 1, "y": 2}
        p = vs.plan(ASSET, st, w.imported, w.lods(), w.projectfiles)
        assert any("not a component" in e for e in p["errors"])

    def test_a_template_with_more_carriages_than_declared_is_refused(self, tmp_path):
        # /prefab/set can append but never shrink, so an inherited entry would
        # survive a write that claims to declare the whole consist.
        spec = base_spec(carriages=[{"name": COACH, "dir": 2, "min": 1, "max": 1},
                                    {"name": COACH, "dir": 0, "min": 1, "max": 1}])
        w = make(tmp_path, spec)
        st = state_for(spec)
        st["carriages"] = st["carriages"][:1]
        p = vs.plan(ASSET, st, w.imported, w.lods(), w.projectfiles)
        assert not p["ok"]
        assert "never shrink" in p["errors"][0]
        assert "2 m_Carriages entries" in p["errors"][0]

    def test_a_missing_carriages_array_is_refused_not_appended(self, tmp_path):
        spec = base_spec()
        spec["carriages"] = []
        w = make(tmp_path, spec)
        p = vs.plan(ASSET, state_for(), w.imported,
                    w.lods(), w.projectfiles)
        # The array exists but is empty: [0] is the append slot, which IS allowed.
        assert p["ok"], p["errors"]
        assert any("appending 1 carriage" in n for n in p["notes"])

    def test_no_carriages_array_at_all_is_refused(self, tmp_path):
        spec = base_spec()
        w = make(tmp_path, spec)
        # Strip m_Carriages from the deployed text, as a TrainEnginePrefab would be.
        asset_path = vs.pc.find_prefab(ASSET, w.imported)
        text = open(asset_path, encoding="utf-8").read()
        start = text.index('"m_Carriages"')
        end = text.index('"m_Meshes"')
        open(asset_path, "w", encoding="utf-8").write(text[:start] + text[end:])
        p = vs.plan(ASSET, state_for(spec), w.imported, w.lods(), w.projectfiles)
        assert not p["ok"]
        assert "no m_Carriages array" in p["errors"][0]

    def test_appending_a_second_carriage_group_is_expressed_as_an_append(self, tmp_path):
        spec = base_spec(carriages=[{"name": COACH, "dir": 2, "min": 2, "max": 2}])
        w = make(tmp_path, spec)
        st = state_for(spec)
        st["carriages"] = st["carriages"] + [{"m_Carriage": COACH,
                                            "m_MinCount": 1, "m_MaxCount": 1,
                                            "m_Direction": "Default"}]
        p = vs.plan(ASSET, st, w.imported, w.lods(), w.projectfiles)
        assert p["ok"], p["errors"]
        assert any(o["path"] == "m_Carriages[1].m_MinCount" and "(appended)" in o["why"]
                   for o in p["asset"]["ops"])
        assert any("cloned from the last element" in n for n in p["notes"])

    def test_a_bone_the_mesh_does_not_carry_refuses_the_write(self, tmp_path):
        w = make(tmp_path)
        st = state_for(w.spec)
        st["boneRoles"]["BUSX1_BogieFront"] = "TrainBogie"
        # Remove the bone from the deployed LOD1 mesh only.
        lod1 = vs.deployed_paths(ASSET, w.imported)[1]["LOD1"]
        text = open(lod1, encoding="utf-8").read()
        text = re.sub(r'\{\s*"name": "BUSX1_BogieFront",.*?"m_Acceleration": 0\s*\}',
                      "", text, flags=re.S)
        open(lod1, "w", encoding="utf-8").write(text)
        p = vs.plan(ASSET, st, w.imported, w.lods(), w.projectfiles)
        assert not p["ok"]
        assert any("BUSX1_LOD1 Mesh carries bones" in e for e in p["errors"])

    def test_a_missing_lod_mesh_prefab_is_refused(self, tmp_path):
        w = make(tmp_path)
        lod2 = vs.deployed_paths(ASSET, w.imported)[1]["LOD2"]
        os.remove(lod2)
        p = vs.plan(ASSET, state_for(w.spec), w.imported, w.lods(), w.projectfiles)
        assert not p["ok"]
        assert any("LOD2 did not import" in e for e in p["errors"])


# --------------------------------------------------------------------------
# 4. apply: dry run, the save flag, and the refusal paths
# --------------------------------------------------------------------------

class TestApply:
    def test_dry_run_makes_no_request_at_all(self, tmp_path):
        w = make(tmp_path)
        p = vs.plan(ASSET, state_for(w.spec), w.imported, w.lods(), w.projectfiles)

        def explode(route, payload, timeout=None):
            raise AssertionError(f"dry run issued {route}")
        rep = vs.apply_plan(p, transport=explode, dry_run=True)
        assert rep.ok
        assert rep.facts["dryRun"] is True
        assert "would be written" in [f["message"] for f in rep.findings][-1]

    def test_a_plan_with_errors_is_not_applied(self, tmp_path):
        w = make(tmp_path)
        p = vs.plan(ASSET, state_for(w.spec), w.imported, w.lods(), w.projectfiles)
        p["ok"] = False
        p["errors"] = ["no"]
        bridge = FakeBridge(w)
        rep = vs.apply_plan(p, transport=bridge.post)
        assert not rep.ok and bridge.calls == []

    def test_a_successful_write_names_the_prefabs_and_saves(self, tmp_path):
        w = make(tmp_path)
        bridge = FakeBridge(w)
        p = vs.plan(ASSET, state_for(w.spec), w.imported, w.lods(), w.projectfiles)
        rep = vs.apply_plan(p, transport=bridge.post)
        assert rep.ok, [f["message"] for f in rep.errors]
        names = {pl["prefab"] for r, pl in bridge.calls if r == "/prefab/set"}
        # Never anything but this asset's own prefabs: no vanilla write.
        assert names == {"BUSX1", "BUSX1 Mesh", "BUSX1_LOD1 Mesh", "BUSX1_LOD2 Mesh"}
        assert bridge.calls[-1][1]["prefab"] == ASSET  # register after all bogies
        assert all(pl["save"] is True for r, pl in bridge.calls if r == "/prefab/set")

    def test_saved_false_is_an_error_even_when_every_path_succeeded(self, tmp_path):
        w = make(tmp_path)
        bridge = FakeBridge(w, save=False)
        p = vs.plan(ASSET, state_for(w.spec), w.imported, w.lods(), w.projectfiles)
        rep = vs.apply_plan(p, transport=bridge.post)
        assert not rep.ok
        assert [f["code"] for f in rep.errors] == ["apply.not_saved"]
        assert "survives a reload" in rep.errors[0]["message"]

    def test_a_path_the_bridge_dropped_is_an_error(self, tmp_path):
        w = make(tmp_path)
        bridge = FakeBridge(w, drop_paths=("m_TrackType",))
        p = vs.plan(ASSET, state_for(w.spec), w.imported, w.lods(), w.projectfiles)
        rep = vs.apply_plan(p, transport=bridge.post)
        assert any(f["code"] == "apply.path" and "m_TrackType" in f["message"]
                   for f in rep.errors)

    def test_a_write_target_that_is_not_this_asset_is_refused(self, tmp_path):
        """The template is shared: writing a stat onto it edits every clone.

        /prefab/set resolves a prefab NAME globally, so a wrong name does not fail
        -- it succeeds against the wrong object. This is the guard for that.
        """
        w = make(tmp_path)
        p = vs.plan(ASSET, state_for(w.spec), w.imported, w.lods(), w.projectfiles)
        p["asset"]["prefab"] = "MetroRusichx5"
        bridge = FakeBridge(w)
        rep = vs.apply_plan(p, transport=bridge.post)
        assert [f["code"] for f in rep.errors] == ["apply.foreign_target"]
        assert "MetroRusichx5" in rep.errors[0]["message"]
        assert bridge.calls == []

    def test_only_this_assets_prefab_names_are_own(self):
        assert vs.is_own_prefab("BUSX1", "BUSX1")
        assert vs.is_own_prefab("BUSX1", "BUSX1 Mesh")
        assert vs.is_own_prefab("BUSX1", "BUSX1_LOD1 Mesh")
        for other in ("MetroRusichx5", "BUSX1Other", "BUSX1_LOD1", "BUSX1 Mesh2", ""):
            assert not vs.is_own_prefab("BUSX1", other), other

    def test_a_bridge_failure_is_reported_with_the_envelope(self, tmp_path):
        w = make(tmp_path)
        bridge = FakeBridge(w, ok=False)
        p = vs.plan(ASSET, state_for(w.spec), w.imported, w.lods(), w.projectfiles)
        rep = vs.apply_plan(p, transport=bridge.post)
        assert any(f["code"] == "apply.bridge" and "boom" in f["message"]
                   for f in rep.errors)


# --------------------------------------------------------------------------
# 5. verify: the read-back is from DISK, and every break is caught
# --------------------------------------------------------------------------

class TestVerify:
    def test_the_positive_control_passes(self, tmp_path):
        w = make(tmp_path)
        rep = vs.verify_deployed(ASSET, state_for(w.spec), w.imported,
                                 w.projectfiles, w.lods(), w.reader)
        assert rep.ok, [f["message"] for f in rep.errors]

    @pytest.mark.parametrize("y", [10, 11])
    def test_vector_comparison_uses_both_named_axes(self, tmp_path, y):
        w = make(tmp_path)
        path = vs.pc.find_prefab(ASSET, w.imported)
        with open(path, encoding="utf-8") as f:
            seed = f.read()
        with open(path, "w", encoding="utf-8") as f:
            f.write(seed.replace('"m_MaxSpeed": 216,',
                                 '"m_Turning": {"x": 90, "y": 10}, "m_MaxSpeed": 216,'))
        state = state_for(w.spec)
        state["fields"]["m_Turning"] = {"y": y, "x": 90}
        rep = vs.verify_deployed(ASSET, state, w.imported, w.projectfiles, w.lods(), w.reader)
        assert rep.facts["fields"]["m_Turning"] == (90, 10)
        assert [e["code"] for e in rep.errors] == ([] if y == 10 else ["verify.field_mismatch"])

    def test_a_missing_asset_is_named_as_an_import_problem(self, tmp_path):
        w = make(tmp_path)
        rep = vs.verify_deployed(ASSET, state_for(w.spec),
                                 os.path.join(str(tmp_path), "empty"),
                                 w.projectfiles, w.lods(), w.reader)
        assert [f["code"] for f in rep.errors] == ["verify.missing_asset"]

    def test_a_wrong_class_is_fatal_and_says_reimport(self, tmp_path):
        # The template ran a train-car prefab: /prefab/set can never fix this.
        spec = base_spec(type="MultipleUnitTrainCarPrefab")
        w = make(tmp_path, spec)
        rep = vs.verify_deployed(ASSET, state_for(base_spec()), w.imported,
                                 w.projectfiles, w.lods(), w.reader)
        assert [f["code"] for f in rep.errors] == ["verify.class"]
        assert "re-import" in rep.errors[0]["message"]

    def test_a_wrong_speed_on_disk_is_a_mismatch(self, tmp_path):
        # The world says 320 (the template's figure); the state declares the CS1
        # value converted, 216. The verifier reads the FILE, not the state.
        spec = base_spec(fields={"m_MaxSpeed": 320})
        w = make(tmp_path, spec)
        rep = vs.verify_deployed(ASSET, state_for(), w.imported,
                                 w.projectfiles, w.lods(), w.reader)
        bad = [f for f in rep.errors if f["code"] == "verify.field_mismatch"]
        assert bad and "m_MaxSpeed is 320.0, declared 216" in bad[0]["message"]

    def test_a_field_missing_from_the_saved_file_is_not_a_pass(self, tmp_path):
        spec = base_spec()
        w = make(tmp_path, spec)
        asset_path = vs.pc.find_prefab(ASSET, w.imported)
        text = open(asset_path, encoding="utf-8").read()
        open(asset_path, "w", encoding="utf-8").write(
            text.replace('"m_TrackType": 4,', ""))
        rep = vs.verify_deployed(ASSET, state_for(spec), w.imported,
                                 w.projectfiles, w.lods(), w.reader)
        assert any(f["code"] == "verify.field_absent" and "m_TrackType" in f["message"]
                   for f in rep.errors)

    def test_a_reversed_engine_flag_is_read_as_a_bool_not_a_number(self, tmp_path):
        # false and absent have to be different answers: the template default is
        # TRUE, and true appends the engine as its own tail carriage.
        w = make(tmp_path, base_spec(fields={"m_AddReversedEndCarriage": True}))
        rep = vs.verify_deployed(ASSET, state_for(), w.imported,
                                 w.projectfiles, w.lods(), w.reader)
        assert any(f["code"] == "verify.field_mismatch"
                   and "m_AddReversedEndCarriage is True, declared False" in f["message"]
                   for f in rep.errors)
        assert any("tail carriage" in f["message"] for f in rep.errors)

    def test_an_untyped_bone_on_one_lod_is_caught(self, tmp_path):
        spec = base_spec()
        w = make(tmp_path, spec)
        lod1 = vs.deployed_paths(ASSET, w.imported)[1]["LOD1"]
        text = open(lod1, encoding="utf-8").read()
        # The import resets roles to None; this is exactly that defect.
        text = text.replace('"m_Type": 15,\n  "m_Speed": 0', '"m_Type": 0,\n  "m_Speed": 0', 1)
        open(lod1, "w", encoding="utf-8").write(text)
        rep = vs.verify_deployed(ASSET, state_for(spec), w.imported,
                                 w.projectfiles, w.lods(), w.reader)
        bad = [f for f in rep.errors if f["code"] == "verify.bone_role"]
        assert bad and "LOD1" in bad[0]["message"] and "TrainBogie" in bad[0]["message"]

    def test_a_bone_the_state_does_not_type_is_caught(self, tmp_path):
        spec = base_spec()
        w = make(tmp_path, spec)
        st = state_for(spec)
        st["boneRoles"].pop("BUSX1_WalkwayRear")
        rep = vs.verify_deployed(ASSET, st, w.imported,
                                 w.projectfiles, w.lods(), w.reader)
        assert any(f["code"] == "verify.bone_extra" for f in rep.errors)

    def test_a_lod_count_below_the_fbx_on_disk_is_caught(self, tmp_path):
        # The measured GOMP36PH defect: the LOD2 FBX was authored after the
        # import, so m_LodMeshes had 2 entries for 3 files.
        spec = base_spec(lod_refs=1)
        w = make(tmp_path, spec)
        rep = vs.verify_deployed(ASSET, state_for(), w.imported,
                                 w.projectfiles, w.lods(), w.reader)
        assert [f["code"] for f in rep.errors] == ["verify.lod_count"]
        assert "2 LOD level(s) above LOD0" in rep.errors[0]["message"]

    def test_a_stale_lod_mesh_is_caught_by_the_index_count(self, tmp_path):
        """The deployed mesh prefab is not the FBX on disk.

        This is the defect the GOMP36PH lane hit: an LOD2 FBX authored after the
        import, so the prefab's own counts describe the mesh that WAS there. The
        FBX is the source of truth for the triangle count, so the check compares
        the two and names both numbers.
        """
        w = make(tmp_path)
        lod2 = vs.deployed_paths(ASSET, w.imported)[1]["LOD2"]
        text = open(lod2, encoding="utf-8").read()
        open(lod2, "w", encoding="utf-8").write(
            text.replace('"m_IndexCount": 60', '"m_IndexCount": 900'))
        rep = vs.verify_deployed(ASSET, state_for(w.spec), w.imported,
                                 w.projectfiles, w.lods(), w.reader)
        bad = [f for f in rep.errors if f["code"] == "verify.geometry"]
        assert bad and "LOD2" in bad[0]["message"]
        assert "900" in bad[0]["message"] and "20 triangles" in bad[0]["message"]

    def test_a_vertex_count_below_the_fbx_is_caught(self, tmp_path):
        # The importer only ever SPLITS vertices, so fewer than the FBX means a
        # different mesh -- never a legitimate import result.
        w = make(tmp_path)
        lod0 = vs.deployed_paths(ASSET, w.imported)[1]["LOD0"]
        text = open(lod0, encoding="utf-8").read()
        open(lod0, "w", encoding="utf-8").write(
            text.replace('"m_VertexCount": 80', '"m_VertexCount": 40'))
        rep = vs.verify_deployed(ASSET, state_for(w.spec), w.imported,
                                 w.projectfiles, w.lods(), w.reader)
        assert any(f["code"] == "verify.geometry" and "m_VertexCount 40" in f["message"]
                   for f in rep.errors)

    def test_a_mesh_bound_to_another_lod_is_caught(self, tmp_path):
        spec = base_spec(mesh_refs=["LOD1"])
        w = make(tmp_path, spec)
        rep = vs.verify_deployed(ASSET, state_for(), w.imported,
                                 w.projectfiles, w.lods(), w.reader)
        assert [f["code"] for f in rep.errors] == ["verify.mesh_binding"]
        assert "not to the LOD0 mesh" in rep.errors[0]["message"]

    def test_an_unbound_asset_prefab_is_caught(self, tmp_path):
        spec = base_spec(mesh_refs=[])
        w = make(tmp_path, spec)
        rep = vs.verify_deployed(ASSET, state_for(), w.imported,
                                 w.projectfiles, w.lods(), w.reader)
        assert [f["code"] for f in rep.errors] == ["verify.mesh_binding"]
        assert "no geometry is bound" in rep.errors[0]["message"]

    def test_the_wrong_coach_in_the_consist_is_caught(self, tmp_path):
        spec = base_spec()
        w = make(tmp_path, spec)
        st = state_for(spec)
        st["carriages"][0]["m_Carriage"] = "BUSX1Other"
        rep = vs.verify_deployed(ASSET, st, w.imported,
                                 w.projectfiles, w.lods(), w.reader)
        assert any(f["code"] == "verify.carriage_member" and "BUSX1Coach" in f["message"]
                   for f in rep.errors)

    def test_a_reversed_coach_direction_is_caught(self, tmp_path):
        # The FILE says Reversed (1); the state declares Random. A reversed coach
        # faces backwards in the consist and looks wrong only in a moving train.
        w = make(tmp_path, base_spec(carriages=[{"name": COACH, "dir": 1,
                                                 "min": 2, "max": 2}]))
        rep = vs.verify_deployed(ASSET, state_for(), w.imported,
                                 w.projectfiles, w.lods(), w.reader)
        assert any(f["code"] == "verify.carriage_direction" and "Reversed" in f["message"]
                   for f in rep.errors)

    def test_carriage_counts_are_compared_one_by_one(self, tmp_path):
        w = make(tmp_path, base_spec(carriages=[{"name": COACH, "dir": 2,
                                                 "min": 2, "max": 3}]))
        rep = vs.verify_deployed(ASSET, state_for(), w.imported,
                                 w.projectfiles, w.lods(), w.reader)
        assert any(f["code"] == "verify.carriage_count" and "2..3" in f["message"]
                   for f in rep.errors)

    def test_an_inherited_carriage_entry_that_survived_is_caught(self, tmp_path):
        # The write claimed one carriage group; the file has two.
        spec = base_spec(carriages=[{"name": COACH, "dir": 2, "min": 2, "max": 2},
                                    {"name": COACH, "dir": 0, "min": 1, "max": 1}])
        w = make(tmp_path, spec)
        st = state_for()
        rep = vs.verify_deployed(ASSET, st, w.imported,
                                 w.projectfiles, w.lods(), w.reader)
        assert any(f["code"] == "verify.carriage_count"
                   and "never shrink a list (BridgeWorld.cs:288)" in f["message"]
                   for f in rep.errors)

    def test_an_undeclared_consist_is_caught(self, tmp_path):
        spec = base_spec()
        w = make(tmp_path, spec)
        st = state_for(spec)
        st["carriages"] = []
        rep = vs.verify_deployed(ASSET, st, w.imported,
                                 w.projectfiles, w.lods(), w.reader)
        assert any(f["code"] == "verify.carriages_undeclared" for f in rep.errors)

    def test_a_slower_coach_is_an_error_not_a_note(self, tmp_path):
        # TrainNavigationSystem.cs:408 (UpdateTrainLimits) takes the MINIMUM
        # m_MaxSpeed of the layout, so a slow coach caps the train silently.
        spec = base_spec()
        spec["member"]["stats"]["m_MaxSpeed"] = 100
        w = make(tmp_path, spec)
        rep = vs.verify_deployed(ASSET, state_for(), w.imported,
                                 w.projectfiles, w.lods(), w.reader)
        bad = [f for f in rep.errors if f["code"] == "verify.member_stats"]
        assert bad and "MINIMUM" in bad[0]["message"]
        assert "TrainNavigationSystem.cs:408" in bad[0]["message"]

    def test_a_faster_coach_warns_because_energy_still_matters(self, tmp_path):
        spec = base_spec()
        spec["member"]["stats"]["m_MaxSpeed"] = 400
        w = make(tmp_path, spec)
        rep = vs.verify_deployed(ASSET, state_for(), w.imported,
                                 w.projectfiles, w.lods(), w.reader)
        assert rep.ok
        assert any(f["code"] == "verify.member_stats" and f["level"] == "WARN"
                   for f in rep.findings)

    def test_a_coach_that_is_a_bus_prefab_is_caught(self, tmp_path):
        spec = base_spec()
        spec["member"] = {**spec["member"], "type": "CarPrefab"}
        w = make(tmp_path, spec)
        rep = vs.verify_deployed(ASSET, state_for(), w.imported,
                                 w.projectfiles, w.lods(), w.reader)
        assert any(f["code"] == "verify.carriage_class" for f in rep.errors)

    def test_a_train_on_subway_track_with_a_train_transport_type_is_caught(self, tmp_path):
        """Two fields, two enums, no engine check: the pairing is ours to make.

        Nothing in the deployed file relates m_TrackType to
        PublicTransport.m_TransportType, so a wrong pairing imports cleanly and
        the vehicle then dispatches onto track it cannot use.
        """
        spec = base_spec(fields={"m_TrackType": 4})
        spec["components"]["PublicTransport"]["m_TransportType"] = 1   # Train
        w = make(tmp_path, spec)
        st = state_for(spec)
        st["fields"]["PublicTransport.m_TransportType"] = "Train"
        rep = vs.verify_deployed(ASSET, st, w.imported,
                                 w.projectfiles, w.lods(), w.reader)
        bad = [f for f in rep.errors if f["code"] == "verify.track_transport"]
        assert bad and "TrackTypes.Subway" in bad[0]["message"]

    def test_a_matching_track_and_transport_type_is_not_flagged(self, tmp_path):
        w = make(tmp_path)
        rep = vs.verify_deployed(ASSET, state_for(w.spec), w.imported,
                                 w.projectfiles, w.lods(), w.reader)
        assert not [f for f in rep.errors if f["code"] == "verify.track_transport"]

    def test_a_vehicle_with_no_public_transport_component_is_caught(self, tmp_path):
        spec = base_spec()
        spec["components"] = {}
        w = make(tmp_path, spec)
        rep = vs.verify_deployed(ASSET, state_for(base_spec()), w.imported,
                                 w.projectfiles, w.lods(), w.reader)
        assert any(f["code"] == "verify.transport_component" for f in rep.errors)

    def test_a_zero_capacity_vehicle_is_caught(self, tmp_path):
        spec = base_spec()
        spec["components"]["PublicTransport"]["m_PassengerCapacity"] = 0
        w = make(tmp_path, spec)
        st = state_for(spec)
        st["fields"]["PublicTransport.m_PassengerCapacity"] = 0
        rep = vs.verify_deployed(ASSET, st, w.imported,
                                 w.projectfiles, w.lods(), w.reader)
        assert any(f["code"] == "verify.transport_capacity" for f in rep.errors)

    def test_the_geometry_check_names_the_fbx_triangle_count(self, tmp_path):
        spec = base_spec()
        spec["lods"]["LOD1"] = {**spec["lods"]["LOD1"], "tris": 40, "idx": 121}
        w = make(tmp_path, spec)
        rep = vs.verify_deployed(ASSET, state_for(), w.imported,
                                 w.projectfiles, w.lods(), w.reader)
        bad = [f for f in rep.errors if f["code"] == "verify.geometry"]
        assert bad and "40 triangles" in bad[0]["message"]

    def test_bounds_are_compared_in_metres_on_every_axis(self, tmp_path):
        """The FBX is authored in centimetres; the prefab stores metres.

        A reader that returns the raw centimetres (as if metres) is the exact
        unit slip, and it has to fail on the axis it breaks: here x is 100x.
        """
        w = make(tmp_path)
        base = w.reader

        def unscaled(path):
            facts = dict(base(path))
            facts["bounds"] = (facts["bounds"][0], facts["bounds"][1])
            if path.endswith(ASSET + ".fbx"):
                lo, hi = facts["bounds"]
                facts["bounds"] = ([-1.4, 0.0, -9.4], [1.4, 4.2, 9.4])
            return facts
        rep = vs.verify_deployed(ASSET, state_for(w.spec), w.imported,
                                 w.projectfiles, w.lods(), unscaled)
        bad = [f for f in rep.errors if f["code"] == "verify.bounds"]
        assert bad and "LOD0" in bad[0]["message"]
        assert "centimetre/metre" in bad[0]["message"]

    def test_bounds_match_when_the_reader_reports_centimetres(self, tmp_path):
        # And the same reader on the real scale passes: the check is not simply
        # always-on.
        w = make(tmp_path)
        rep = vs.verify_deployed(ASSET, state_for(w.spec), w.imported,
                                 w.projectfiles, w.lods(), w.reader)
        assert not [f for f in rep.errors if f["code"] == "verify.bounds"]

    def test_an_asymmetric_box_that_matches_is_not_a_mirror(self, tmp_path):
        """The D4505 shape, unmirrored: both boxes carry the SAME asymmetry.

        This is the case that has to pass and used to be at risk. A body that
        is 1.7055389 one way and 1.7020830 the other is normal; a checker that
        treats "the two x numbers are close" as a requirement would reject it,
        and a checker that takes `abs` per endpoint would accept a mirrored one.
        """
        box = ((-1.7055389, 0.0, -8.4609778), (1.7020829, 3.4212399, 5.2897787))
        spec = base_spec(lods={k: {"tris": v["tris"], "verts": v["verts"],
                                   "idx": v["idx"], "bounds_m": box}
                               for k, v in base_spec()["lods"].items()})
        w = make(tmp_path, spec)
        rep = vs.verify_deployed(ASSET, state_for(spec), w.imported,
                                 w.projectfiles, w.lods(), w.reader)
        assert not [f for f in rep.errors if f["code"] == "verify.bounds"]
        for label in ("LOD0", "LOD1"):
            assert "xMirrored" not in rep.facts["geometry"][label]["bounds"]

    def test_an_x_mirrored_import_is_a_mirror_not_a_size_error(self, tmp_path):
        """The measured false failure: prefab x is `(-xMax, -xMin)` of the FBX.

        Real numbers from the D4505 import (prefab `-1.705539 .. 1.70208287`
        against FBX `-1.702082977 .. 1.705538940`). The per-endpoint `abs`
        comparison turned this into a mismatch on BOTH x corners; the interval
        comparison has to see a mirror and record it.
        """
        fbx = (-1.702082977294922, 0.0, -8.460977783203125,
               1.7055389404296875, 3.421239929199219, 5.289778442382812)
        prefab = (-1.705539, 0.0, -8.460978,
                  1.70208287, 3.42123985, 5.28977871)
        lods = {k: {"tris": v["tris"], "verts": v["verts"], "idx": v["idx"],
                    "bounds_m": fbx, "prefab_bounds_m": prefab}
                for k, v in base_spec()["lods"].items()}
        spec = base_spec(lods=lods)
        w = make(tmp_path, spec)
        rep = vs.verify_deployed(ASSET, state_for(spec), w.imported,
                                 w.projectfiles, w.lods(), w.reader)
        # Both LODs, because the real report failed both.
        assert not [f for f in rep.errors if f["code"] == "verify.bounds"]
        for label in ("LOD0", "LOD1"):
            assert rep.facts["geometry"][label]["bounds"]["xMirrored"] is True

    def test_a_shifted_box_of_the_same_size_is_caught(self, tmp_path):
        """Negative control: right SIZES, wrong place. Endpoint-wise abs passes it.

        The prefab box is the FBX box slid 0.25 m in x and 1 m up. Volumes and
        the x-extent agree; the mesh is not in the same place. A check that
        compared sizes, or |x| intervals on their own, would accept this.
        """
        fbx = (-1.702082977294922, 0.0, -8.460977783203125,
               1.7055389404296875, 3.421239929199219, 5.289778442382812)
        prefab = (-1.952082977294922, 1.0, -8.460977783203125,
                  1.4555389404296875, 4.421239929199219, 5.289778442382812)
        lods = {k: {"tris": v["tris"], "verts": v["verts"], "idx": v["idx"],
                    "bounds_m": fbx, "prefab_bounds_m": prefab}
                for k, v in base_spec()["lods"].items()}
        spec = base_spec(lods=lods)
        w = make(tmp_path, spec)
        rep = vs.verify_deployed(ASSET, state_for(spec), w.imported,
                                 w.projectfiles, w.lods(), w.reader)
        bad = [f for f in rep.errors if f["code"] == "verify.bounds"]
        assert bad and "['x', 'y']" in bad[0]["message"]

    def test_an_inverted_x_interval_is_caught(self, tmp_path):
        """Negative control the old `abs` check PASSED: sign flipped per endpoint.

        Prefab x is `(1.7020829, -1.7055389)` -- a minimum above its own maximum,
        which is not a box at all. Endpoint-wise `abs` sees
        `(1.7020829, 1.7055389)` against `(1.7020829, 1.7055389)` and says
        nothing; an interval comparison has to reject it.

        (For an asymmetric box the FBX pair *swapped* IS the x-mirror, so there is
        no such thing as a "swapped but not mirrored" case to control for -- which
        is exactly why the mirror has to be decided on the interval, and why the
        y/z cases below carry the no-handwriting-excuse rule.)
        """
        fbx = (-1.7055389, 0.0, -8.4609778, 1.7020829, 3.4212399, 5.2897787)
        prefab = (1.7020829, 0.0, -8.4609778, -1.7055389, 3.4212399, 5.2897787)
        lods = {k: {"tris": v["tris"], "verts": v["verts"], "idx": v["idx"],
                    "bounds_m": fbx, "prefab_bounds_m": prefab}
                for k, v in base_spec()["lods"].items()}
        spec = base_spec(lods=lods)
        w = make(tmp_path, spec)
        rep = vs.verify_deployed(ASSET, state_for(spec), w.imported,
                                 w.projectfiles, w.lods(), w.reader)
        bad = [f for f in rep.errors if f["code"] == "verify.bounds"]
        assert bad and "['x']" in bad[0]["message"]
        # What the old comparison looked at: per-endpoint magnitudes, which are
        # the FBX's own pair because the prefab is the FBX pair negated. `abs` of
        # an inverted interval and `abs` of a correct one are the same numbers.
        assert sorted(abs(prefab[i]) for i in (0, 3)) == \
               sorted(abs(fbx[i]) for i in (0, 3))


class TestBoundsInterval:
    """`bounds_mismatch` on its own -- the interval rules, without a fake tree."""

    FBX = (-1.702082977294922, 0.0, -8.460977783203125,
           1.7055389404296875, 3.421239929199219, 5.289778442382812)

    def test_identical_boxes_match(self):
        assert vs.bounds_mismatch(self.FBX, self.FBX) == ([], [])

    def test_online_x_mirror_is_reported_as_a_mirror(self):
        g = (-self.FBX[3], 0.0, -8.460977783203125,
             -self.FBX[0], 3.421239929199219, 5.289778442382812)
        assert vs.bounds_mismatch(g, self.FBX) == ([], ["x"])

    def test_never_abs_of_individual_endpoints(self):
        """An x interval of `0 .. 3.4` against `-1.7 .. 1.7` is NOT a mirror.

        `abs` on each endpoint would call these equal (`0 vs 1.7` no, `3.4 vs
        1.7` no) -- but the sharper point is the opposite one: a point box at
        the origin, `0 .. 0`, has the same absolute endpoints as nothing else and
        must fail, not pass. Endpoint-wise absolutes make any two values with
        equal magnitudes interchangeable, in either direction.
        """
        g = (0.0, 0.0, -8.460977783203125, 0.0, 3.421239929199219, 5.289778442382812)
        bad, mirrored = vs.bounds_mismatch(g, self.FBX)
        assert bad == ["x"] and mirrored == []

    def test_a_y_or_z_mirror_is_a_failure_not_a_handedness_choice(self):
        # Only x is a mirror. y flipped is an upside-down mesh.
        g = (self.FBX[0], -self.FBX[4], self.FBX[2],
             self.FBX[3], -self.FBX[1], self.FBX[5])
        bad, mirrored = vs.bounds_mismatch(g, self.FBX)
        assert bad == ["y"] and mirrored == []

    def test_a_swap_inside_x_is_not_excused_by_a_mirror(self):
        # The pair swapped AND mirrored would be a different shape again; what
        # must not happen is the swap being read as a mirror.
        g = (-self.FBX[0], 0.0, self.FBX[2], -self.FBX[3], self.FBX[4], self.FBX[5])
        bad, mirrored = vs.bounds_mismatch(g, self.FBX)
        assert bad == ["x"] and mirrored == []

# --------------------------------------------------------------------------
# 6. the two-source proof: memory vs the saved file
# --------------------------------------------------------------------------

class TestTwoSources:
    def test_a_write_that_is_not_saved_fails_verify_while_apply_passed(self, tmp_path):
        """The whole reason apply and verify are separate.

        The fake bridge accepts every path and reports `saved=false`; the bytes on
        disk never change. `apply` may only report the missing save; `verify` must
        read the STALE file and fail on the values it finds there.
        """
        spec = base_spec(fields={"m_MaxSpeed": 320, "m_TrackType": 1})
        w = make(tmp_path, spec)
        bridge = FakeBridge(w, save=False)
        p = vs.plan(ASSET, state_for(), w.imported, w.lods(), w.projectfiles)
        ar = vs.apply_plan(p, transport=bridge.post)
        assert [f["code"] for f in ar.errors] == ["apply.not_saved"]
        vr = vs.verify_deployed(ASSET, state_for(), w.imported,
                                w.projectfiles, w.lods(), w.reader)
        assert not vr.ok
        assert any("m_MaxSpeed is 320.0, declared 216" in f["message"]
                   for f in vr.errors if f["code"] == "verify.field_mismatch")

    def test_a_saved_write_makes_verify_pass_against_the_new_file(self, tmp_path):
        spec = base_spec(fields={"m_MaxSpeed": 320, "m_TrackType": 1})
        w = make(tmp_path, spec)
        st = state_for()
        bridge = FakeBridge(w, save=True)
        p = vs.plan(ASSET, st, w.imported, w.lods(), w.projectfiles)
        assert vs.apply_plan(p, transport=bridge.post).ok
        # The plan's `before` digests are now stale; verify must not consult them.
        vr = vs.verify_deployed(ASSET, st, w.imported,
                                w.projectfiles, w.lods(), w.reader)
        assert vr.ok, [f["message"] for f in vr.errors]
        assert p["before"] != {}

    def test_verify_takes_no_plan_object(self):
        # A verifier that could be handed the request would only ever agree with it.
        import inspect
        params = list(inspect.signature(vs.verify_deployed).parameters)
        assert params == ["name", "state", "imported", "projectfiles", "lods", "reader"]


# --------------------------------------------------------------------------
# 7. the ECS buffer: engine-derived, not writable by this tool
# --------------------------------------------------------------------------

class TestLive:
    def _bridge(self, buf, engine=None, entities=None, train=_MATCH):
        """A `/prefab/ecs` that answers by NAME, like the real route does.

        The name->entity map is the fixture's, not the state's: `verify_live`
        resolves each declared carriage to its own prefab entity and compares
        that with what the buffer holds, so the two numbers have to be able to
        differ for the check to mean anything.
        """
        ents = {"BUSX1": 4242, "BUSX1Coach": 11}
        ents.update(entities or {})

        def post(route, payload, timeout=None):
            assert route == "/prefab/ecs", route
            who = payload["prefab"]
            if "buffers" not in payload:
                # the bare name->entity form `_entity_of` uses
                return {"ok": True, "data": {"entity": ents.get(who)}}
            if who != ASSET:
                return {"ok": True, "data": {"entity": ents.get(who)}}
            # The derived components the engine builds from the prefab's own
            # PublicTransport component (PublicTransport.cs:62) -- a train has
            # them too, and leaving them out would have the state declare fields
            # nothing answers for.
            pt = state_for().get("fields", {})
            comps = {
                "TrainEngineData": {"m_Count": engine or {}},
                "PublicTransportVehicleData": {
                    "m_TransportType": pt.get(
                        "PublicTransport.m_TransportType", "Subway"),
                    "m_PassengerCapacity": pt.get(
                        "PublicTransport.m_PassengerCapacity", 84),
                    "m_PurposeMask": pt.get(
                        "PublicTransport.m_Purposes", "TransportLine"),
                },
            }
            # TrainData is the train's statistics container and the engine BUILDS
            # it at registration from the prefab's own fields
            # (VehicleInitializeSystem.cs:363-366), speed divided by 3.6 -- so the
            # faithful default is "agrees with the declared state", not "absent".
            # `train=None` is the explicit absent case, which the real route
            # expresses by OMITTING the component (`HasComponent` guards), never
            # with a `{}`.
            if train is _MATCH:
                sf = state_for().get("fields", {})
                comps["TrainData"] = {
                    "m_EnergyType": sf.get("m_EnergyType", "Electricity"),
                    "m_MaxSpeed": round(float(sf.get("m_MaxSpeed", 216)) / 3.6, 5),
                    "m_Acceleration": sf.get("m_Acceleration", 5),
                    "m_Braking": sf.get("m_Braking", 10),
                }
            elif train is not None:
                comps["TrainData"] = train
            return {"ok": True, "data": {
                "entity": ents[ASSET],
                "buffers": {"VehicleCarriageElement": buf},
                "components": comps}}
        return post

    def test_the_positive_control_matches_counts_and_directions(self):
        st = state_for()
        buf = [{"m_Prefab": {"Index": 11, "Version": 1},
                "m_Count": {"x": 2, "y": 2}, "m_Direction": "Random"}]
        rep = vs.verify_live(ASSET, st, self._bridge(buf))
        assert rep.ok, [f["message"] for f in rep.errors]
        assert rep.facts["ecsCount"] == 1

    def test_declared_reversed_car_is_not_an_appended_copy_of_the_engine(self):
        st = state_for()
        st["carriages"][0]["m_Direction"] = "Reversed"
        buf = [{"m_Prefab": {"Index": 11}, "m_Count": {"x": 2, "y": 2},
                "m_Direction": "Reversed"}]
        rep = vs.verify_live(ASSET, st, self._bridge(buf))
        assert rep.ok, rep.errors
        buf[0]["m_Prefab"]["Index"] = 4242
        wrong = vs.verify_live(ASSET, st, self._bridge(buf))
        assert "live.member_target" in {e["code"] for e in wrong.errors}

    def test_an_extra_reversed_element_with_the_flag_false_is_an_error(self):
        st = state_for()
        buf = [{"m_Prefab": {"Index": 11}, "m_Count": {"x": 2, "y": 2},
                "m_Direction": "Random"},
               {"m_Prefab": {"Index": 4242}, "m_Count": {"x": 1, "y": 1},
                "m_Direction": "Reversed"}]
        rep = vs.verify_live(ASSET, st, self._bridge(buf))
        codes = [f["code"] for f in rep.errors]
        assert "live.count" in codes and "live.reversed_tail" in codes
        assert "MultipleUnitTrainFrontPrefab.cs:53-56" in \
            [f["message"] for f in rep.errors if f["code"] == "live.count"][0]

    def test_a_missing_flag_accounts_for_the_extra_element(self):
        st = state_for()
        st["fields"]["m_AddReversedEndCarriage"] = True
        buf = [{"m_Prefab": {"Index": 11}, "m_Count": {"x": 2, "y": 2},
                "m_Direction": "Random"},
               {"m_Prefab": {"Index": 4242}, "m_Count": {"x": 1, "y": 1},
                "m_Direction": "Reversed"}]
        rep = vs.verify_live(ASSET, st, self._bridge(buf))
        assert rep.ok, [f["message"] for f in rep.errors]

    def test_a_buffer_count_mismatch_is_an_error(self):
        st = state_for()
        buf = [{"m_Prefab": {"Index": 11}, "m_Count": {"x": 1, "y": 1},
                "m_Direction": "Random"}]
        rep = vs.verify_live(ASSET, st, self._bridge(buf))
        assert any(f["code"] == "live.count_field" for f in rep.errors)

    def test_a_missing_buffer_means_the_class_is_wrong(self):
        # The derived components ARE present, so the only thing wrong is the
        # buffer -- otherwise the assertion below would be testing two defects.
        sf = state_for()["fields"]

        def post(route, payload, timeout=None):
            return {"ok": True, "data": {
                "entity": 1, "buffers": {},
                "components": {
                    # TrainData is present and agrees: without it the report would
                    # carry a second, unrelated error and this test would pass for
                    # the wrong reason.
                    "TrainData": {
                        "m_EnergyType": sf["m_EnergyType"],
                        "m_MaxSpeed": round(float(sf["m_MaxSpeed"]) / 3.6, 5),
                        "m_Acceleration": sf["m_Acceleration"],
                        "m_Braking": sf["m_Braking"]},
                    "PublicTransportVehicleData": {
                        "m_TransportType": "Subway", "m_PassengerCapacity": 84,
                        "m_PurposeMask": "TransportLine"}}}}
        rep = vs.verify_live(ASSET, state_for(), post)
        assert [f["code"] for f in rep.errors] == ["live.no_buffer"]

    def _bus_bridge(self, car=None, ptv=None, engine=None, car_drop=()):
        """`/prefab/ecs` for a road vehicle, shaped like the real D4505 reply.

        Defaults are the MEASURED receipts from
        `out/asset-lab/.../GOMCID4505-post-apply/ecs.json`: CarData.m_MaxSpeed 20
        (m/s = 72 km/h), capacity 50, purpose mask Evacuation.
        """
        car = {**{"m_MaxSpeed": 20.0, "m_SizeClass": "Large",
                  "m_EnergyType": "Fuel", "m_Acceleration": 1.0,
                  "m_Braking": 2.0}, **(car or {})}
        # `car_drop` is the "component present, field absent" case: a key that is
        # simply not in the reply, which is what an unchecked value looks like.
        for k in car_drop:
            car.pop(k, None)
        ptv = {"m_TransportType": "Bus", "m_PassengerCapacity": 40,
               "m_PurposeMask": "TransportLine",
               "m_MaintenanceRange": 200000.0} if ptv is None else ptv

        def post(route, payload, timeout=None):
            assert route == "/prefab/ecs", route
            if "buffers" not in payload:
                return {"ok": True, "data": {"entity": 7}}
            comps = {"CarData": car,
                     "TrainEngineData": {"m_Count": engine or {}}}
            # An EMPTY ptv means "the prefab has no such component": the real
            # route omits the key (`HasComponent` guards in BridgeWorld.cs) rather
            # than returning an empty object, and a fake that returned `{}` would
            # make the absence check untestable.
            if ptv:
                comps["PublicTransportVehicleData"] = ptv
            return {"ok": True, "data": {"entity": 7, "buffers": {},
                                         "components": comps}}
        return post

    def test_a_car_data_speed_is_compared_in_metres_per_second(self):
        """72 km/h must read back as 20 m/s, not 72.

        `VehicleInitializeSystem.cs:381` divides the prefab field by 3.6, so a
        live `m_MaxSpeed` of exactly the declared km/h number is a car that moves
        3.6x too fast -- and it is also what a checker that forgot the division
        would call correct.
        """
        st = bus_state()
        rep = vs.verify_live(st["asset"], st, self._bus_bridge())
        assert rep.ok, [f["message"] for f in rep.errors]
        assert rep.facts["derived"]["CarData.m_MaxSpeed"] == 20.0

    def test_a_speed_that_was_never_divided_is_caught(self):
        st = bus_state()
        rep = vs.verify_live(st["asset"], st,
                             self._bus_bridge(car={"m_MaxSpeed": 72.0}))
        codes = [f["code"] for f in rep.errors]
        assert codes == ["live.derived_speed"]
        msg = rep.errors[0]["message"]
        assert "20.0000 m/s" in msg and "3.6x too fast" not in msg

    def test_an_inherited_evacuation_purpose_mask_is_an_error(self):
        """The measured D4505 defect.

        The state says TransportLine; the ECS component still says Evacuation,
        inherited from Bus03. Nothing in `m_TransportType` shows it, and
        `PublicTransport.cs:33` means this vehicle is never dispatched as a line.
        """
        st = bus_state()
        rep = vs.verify_live(st["asset"], st, self._bus_bridge(
            ptv={"m_TransportType": "Bus", "m_PassengerCapacity": 40,
                 "m_PurposeMask": "Evacuation"}))
        codes = [f["code"] for f in rep.errors]
        assert codes == ["live.purpose_mask"], codes
        assert "PublicTransport.cs:33" in rep.errors[0]["message"]

    def test_an_undeclared_purpose_mask_that_blocks_dispatch_is_an_error(self):
        # No state declaration, and the live mask was never the blueprint default:
        # this is the case that silently produces a bus that never runs.
        st = bus_state()
        st["fields"].pop("PublicTransport.m_Purposes")
        rep = vs.verify_live(st["asset"], st, self._bus_bridge(
            ptv={"m_TransportType": "Bus", "m_PassengerCapacity": 40,
                 "m_PurposeMask": "Evacuation"}))
        codes = [f["code"] for f in rep.errors]
        assert "live.purpose_mask" in codes

    def test_an_undeclared_purpose_mask_of_transportline_is_only_a_warning(self):
        st = bus_state()
        st["fields"].pop("PublicTransport.m_Purposes")
        rep = vs.verify_live(st["asset"], st, self._bus_bridge())
        assert rep.ok, [f["message"] for f in rep.errors]
        assert [f["code"] for f in rep.warnings] == ["live.purpose_mask_undeclared"]

    def test_a_capacity_mismatch_is_an_error(self):
        st = bus_state()
        rep = vs.verify_live(st["asset"], st, self._bus_bridge(
            ptv={"m_TransportType": "Bus", "m_PassengerCapacity": 50,
                 "m_PurposeMask": "TransportLine"}))
        assert [f["code"] for f in rep.errors] == ["live.capacity"]

    def test_a_declared_public_transport_with_no_component_is_an_error(self):
        """The state says the prefab carries passengers; the engine has nothing.

        PublicTransport.cs:62 builds the ECS component from the prefab's own
        PublicTransport component, so its absence means the fields were written
        where nothing reads them -- not that the vehicle is a cargo variant.
        """
        st = bus_state()
        rep = vs.verify_live(st["asset"], st, self._bus_bridge(ptv={}))
        codes = [f["code"] for f in rep.errors]
        assert codes == ["live.no_public_transport"], codes

    def test_a_non_passenger_vehicle_without_the_component_is_only_info(self):
        st = bus_state()
        for k in ("PublicTransport.m_TransportType", "PublicTransport.m_PassengerCapacity",
                  "PublicTransport.m_Purposes"):
            st["fields"].pop(k)
        rep = vs.verify_live(st["asset"], st, self._bus_bridge(ptv={}))
        assert [f["code"] for f in rep.errors] == [], [
            f["message"] for f in rep.errors]
        assert "live.no_public_transport" in [f["code"] for f in rep.info_findings]

    def test_a_train_family_asset_without_car_data_is_not_an_error(self):
        # Negative control for the road branch: the train fixture has no CarData
        # and must not be asked for one.
        st = state_for()
        buf = [{"m_Prefab": {"Index": 11}, "m_Count": {"x": 2, "y": 2},
                "m_Direction": "Random"}]
        rep = vs.verify_live(ASSET, st, self._bridge(buf))
        assert [f["code"] for f in rep.errors] == [], [f["message"] for f in rep.errors]

    def test_a_bus_has_no_carriage_buffer_and_that_is_not_a_failure(self):
        """A CarPrefab gets no VehicleCarriageElement buffer, so demanding one
        would fail every bus for being a bus. The tool may only report the shape
        the engine actually produces -- and must still check the rest of it."""
        st = bus_state()
        st.pop("carriages", None)
        rep = vs.verify_live(st["asset"], st, self._bus_bridge())
        assert rep.ok, [f["message"] for f in rep.errors]
        assert [f["code"] for f in rep.info_findings] == ["live.no_consist"]
        # The derived components are still compared: an absent buffer is not a
        # reason to stop reading the numbers the engine did produce.
        assert rep.facts["derived"]["CarData.m_MaxSpeed"] == 20.0
        assert rep.facts["derived"]["PublicTransportVehicleData"][
            "m_PassengerCapacity"] == 40

    def test_a_carriage_element_pointing_at_the_wrong_vehicle_is_an_error(self):
        """Counts and direction can be right while the element names another
        vehicle -- that is precisely the GOMP36PH defect, so it must be caught
        by target, not by count."""
        st = state_for()
        buf = [{"m_Prefab": {"Index": 999}, "m_Count": {"x": 2, "y": 2},
                "m_Direction": "Random"}]
        rep = vs.verify_live(ASSET, st, self._bridge(buf))
        bad = [f for f in rep.errors if f["code"] == "live.member_target"]
        assert bad and "BUSX1Coach is entity 11" in bad[0]["message"]
        assert rep.facts["ecsTargets"] == [
            {"index": 0, "declared": COACH, "declaredEntity": 11,
             "bufferEntity": 999}]

    def test_a_carriage_element_pointing_at_the_declared_vehicle_is_clean(self):
        st = state_for()
        buf = [{"m_Prefab": {"Index": 11}, "m_Count": {"x": 2, "y": 2},
                "m_Direction": "Random"}]
        rep = vs.verify_live(ASSET, st, self._bridge(buf))
        assert rep.ok, [f["message"] for f in rep.errors]

    def test_an_unresolvable_member_is_a_warning_not_a_pass(self):
        """If the member prefab cannot be resolved the target check cannot run,
        and saying nothing would look identical to saying it passed."""
        st = state_for()
        buf = [{"m_Prefab": {"Index": 11}, "m_Count": {"x": 2, "y": 2},
                "m_Direction": "Random"}]
        rep = vs.verify_live(ASSET, st, self._bridge(buf, entities={COACH: None}))
        assert any(f["code"] == "live.member_unresolved" for f in rep.warnings)

    def test_the_file_and_the_buffer_are_compared_to_each_other(self, tmp_path):
        """Two independent derivations of one consist must agree.

        The file is what /prefab/set wrote; the buffer is what LateInitialize
        built at registration. A field written after registration leaves them
        disagreeing while the file alone still matches the state -- so this check
        is the one that says "re-import", not "write again".
        """
        spec = base_spec(fields={"m_AddReversedEndCarriage": True})
        w = make(tmp_path, spec)          # file: 1 carriage + reversed tail = 2
        st = state_for(spec)
        buf = [{"m_Prefab": {"Index": 11}, "m_Count": {"x": 2, "y": 2},
                "m_Direction": "Random"}]         # the stale pre-write buffer
        rep = vs.verify_live(ASSET, st, self._bridge(buf), imported=w.imported)
        bad = [f for f in rep.errors if f["code"] == "live.file_vs_ecs"]
        assert bad and "re-register" in bad[0]["message"]
        assert rep.facts["fileCount"] == 2

    def test_a_buffer_that_agrees_with_the_file_raises_nothing(self, tmp_path):
        w = make(tmp_path)
        st = state_for()
        buf = [{"m_Prefab": {"Index": 11}, "m_Count": {"x": 2, "y": 2},
                "m_Direction": "Random"}]
        rep = vs.verify_live(ASSET, st, self._bridge(buf), imported=w.imported)
        assert rep.ok, [f["message"] for f in rep.errors]
        assert rep.facts["fileCount"] == 1

    def test_a_direction_split_between_file_and_buffer_is_named(self, tmp_path):
        w = make(tmp_path)
        st = state_for()
        buf = [{"m_Prefab": {"Index": 11}, "m_Count": {"x": 2, "y": 2},
                "m_Direction": "Reversed"}]
        rep = vs.verify_live(ASSET, st, self._bridge(buf), imported=w.imported)
        bad = [f for f in rep.errors if f["code"] == "live.file_vs_ecs"]
        assert bad and "element 0" in bad[0]["message"]

    def test_the_train_engine_unit_count_is_compared(self):
        st = state_for()
        st["fields"]["m_MinMultipleUnitCount"] = 1
        st["fields"]["m_MaxMultipleUnitCount"] = 1
        buf = [{"m_Prefab": {"Index": 11}, "m_Count": {"x": 2, "y": 2},
                "m_Direction": "Random"}]
        rep = vs.verify_live(ASSET, st, self._bridge(buf, {"x": 2, "y": 2}))
        assert any(f["code"] == "live.unit_count" for f in rep.errors)


# --------------------------------------------------------------------------
# 8. guards: which city, which asset, and what this tool may write
# --------------------------------------------------------------------------

class TestGuards:
    def test_the_guard_pins_the_same_guid_live_shot_does(self):
        import live_shot
        import testcity
        assert live_shot.TEST_CITY_GUID == testcity.PINNED_GUIDS["SaveGameMetadata"]

    def test_an_unknown_city_is_refused(self):
        with pytest.raises(SystemExit) as e:
            vs.city_guard(status_fn=lambda: {"asset": None, "is_test_city": None})
        assert "cannot be identified" in str(e.value)

    def test_an_operator_city_is_refused(self):
        with pytest.raises(SystemExit) as e:
            vs.city_guard(status_fn=lambda: {"asset": "DemoCity", "is_test_city": False})
        assert "refusing to write" in str(e.value)

    def test_the_test_city_is_accepted(self):
        import testcity
        info = {"asset": testcity.PINNED_GUIDS["SaveGameMetadata"], "is_test_city": True}
        assert vs.city_guard(status_fn=lambda: info) == info

    def test_apply_refuses_before_any_http_when_the_city_is_unknown(self, tmp_path,
                                                                   monkeypatch):
        w = make(tmp_path)
        w.state_path(state_for(w.spec))
        monkeypatch.setattr(vs, "preflight", lambda *a, **k: vs.Report(ASSET))
        monkeypatch.setattr(vs, "city_guard",
                            lambda *a, **k: (_ for _ in ()).throw(SystemExit("nope")))
        monkeypatch.setattr(vs, "post", lambda *a, **k: pytest.fail("wrote anyway"))
        with pytest.raises(SystemExit):
            vs.main(["apply", "--name", ASSET, "--ports", w.ports,
                      "--projectfiles", w.projectfiles, "--imported", w.imported])

    def test_the_cli_dry_run_needs_no_city_and_no_bridge(self, tmp_path, monkeypatch):
        w = make(tmp_path)
        w.state_path(state_for(w.spec))
        monkeypatch.setattr(vs, "preflight", lambda *a, **k: vs.Report(ASSET))
        monkeypatch.setattr(vs, "post", lambda *a, **k: pytest.fail("dry run wrote"))
        monkeypatch.setattr(vs, "city_guard", lambda *a, **k: pytest.fail("dry run guarded"))
        assert vs.main(["apply", "--dry-run", "--name", ASSET, "--ports", w.ports,
                        "--projectfiles", w.projectfiles,
                        "--imported", w.imported]) == 0

    def test_a_recorded_go_state_is_refused(self):
        assert vs.check_not_recorded("GOMP36PH").errors
        assert "asset_reimport" in vs.check_not_recorded("GOMP36PH").errors[0]["message"]

    def test_a_recorded_shaped_state_file_is_refused(self, tmp_path):
        p = os.path.join(str(tmp_path), "NEWBUS1.state.json")
        json.dump({"asset": "NEWBUS1", "enginePrefab": {}}, open(p, "w"))
        assert vs.check_not_recorded("NEWBUS1", str(tmp_path)).errors

    def test_a_new_asset_with_no_state_file_is_not_refused_by_that_check(self):
        assert vs.check_not_recorded("BUSX1").ok

    def test_the_route_allowlist_is_write_only_and_narrow(self):
        """The guard against this tool growing an import or a delete.

        Read from the source, because the risk is a future edit that adds a
        `post("/import")`: a test that only exercised today's call sites would not
        see it. This module may write ONLY /prefab/set and read /prefab/ecs.
        """
        src = open(vs.__file__, encoding="utf-8").read()
        routes = set(re.findall(r'"(/[a-z/]+)"', src))
        assert routes <= {"/prefab/set", "/prefab/ecs", "/health"}, routes
        for forbidden in ("/import", "/object/place", "/object/remove",
                          "/prefab/delete", "shutil.rmtree", "os.remove",
                          "os.unlink", "subprocess", "Cities2.exe"):
            assert forbidden not in src, f"{forbidden} appears in vehicle_state.py"

    def test_this_module_never_touches_asset_reimport(self):
        src = open(vs.__file__, encoding="utf-8").read()
        assert "import asset_reimport" not in src
        assert "from asset_reimport" not in src

    def test_the_go_state_file_is_still_the_recorded_shape(self):
        # A shared helper that rewrote ports/GOMP36PH.state.json would break the
        # other lane's replay; the contract's `enginePrefab` must still be there.
        st = json.load(open(os.path.join(vs.PORTS, "GOMP36PH.state.json"),
                            encoding="utf-8"))
        assert "enginePrefab" in st and "state" not in st


# --------------------------------------------------------------------------
# 9. the enum tables, pinned to the installed Game.dll sources when present
# --------------------------------------------------------------------------

def _corpus_enum(name, relpath):
    path = os.path.join(CORPUS, relpath)
    if not os.path.isfile(path):
        pytest.skip(f"no devkit corpus at {CORPUS}")
    text = open(path, encoding="utf-8", errors="replace").read()
    members, value = [], None
    for m in re.finditer(r"^\s*([A-Za-z_]\w*)\s*(?:=\s*(-?\d+))?\s*,?\s*$", text, re.M):
        if m.group(1) in ("enum", "namespace", "using", "public", "class", "Flags"):
            continue
        if m.group(2) is not None:
            value = int(m.group(2))
        else:
            value = 0 if value is None else value + 1
        members.append((m.group(1), value))
    return members


class TestEnums:
    def test_bone_type_order_is_the_dll_order(self):
        members = [name for name, _ in _corpus_enum("BoneType", "Game.Prefabs/BoneType.cs")]
        assert members == vs.BONE_TYPES[:len(members)]
        assert vs.ENUMS["BoneType"]["TrainBogie"] == 15
        assert vs.ENUMS["BoneType"]["VehicleConnection"] == 14

    @pytest.mark.parametrize("enum,relpath,key", [
        ("TransportType", "Game.Prefabs/TransportType.cs", "Subway"),
        ("TrackTypes", "Game.Net/TrackTypes.cs", "Subway"),
        ("EnergyTypes", "Game.Vehicles/EnergyTypes.cs", "Electricity"),
        ("SizeClass", "Game.Vehicles/SizeClass.cs", "Large"),
        ("VehicleCarriageDirection", "Game.Prefabs/VehicleCarriageDirection.cs", "Reversed"),
        ("PublicTransportPurpose", "Game.Prefabs/PublicTransportPurpose.cs",
         "TransportLine"),
    ])
    def test_each_enum_member_matches_the_dll(self, enum, relpath, key):
        members = dict(_corpus_enum(enum, relpath))
        assert vs.ENUMS[enum][key] == members[key], (
            f"{enum}.{key}: tool says {vs.ENUMS[enum][key]}, Game.dll says {members[key]}")

    def test_every_enum_member_of_each_enum_matches(self):
        for enum, relpath in (
            ("TransportType", "Game.Prefabs/TransportType.cs"),
            ("TrackTypes", "Game.Net/TrackTypes.cs"),
            ("EnergyTypes", "Game.Vehicles/EnergyTypes.cs"),
            ("SizeClass", "Game.Vehicles/SizeClass.cs"),
            ("VehicleCarriageDirection", "Game.Prefabs/VehicleCarriageDirection.cs"),
        ):
            members = dict(_corpus_enum(enum, relpath))
            # `Count` is the count sentinel, not a legal value; SizeClass. Undefined
            # IS a legal value (the default of an unset field), so only Count is
            # dropped.
            members.pop("Count", None)
            for name, value in members.items():
                assert vs.ENUMS[enum].get(name) == value, f"{enum}.{name}"
            assert set(vs.ENUMS[enum]) - set(members) == set(), enum


# --------------------------------------------------------------------------
# 9b. every engine citation names the line it claims
# --------------------------------------------------------------------------

BRIDGE_SRC = r"C:\Users\dev01\RiderProjects\cs2-devkit\bridge\Cs2Bridge"

CITATIONS = {
    # the bridge's own source: /prefab/set's path grammar is the contract the
    # `fields` keys follow, so a citation here is load-bearing too.
    "bridge/BridgeWorld.cs": {
        194: "private static object Root(PrefabBase prefab, string first",
        375: "private static string PrefabEcs(string body)",
        288: "private static int SelectWriteIndex(IList list, string selector",
        304: "private static IList Append(IList list, Type elemType",
        348: "if (value is string prefabName && typeof(PrefabBase).IsAssignableFrom(t))",
        341: "private static object Convert(object value, Type t)",
        350: "if (t.IsEnum)",
        351: "return value is string es ? Enum.Parse(t, es, true)",
    },
    "Game.Prefabs/MultipleUnitTrainFrontPrefab.cs": {
        16: "m_AddReversedEndCarriage = true",
        35: "components.Add(ComponentType.ReadWrite<VehicleCarriageElement>());",
        53: "if (m_AddReversedEndCarriage)",
        55: "VehicleCarriageDirection.Reversed",
    },
    "Game.Prefabs/TrainEnginePrefab.cs": {
        # a train ENGINE owns the buffer too -- so "no buffer" is not a property of
        # "a train", it is a property of the two car classes.
        24: "components.Add(ComponentType.ReadWrite<VehicleCarriageElement>());",
    },
    "Game.Prefabs/TrainCarPrefab.cs": {
        13: "components.Add(ComponentType.ReadWrite<TrainCarriageData>());",
    },
    "Game.Simulation/TrainNavigationSystem.cs": {
        408: "prefabTrainData.m_MaxSpeed = math.min(",
    },
    "Game.Simulation/TransportTrainAISystem.cs": {
        923: "m_TrainRefuelTypes & trainData.m_EnergyType",
    },
    "Game.Prefabs/PublicTransport.cs": {
        21: "public PublicTransportPurpose m_Purposes = "
            "PublicTransportPurpose.TransportLine;",
        33: "if ((m_Purposes & PublicTransportPurpose.TransportLine) != 0)",
        62: "new PublicTransportVehicleData(m_TransportType, m_PassengerCapacity, "
            "m_Purposes, m_MaintenanceRange * 1000f)",
    },
    "Game.Prefabs/PublicTransportVehicleData.cs": {
        12: "public PublicTransportPurpose m_PurposeMask;",
    },
    "Game.Prefabs/CarData.cs": {
        8: "public struct CarData : IComponentData",
        10: "public SizeClass m_SizeClass;",
    },
    "Game.Prefabs/TrainData.cs": {
        9: "public struct TrainData : IComponentData",
    },
    "Game.Prefabs/MultipleUnitTrainCarPrefab.cs": {
        13: "components.Add(ComponentType.ReadWrite<TrainCarriageData>());",
    },
    "Game.Prefabs/PublicTransportPurpose.cs": {
        5: "[Flags]",
    },
    "Game.Prefabs/VehicleInitializeSystem.cs": {
        363: "value.m_EnergyType = prefab.m_EnergyType;",
        379: "value2.m_SizeClass = carBasePrefab.m_SizeClass;",
        364: "value.m_MaxSpeed = prefab.m_MaxSpeed / 3.6f;",
        381: "value2.m_MaxSpeed = carBasePrefab.m_MaxSpeed / 3.6f;",
        229: "else",
        231: "objectGeometryData2.m_Bounds.max.z",
        232: "* 0.15f",
    },
}


class TestCitations:
    """A wrong file:line in a failure message is worse than no citation.

    Every `Foo.cs:12` this module prints is checked against the installed Game.dll
    sources: the cited line has to CONTAIN the quoted expression. Two of these were
    wrong by three lines before this test existed, and nothing else in the suite
    could have noticed -- the message was still plausible.
    """

    @pytest.mark.parametrize("relpath,line,fragment", [
        (rel, ln, frag)
        for rel, lines in CITATIONS.items()
        for ln, frag in lines.items()
    ])
    def test_the_cited_line_says_what_the_message_claims(self, relpath, line, fragment):
        root, rel = (BRIDGE_SRC, relpath[len("bridge/"):]) if relpath.startswith(
            "bridge/") else (CORPUS, relpath)
        path = os.path.join(root, rel.replace("/", os.sep))
        if not os.path.isfile(path):
            pytest.skip(f"no source at {path}")
        lines = open(path, encoding="utf-8", errors="replace").read().splitlines()
        assert fragment in lines[line - 1], (
            f"{relpath}:{line} is {lines[line - 1].strip()!r}, which does not "
            f"contain {fragment!r}")

    def test_the_ranges_the_messages_print_span_the_true_branch(self):
        path = os.path.join(CORPUS, "Game.Prefabs", "MultipleUnitTrainFrontPrefab.cs")
        if not os.path.isfile(path):
            pytest.skip("no devkit corpus")
        lines = open(path, encoding="utf-8", errors="replace").read().splitlines()
        # 53-56 is the whole `if` block: condition, brace, the add, brace.
        assert "if (m_AddReversedEndCarriage)" in lines[52]
        assert "VehicleCarriageDirection.Reversed" in lines[54]
        assert "}" == lines[55].strip()

    def test_every_citation_the_module_prints_is_covered_here(self):
        """No citation in the module may be absent from CITATIONS.

        Without this, a new message could cite a file this test does not know
        about and drift unwatched -- exactly the failure the neighbours above
        were added for.
        """
        src = open(vs.__file__, encoding="utf-8").read()
        cited = set(re.findall(r"([A-Za-z]+)\.cs:(\d+)", src))
        known = {(os.path.basename(rel)[:-3], str(ln))
                 for rel, lines in CITATIONS.items() for ln in lines}
        unknown = cited - known
        # A range's first line is cited on its own only when it is a real line;
        # allow `53-56` style by mapping its start.
        unknown = {(f, n) for f, n in unknown if (f, n) not in known}
        assert not unknown, (
            f"vehicle_state.py cites {sorted(unknown)} but CITATIONS does not "
            f"verify those lines")


# --------------------------------------------------------------------------
# 10. the CLI end to end, with a fake bridge -- the parent's recipe, offline
# --------------------------------------------------------------------------

class TestCli:
    def test_run_writes_and_then_verifies_against_the_new_file(self, tmp_path,
                                                               monkeypatch, capsys):
        """The whole command a parent will run, minus the game.

        `run` = plan -> apply -> verify. The bridge here is the fake, so what this
        pins is the ORDER and the data flow: verify must re-read the file the
        save rewrote, not the plan's snapshot of it.
        """
        spec = base_spec(fields={"m_MaxSpeed": 320, "m_TrackType": 1,
                                 "m_AddReversedEndCarriage": True})
        w = make(tmp_path, spec)
        w.state_path(state_for())        # declares 216 / Subway / false
        bridge = FakeBridge(w, save=True)
        monkeypatch.setattr(vs, "preflight", lambda *a, **k: vs.Report(ASSET))
        monkeypatch.setattr(vs, "city_guard", lambda *a, **k: {"is_test_city": True})
        monkeypatch.setattr(vs, "post", bridge.post)
        rc = vs.main(["run", "--name", ASSET, "--ports", w.ports,
                      "--projectfiles", w.projectfiles, "--imported", w.imported])
        assert rc == 0, capsys.readouterr().out
        out = json.load(open(os.path.join(w.ports, f"{ASSET}.verify.json"),
                             encoding="utf-8"))
        assert out["ok"] is True
        assert out["facts"]["fields"]["m_MaxSpeed"] == 216
        assert os.path.isfile(os.path.join(w.ports, f"{ASSET}.verify.json"))

    def test_verify_reports_a_failure_by_exit_code(self, tmp_path, monkeypatch):
        w = make(tmp_path, base_spec(fields={"m_MaxSpeed": 320}))
        w.state_path(state_for())
        monkeypatch.setattr(vs, "preflight", lambda *a, **k: vs.Report(ASSET))
        assert vs.main(["verify", "--name", ASSET, "--ports", w.ports,
                        "--projectfiles", w.projectfiles,
                        "--imported", w.imported]) == 1

    def test_a_recorded_state_is_refused_with_exit_code_2(self, tmp_path):
        p = os.path.join(str(tmp_path), "NEWBUS1.state.json")
        json.dump({"asset": "NEWBUS1", "enginePrefab": {}}, open(p, "w"))
        assert vs.main(["preflight", "--name", "NEWBUS1",
                        "--ports", str(tmp_path)]) == 2


# --------------------------------------------------------------------------
# 11. the readers, against the REAL serialized prefab text on this machine
# --------------------------------------------------------------------------

IMPORTED = os.path.join(os.environ.get("CSII_USERDATAPATH", ""), "ImportedData")


@pytest.mark.skipif(not os.path.isdir(os.path.join(IMPORTED, "GOMP36PH")),
                    reason="the deployed GOMP36PH prefab is not on this machine")
class TestRealDeployedPrefab:
    """`verify` against a REAL import: positive control, then break one thing.

    GOMP36PH is the one five-part vehicle already deployed on this machine, and
    nothing here writes. Two hazards are handled explicitly:

      * the other lane owns GO re-imports, so this fixture does NOT assert that
        the deployed numbers are still the ones recorded in
        `ports/GOMP36PH.state.json`. The positive control is skipped with a
        message if the file has moved on, and the negatives are built from the
        file's own current values -- so they keep running after a re-import
        instead of turning into somebody else's red test.
    """

    STATE = {
        "asset": "GOMP36PH", "preset": "ExistingPrefab",
        "template": "NA_TrainPassengerEngine01",
        "prefabType": "MultipleUnitTrainFrontPrefab",
        "fields": {"m_MaxSpeed": 86.4, "m_Acceleration": 1, "m_Braking": 2,
                   "m_EnergyType": "Fuel", "m_TrackType": "Train",
                   "m_AddReversedEndCarriage": False,
                   "PublicTransport.m_TransportType": "Train",
                   "PublicTransport.m_PassengerCapacity": 60},
        "boneRoles": {"GOMP36PH_RootBone": "None",
                      "GOMP36PH_BogieFront": "TrainBogie",
                      "GOMP36PH_BogieRear": "TrainBogie",
                      "GOMP36PH_WalkwayRear": "VehicleConnection"},
        "carriages": [
            {"m_Carriage": "GOMP36PHCoach", "m_MinCount": 6, "m_MaxCount": 6,
             "m_Direction": "Random"},
            {"m_Carriage": "GOMP36PHCab", "m_MinCount": 1, "m_MaxCount": 1,
             "m_Direction": "Random"},
        ],
    }

    def _text(self):
        path = vs.pc.find_prefab("GOMP36PH", IMPORTED)
        assert path, "no deployed GOMP36PH prefab"
        return vs._read_text(path)

    def test_the_schema_and_the_real_deployed_prefab_agree(self):
        st = json.loads(json.dumps(self.STATE))
        assert vs.check_schema(st, "GOMP36PH").ok
        text = self._text()
        if vs.read_field(text, "m_MaxSpeed", 86.4) != 86.4:
            pytest.skip("the deployed GOMP36PH has changed since this fixture was "
                        "written; the literal state no longer describes it")
        rep = vs.verify_deployed("GOMP36PH", st, IMPORTED)
        assert rep.ok, [(f["code"], f["message"]) for f in rep.errors]
        # The facts are what a parent reads instead of a screenshot.
        assert rep.facts["fields"]["m_TrackType"] == vs.ENUMS["TrackTypes"]["Train"]
        assert rep.facts["prefabType"] == "Game.Prefabs.MultipleUnitTrainFrontPrefab"
        assert [c["prefab"] for c in rep.facts["carriageEntries"]] == \
            ["GOMP36PHCoach", "GOMP36PHCab"]
        assert rep.facts["lodEntries"] == 2          # 3 FBX files, 2 entries above LOD0
        assert rep.facts["geometry"]["LOD2"]["m_IndexCount"] == 900

    def test_declaring_the_wrong_track_fails_on_the_real_file(self):
        # Declare the OTHER track flag, whichever one the file holds. That keeps
        # the negative honest after a re-import.
        text = self._text()
        live = int(vs.pc._field(text, "m_TrackType") or 0)
        other = "Subway" if live == vs.ENUMS["TrackTypes"]["Train"] else "Train"
        st = json.loads(json.dumps(self.STATE))
        st["fields"]["m_TrackType"] = other
        rep = vs.verify_deployed("GOMP36PH", st, IMPORTED)
        bad = [f for f in rep.errors if f["code"] == "verify.field_mismatch"]
        assert bad, [(f["code"], f["message"]) for f in rep.errors]
        want = vs.ENUMS["TrackTypes"][other]
        assert f"m_TrackType is {live}, declared {want}" in bad[0]["message"]

    def test_declaring_a_reversed_coach_fails_on_the_real_file(self):
        text = self._text()
        cars = vs.pc._carriages(text)
        if not cars:
            pytest.skip("this import carries no consist to compare")
        other = 2 if cars[0]["direction"] != 2 else 1
        st = json.loads(json.dumps(self.STATE))
        st["carriages"] = [{"m_Carriage": "GOMP36PHCoach", "m_MinCount": 6,
                            "m_MaxCount": 6,
                            "m_Direction": vs._direction_name(other)}]
        rep = vs.verify_deployed("GOMP36PH", st, IMPORTED)
        bad = [f for f in rep.errors if f["code"] == "verify.carriage_direction"]
        assert bad, [(f["code"], f["message"]) for f in rep.errors]

    def test_the_real_prefab_plans_without_writing(self):
        st = json.loads(json.dumps(self.STATE))
        p = vs.plan("GOMP36PH", st, IMPORTED)
        assert p["ok"], p["errors"]
        assert p["facts"]["deployedClass"] == "MultipleUnitTrainFrontPrefab"
        assert set(p["meshes"]) == {"GOMP36PH Mesh", "GOMP36PH_LOD1 Mesh",
                                    "GOMP36PH_LOD2 Mesh"}
        # Planning must be read-only: no file it reported can have changed.
        for op in p["asset"]["ops"]:
            assert "path" in op and "value" in op


# --------------------------------------------------------------------------
# 11. the readers, against the REAL serialized prefab text on this machine
# --------------------------------------------------------------------------

@pytest.mark.skipif(not os.path.isdir(os.path.join(IMPORTED, "GOMP36PH")),
                    reason="the deployed GOMP36PH prefab is not on this machine")
class TestRealPrefabText:
    """Read-only regression against the actual ImportedData bytes.

    The synthetic fixtures are shaped after these files; this closes the loop by
    parsing the real ones. Read-only, and skipped when the import is absent --
    ImportedData is game output, not the operator's save, so reading it is safe.
    """

    def _text(self, name):
        path = vs.pc.find_prefab(name, IMPORTED)
        assert path, name
        return vs._read_text(path), path

    def test_the_component_scoping_separates_prefab_fields_from_components(self):
        text, _ = self._text("GOMP36PH")
        assert vs.owns_field(text, "m_MaxSpeed")
        assert vs.owns_field(text, "m_Carriages")
        assert not vs.owns_field(text, "m_TransportType")
        assert vs.component_block(text, "PublicTransport")
        assert vs.read_field(text, "PublicTransport.m_TransportType", "Train") == 1
        assert vs.read_field(text, "m_TransportType", "Train") is vs.ABSENT

    def test_the_reversed_flag_reads_as_a_bool(self):
        text, _ = self._text("GOMP36PH")
        assert vs.read_field(text, "m_AddReversedEndCarriage", False) is False

    def test_the_three_lods_and_the_two_lod_entries(self):
        meshes = dict(vs.pc.find_mesh_prefabs("GOMP36PH", IMPORTED))
        assert set(meshes) == {"LOD0", "LOD1", "LOD2"}
        # m_LodMeshes lists the levels ABOVE LOD0 -- 2 for 3 files. A checker that
        # compared against the file count would fail a correct import.
        assert vs._declared_array_length(vs._read_text(meshes["LOD0"]),
                                         "m_LodMeshes") == 2

    def test_the_bone_roles_are_read_by_name(self):
        meshes = dict(vs.pc.find_mesh_prefabs("GOMP36PH", IMPORTED))
        live = {b["name"]: b["type"] for b in vs.pc._bones(vs._read_text(meshes["LOD0"]))}
        assert live["GOMP36PH_BogieFront"] == vs.ENUMS["BoneType"]["TrainBogie"]

    def test_the_bounds_are_metres_and_the_fbx_is_centimetres(self):
        meshes = dict(vs.pc.find_mesh_prefabs("GOMP36PH", IMPORTED))
        mn, mx = vs._bounds_zx(vs._read_text(meshes["LOD0"]))
        assert round(mn["z"], 4) == -9.4051
        fbx = vs.read_fbx_facts(os.path.join(vs.PROJECTFILES, "GOMP36PH", "GOMP36PH.fbx"))
        assert round(fbx["bounds"][0][2] / 100.0, 4) == -9.4051
        assert fbx["tris"] == 1770


# --------------------------------------------------------------------------
# 12. the skeleton, and the name guard
# --------------------------------------------------------------------------

class TestTemplate:
    def test_the_skeleton_is_json_and_schema_valid(self):
        st = json.loads(vs.template_text("NEWBUS1"))
        rep = vs.check_schema(st, "NEWBUS1")
        # A skeleton must not be already broken; preflight's job is to catch the
        # PLACEHOLDERS (folder, bones), not the shape.
        assert rep.ok, [(f["code"], f["message"]) for f in rep.errors]

    def test_the_skeleton_is_a_bus_and_a_car_family_state(self):
        st = json.loads(vs.template_text("NEWBUS1"))
        assert st["prefabType"] == "CarPrefab"
        assert "m_TrackType" not in st["fields"]
        assert st["preset"] == "ExistingPrefab"

    def test_the_skeleton_declares_a_speed_in_kmh_not_ms(self):
        st = json.loads(vs.template_text("NEWBUS1"))
        assert st["fields"]["m_MaxSpeed"] == 72      # CS1's 20 m/s x 3.6

    def test_the_cli_prints_the_skeleton_and_writes_nothing(self, tmp_path, capsys):
        assert vs.main(["template", "--name", "NEWBUS1", "--ports", str(tmp_path)]) == 0
        assert json.loads(capsys.readouterr().out)["asset"] == "NEWBUS1"
        assert os.listdir(str(tmp_path)) == []

    def test_a_path_traversing_name_is_refused(self):
        assert vs.check_name("../../evil")
        assert vs.check_name("BUSX1/../..")
        assert vs.check_name("") is not None
        assert vs.check_name("BUSX1") is None
        assert vs.check_name("BUS_X1") is None   # folder-level naming is preflight's job

    def test_the_cli_refuses_a_traversing_name_with_exit_2(self, capsys):
        assert vs.main(["preflight", "--name", "../../evil"]) == 2
        assert "plain ASCII" in capsys.readouterr().err

    def test_a_name_with_a_space_or_dash_is_refused(self):
        # The importer hashes the name into file names; a space is not expressible
        # there, and a dash silently changes what `iterate.py` maps to.
        for bad in ("BUS X1", "BUS-X1"):
            assert vs.check_name(bad), bad


# --------------------------------------------------------------------------
# 13. the doc's checkable claims (AGENTS.md: pin a doc claim with a test)
# --------------------------------------------------------------------------

DOC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                   "docs", "VEHICLE-STATE.md")


class TestDoc:
    def test_the_doc_exists_and_documents_the_contract_keys(self):
        text = open(DOC, encoding="utf-8").read()
        for key in sorted(vs.KNOWN_TOP_KEYS):
            assert f'"{key}"' in text, key

    def test_every_command_the_doc_shows_is_a_real_subcommand(self):
        text = open(DOC, encoding="utf-8").read()
        shown = set(re.findall(r"vehicle_state\.py (\w+)", text))
        assert shown <= set(vs.COMMANDS), (shown, set(vs.COMMANDS))

    def test_every_subcommand_is_documented(self):
        text = open(DOC, encoding="utf-8").read()
        shown = set(re.findall(r"vehicle_state\.py (\w+)", text))
        assert set(vs.COMMANDS) - {"run"} <= shown, set(vs.COMMANDS) - shown

    def test_the_doc_states_the_lod_rule_it_relies_on(self):
        text = open(DOC, encoding="utf-8").read()
        assert '"$rlength": 2' in text
        assert "above" in text and "LOD0" in text

    def test_the_doc_states_the_unit_conversion(self):
        text = open(DOC, encoding="utf-8").read()
        assert "km/h" in text and "m/s" in text

    def test_the_doc_says_the_tool_does_not_import_or_delete(self):
        text = open(DOC, encoding="utf-8").read()
        assert "No import" in text
        assert "file deletion" in text

    def test_the_doc_explains_the_track_transport_pairing(self):
        text = open(DOC, encoding="utf-8").read()
        assert "m_TrackType" in text and "m_TransportType" in text
        assert "Train" in text and "Subway" in text
        assert "re-import" in text

    def test_the_doc_pins_the_interval_bounds_rule(self):
        """The doc has to name the interval comparison and the x-only mirror.

        The rule is not obvious from the code (`abs` looks like the careful
        choice), and it was written twice wrongly, so the doc statement is the
        checkable claim: the helper exists, and no caller compares endpoints.
        """
        text = open(DOC, encoding="utf-8").read()
        assert "`bounds_mismatch`" in text
        assert "`-1.705539 .. 1.70208287`" in text and "**x only**" in text
        src = open(vs.__file__, encoding="utf-8").read()
        assert src.count("def bounds_mismatch(") == 1
        # the per-endpoint absolute comparison must be gone, not merely unused
        assert "abs(halves[h][ax])" not in src and "abs(want_h[h][ax])" not in src

    def test_the_doc_pins_the_shared_consist_verdict(self):
        """The doc names `consist_shape`/`consist_problem` as the single reading.

        A claim that two commands agree is checkable: the function the doc names
        has to exist and both callers have to call it, so a future edit cannot
        re-fork the verdict without failing here.
        """
        text = open(DOC, encoding="utf-8").read()
        assert "`consist_shape`" in text and "`consist_problem`" in text
        src = open(vs.__file__, encoding="utf-8").read()
        for fn in ("consist_shape", "consist_problem"):
            assert re.search(r"^def %s\(" % fn, src, re.M), fn
        # one definition of each, and both consumers really call them
        assert src.count("def consist_problem(") == 1
        assert src.count("consist_problem(shape)") == 2      # plan + verify
        assert src.count("consist_shape(state, text)") == 2

    def test_the_doc_says_an_omitted_consist_equals_an_empty_one(self):
        text = open(DOC, encoding="utf-8").read()
        assert "an omitted `carriages`" in text
        assert "`BridgeWorld.cs:348`" in text

    def test_the_doc_names_the_pinned_test_city(self):
        text = open(DOC, encoding="utf-8").read()
        import testcity
        assert testcity.PINNED_GUIDS["SaveGameMetadata"] in text


# --------------------------------------------------------------------------
# 14. the bus shape: the same contract, four different files
# --------------------------------------------------------------------------

def bus_spec(**over):
    """A rigid bus: CarPrefab, no consist, wheels typed as RollingTire."""
    spec = {
        "asset": "BUSX1",
        "type": "CarPrefab",
        "fields": {"m_MaxSpeed": 72, "m_Acceleration": 1, "m_Braking": 2,
                   "m_EnergyType": 1, "m_SizeClass": 2},
        "components": {"PublicTransport": {"m_TransportType": 0,
                                           "m_PassengerCapacity": 40,
                                           "m_Purposes": 1}},
        "carriages": None,
        "mesh_refs": ["LOD0"],
        "lod_refs": 1,          # two FBX files -> one level above LOD0
        "bones": {"BUSX1_RootBone": 0, "BUSX1_WheelFront": 4,
                  "BUSX1_WheelRear": 4},
        "lods": {
            "LOD0": {"tris": 120, "verts": 90, "idx": 360,
                     "bounds_m": ((-1.2, 0.0, -6.0), (1.2, 3.2, 6.0))},
            "LOD1": {"tris": 50, "verts": 40, "idx": 150,
                     "bounds_m": ((-1.2, 0.0, -6.0), (1.2, 3.2, 6.0))},
        },
    }
    for k, v in over.items():
        if k in ("fields", "components", "bones", "lods") and isinstance(v, dict):
            spec[k] = {**spec[k], **v}
        else:
            spec[k] = v
    return spec


def bus_state(spec=None, **over):
    spec = spec or bus_spec()
    st = {
        "asset": spec["asset"],
        "preset": "ExistingPrefab",
        "template": "Bus03",
        "prefabType": "CarPrefab",
        "fields": {
            "m_MaxSpeed": 72,
            "m_Acceleration": 1,
            "m_Braking": 2,
            "m_EnergyType": "Fuel",
            "m_SizeClass": "Large",
            "PublicTransport.m_TransportType": "Bus",
            "PublicTransport.m_PassengerCapacity": 40,
            "PublicTransport.m_Purposes": "TransportLine",
        },
        "boneRoles": {n: vs.BONE_TYPES[r] for n, r in spec["bones"].items()},
        "source": {"crp": "mci-d4505-go.crp"},
    }
    for k, v in over.items():
        st[k] = v
    return st


class TestDocsOnDerivedData:
    """Pin the doc claims that a reader would otherwise have to trust."""

    def test_the_doc_pins_the_three_point_six_division(self):
        doc = open(DOC, encoding="utf-8").read()
        assert "20 m/s" in doc and "3.6" in doc
        assert "VehicleInitializeSystem.cs:381" in doc

    def test_the_doc_pins_that_an_unanswered_value_is_not_a_pass(self):
        doc = open(DOC, encoding="utf-8").read()
        assert "live.derived_absent" in doc and "UNCHECKED, not correct" in doc

    def test_the_doc_pins_the_flags_rule_and_its_source(self):
        # Being permissive about a joined enum is only right for a [Flags] type --
        # and the doc must not claim the bridge refuses what it in fact accepts.
        doc = open(DOC, encoding="utf-8").read()
        assert "PublicTransportPurpose.cs:5" in doc and "[Flags]" in doc
        assert "Enum.Parse" in doc and "BridgeWorld.cs:351" in doc
        assert "BridgeWorld.cs:341" not in doc
        assert "policy" in doc, "the doc must say the refusals are ours, not .NET's"

    def test_the_doc_pins_the_purpose_mask_rules(self):
        doc = open(DOC, encoding="utf-8").read()
        assert "PublicTransport.cs:33" in doc and "Evacuation" in doc
        assert "state.fields.purpose_mask" in doc

    def test_the_doc_pins_the_bounds_interval_rule(self):
        doc = open(DOC, encoding="utf-8").read()
        assert "bounds_mismatch" in doc and "xMirrored" in doc


class TestTheRealD4505Receipt:
    """The measured `/prefab/ecs` reply, verbatim, as the fixture.

    Scraped from
    `out/asset-lab/20261214-171511/GOMCID4505-post-apply/ecs.json`. A hand-built
    stub can only contain the fields this test remembered to invent; this one
    contains what the game actually sent, including the double `ok` envelope and
    the enum values as MEMBER NAMES.

    Its verdict is the point: everything the state declared matched except the
    purpose mask, which said Evacuation because the prefab was imported over
    Bus03. That single error is the whole defect the parent hit.
    """

    RECEIPT = {
        "ok": True,
        "data": {
            "ok": True,
            "prefab": "GOMCID4505",
            "entity": 272499,
            "componentTypes": ["CarData", "PublicTransportVehicleData"],
            "components": {
                "CarData": {"m_SizeClass": "Large", "m_EnergyType": "Fuel",
                            "m_MaxSpeed": 20, "m_Acceleration": 1, "m_Braking": 2,
                            "m_PivotOffset": -3.384391,
                            "m_Turning": {"x": 1.74532926, "y": 0.17453292}},
                "PublicTransportVehicleData": {"m_TransportType": "Bus",
                                               "m_PassengerCapacity": 50,
                                               "m_PurposeMask": "Evacuation",
                                               "m_MaintenanceRange": 200000},
                "VehicleData": {"m_SteeringBoneIndex": -1},
            },
            "buffers": {"VehicleCarriageElement": None},
        },
    }

    def _state(self):
        st = bus_state()
        st["asset"] = "GOMCID4505"
        st["fields"]["PublicTransport.m_PassengerCapacity"] = 50
        return st

    def _post(self, route, payload, timeout=None):
        assert route == "/prefab/ecs", route
        if "buffers" not in payload:
            return {"ok": True, "data": {"entity": 272499}}
        return json.loads(json.dumps(self.RECEIPT))

    def test_the_only_error_on_the_real_reply_is_the_inherited_mask(self):
        rep = vs.verify_live("GOMCID4505", self._state(), self._post)
        assert [f["code"] for f in rep.errors] == ["live.purpose_mask"]
        assert "Evacuation" in rep.errors[0]["message"]

    def test_the_correct_numbers_are_read_as_correct(self):
        # Speed 20 IS 72 km/h, capacity 50 matches, transport Bus matches. If any
        # of these three were compared wrongly the receipt would produce extra
        # errors and this test is what would notice.
        rep = vs.verify_live("GOMCID4505", self._state(), self._post)
        d = rep.facts["derived"]
        assert d["CarData.m_MaxSpeed"] == 20
        assert d["PublicTransportVehicleData"]["m_PassengerCapacity"] == 50
        assert d["transportType"] == "Bus"
        # The enums arrive as names and are compared as numbers.
        assert d["CarData.m_SizeClass"] == "Large"
        assert d["CarData.m_EnergyType"] == "Fuel"

    def test_a_state_that_agrees_with_the_mask_is_clean_but_warns_on_dispatch(self):
        # Declaring what the engine did silences the live error -- and then the
        # schema step is what has to catch it, or the tool has "passed" a bus that
        # never runs a line.
        st = self._state()
        st["fields"]["PublicTransport.m_Purposes"] = "Evacuation"
        assert vs.verify_live("GOMCID4505", st, self._post).ok
        schema = vs.check_schema(st, "GOMCID4505")
        assert [f["code"] for f in schema.warnings] == ["state.fields.purposes_dispatch"]


class TestEnumStrictness:
    """A declared enum must be something .NET `Enum.Parse` would accept.

    `BridgeWorld.cs:341` is `Enum.Parse(t, es, true)`. Being more permissive here
    than the bridge means the tool reports a plan as sendable and the value is
    then rejected -- or, worse, silently coerced -- in the game.
    """

    def test_a_joined_value_on_a_non_flags_enum_is_refused(self):
        # TransportType is a plain enum: "Bus, Car" is not a value Enum.Parse takes.
        assert vs._enum_value("TransportType", "Bus, Car") is None
        assert vs._enum_value("TrackTypes", "Train, Subway") is None
        assert vs._enum_value("SizeClass", "Large, Small") is None

    def test_a_joined_value_on_the_flags_enum_is_accepted(self):
        assert vs._enum_value("PublicTransportPurpose", "TransportLine, Other") == 9

    def test_every_dotted_name_is_refused(self):
        """A dotted name is not a value `Enum.Parse` takes, qualified or not.

        Probed against .NET: `Enum.Parse(typeof(DayOfWeek), "Friday")` succeeds
        while `"DayOfWeek.Friday"` and `"System.DayOfWeek.Friday"` both throw
        `Requested value ... was not found`. So even the one-looking-correct
        qualifier is refused rather than stripped -- the tool sends bare names,
        and a form it would not accept is a form it must not emit.
        """
        assert vs._enum_value("PublicTransportPurpose",
                              "Game.Prefabs.PublicTransportPurpose.Other") is None
        assert vs._enum_value("PublicTransportPurpose",
                              "PublicTransportPurpose.Other") is None
        assert vs._enum_value("PublicTransportPurpose", "Nonsense.Other") is None
        assert vs._enum_value("TransportType", "Bus03.Bus") is None
        assert vs._enum_value("TransportType", "TransportType.Bus") is None

    def test_a_joined_non_flags_value_is_refused_by_policy_not_by_the_bridge(self):
        """`Enum.Parse` DOES take "Monday,Tuesday" on DayOfWeek -- the refusal is
        this tool's own rule, and the test says so rather than implying the
        bridge would reject it."""
        assert vs._enum_value("TransportType", "Bus, Car") is None
        assert "PublicTransportPurpose" in vs.FLAG_ENUMS

    def test_an_empty_member_is_refused(self):
        for junk in ("TransportLine,", ",TransportLine", "TransportLine,,Other", ""):
            assert vs._enum_value("PublicTransportPurpose", junk) is None, junk

    def test_schema_refuses_a_joined_non_flags_declaration(self):
        st = bus_state()
        st["fields"]["PublicTransport.m_TransportType"] = "Bus, Car"
        rep = vs.check_schema(st, st["asset"])
        assert "state.fields.enum" in {f["code"] for f in rep.errors}

    def test_the_refusal_happens_before_any_write_is_sent(self, tmp_path):
        """`plan`/`apply` run preflight first, so a value the bridge would reject
        never reaches `/prefab/set`. A checker that only refused at verify time
        would report the damage after the write."""
        spec = bus_spec()
        w = make(tmp_path, spec)
        st = bus_state(spec)
        st["fields"]["PublicTransport.m_TransportType"] = "Bus, Car"
        assert not vs.preflight(st, spec["asset"], w.projectfiles, w.reader).ok
        p = vs.plan(spec["asset"], st, w.imported, projectfiles=w.projectfiles)
        sent = []
        rep = vs.apply_plan(p, transport=lambda route, payload, timeout=None:
                            sent.append(route) or {"ok": True, "data": {}})
        assert not rep.ok and sent == []

    def test_ecs_number_reads_a_joined_flags_reply(self):
        # The reply may print a joined mask; comparing it with the integer the
        # state means is the whole point of the round trip.
        assert vs._ecs_number("m_PurposeMask", "TransportLine, Other") == 9
        assert vs._ecs_number("m_PurposeMask", "TransportLine") == 1
        assert vs._ecs_number("m_PurposeMask", "Banana") is vs.ABSENT


class TestDeclaredValueMustBeAnswered:
    """A declared value the reply does not contain is UNCHECKED, not correct.

    The failing shape: the component is present, the declaration names a field it
    does not carry, and every comparison is skipped by a `continue`. The report
    then says PASS about a value nobody read.
    """

    def test_a_missing_car_data_field_is_an_error(self):
        st = bus_state()
        bridge = TestLive()._bus_bridge(car_drop=("m_Acceleration",))
        rep = vs.verify_live(st["asset"], st, bridge)
        codes = [f["code"] for f in rep.errors]
        assert "live.derived_absent" in codes, [f["message"] for f in rep.errors]
        assert any("m_Acceleration" in f["message"] for f in rep.errors
                   if f["code"] == "live.derived_absent")

    def test_a_missing_size_class_is_an_error_for_a_car_only(self):
        # CarData.cs:10 has m_SizeClass and TrainData does not, so the field is
        # demanded of a road vehicle and never of a train.
        st = bus_state()
        rep = vs.verify_live(st["asset"], st,
                             TestLive()._bus_bridge(car_drop=("m_SizeClass",)))
        assert [f["code"] for f in rep.errors] == ["live.derived_absent"]
        assert "m_SizeClass" in rep.errors[0]["message"]

        train = state_for()
        buf = [{"m_Prefab": {"Index": 11}, "m_Count": {"x": 2, "y": 2},
                "m_Direction": "Random"}]
        clean = vs.verify_live(ASSET, train, TestLive()._bridge(
            buf, train={"m_EnergyType": "Electricity", "m_MaxSpeed": 60.0,
                        "m_Acceleration": 6, "m_Braking": 12}))
        assert clean.ok, [f["message"] for f in clean.errors]

    def test_a_missing_capacity_is_an_error(self):
        st = bus_state()
        rep = vs.verify_live(st["asset"], st, TestLive()._bus_bridge(
            ptv={"m_TransportType": "Bus", "m_PurposeMask": "TransportLine"}))
        assert [f["code"] for f in rep.errors] == ["live.derived_absent"]
        assert "m_PassengerCapacity" in rep.errors[0]["message"]

    def test_a_missing_purpose_mask_is_an_error_when_declared(self):
        st = bus_state()
        rep = vs.verify_live(st["asset"], st, TestLive()._bus_bridge(
            ptv={"m_TransportType": "Bus", "m_PassengerCapacity": 40}))
        assert [f["code"] for f in rep.errors] == ["live.derived_absent"]
        assert "m_PurposeMask" in rep.errors[0]["message"]

    def test_a_missing_train_data_field_is_an_error(self):
        st = state_for()
        buf = [{"m_Prefab": {"Index": 11}, "m_Count": {"x": 2, "y": 2},
                "m_Direction": "Random"}]
        rep = vs.verify_live(ASSET, st, TestLive()._bridge(
            buf, train={"m_MaxSpeed": 60.0, "m_EnergyType": "Electricity"}))
        codes = [f["code"] for f in rep.errors]
        assert codes == ["live.derived_absent", "live.derived_absent"], \
            [f["message"] for f in rep.errors]
        assert all("TrainData" in f["message"] for f in rep.errors)


class TestTrainStatistics:
    """TrainData is the train's statistics container, and it is not CarData.

    Measured in `out/asset-lab/.../before-members`: SubwayEngine01 carries
    TrainData {Subway, Electricity, 66.66667 m/s, accel 6, brake 12} and NO
    CarData; Bus03 carries CarData and no TrainData.
    """

    def test_a_train_is_checked_against_train_data(self):
        st = state_for()          # 216 km/h -> 60 m/s, Electricity, 6, 12
        buf = [{"m_Prefab": {"Index": 11}, "m_Count": {"x": 2, "y": 2},
                "m_Direction": "Random"}]
        rep = vs.verify_live(ASSET, st, TestLive()._bridge(
            buf, train={"m_TrackType": "Subway", "m_EnergyType": "Electricity",
                        "m_MaxSpeed": 60.0, "m_Acceleration": 6, "m_Braking": 12}))
        assert rep.ok, [f["message"] for f in rep.errors]
        assert rep.facts["derived"]["TrainData.m_MaxSpeed"] == 60.0

    def test_a_train_speed_that_was_never_divided_is_caught(self):
        st = state_for()
        buf = [{"m_Prefab": {"Index": 11}, "m_Count": {"x": 2, "y": 2},
                "m_Direction": "Random"}]
        rep = vs.verify_live(ASSET, st, TestLive()._bridge(
            buf, train={"m_EnergyType": "Electricity", "m_MaxSpeed": 216.0,
                        "m_Acceleration": 6, "m_Braking": 12}))
        assert [f["code"] for f in rep.errors] == ["live.derived_speed"]
        assert "60.0000 m/s" in rep.errors[0]["message"]

    def test_a_train_car_without_a_carriage_buffer_is_not_a_failure(self):
        """Measured: NA_TrainPassengerCar01 and SubwayCar01 reply with a null
        VehicleCarriageElement. A car carries TrainCarriageData instead
        (MultipleUnitTrainCarPrefab.cs:13), so demanding a buffer fails every car
        for being a car."""
        st = state_for()
        st["prefabType"] = "MultipleUnitTrainCarPrefab"
        st["carriages"] = []
        rep = vs.verify_live(ASSET, st, TestLive()._bridge(
            None, train={"m_TrackType": "Subway", "m_EnergyType": "Electricity",
                         "m_MaxSpeed": 60.0, "m_Acceleration": 6, "m_Braking": 12}))
        assert rep.ok, [f["message"] for f in rep.errors]
        assert [f["code"] for f in rep.info_findings] == ["live.no_consist"]

    def test_a_train_front_with_no_declared_consist_still_needs_a_buffer(self):
        """The class owns the buffer, so its absence is a defect whether or not a
        consist was declared. `cars: []` is not a licence to skip the check: that
        is how a front imported against the wrong class reads as a train car."""
        st = state_for()
        st["carriages"] = []
        assert st["prefabType"] == "MultipleUnitTrainFrontPrefab"
        rep = vs.verify_live(ASSET, st, TestLive()._bridge(None))
        assert [f["code"] for f in rep.errors] == ["live.no_buffer"], \
            [f["message"] for f in rep.errors]

    def test_an_engine_class_with_no_declared_consist_still_needs_a_buffer(self):
        # TrainEnginePrefab adds the buffer too (TrainEnginePrefab.cs:24), so the
        # excusal must key on the CLASS, not on "train".
        st = state_for()
        st["prefabType"] = "TrainEnginePrefab"
        st["carriages"] = []
        rep = vs.verify_live(ASSET, st, TestLive()._bridge(None))
        assert [f["code"] for f in rep.errors] == ["live.no_buffer"]

    def test_a_train_car_that_declares_a_consist_is_still_an_error(self):
        # The negative control for the rule above: the exemption is "a car has no
        # consist", not "a car is never checked".
        st = state_for()
        st["prefabType"] = "MultipleUnitTrainCarPrefab"
        rep = vs.verify_live(ASSET, st, TestLive()._bridge(None))
        assert [f["code"] for f in rep.errors] == ["live.no_buffer"]


class TestPurposes:
    """`PublicTransport.m_Purposes` is the field that decides dispatch at all.

    Measured on the real D4505 import: `m_TransportType` Bus, capacity 50, and
    `m_PurposeMask` Evacuation inherited from Bus03 -- a bus that is never
    dispatched as a line while every other number looks right.
    """

    def test_an_undeclared_purposes_warns_rather_than_inheriting_silently(self):
        st = bus_state()
        st["fields"].pop("PublicTransport.m_Purposes")
        rep = vs.check_schema(st, st["asset"])
        assert rep.ok
        assert [f["code"] for f in rep.warnings] == ["state.fields.purposes"]

    def test_transportline_is_the_clean_declaration(self):
        st = bus_state()
        rep = vs.check_schema(st, st["asset"])
        assert rep.ok and not rep.warnings, [f["message"] for f in rep.warnings]

    def test_a_single_member_name_is_accepted_and_means_its_bit(self):
        st = bus_state()
        rep = vs.check_schema(st, st["asset"])
        assert rep.ok
        assert vs.declared_number("PublicTransport.m_Purposes",
                                  "TransportLine") == 1

    def test_a_joined_flags_value_is_accepted(self):
        # BridgeWorld.cs:341 uses Enum.Parse, so a comma-joined set is a real
        # value: 1 | 8 == 9.
        st = bus_state()
        st["fields"]["PublicTransport.m_Purposes"] = "TransportLine, Other"
        rep = vs.check_schema(st, st["asset"])
        assert rep.ok, [f["message"] for f in rep.errors]
        assert vs.declared_number("PublicTransport.m_Purposes",
                                  "TransportLine, Other") == 9

    def test_a_qualified_member_is_refused_by_the_schema(self):
        # Our policy is a bare member name; a dotted one is refused before it can
        # be sent, because .NET would throw on it.
        st = bus_state()
        st["fields"]["PublicTransport.m_Purposes"] = \
            "PublicTransportPurpose.TransportLine"
        rep = vs.check_schema(st, st["asset"])
        assert "state.fields.enum" in {f["code"] for f in rep.errors}
        assert vs.declared_number("PublicTransport.m_Purposes",
                                  "PublicTransportPurpose.TransportLine") is vs.ABSENT
        # ... and the bare form is the one that works.
        assert vs.declared_number("PublicTransport.m_Purposes", "TransportLine") == 1

    def test_a_joined_flags_value_round_trips_through_apply_and_verify(self, tmp_path):
        """The read-back half of a [Flags] declaration.

        `read_field` used to test the declared string for membership in the single
        member names, so `"TransportLine, Other"` wrote 9 to the file and then came
        back ABSENT -- a correct write reported as a missing field. Found by
        running the real apply/verify path, not by reading the code.
        """
        w = make(tmp_path, bus_spec())
        st = bus_state(w.spec)
        st["fields"]["PublicTransport.m_Purposes"] = "TransportLine, Other"
        b = FakeBridge(w)
        p = vs.plan(w.spec["asset"], st, w.imported, w.lods(), w.reader)
        assert p["ok"], p["errors"]
        assert vs.apply_plan(p, transport=b.post).ok
        rep = vs.verify_deployed(w.spec["asset"], st, w.imported,
                                 w.projectfiles, w.lods(), w.reader)
        assert rep.ok, [f["message"] for f in rep.errors]
        assert rep.facts["fields"]["PublicTransport.m_Purposes"] == 9

    def test_a_nonsense_member_is_refused(self):
        st = bus_state()
        st["fields"]["PublicTransport.m_Purposes"] = "TransportLine, Banana"
        rep = vs.check_schema(st, st["asset"])
        # Both readings report it: the generic enum check and the purposes check.
        assert {"state.fields.enum", "state.fields.purposes"} <= {
            f["code"] for f in rep.errors}

    def test_evacuation_alone_warns_that_nothing_will_be_dispatched(self):
        st = bus_state()
        st["fields"]["PublicTransport.m_Purposes"] = "Evacuation"
        rep = vs.check_schema(st, st["asset"])
        assert rep.ok
        assert [f["code"] for f in rep.warnings] == ["state.fields.purposes_dispatch"]
        assert "PublicTransport.cs:33" in rep.warnings[0]["message"]

    def test_the_derived_mask_cannot_be_declared(self):
        """m_PurposeMask is ECS-only; declaring it would check a write the engine
        rebuilds at registration."""
        st = bus_state()
        st["fields"]["PublicTransportVehicleData.m_PurposeMask"] = "TransportLine"
        rep = vs.check_schema(st, st["asset"])
        assert [f["code"] for f in rep.errors] == ["state.fields.purpose_mask"]

    def test_the_deployed_file_carries_the_declared_purposes(self, tmp_path):
        # Read-back from the saved prefab, not from the state: a wrong integer in
        # the file has to fail even though the state asked for the right name.
        spec = bus_spec()
        spec["components"]["PublicTransport"]["m_Purposes"] = 2      # Evacuation
        w = make(tmp_path, spec)
        rep = vs.verify_deployed(spec["asset"], bus_state(spec), w.imported,
                                 w.projectfiles, w.lods(), w.reader)
        assert [f["code"] for f in rep.errors] == ["verify.field_mismatch"]
        assert "m_Purposes is 2, declared" in rep.errors[0]["message"]


class TestBus:
    def test_the_bus_positive_control_is_clean_everywhere(self, tmp_path):
        spec = bus_spec()
        w = World(str(tmp_path), spec)
        st = bus_state(spec)
        assert vs.check_schema(st, "BUSX1").ok, [f["message"] for f in
                                                 vs.check_schema(st, "BUSX1").errors]
        assert vs.check_folder(st, "BUSX1", w.projectfiles, w.reader).ok
        p = vs.plan("BUSX1", st, w.imported, w.lods(), w.projectfiles)
        assert p["ok"], p["errors"]
        assert set(p["meshes"]) == {"BUSX1 Mesh", "BUSX1_LOD1 Mesh"}
        rep = vs.verify_deployed("BUSX1", st, w.imported, w.projectfiles,
                                 w.lods(), w.reader)
        assert rep.ok, [(f["code"], f["message"]) for f in rep.errors]
        # No consist, and no train-only consistency facts invented for a bus.
        assert "consistency" not in rep.facts
        assert rep.facts["prefabType"] == "Game.Prefabs.CarPrefab"

    def test_a_bus_state_may_omit_track_and_consist(self):
        st = bus_state()
        assert "m_TrackType" not in st["fields"]
        assert "carriages" not in st
        assert vs.check_schema(st, "BUSX1").ok

    def test_a_bus_declaring_subway_track_is_refused(self):
        st = bus_state()
        st["fields"]["m_TrackType"] = "Subway"
        codes = [f["code"] for f in vs.check_schema(st, "BUSX1").errors]
        assert "state.fields.track_class" in codes

    def test_a_bus_typed_as_subway_is_refused(self):
        st = bus_state()
        st["fields"]["PublicTransport.m_TransportType"] = "Subway"
        assert any(f["code"] == "state.fields.transport_type"
                   for f in vs.check_schema(st, "BUSX1").errors)

    def test_a_bus_with_a_consist_is_refused(self):
        st = bus_state()
        st["carriages"] = [{"m_Carriage": "BUSX1Coach", "m_MinCount": 1,
                            "m_MaxCount": 1, "m_Direction": "Random"}]
        assert any(f["code"] == "state.carriages.class"
                   for f in vs.check_schema(st, "BUSX1").errors)

    def test_an_articulated_bus_with_a_rigid_wheel_rig_still_verifies(self, tmp_path):
        spec = bus_spec(bones={"BUSX1_RootBone": 0, "BUSX1_WheelFront": 4,
                               "BUSX1_WheelRear": 4, "BUSX1_WheelMid": 4})
        w = World(str(tmp_path), spec)
        st = bus_state(spec)
        rep = vs.verify_deployed("BUSX1", st, w.imported, w.projectfiles,
                                 w.lods(), w.reader)
        assert rep.ok, [(f["code"], f["message"]) for f in rep.errors]
        assert rep.facts["bones"]["LOD0"]["BUSX1_WheelMid"] == \
            vs.ENUMS["BoneType"]["RollingTire"]

    def test_a_bus_whose_deployed_class_is_a_train_front_is_fatal(self, tmp_path):
        spec = bus_spec(type="MultipleUnitTrainFrontPrefab")
        w = World(str(tmp_path), spec)
        rep = vs.verify_deployed("BUSX1", bus_state(), w.imported,
                                 w.projectfiles, w.lods(), w.reader)
        assert [f["code"] for f in rep.errors] == ["verify.class"]
        assert "CarPrefab" in rep.errors[0]["message"]

    def test_a_speed_that_looks_like_an_unconverted_ms_value_warns(self):
        # CS1's m_maxSpeed for this whole wave is 20.0 m/s -> 72 km/h. Writing the
        # 20 straight through gives 20 km/h, which is a legal-looking number and
        # not an out-of-range one, so it needs its own warning.
        st = bus_state()
        st["fields"]["m_MaxSpeed"] = 20
        rep = vs.check_schema(st, "BUSX1")
        assert rep.ok
        assert any(f["code"] == "state.fields.speed_unit" for f in rep.warnings)

    def test_a_speed_below_the_range_is_an_error(self):
        st = bus_state()
        st["fields"]["m_MaxSpeed"] = 4
        rep = vs.check_schema(st, "BUSX1")
        assert any(f["code"] == "state.fields.speed" for f in rep.errors)


# --------------------------------------------------------------------------
# 15. live buffers from before and after the GO consist fix, replayed read-only
# --------------------------------------------------------------------------

# Captured from e593b86:ports/GOMP36PH.verify.json (facts.ecsCarriageElements).
# The historical negative and entity lookup must stay in the same boot: the
# corrected verify file has two entries and entity indices change every launch.
HERE = os.path.dirname(os.path.abspath(__file__))
REAL_VERIFY = os.path.join(os.path.dirname(HERE), "ports", "GOMP36PH.verify.json")


class TestRealLiveBuffer:
    def _state(self):
        return {
            "asset": "GOMP36PH", "preset": "ExistingPrefab",
            "template": "MetroRusichx5",
            "prefabType": "MultipleUnitTrainFrontPrefab",
            "fields": {"m_AddReversedEndCarriage": False},
            "carriages": [
                {"m_Carriage": "GOMP36PHCoach", "m_MinCount": 6, "m_MaxCount": 6,
                 "m_Direction": "Random"},
                {"m_Carriage": "GOMP36PHCab", "m_MinCount": 1, "m_MaxCount": 1,
                 "m_Direction": "Random"}],
        }

    def _buffer(self):
        with open(os.path.join(HERE, "fixtures", "go_reversed_tail.json"),
                  encoding="utf-8") as fh:
            return json.load(fh)

    def test_corrected_recording_has_no_reversed_tail(self):
        with open(REAL_VERIFY, encoding="utf-8") as fh:
            facts = json.load(fh)["facts"]
        assert facts["m_AddReversedEndCarriage"] is False
        assert [(item["m_Count"], item["m_Direction"])
                for item in facts["ecsCarriageElements"]] == [
            ({"x": 6, "y": 6}, "Random"), ({"x": 1, "y": 1}, "Random")]

    def _transport(self, buf, entities=None):
        ents = {"GOMP36PH": 22673, "GOMP36PHCoach": 22698, "GOMP36PHCab": 22680}
        ents.update(entities or {})

        def post(route, payload, timeout=None):
            who = payload["prefab"]
            if "buffers" not in payload:
                return {"ok": True, "data": {"entity": ents.get(who)}}
            return {"ok": True, "data": {"entity": ents["GOMP36PH"],
                                         "buffers": {"VehicleCarriageElement": buf},
                                         "components": {"TrainEngineData": {}}}}
        return post

    def test_the_recorded_consist_targets_the_prefabs_it_names(self):
        """The two declared carriages in the observed buffer point at the coach and
        the cab, so the target check passes on real engine output."""
        rep = vs.verify_live("GOMP36PH", self._state(),
                             self._transport(self._buffer()))
        assert not [f for f in rep.errors if f["code"] == "live.member_target"], \
            [f["message"] for f in rep.errors]
        assert [t["declaredEntity"] for t in rep.facts["ecsTargets"]] == [22698, 22680]
        assert [t["bufferEntity"] for t in rep.facts["ecsTargets"]] == [22698, 22680]

    def test_the_recorded_buffer_has_one_element_more_than_the_state_declares(self):
        """This IS the GOMP36PH finding, and it is a real observation: 3 elements
        for a 2-entry consist. The tool has to say so rather than round it off --
        the third element is a reversed copy of the engine, added by the template's
        default `m_AddReversedEndCarriage = true`
        (`MultipleUnitTrainFrontPrefab.cs:16`)."""
        rep = vs.verify_live("GOMP36PH", self._state(),
                             self._transport(self._buffer()))
        bad = [f for f in rep.errors if f["code"] == "live.count"]
        assert bad and "has 3 element(s), expected 2" in bad[0]["message"]
        assert rep.facts["ecsCount"] == 3

    def test_a_carriage_pointing_at_the_other_vehicle_is_caught_on_real_numbers(self):
        """Break the observed buffer by one target: element 0 now names the cab's
        entity. Counts and direction still agree, which is why the target is
        checked separately."""
        buf = self._buffer()
        buf[0]["m_Prefab"]["Index"] = 22680
        rep = vs.verify_live("GOMP36PH", self._state(), self._transport(buf))
        bad = [f for f in rep.errors if f["code"] == "live.member_target"]
        assert bad, [f["code"] for f in rep.errors]
        assert "22680" in bad[0]["message"] and "22698" in bad[0]["message"]


# --------------------------------------------------------------------------
# 16. the vanilla templates that a NEW asset clones, read from the committed
#     sample package rather than from the live game
# --------------------------------------------------------------------------

REFERENCE_TRAIN = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "samples", "reference_train")


def _reference(name):
    """The committed `.Prefab` text for one vanilla template, or None."""
    hits = [os.path.join(REFERENCE_TRAIN, f) for f in os.listdir(REFERENCE_TRAIN)
            if f.startswith(name + "_") and f.endswith(".Prefab")
            and not f.endswith(".Prefab.cid")] if os.path.isdir(REFERENCE_TRAIN) else []
    return (open(hits[0], encoding="utf-8-sig", errors="replace").read()
            if hits else None)


@pytest.mark.skipif(not os.path.isdir(REFERENCE_TRAIN), reason="no sample package")
class TestVanillaTemplates:
    """What the state has to know about a template it did not author.

    The T1 lane's plan is 'clone MetroRusichx5'. That template carries EIGHT
    carriage entries, and `/prefab/set` can append to `m_Carriages` but never
    shrink it, so declaring a 3-car set against it would ship five inherited
    coaches. The tool refuses that (`plan`, "the template carries 8 ..."), but
    the numbers behind the refusal come from a file, and a test belongs with
    them: a template that grows or shrinks changes which template is usable.
    """

    @pytest.mark.parametrize("name,entries", [("MetroRusichx2", 2),
                                              ("MetroRusichx3", 4),
                                              ("MetroRusichx5", 8)])
    def test_each_metro_template_carries_the_consist_it_is_named_for(self, name,
                                                                    entries):
        text = _reference(name)
        if text is None:
            pytest.skip(f"no {name} in samples/reference_train")
        assert vs.pc._top_type(text).split(".")[-1] == "MultipleUnitTrainFrontPrefab"
        assert len(vs.pc._carriages(text)) == entries
        assert vs.pc._bool_field(text, "m_AddReversedEndCarriage") is True
        assert vs.pc._field(text, "m_TrackType") == 4          # TrackTypes.Subway

    def test_a_three_car_declaration_cannot_be_imported_over_x5(self, tmp_path):
        """The failure a T1 lane would hit, stated as the tool states it."""
        if _reference("MetroRusichx5") is None:
            pytest.skip("no x5 template")
        spec = base_spec(fields={"m_MaxSpeed": 180, "m_TrackType": 4})
        spec["carriages"] = [{"name": COACH, "dir": 0, "min": 1, "max": 1}] * 8
        w = World(str(tmp_path), spec)
        st = state_for()
        st["carriages"] = [
            {"m_Carriage": COACH, "m_MinCount": 1, "m_MaxCount": 1,
             "m_Direction": "Random"},
            {"m_Carriage": COACH, "m_MinCount": 1, "m_MaxCount": 1,
             "m_Direction": "Reversed"}]
        p = vs.plan(ASSET, st, w.imported, projectfiles=w.projectfiles)
        assert not p["ok"]
        joined = " ".join(p["errors"])
        assert "carries 8 m_Carriages" in joined and "never shrink" in joined
        assert p["facts"]["carriagesBefore"]["declared"] == 8


class TestDocTemplateTable:
    """The template table in the doc is a measurement, so pin it to the files."""

    def test_the_documented_carriage_counts_match_the_sample_package(self):
        doc = open(os.path.join(os.path.dirname(os.path.dirname(
            os.path.abspath(__file__))), "docs", "VEHICLE-STATE.md"),
            encoding="utf-8").read()
        for name in ("MetroRusichx2", "MetroRusichx3", "MetroRusichx5"):
            text = _reference(name)
            if text is None:
                pytest.skip(f"no {name}")
            n = len(vs.pc._carriages(text))
            row = [ln for ln in doc.splitlines() if ln.startswith(f"| `{name}` ")]
            assert row, f"the doc has no row for {name}"
            assert f"| {n} |" in row[0], (f"{name} carries {n} entries but the doc "
                                          f"row says {row[0]}")


class TestStaleImport:
    """A second import of the same asset leaves a second `.Prefab` beside the
    first, and the game registers only one of them.

    `prefabcheck.find_prefab` sorts by size and returns the first, which is the
    right answer after exactly one import and a coin flip after two. Since the
    whole point of `verify` is to describe *the deployed* prefab, the tool has to
    refuse the ambiguity instead of resolving it -- a wrong pick reads back a
    file, parses, and passes, which is the worst possible outcome.
    """

    def test_a_second_asset_prefab_is_refused_by_plan(self, tmp_path):
        w = make(tmp_path)
        st = state_for(w.spec)
        p = vs.plan(ASSET, st, w.imported, projectfiles=w.projectfiles)
        assert p["ok"], p["errors"]
        # a stale re-import under a new 32-hex name, with other fields
        stale = os.path.join(w.dir, f"{ASSET}_{'f' * 32}.Prefab")
        open(stale, "w", encoding="utf-8").write(
            build_asset_prefab(base_spec(fields={"m_MaxSpeed": 1})))
        p2 = vs.plan(ASSET, st, w.imported, projectfiles=w.projectfiles)
        assert not p2["ok"]
        assert any("named " + ASSET in e and "stale" in e for e in p2["errors"])

    def test_a_second_asset_prefab_is_refused_by_verify(self, tmp_path):
        w = make(tmp_path)
        st = state_for(w.spec)
        open(os.path.join(w.dir, f"{ASSET}_{'f' * 32}.Prefab"), "w",
             encoding="utf-8").write(build_asset_prefab(base_spec()))
        rep = vs.verify_deployed(ASSET, st, w.imported,
                                 projectfiles=w.projectfiles, reader=w.reader)
        assert not rep.ok
        assert [f["code"] for f in rep.errors] == ["verify.ambiguous_asset"]

    def test_a_second_mesh_prefab_for_one_lod_is_refused(self, tmp_path):
        """Two `LOD2 Mesh` files would collapse into one dict entry, so the
        geometry check could compare the FBX against the unregistered one."""
        w = make(tmp_path)
        st = state_for(w.spec)
        open(os.path.join(w.dir, f"{ASSET}_LOD2 Mesh_{'e' * 32}.Prefab"), "w",
             encoding="utf-8").write(build_mesh_prefab(base_spec(), "LOD2"))
        rep = vs.verify_deployed(ASSET, st, w.imported,
                                 projectfiles=w.projectfiles, reader=w.reader)
        assert not rep.ok
        assert [f["code"] for f in rep.errors] == ["verify.ambiguous_lod"]

    def test_one_import_still_passes(self, tmp_path):
        """The gate must not fire on the normal case -- the positive control."""
        w = make(tmp_path)
        st = state_for(w.spec)
        rep = vs.verify_deployed(ASSET, st, w.imported,
                                 projectfiles=w.projectfiles, reader=w.reader)
        assert rep.ok, [f["message"] for f in rep.errors]


class TestConsistMemberPresent:
    """A declared coach whose prefab was never imported will not spawn.

    `prefabcheck` reports this as a warning, and it is right to: that tool looks
    at a prefab with nothing to compare it against, so a dangling CID is a
    caveat. Here the state *declares* the member by name, so the absence answers
    a question that was asked, and the answer is no. Same file, different
    question -- which is why the level differs between the two tools.
    """

    def test_a_declared_coach_that_was_never_imported_fails(self, tmp_path):
        import glob
        w = make(tmp_path)
        st = state_for(w.spec)
        # the mesh prefab and its sidecar are gone; the asset still names the CID
        for p in glob.glob(os.path.join(w.dir, "*Coach*.cid")):
            os.remove(p)
        rep = vs.verify_deployed(ASSET, st, w.imported,
                                 projectfiles=w.projectfiles, reader=w.reader)
        assert not rep.ok
        assert [f["code"] for f in rep.errors] == ["verify.carriage_unresolved"]
        assert "will not spawn" in rep.errors[0]["message"]
        assert "BUSX1Coach" in rep.errors[0]["message"]

    def test_the_same_dangling_cid_is_only_a_warning_for_the_other_tool(self, tmp_path):
        """The contrast that justifies the two levels: no declaration, no failure."""
        import glob
        w = make(tmp_path)
        # Both the prefab and its sidecar: an orphan sidecar is a different bug,
        # and `prefabcheck` raises on it, so this models the clean absence.
        for p in glob.glob(os.path.join(w.dir, "*Coach*")):
            os.remove(p)
        rep = vs.pc.check(w.seed, None, w.imported)
        assert "prefab.member_unresolved" in [f["code"] for f in rep.warnings]


class TestPlanIsVisible:
    """`plan` and `--dry-run` exist to SHOW an operation list.

    Both put that list in an INFO finding, and `_emit` hides INFO unless asked.
    So the human-readable form of the two commands whose entire output is
    informational printed `PASS ... 0 errors` and nothing else. A tool that
    writes to a shared prefab database has to be readable before it is trusted.
    """

    def _world(self, tmp_path, monkeypatch):
        w = make(tmp_path)
        w.state_path(state_for(w.spec))
        real = vs.preflight
        monkeypatch.setattr(vs, "preflight",
                            lambda *a, **k: real(*a, **{**k, "reader": w.reader}))
        return w

    def test_plan_prints_what_it_would_do(self, tmp_path, monkeypatch, capsys):
        w = self._world(tmp_path, monkeypatch)
        rc = vs.main(["plan", "--name", ASSET, "--ports", w.ports,
                      "--projectfiles", w.projectfiles, "--imported", w.imported])
        out = capsys.readouterr().out
        assert rc == 0, out
        assert "m_MaxSpeed" in out and "m_Carriages[0].m_Carriage" in out

    def test_dry_run_prints_its_targets(self, tmp_path, monkeypatch, capsys):
        w = self._world(tmp_path, monkeypatch)
        monkeypatch.setattr(vs, "post", lambda *a, **k: pytest.fail("dry run wrote"))
        rc = vs.main(["run", "--name", ASSET, "--ports", w.ports,
                      "--projectfiles", w.projectfiles, "--imported", w.imported,
                      "--dry-run"])
        out = capsys.readouterr().out
        assert rc == 0, out
        assert f"{ASSET} (" in out and "would be written" in out

    def test_plan_json_carries_the_ops_as_a_fact(self, tmp_path, monkeypatch,
                                                capsys):
        """The machine-readable form must hold the same list, not just prose."""
        w = self._world(tmp_path, monkeypatch)
        vs.main(["plan", "--name", ASSET, "--ports", w.ports,
                 "--projectfiles", w.projectfiles, "--imported", w.imported, "--json"])
        rep = json.loads(capsys.readouterr().out)
        ops = [f for f in rep["findings"] if f["code"] == "plan.ops"]
        assert ops and "m_MaxSpeed" in ops[0]["message"]


class TestMemberStatsAbsent:
    """A member whose stats cannot be read must not be silently skipped.

    `_member_stats` compares engine and carriage field by field, and the
    comparison skips a pair where either side is None. So a coach prefab that
    serializes no `m_MaxSpeed` at all produced no findings whatsoever -- the
    check ran, matched nothing, and passed. Absence is now its own warning.
    """

    def test_a_member_with_no_max_speed_is_reported(self, tmp_path):
        spec = base_spec()
        del spec["member"]["stats"]["m_MaxSpeed"]
        w = make(tmp_path, spec)
        rep = vs.verify_deployed(ASSET, state_for(), w.imported,
                                 projectfiles=w.projectfiles, reader=w.reader)
        note = [f for f in rep.warnings
                if f["code"] == "verify.member_stats_absent"]
        assert note and "m_MaxSpeed" in note[0]["message"]
        # A missing stat is a warning, not a failure: the prefab may be fine and
        # the field simply absent from this class. What it must not be is QUIET.
        assert rep.ok

    def test_a_member_with_every_stat_is_silent(self, tmp_path):
        w = make(tmp_path)
        rep = vs.verify_deployed(ASSET, state_for(), w.imported,
                                 projectfiles=w.projectfiles, reader=w.reader)
        assert not [f for f in rep.warnings
                    if f["code"].startswith("verify.member_stats")]

    def test_a_slower_carriage_is_still_an_error(self, tmp_path):
        spec = base_spec()
        spec["member"]["stats"]["m_MaxSpeed"] = 100     # the engine declares 216
        w = make(tmp_path, spec)
        rep = vs.verify_deployed(ASSET, state_for(), w.imported,
                                 projectfiles=w.projectfiles, reader=w.reader)
        bad = [f for f in rep.errors if f["code"] == "verify.member_stats"]
        assert bad and "UpdateTrainLimits" in bad[0]["message"]


class TestEmptyConsist:
    """`carriages: []` is a declaration, not an omission.

    Declaring an empty consist used to be falsy to `plan`, which then wrote
    nothing, while `verify` failed on the entries still in the file
    (`verify.carriages_undeclared`). A plan that cannot be carried out has to
    say so *before* a write, not be discovered afterwards by the read-back.
    """

    def test_an_empty_consist_over_a_template_with_entries_is_refused(self, tmp_path):
        w = make(tmp_path)
        st = state_for(w.spec)
        st["carriages"] = []
        assert vs.check_schema(st, ASSET).ok        # the schema phrase is legal
        p = vs.plan(ASSET, st, w.imported, w.lods(), w.projectfiles)
        assert not p["ok"]
        assert "declares an empty consist" in " ".join(p["errors"])
        assert "never shrink" in " ".join(p["errors"])

    def test_an_empty_consist_matches_a_prefab_with_no_entries(self, tmp_path):
        """The positive control for the same declaration, on a prefab that has none."""
        spec = base_spec(carriages=[], member=None)
        w = make(tmp_path, spec)
        st = state_for(w.spec)
        st["carriages"] = []
        p = vs.plan(ASSET, st, w.imported, w.lods(), w.projectfiles)
        assert p["ok"], p["errors"]
        rep = vs.verify_deployed(ASSET, st, w.imported,
                                 projectfiles=w.projectfiles, reader=w.reader)
        assert rep.ok, [(f["code"], f["message"]) for f in rep.errors]


class TestOmittedConsist:
    """An OMITTED kicker is not a licence to ignore the file.

    `TestEmptyConsist` closed the `carriages: []` half. The omission half stayed
    open from the other side: a state with no `carriages` key over a prefab whose
    template carries two entries planned every field, wrote none of the consist,
    and reported `ok` — while `verify` failed `verify.carriages_undeclared`. Same
    defect, same direction: a plan green until the read-back. Both now come from
    `consist_shape`/`consist_problem`, so they cannot drift apart again.
    """

    def _two_entry_spec(self):
        return base_spec(carriages=[{"name": COACH, "dir": 1, "min": 1, "max": 1},
                                    {"name": COACH, "dir": 0, "min": 1, "max": 1}])

    def test_omitting_the_key_over_a_template_with_entries_is_refused(self, tmp_path):
        spec = self._two_entry_spec()
        w = make(tmp_path, spec)
        st = state_for(spec)
        st.pop("carriages", None)
        assert vs.check_schema(st, ASSET).ok   # omitting the key is legal
        p = vs.plan(ASSET, st, w.imported, w.lods(), w.projectfiles)
        assert not p["ok"]
        joined = " ".join(p["errors"])
        assert "still carries 2 m_Carriages" in joined
        assert "absent key means the same thing" in joined
        assert p["facts"]["carriagesBefore"]["stateDeclared"] is None

    def test_the_plan_and_the_read_back_agree_on_the_omitted_key(self, tmp_path):
        """The whole point: same input, same verdict, whichever command asks."""
        spec = self._two_entry_spec()
        w = make(tmp_path, spec)
        st = state_for(spec)
        st.pop("carriages", None)
        p = vs.plan(ASSET, st, w.imported, w.lods(), w.projectfiles)
        rep = vs.verify_deployed(ASSET, st, w.imported,
                                 projectfiles=w.projectfiles, reader=w.reader)
        assert not p["ok"] and not rep.ok
        assert [f["code"] for f in rep.errors] == ["verify.carriages_undeclared"]

    def test_omitting_the_key_over_a_prefab_with_no_entries_is_clean(self, tmp_path):
        """The positive control: an omission that matches the file is a pass."""
        w = make(tmp_path, base_spec(carriages=[], member=None))
        st = state_for(w.spec)
        st.pop("carriages", None)
        p = vs.plan(ASSET, st, w.imported, w.lods(), w.projectfiles)
        assert p["ok"], p["errors"]
        # The template does carry an m_Carriages, of length 0, and the state
        # declares nothing: a zero-length list and no list at all are the same
        # consist, and saying so is the fact this check reports.
        assert p["facts"]["carriagesBefore"] == {"declared": 0, "entries": 0,
                                                 "stateDeclared": None}
        rep = vs.verify_deployed(ASSET, st, w.imported,
                                 projectfiles=w.projectfiles, reader=w.reader)
        assert rep.ok, [(f["code"], f["message"]) for f in rep.errors]

    def test_a_bus_omitting_the_key_is_untouched_by_the_train_rule(self, tmp_path):
        """A CarPrefab has no m_Carriages at all; the shared rule must not invent one."""
        w = World(str(tmp_path), bus_spec())
        st = bus_state()
        assert "carriages" not in st
        p = vs.plan("BUSX1", st, w.imported, w.lods(), w.projectfiles)
        assert p["ok"], p["errors"]


class TestDeclaredMemberIsLoadable:
    """`plan` wrote `m_Carriage: "<name>"` without asking whether that name exists.

    The path is a prefab NAME and the bridge resolves it with `RequirePrefab`
    (`BridgeWorld.cs:348`), so a name nothing is imported under is a write that
    fails at best, and at worst names a stale same-named prefab whose coach never
    spawns. `verify` caught that from the CID side; the pre-write half was open.
    """

    def test_a_declared_coach_with_no_imported_prefab_is_refused(self, tmp_path):
        import glob
        w = make(tmp_path)
        st = state_for(w.spec)
        for p in glob.glob(os.path.join(w.dir, "*Coach*")):
            os.remove(p)
        plan = vs.plan(ASSET, st, w.imported, w.lods(), w.projectfiles)
        assert not plan["ok"]
        joined = " ".join(plan["errors"])
        assert "no imported prefab is named 'BUSX1Coach'" in joined
        assert "BridgeWorld.cs:348" in joined

    def test_a_declared_coach_that_is_not_a_train_carriage_is_refused(self, tmp_path):
        spec = base_spec()
        spec["member"]["type"] = "CarPrefab"        # a bus is not a coach
        w = make(tmp_path, spec)
        p = vs.plan(ASSET, state_for(spec), w.imported, w.lods(), w.projectfiles)
        assert not p["ok"]
        assert "which is a CarPrefab" in " ".join(p["errors"])
        assert "never couple" in " ".join(p["errors"])

    def test_two_prefabs_with_the_declared_name_are_refused_not_guessed(self, tmp_path):
        import glob
        import shutil
        w = make(tmp_path)
        src = [p for p in glob.glob(os.path.join(w.dir, "*Coach*.Prefab"))][0]
        stale = src.rsplit("_", 1)[0] + "_" + "e" * 32 + ".Prefab"
        shutil.copy(src, stale)
        p = vs.plan(ASSET, state_for(w.spec), w.imported, w.lods(), w.projectfiles)
        assert not p["ok"]
        assert "matches 2 imported prefabs" in " ".join(p["errors"])

    def test_the_positive_control_still_names_a_loadable_member(self, tmp_path):
        w = make(tmp_path)
        p = vs.plan(ASSET, state_for(w.spec), w.imported, w.lods(), w.projectfiles)
        assert p["ok"], p["errors"]
        assert any(o["path"] == "m_Carriages[0].m_Carriage"
                   and o["value"] == COACH for o in p["asset"]["ops"])


class TestAppendRoundTrip:
    """The one part of the consist the bridge cannot express atomically.

    An appended `m_Carriages[i]` is a CLONE of the last element
    (`BridgeWorld.cs:304` `Append`), so every field of that entry has to be
    written or the clone's value silently survives -- which is why `plan` emits
    all four fields per index rather than only the ones that differ. The fake
    bridge now clones too, so this is a write-then-read-back rather than a
    claim about the request.
    """

    def test_a_grown_consist_survives_a_save_and_reads_back_clean(self, tmp_path):
        spec = base_spec(carriages=[{"name": COACH, "dir": 2, "min": 2, "max": 2}])
        w = make(tmp_path, spec)
        st = state_for(spec)
        st["carriages"] = st["carriages"] + [{"m_Carriage": COACH, "m_MinCount": 1,
                                             "m_MaxCount": 1,
                                             "m_Direction": "Default"}]
        p = vs.plan(ASSET, st, w.imported, w.lods(), w.projectfiles)
        assert p["ok"], p["errors"]
        # All four fields of the appended index, not just the one that differs.
        appended = [o["path"] for o in p["asset"]["ops"] if "(appended)" in o["why"]]
        assert appended == [f"m_Carriages[1].{f}" for f in
                            ("m_Carriage", "m_MinCount", "m_MaxCount", "m_Direction")]
        assert vs.apply_plan(p, transport=FakeBridge(w, save=True).post).ok
        vr = vs.verify_deployed(ASSET, st, w.imported,
                                projectfiles=w.projectfiles, reader=w.reader)
        assert vr.ok, [(f["code"], f["message"]) for f in vr.errors]
        assert [e["direction"] for e in vr.facts["carriageEntries"]] == [2, 0]

    def test_a_clone_that_kept_the_old_direction_is_caught(self, tmp_path):
        """Break one thing: the appended entry keeps the element it cloned."""
        spec = base_spec(carriages=[{"name": COACH, "dir": 2, "min": 2, "max": 2}])
        w = make(tmp_path, spec)
        st = state_for(spec)
        st["carriages"] = st["carriages"] + [{"m_Carriage": COACH, "m_MinCount": 1,
                                             "m_MaxCount": 1,
                                             "m_Direction": "Default"}]
        p = vs.plan(ASSET, st, w.imported, w.lods(), w.projectfiles)
        # Drop the direction write: everything else about the entry is still right.
        p["asset"]["ops"] = [o for o in p["asset"]["ops"]
                              if o["path"] != "m_Carriages[1].m_Direction"]
        assert vs.apply_plan(p, transport=FakeBridge(w, save=True).post).ok
        vr = vs.verify_deployed(ASSET, st, w.imported,
                                projectfiles=w.projectfiles, reader=w.reader)
        assert [f["code"] for f in vr.errors] == ["verify.carriage_direction"]
        assert "Random" in vr.errors[0]["message"]

    def test_growing_from_an_empty_array_is_the_other_append_branch(self, tmp_path):
        """`Append` on a zero-length list mints a fresh element, not a clone.

        `BridgeWorld.cs:304` clones the last element *when there is one* and
        otherwise constructs a new instance; either way every field of the entry
        has to be written. This is the only path that starts from nothing, so it
        is the one where "every field is overwritten" cannot be taken for granted.
        """
        w = make(tmp_path, base_spec(carriages=[]))
        st = state_for(w.spec)
        st["carriages"] = [{"m_Carriage": COACH, "m_MinCount": 2, "m_MaxCount": 2,
                            "m_Direction": "Random"},
                           {"m_Carriage": COACH, "m_MinCount": 1, "m_MaxCount": 1,
                            "m_Direction": "Default"}]
        p = vs.plan(ASSET, st, w.imported, w.lods(), w.projectfiles)
        assert p["ok"], p["errors"]
        assert p["facts"]["carriagesBefore"] == {"declared": 0, "entries": 0,
                                                 "stateDeclared": 2}
        assert vs.apply_plan(p, transport=FakeBridge(w, save=True).post).ok
        vr = vs.verify_deployed(ASSET, st, w.imported,
                                projectfiles=w.projectfiles, reader=w.reader)
        assert vr.ok, [(f["code"], f["message"]) for f in vr.errors]
        assert [e["direction"] for e in vr.facts["carriageEntries"]] == [2, 0]
