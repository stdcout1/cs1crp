"""`tools/logo_replay.py`: the member replay plan, and read-back that can fail.

Why this file exists
--------------------
A re-import resets whatever the Asset Importer copies from the template -- bone
roles, train stats, `m_AddReversedEndCarriage`, `m_Carriages`. The engine's
`asset_reimport.py` replays those from `ports/GOMP36PH.state.json`. The coach
members have no such state file, and cannot borrow the engine's: bone names are
per-asset (`GOMP36PHCoach_BogieFront`), so an engine-driven replay matches zero
bones and either raises or sets nothing.

The replay source for a coach is therefore the deployment itself, archived as
JSON. These tests pin the two things that are easy to get silently wrong:

  * the **LOD1 bone-role repair** takes a role by exact bone name from the
    member's own main mesh -- and refuses to borrow across members, whose bone
    names differ;
  * the **read-back can fail**. A comparator that only ever says "ok" is worse
    than none, so there is a tampered-snapshot control: change one bone role or
    one stat and the diff must name that exact field.

Everything here is synthetic or an archived fixture. No game, no bridge, no
writes outside `tmp_path`.
"""
from __future__ import annotations

import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools"))


@pytest.fixture()
def replay():
    return pytest.importorskip("logo_replay")


def _bone(name, role, parent=0):
    return {"name": name, "position": {"x": 0, "y": 0, "z": 0},
            "m_Type": role, "parentId": parent}


def _mesh_prefab(name, bones, verts=1754):
    return {"ok": True, "prefab": name, "prefabType": "RenderPrefab",
            "prefabFields": {"m_VertexCount": verts, "m_IndexCount": 3678,
                             "m_MeshCount": 1, "m_IsImpostor": False,
                             "m_IsPlaceholder": False},
            "components": [{"type": "ProceduralAnimationProperties",
                            "fullType": "Game.Prefabs.ProceduralAnimationProperties",
                            "fields": {"m_Bones": bones, "m_Animations": [], "active": True}}]}


def _member_prefab(name, *, front=False, carriages=None, reversed_end=None):
    pf = {"m_TrackType": "Train", "m_EnergyType": "Fuel", "m_MaxSpeed": 86.4,
          "m_Acceleration": 1, "m_Braking": 2, "m_Circular": False}
    if reversed_end is not None:
        pf["m_AddReversedEndCarriage"] = reversed_end
    if carriages is not None:
        pf["m_Carriages"] = carriages
    return {"ok": True, "prefab": name,
            "prefabType": "MultipleUnitTrainFrontPrefab" if front
            else "MultipleUnitTrainCarPrefab",
            "prefabFields": pf, "components": []}


@pytest.fixture()
def snap(replay, tmp_path):
    """An archive shaped like the real one: main mesh typed, LOD1 bones untyped."""
    d = tmp_path / "archive"
    d.mkdir()
    main = [_bone("X_RootBone", "None", -1), _bone("X_BogieFront", "TrainBogie"),
            _bone("X_BogieRear", "TrainBogie"), _bone("X_WalkwayFront", "VehicleConnection"),
            _bone("X_WalkwayRear", "VehicleConnection")]
    lod1 = [_bone("X_RootBone", "None", -1), _bone("X_BogieFront", "None"),
            _bone("X_BogieRear", "None"), _bone("X_WalkwayFront", "None"),
            _bone("X_WalkwayRear", "None")]
    for n, b, v in (("X Mesh", main, 1754), ("X_LOD1 Mesh", lod1, 763)):
        (d / f"{n}.prefab.json").write_text(json.dumps(_mesh_prefab(n, b, v)))
    (d / "X.prefab.json").write_text(json.dumps(_member_prefab("X")))
    return d


# ---------------------------------------------------------------------------
# The plan


class TestPlan:
    def test_lod1_untyped_bones_are_repaired_by_exact_name(self, replay, snap):
        plan = replay.plan_replay(snap, "X")
        lod1 = next(p for p in plan["payloads"] if p["prefab"] == "X_LOD1 Mesh")
        sets = lod1["set"]
        assert sets["ProceduralAnimationProperties.m_Bones[name=X_BogieFront].m_Type"] \
            == "TrainBogie"
        assert sets["ProceduralAnimationProperties.m_Bones[name=X_WalkwayRear].m_Type"] \
            == "VehicleConnection"
        # The root bone has no role in either mesh; it must be left alone rather
        # than invented, or the replay writes a role nothing ever had.
        assert not any("RootBone" in k for k in sets)

    def test_the_repair_is_announced_not_silent(self, replay, snap):
        plan = replay.plan_replay(snap, "X")
        joined = " ".join(plan["notes"])
        assert "archived as 'None'" in joined and "repaired to 'TrainBogie'" in joined

    def test_main_mesh_is_first_and_typed_bones_are_kept(self, replay, snap):
        plan = replay.plan_replay(snap, "X")
        assert plan["mainMesh"] == "X Mesh"
        assert plan["meshes"] == ["X Mesh", "X_LOD1 Mesh"]
        main = next(p for p in plan["payloads"] if p["prefab"] == "X Mesh")
        assert main["set"]["ProceduralAnimationProperties.m_Bones[name=X_BogieFront].m_Type"] \
            == "TrainBogie"
        assert not any("repaired" in n and "X Mesh:" in n for n in plan["notes"])

    def test_a_role_is_never_borrowed_from_another_member(self, replay, snap):
        # The trap: give Y a bone whose NAME X's main mesh types, but which Y's
        # own main mesh leaves untyped. A repair that searched the whole archive
        # would import X's role into Y's rig. The repair must read only the
        # member's own main mesh, so this stays unset.
        (snap / "Y Mesh.prefab.json").write_text(
            json.dumps(_mesh_prefab("Y Mesh", [_bone("X_BogieFront", "None")])))
        (snap / "Y_LOD1 Mesh.prefab.json").write_text(
            json.dumps(_mesh_prefab("Y_LOD1 Mesh", [_bone("X_BogieFront", "None")])))
        (snap / "Y.prefab.json").write_text(json.dumps(_member_prefab("Y")))
        plan = replay.plan_replay(snap, "Y")
        key = "ProceduralAnimationProperties.m_Bones[name=X_BogieFront].m_Type"
        for p in plan["payloads"]:
            assert key not in p["set"], (
                f"{p['prefab']} took a role from another member's mesh; the repair "
                f"must read only the member's own main mesh")
        assert any("left alone" in n and "X_BogieFront" in n for n in plan["notes"])

    def test_a_prefix_member_does_not_pick_up_its_neighbours_meshes(self, replay, snap):
        # `GOMP36PH` prefixes `GOMP36PHCoach`. Exact name equality must hold.
        (snap / "GOMP36PH Mesh.prefab.json").write_text(
            json.dumps(_mesh_prefab("GOMP36PH Mesh", [_bone("GOMP36PH_BogieFront", "TrainBogie")])))
        (snap / "GOMP36PH.prefab.json").write_text(json.dumps(_member_prefab("GOMP36PH")))
        (snap / "GOMP36PHCoach Mesh.prefab.json").write_text(
            json.dumps(_mesh_prefab("GOMP36PHCoach Mesh",
                                    [_bone("GOMP36PHCoach_BogieFront", "TrainBogie")])))
        (snap / "GOMP36PHCoach.prefab.json").write_text(
            json.dumps(_member_prefab("GOMP36PHCoach")))
        assert replay.mesh_prefabs_for(snap, "GOMP36PH") == ["GOMP36PH Mesh"]
        assert replay.mesh_prefabs_for(snap, "GOMP36PHCoach") == ["GOMP36PHCoach Mesh"]

    def test_carriages_are_never_replayed_as_empty(self, replay, snap):
        car = [{"m_Carriage": {}, "m_Direction": "Front", "m_MinCount": 6, "m_MaxCount": 6}]
        (snap / "X.prefab.json").write_text(
            json.dumps(_member_prefab("X", front=True, carriages=car, reversed_end=False)))
        plan = replay.plan_replay(snap, "X")
        # No payload may carry m_Carriages at all: it is a buffer, not a settable
        # field, and a replayed [] would silently drop the consist.
        for p in plan["payloads"]:
            assert "m_Carriages" not in p["set"]
        assert any("must survive the re-import" in n for n in plan["notes"])

    def test_the_reversed_tail_flag_is_planned_as_a_bool(self, replay, snap):
        (snap / "X.prefab.json").write_text(
            json.dumps(_member_prefab("X", front=True, reversed_end=False)))
        plan = replay.plan_replay(snap, "X")
        flags = [p for p in plan["payloads"] if "m_AddReversedEndCarriage" in p["set"]]
        assert len(flags) == 1
        assert flags[0]["set"]["m_AddReversedEndCarriage"] is False

    def test_a_car_prefab_without_the_flag_says_nothing_about_it(self, replay, snap):
        plan = replay.plan_replay(snap, "X")          # a car, not a front
        assert not any("m_AddReversedEndCarriage" in n for n in plan["notes"])


# ---------------------------------------------------------------------------
# Read-back, including the negative control


class TestDiff:
    def test_an_unchanged_snapshot_is_ok(self, replay, snap):
        res = replay.diff_member(snap, snap, "X")
        assert res["ok"] and res["drift"] == []

    def test_a_changed_lod1_bone_role_is_named(self, replay, snap, tmp_path):
        # NEGATIVE CONTROL. This is the read-back that has to be able to fail:
        # a validator that cannot report the defect it was built for is the
        # failure mode this whole lane exists to stop. Change one role, and the
        # diff must name the exact bone.
        fresh = tmp_path / "fresh"
        fresh.mkdir()
        for f in snap.iterdir():
            data = json.loads(f.read_text())
            if f.name == "X_LOD1 Mesh.prefab.json":
                data["components"][0]["fields"]["m_Bones"][1]["m_Type"] = "VehicleConnection"
            (fresh / f.name).write_text(json.dumps(data))
        res = replay.diff_member(snap, fresh, "X")
        assert not res["ok"]
        fields = [d["field"] for d in res["drift"]]
        assert ("ProceduralAnimationProperties.m_Bones[X_BogieFront].m_Type" in fields), fields
        d = next(d for d in res["drift"] if "X_BogieFront" in d["field"])
        assert (d["before"], d["after"]) == ("None", "VehicleConnection")

    def test_a_changed_stat_is_named(self, replay, snap, tmp_path):
        fresh = tmp_path / "fresh"
        fresh.mkdir()
        for f in snap.iterdir():
            data = json.loads(f.read_text())
            if f.name == "X.prefab.json":
                data["prefabFields"]["m_MaxSpeed"] = 24.0
            (fresh / f.name).write_text(json.dumps(data))
        res = replay.diff_member(snap, fresh, "X")
        assert not res["ok"]
        assert any(d["field"] == "m_MaxSpeed" and d["before"] == 86.4
                   and d["after"] == 24.0 for d in res["drift"])

    def test_a_missing_prefab_is_drift_not_a_skip(self, replay, snap, tmp_path):
        # The loudest way for "the deployment came back" to be false is for it
        # not to be there at all. Skipping a missing side would pass silently.
        fresh = tmp_path / "fresh"
        fresh.mkdir()
        for f in snap.iterdir():
            if f.name != "X_LOD1 Mesh.prefab.json":
                (fresh / f.name).write_text(f.read_text())
        res = replay.diff_member(snap, fresh, "X")
        assert not res["ok"]
        assert any(d["prefab"] == "X_LOD1 Mesh" and d["field"] == "<prefab>"
                   for d in res["drift"])

    def test_a_reversed_tail_flag_flip_is_caught(self, replay, snap, tmp_path):
        # False -> True appends a reversed copy of the engine at the far end.
        (snap / "X.prefab.json").write_text(
            json.dumps(_member_prefab("X", front=True, reversed_end=False)))
        fresh = tmp_path / "fresh"
        fresh.mkdir()
        for f in snap.iterdir():
            data = json.loads(f.read_text())
            if f.name == "X.prefab.json":
                data["prefabFields"]["m_AddReversedEndCarriage"] = True
            (fresh / f.name).write_text(json.dumps(data))
        res = replay.diff_member(snap, fresh, "X")
        assert not res["ok"]
        assert any(d["field"] == "m_AddReversedEndCarriage"
                   and d["before"] is False and d["after"] is True for d in res["drift"])

    def test_the_engine_and_a_coach_do_not_share_a_prefab_set(self, replay, snap):
        (snap / "GOMP36PH Mesh.prefab.json").write_text(
            json.dumps(_mesh_prefab("GOMP36PH Mesh", [_bone("GOMP36PH_BogieFront", "TrainBogie")])))
        (snap / "GOMP36PH.prefab.json").write_text(json.dumps(_member_prefab("GOMP36PH")))
        (snap / "GOMP36PHCoach Mesh.prefab.json").write_text(
            json.dumps(_mesh_prefab("GOMP36PHCoach Mesh",
                                    [_bone("GOMP36PHCoach_BogieFront", "TrainBogie")])))
        (snap / "GOMP36PHCoach.prefab.json").write_text(
            json.dumps(_member_prefab("GOMP36PHCoach")))
        res = replay.diff_member(snap, snap, "GOMP36PH")
        assert "GOMP36PHCoach Mesh" not in res["prefabs"]
        assert "GOMP36PH Mesh" in res["prefabs"]
