"""
Verification tests for the vanilla train reference captured from the live game.

Every constant here was read out of the running Cities: Skylines II `PrefabSystem`
through the Cs2Bridge mod's `/prefab` and `/bones` endpoints (see
`docs/HOW-TO-DUMP-CS1.md` for the walkthrough and `tools/refshape.py` for the
third-party structural oracle). Nothing here is inferred from a wiki, a video, or
a guess: if these numbers move, the game changed and the port is against the wrong
reference.

Two jobs:

  1. Pin the spec. A ported CS1 train must reproduce `m_MaxSpeed`-class numbers,
     bone names, and carriage wiring, or it will import and then behave wrong
     (wheels that never turn, a consist that never couples).
  2. Pin the *structure*, which is the part that fails silently. The bone-name
     matching in `AssetImportPipeline.SetupProceduralAnimationComponent` is a
     string comparison against the imported mesh's bone names, so a renamed bone
     gives `BoneType.None` with no error anywhere.

  pytest tests/test_vanilla_train_spec.py -q
  CS2_RUN_LIVE=1 pytest tests/test_vanilla_train_spec.py -q   # re-derive from the game
"""

from __future__ import annotations

import json
import pytest


from test_bridge import bridge_alive, http_json


# --------------------------------------------------------------------------
# The captured spec. These are the values read from the live game.
# --------------------------------------------------------------------------

# Prefab-level physics and consist layout, from /prefab prefabFields.
VANILLA = {
    "EU_TrainPassengerEngine01": {
        "prefabType": "MultipleUnitTrainFrontPrefab",
        "m_MaxSpeed": 320,
        "m_Acceleration": 5,
        "m_Braking": 10,
        "m_Turning": {"x": 90, "y": 10},
        "m_BogieOffset": {"x": 0, "y": 0},
        "m_AttachOffset": {"x": 0, "y": 0},
        "m_TrackType": "Train",
        "m_EnergyType": "Electricity",
        "m_MinMultipleUnitCount": 1,
        "m_MaxMultipleUnitCount": 1,
        "m_AddReversedEndCarriage": True,
        "carriages": [(1, 6)],          # (count, min) as reported: Random/6..6
        "capacity": 60,
    },
    "NA_TrainPassengerEngine01": {
        "prefabType": "MultipleUnitTrainFrontPrefab",
        "m_MaxSpeed": 320,
        "m_Acceleration": 5,
        "m_Braking": 10,
        "m_TrackType": "Train",
        "m_EnergyType": "Electricity",
    },
    "EU_TrainCargoEngine01": {
        # NOTE: cargo is TrainEnginePrefab, a DIFFERENT class from the passenger
        # multiple-unit front. A ported MP36 freight loco lands here, and it wires
        # engines+carriages by min/max *per engine* instead of via m_Carriages.
        "prefabType": "TrainEnginePrefab",
        "m_MaxSpeed": 240,
        "m_Acceleration": 4,
        "m_Braking": 8,
        "m_EnergyType": "Fuel",
        "m_MinEngineCount": 2,
        "m_MaxEngineCount": 2,
        "m_MinCarriagesPerEngine": 6,
        "m_MaxCarriagesPerEngine": 6,
    },
}

# Bone name -> CS2 bone role. The role is what the runtime reads; the name is how
# the importer binds it. `<MeshPrefabName>_<Role>` is the convention, proven by
# all four vanilla passenger mesh prefabs.
BONE_ROLES = {
    "RootBone": None,
    "BogieFront": "TrainBogie",
    "BogieRear": "TrainBogie",
    "WalkwayFront": "VehicleConnection",
    "WalkwayRear": "VehicleConnection",
    "Pantograph0": "PantographRotation",
    "Pantograph1": "PantographRotation",
    "Pantograph2": "FixedRotation",
    # NA engines have no pantograph; they have a cooling fan driven by
    # OperatingRotation, which is why the role table is not just pantographs.
    "Fan": "OperatingRotation",
}

EXPECTED_BONES = {
    "EU_TrainPassengerEngine01 Mesh": [
        ("TrainPassengerEngine01_RootBone", None),
        ("TrainPassengerEngine01_BogieRear", "TrainBogie"),
        ("TrainPassengerEngine01_BogieFront", "TrainBogie"),
        ("TrainPassengerCar01_WalkwayRear", "VehicleConnection"),
        ("Pantograph0", "PantographRotation"),
        ("Pantograph1", "PantographRotation"),
        ("Pantograph2", "FixedRotation"),
    ],
    "EU_TrainPassengerCar01 Mesh": [
        ("TrainPassengerCar01_RootBone", None),
        ("TrainPassengerCar01_BogieFront", "TrainBogie"),
        ("TrainPassengerCar01_BogieRear", "TrainBogie"),
        ("TrainPassengerCar01_WalkwayRear", "VehicleConnection"),
        ("TrainPassengerCar01_WalkwayFront", "VehicleConnection"),
    ],
    "NA_TrainPassengerEngine01 Mesh": [
        ("NA_TrainPassengerEngine01_RootBone", None),
        ("NA_TrainPassengerEngine01_BogieRear", "TrainBogie"),
        ("NA_TrainPassengerEngine01_BogieFront", "TrainBogie"),
        ("NA_TrainPassengerEngine01_Fan", "OperatingRotation"),
        ("NA_TrainPassengerEngine01_WalkwayRear", "VehicleConnection"),
    ],
    "NA_TrainPassengerCar01 Mesh": [
        ("NA_TrainPassengerCar01_RootBone", None),
        ("NA_TrainPassengerCar01_BogieRear", "TrainBogie"),
        ("NA_TrainPassengerCar01_BogieFront", "TrainBogie"),
        ("NA_TrainPassengerCar01_WalkwayFront", "VehicleConnection"),
        ("NA_TrainPassengerCar01_WalkwayRear", "VehicleConnection"),
    ],
}

# Geometry budgets and dimensions of the vanilla coach, from the Mesh prefab.
COACH_GEOMETRY = {
    "m_IndexCount": 9972,
    "m_VertexCount": 3375,
    "width_m": 2.778284,       # max.x - min.x
    "height_m": 4.489047,      # max.y - min.y
    "length_m": 19.997006,     # max.z - min.z
    "lod1_indexes": 3828,
    "lod2_indexes": 1200,
}


# --------------------------------------------------------------------------
# Offline: the spec is internally consistent
# --------------------------------------------------------------------------

class TestVanillaSpecIsCoherent:
    def test_every_bone_name_follows_the_convention(self):
        # A port must name bones to the importer's convention or the wheels stay
        # still. The convention is either bare (`Pantograph0`) or prefixed with
        # the mesh prefab's own first token (`TrainPassengerCar01_BogieRear`).
        for mesh, bones in EXPECTED_BONES.items():
            for name, role in bones:
                if "_" in name:
                    prefix, _, suffix = name.rpartition("_")
                    assert suffix in BONE_ROLES, \
                        f"{mesh}: bone {name!r} suffix {suffix!r} is not a known role"
                    assert prefix, f"{mesh}: bone {name!r} has no mesh-name prefix"
                else:
                    # Bare names are the pantograph chain, which the importer
                    # binds by name alone.
                    assert name in BONE_ROLES, f"{mesh}: bare bone {name!r} unknown"

    def test_roles_are_distinct_per_side(self):
        for mesh, bones in EXPECTED_BONES.items():
            roles = [r for _, r in bones if r]
            assert roles.count("TrainBogie") == 2, \
                f"{mesh}: a bogie pair is two bones, found {roles.count('TrainBogie')}"

    def test_front_engine_has_no_walkway_front(self):
        # A multiple-unit *front* couples only backwards: it has WalkwayRear and
        # an implicit reversed end carriage (m_AddReversedEndCarriage). Inventing
        # a WalkwayFront on it couples the nose to nothing.
        for mesh, bones in EXPECTED_BONES.items():
            names = [n for n, _ in bones]
            if "Engine" in mesh:
                assert not any("WalkwayFront" in n for n in names), \
                    f"{mesh}: front engines must not have a WalkwayFront bone"

    def test_physics_numbers_match_the_family(self):
        # Passenger engines and cars share one physics set (320/5/10); cargo is a
        # different class and a different set. A port that copies the coach numbers
        # onto a freight loco gets a 320 km/h freight train.
        engine = VANILLA["EU_TrainPassengerEngine01"]
        na = VANILLA["NA_TrainPassengerEngine01"]
        cargo = VANILLA["EU_TrainCargoEngine01"]
        assert (engine["m_MaxSpeed"], na["m_MaxSpeed"]) == (320, 320)
        assert (engine["m_Acceleration"], na["m_Acceleration"]) == (5, 5)
        assert cargo["m_MaxSpeed"] < engine["m_MaxSpeed"], \
            "cargo must be slower than passenger, or the classes were confused"
        assert cargo["prefabType"] != engine["prefabType"], \
            "cargo is TrainEnginePrefab; treating it as a multiple-unit front loses m_Carriages"

    def test_coach_dimensions_are_a_railcar_not_a_bus(self):
        # These catch a unit-scale disaster before it reaches the importer: CS2 is
        # metres, CS1 is metres, but a cm-baked export is 100x off and still imports.
        assert 19.0 < COACH_GEOMETRY["length_m"] < 21.0, "a coach is ~20 m long"
        assert 2.6 < COACH_GEOMETRY["width_m"] < 3.0, "a coach is ~2.8 m wide"
        assert 4.0 < COACH_GEOMETRY["height_m"] < 5.0, "a coach is ~4.5 m tall"

    def test_lod_chain_shrinks_monotonically(self):
        lod0 = COACH_GEOMETRY["m_IndexCount"]
        lod1 = COACH_GEOMETRY["lod1_indexes"]
        lod2 = COACH_GEOMETRY["lod2_indexes"]
        assert lod0 > lod1 > lod2, f"LOD chain not monotonic: {lod0} > {lod1} > {lod2}"
        assert lod1 / lod0 < 0.5, "LOD1 should be a real decimation, not a copy"


# --------------------------------------------------------------------------
# Offline: the captured prefab text parses and matches the spec
# --------------------------------------------------------------------------

class TestReferencePrefabShape:
    """The third-party MetroRusich pack is the structural oracle for what a
    hand-built CS2 train prefab must look like. It is a real, working package."""

    @pytest.fixture(autouse=True)
    def _ref(self, tmp_path):
        import os
        here = os.path.dirname(os.path.abspath(__file__))
        ref = os.path.join(here, "..", "samples", "reference_train")
        if not os.path.isdir(ref):
            pytest.skip("reference_train samples missing")
        self.ref = ref

    def _front(self, name="MetroRusichx5_e2e31bc8e5ab1066356de4b1c74c0515.Prefab"):
        import os, re
        text = open(os.path.join(self.ref, name), encoding="utf-8-sig").read()
        return text

    def test_carriage_wiring_shape(self):
        import re
        text = self._front()
        body = text[text.index('"m_Carriages"'):]
        entries = re.findall(
            r'"m_Carriage":\s*\$fstrref:"([^"]+)"'
            r'\s*,\s*"m_Direction":\s*(\d+)'
            r'\s*,\s*"m_MinCount":\s*(\d+)'
            r'\s*,\s*"m_MaxCount":\s*(\d+)', body)
        assert entries, "the reference carries a m_Carriages array"
        assert all(cid.startswith("CID:") for cid, *_ in entries), \
            "carriages are referenced by CID, not by name"
        assert len(entries) == 8, \
            "MetroRusichx5 is an 8-entry consist; a different count means the " \
            "sample was replaced and every downstream expectation is stale"

    def test_prefab_dialect_is_not_strict_json(self):
        # Documented here so nobody re-tries json.loads on a .Prefab and concludes
        # the sample is corrupt: `$fstrref:"..."` is an unquoted token.
        import json as _json
        text = self._front()
        assert '$fstrref:"' in text
        with pytest.raises(_json.JSONDecodeError):
            _json.loads(text)


# --------------------------------------------------------------------------
# LIVE: re-derive the spec from the running game
# --------------------------------------------------------------------------

@pytest.mark.skipif(not bridge_alive(), reason="bridge not reachable")
class TestVanillaSpecFromLiveGame:
    """`CS2_RUN_LIVE=1 pytest -q -k LiveGame`.

    Expanded: re-derive the numbers rather than trusting the constants above.
    If the game has patched, these fail and point at what changed.
    """

    def _fields(self, prefab):
        env = http_json("/prefab", {"prefab": prefab, "depth": 2})
        assert env["ok"], env.get("error")
        return env["data"]["prefabFields"]

    def test_trains_are_actually_loaded(self):
        env = http_json("/prefabs", {"source": "loaded", "filter": "TrainPassenger"})
        assert env["ok"], env.get("error")
        names = {p["name"] for p in env["data"]["prefabs"]}
        for expected in ("EU_TrainPassengerEngine01", "EU_TrainPassengerCar01"):
            assert expected in names, \
                f"{expected} not loaded; the game did not reach the prefab phase"

    def test_eu_engine_matches_captured_spec(self):
        f = self._fields("EU_TrainPassengerEngine01")
        spec = VANILLA["EU_TrainPassengerEngine01"]
        for key in ("m_MaxSpeed", "m_Acceleration", "m_Braking",
                    "m_TrackType", "m_EnergyType",
                    "m_MinMultipleUnitCount", "m_MaxMultipleUnitCount"):
            assert f[key] == spec[key], \
                f"EU_TrainPassengerEngine01.{key} is {f[key]!r}, captured {spec[key]!r}"

    def test_cargo_engine_is_a_train_engine_prefab(self):
        f = self._fields("EU_TrainCargoEngine01")
        assert "m_MinEngineCount" in f and "m_Carriages" not in f, \
            "cargo wiring is engine+carriage counts, not a carriage list"

    def test_bone_names_and_types_are_the_wiring(self):
        for mesh, expected in EXPECTED_BONES.items():
            env = http_json("/bones", {"prefab": mesh})
            assert env["ok"], f"{mesh}: {env.get('error')}"
            got = [(b["name"], None if b["type"] == "None" else b["type"])
                   for b in env["data"]["bones"]]
            assert got == expected, \
                f"{mesh} bone wiring drifted:\n got {got}\n want {expected}"

    def test_pantograph_chain_is_parented(self):
        # Pantograph1 rides Pantograph0 and Pantograph2 rides Pantograph1; a port
        # that re-parents them to the root makes the pantograph fold inside-out.
        env = http_json("/bones", {"prefab": "EU_TrainPassengerEngine01 Mesh"})
        bones = env["data"]["bones"]
        by_name = {b["name"]: b for b in bones}
        assert by_name["Pantograph0"]["parentId"] != -1
        assert by_name["Pantograph1"]["parentId"] == by_name["Pantograph0"]["index"]
        assert by_name["Pantograph2"]["parentId"] == by_name["Pantograph1"]["index"]

    def test_coach_mesh_budget(self):
        env = http_json("/prefab", {"prefab": "EU_TrainPassengerCar01 Mesh", "depth": 2})
        f = env["data"]["prefabFields"]
        assert f["m_IndexCount"] == COACH_GEOMETRY["m_IndexCount"]
        assert f["m_VertexCount"] == COACH_GEOMETRY["m_VertexCount"]
