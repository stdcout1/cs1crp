"""Tests for tools/prefabcheck.py -- the deployed-prefab gate.

The premise: `tools/preflight.py` validates a FOLDER and never opens a prefab, so
it certified an asset that had shipped a dead LOD2 and a mirrored livery. Every
test here runs on FIXTURE TEXT shaped like the real `.Prefab` files, so the suite
costs milliseconds and does not need the game, the import, or a user profile.

The fixtures are not invented: the quirks they encode are the ones that made this
tool answer wrong on its first three runs.

  1. bones hang off a `<Name> Mesh_*.Prefab`, the consist off `<Name>_<hash>.Prefab`
     -- reading one and reporting on both printed PASS on the asset whose rig was
     the thing under test;
  2. `position` is a POSITIONAL Vector3 whose type string starts with a digit, so
     "the first three numbers" is (5, x, y) and the bone z comes out wrong;
  3. `m_Type` sits ~1000 chars after `name`, behind `bindPose`, so a narrow window
     reads every bone as None -- indistinguishable from the defect being checked;
  4. the consist's `$fstrref:"CID:..."` only resolves through a `.Prefab.cid`
     sidecar, which is the sole link from a CID to a file.
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools"))
import prefabcheck as pc  # noqa: E402


# ------------------------------------------------------------------ fixtures
#
# Shaped from the real GOMP36PH prefabs: a quad bone, a root bone that is
# legitimately None, and the positional-vector / late-m_Type layout.

def bone(name, m_type, z, parent=-1):
    return f'''{{
  "name": "{name}",
  "position": {{
    "$type": "5|UnityEngine.Vector3, UnityEngine.CoreModule",
    0,
    0.48,
    {z}
  }},
  "rotation": {{
    "$type": "6|UnityEngine.Quaternion, UnityEngine.CoreModule",
    0,
    0,
    0,
    1
  }},
  "bindPose": {{
    "$type": "7|UnityEngine.Matrix4x4, UnityEngine.CoreModule",
    "m00": 1, "m10": 0, "m20": 0,
    "m33": 1
  }},
  "parentId": {parent},
  "m_Type": {m_type},
  "m_Speed": 0,
  "m_Acceleration": 0,
  "bindings": {{ "$rlength": 0 }}
}}'''


def mesh_prefab(bones, lod_count=1):
    body = ",\n".join(bones)
    lod_refs = ",\n".join(f'$fstrref:"CID:{("a" * 32)}"' for _ in range(lod_count))
    return f'''{{
  "$id": 0,
  "$type": "0|Game.Prefabs.RenderPrefab, Game",
  "name": "TEST Mesh",
  "components": {{
    "$rlength": 2,
    "$rcontent": [
      {{
        "$type": "2|Game.Prefabs.ProceduralAnimationProperties, Game",
        "m_Bones": {{
          "$id": 3,
          "$type": "3|Game.Prefabs.ProceduralAnimationProperties+BoneInfo[], Game",
          "$rlength": {len(bones)},
          "$rcontent": [
{body}
          ]
        }}
      }},
      {{
        "$type": "4|Game.Prefabs.LodProperties, Game",
        "m_LodMeshes": {{
          "$rlength": {lod_count},
          "$rcontent": [ {lod_refs} ]
        }}
      }}
    ]
  }}
}}'''


def asset_prefab(prefab_type, carriages, stats, add_reversed=True):
    """A minimal asset prefab. add_reversed mirrors m_AddReversedEndCarriage.

    That field is the ONLY thing that decides whether the engine rides at both ends,
    so it is a parameter rather than baked ``true``: a fixture that always says true
    cannot tell a MU from a loco-hauled consist, and the two behave differently enough
    that the checker has to distinguish them.
    """
    car_text = ",\n".join(
        f'''{{
  "m_Carriage": $fstrref:"CID:{cid}",
  "m_Direction": {d},
  "m_MinCount": {mn},
  "m_MaxCount": {mx}
}}''' for cid, d, mn, mx in carriages)
    return f'''{{
  "$id": 0,
  "$type": "0|{prefab_type}, Game",
  "name": "TEST ENGINE",
  "components": {{
    "$rlength": 2,
    "$rcontent": [
      {{
        "$type": "8|Game.Prefabs.PublicTransport, Game",
        "m_TransportType": 1
      }},
      {{
        "$type": "9|Game.Prefabs.TrainData, Game",
        "m_MaxSpeed": {stats["speed"]},
        "m_EnergyType": {stats["energy"]},
        "m_Acceleration": {stats["accel"]},
        "m_Braking": {stats["brake"]}
      }}
    ]
  }},
  "m_Carriages": {{
    "$id": 12,
    "$type": "15|Game.Prefabs.MultipleUnitTrainCarriageInfo[], Game",
    "$rlength": {len(carriages)},
    "$rcontent": [
{car_text}
    ]
  }},
  "m_AddReversedEndCarriage": {str(add_reversed).lower()}
}}'''


GOOD_STATS = {"speed": 86.4, "energy": 1, "accel": 1, "brake": 2}
BAD_STATS = {"speed": 320, "energy": 2, "accel": 5, "brake": 10}
COACH_CID = "e7f302ba4329039870e9562ab77926c7"


@pytest.fixture
def seeded(tmp_path):
    """A fake ImportedData tree; returns (root, helper to write files)."""
    root = tmp_path / "ImportedData"
    root.mkdir()

    def write(seed, filename, text, cid=None):
        d = root / seed
        d.mkdir(parents=True, exist_ok=True)
        p = d / filename
        p.write_text(text, encoding="utf-8")
        if cid:
            (d / (filename + ".cid")).write_text(cid, encoding="utf-8")
        return str(p)

    return str(root), write


def _good_engine(seeded, coach_stats=GOOD_STATS):
    root, write = seeded
    write("ENG", "ENG Mesh_aaa.Prefab.cid", "", cid="f5" * 16)
    write("ENG Mesh", "dummy", "")  # not used
    write("ENG", "ENG Mesh_aaa.Prefab", mesh_prefab([
        bone("ENG_RootBone", 0, 0.0),
        bone("ENG_BogieFront", 15, 5.8),
        bone("ENG_BogieRear", 15, -5.76),
        bone("ENG_WalkwayRear", 14, -9.405),
    ]))
    write("ENG", "ENG_000.Prefab", asset_prefab(
        "Game.Prefabs.MultipleUnitTrainFrontPrefab",
        [(COACH_CID, 2, 6, 6)], GOOD_STATS), cid="c9" * 16)
    write("COACH", "COACH_000.Prefab", asset_prefab(
        "Game.Prefabs.MultipleUnitTrainCarPrefab", [], coach_stats), cid=COACH_CID)
    return root


# ------------------------------------------------------------------ readers

class TestPositionalVectorParsing:
    """Bug 2: the `"5|UnityEngine.Vector3"` digit is not a coordinate."""

    def test_bone_z_is_the_last_of_three_numbers(self):
        b = pc._bones(mesh_prefab([bone("X_BogieFront", 15, 5.8)]))
        assert b[0]["z"] == pytest.approx(5.8)

    def test_negative_z_keeps_its_sign(self):
        b = pc._bones(mesh_prefab([bone("X_BogieRear", 15, -5.76)]))
        assert b[0]["z"] == pytest.approx(-5.76)

    def test_the_type_digit_does_not_leak_into_the_coordinate(self):
        """Regression: taking the first three numbers yields z == y == 0.48."""
        b = pc._bones(mesh_prefab([bone("X_BogieRear", 15, -5.76)]))
        assert b[0]["z"] != pytest.approx(0.48)


class TestRoleWindow:
    """Bug 3: m_Type is ~1000 chars after name, behind bindPose."""

    def test_role_is_read_past_the_bind_pose(self):
        b = pc._bones(mesh_prefab([bone("X_BogieFront", 15, 5.8)]))
        assert b[0]["type"] == 15

    def test_a_zero_role_still_reads_as_zero_and_is_not_confused_with_absent(self):
        b = pc._bones(mesh_prefab([bone("X_RootBone", 0, 0.0)]))
        assert b[0]["type"] == 0

    def test_every_bone_in_a_quad_rig_is_found(self):
        rig = [bone("X_RootBone", 0, 0), bone("X_BogieFront", 15, 5.8),
               bone("X_BogieRear", 15, -5.76), bone("X_WalkwayRear", 14, -9.4)]
        assert [x["name"] for x in pc._bones(mesh_prefab(rig))] == [
            "X_RootBone", "X_BogieFront", "X_BogieRear", "X_WalkwayRear"]

    def test_a_name_without_the_substring_bone_is_still_a_bone(self):
        """This rig's bogies are `_BogieFront` -- no 'Bone' anywhere in the name."""
        b = pc._bones(mesh_prefab([bone("X_BogieFront", 15, 5.8)]))
        assert len(b) == 1 and b[0]["type"] == 15


class TestCarriages:
    def test_field_order_is_carriage_direction_min_max(self):
        t = asset_prefab("Game.Prefabs.MultipleUnitTrainFrontPrefab",
                         [(COACH_CID, 2, 6, 6)], GOOD_STATS)
        c = pc._carriages(t)
        assert c == [{"cid": COACH_CID, "direction": 2, "min": 6, "max": 6}]

    def test_two_members_keep_their_order(self):
        t = asset_prefab("Game.Prefabs.MultipleUnitTrainFrontPrefab",
                         [(COACH_CID, 2, 6, 6), ("d0" * 16, 2, 1, 1)], GOOD_STATS)
        c = pc._carriages(t)
        assert [x["cid"] for x in c] == [COACH_CID, "d0" * 16]

    def test_no_carriages_key_is_empty_not_an_error(self):
        t = asset_prefab("Game.Prefabs.MultipleUnitTrainCarPrefab", [], GOOD_STATS)
        assert pc._carriages(t) == []


class TestCidResolution:
    """Bug 4: only the .Prefab.cid sidecar links a CID to a file."""

    def test_sidecar_resolves_to_the_prefab(self, seeded):
        root = _good_engine(seeded)
        got = pc.resolve_cid(COACH_CID, imported=root)
        assert got and os.path.basename(got) == "COACH_000.Prefab"

    def test_unknown_cid_resolves_to_none(self, seeded):
        root = _good_engine(seeded)
        assert pc.resolve_cid("ff" * 16, imported=root) is None

    def test_every_imported_prefab_is_addressed_by_its_own_sidecar(self, seeded):
        """The engine's own CID must find the engine, not some other prefab."""
        root = _good_engine(seeded)
        got = pc.resolve_cid("c9" * 16, imported=root)
        assert got and "ENG_000" in got


# ------------------------------------------------------------------ the gate

class TestLodMeshCount:
    """The shipped defect: an LOD2 authored after the import is dead weight."""

    def test_missing_lod_entry_is_an_error(self, seeded, tmp_path):
        root = _good_engine(seeded)
        ad = tmp_path / "asset"
        ad.mkdir()
        for n in ("X_LOD1.fbx", "X_LOD2.fbx"):
            (ad / n).write_bytes(b"")
        rep = pc.check("ENG", asset_dir=str(ad), imported=root)
        codes = [f["code"] for f in rep.errors]
        assert "prefab.lodmesh_count" in codes

    def test_matching_counts_are_quiet(self, seeded, tmp_path):
        root, write = seeded
        write("ENG", "ENG Mesh_aaa.Prefab", mesh_prefab([bone("R", 0, 0)], lod_count=2))
        write("ENG", "ENG_1 Mesh_bbb.Prefab", mesh_prefab([bone("R", 0, 0)]))
        write("ENG", "ENG_000.Prefab", asset_prefab(
            "Game.Prefabs.TrainEnginePrefab", [], GOOD_STATS), cid="c9" * 16)
        ad = tmp_path / "asset"
        ad.mkdir()
        (ad / "X_LOD1.fbx").write_bytes(b"")
        rep = pc.check("ENG", asset_dir=str(ad), imported=root)
        assert not [f for f in rep.errors if f["code"] == "prefab.lodmesh_count"]


class TestBoneRoles:
    def test_all_none_roles_are_an_error(self, seeded):
        root, write = seeded
        write("ENG", "ENG Mesh_aaa.Prefab", mesh_prefab(
            [bone("ENG_RootBone", 0, 0), bone("ENG_BogieFront", 0, 5.8),
             bone("ENG_BogieRear", 0, -5.76)]))
        rep = pc.check("ENG", imported=root)
        assert "prefab.bone_roles" in [f["code"] for f in rep.errors]

    def test_a_typed_rig_passes(self, seeded):
        root = _good_engine(seeded)
        rep = pc.check("ENG", imported=root)
        assert "prefab.bone_roles" not in [f["code"] for f in rep.errors]

    def test_root_bone_may_legitimately_be_none(self, seeded):
        root = _good_engine(seeded)
        rep = pc.check("ENG", imported=root)
        untyped = [f for f in rep.errors
                   if f["code"] == "prefab.bone_roles" and "RootBone" in f["message"]]
        assert not untyped

    def test_an_untyped_lod0_is_a_hard_error(self, seeded):
        """LOD0 is the rig the vehicle actually animates."""
        root, write = seeded
        write("ENG", "ENG Mesh_aaa.Prefab", mesh_prefab(
            [bone("ENG_BogieFront", 0, 5.8)]))
        rep = pc.check("ENG", imported=root)
        roles = [f for f in rep.errors if f["code"] == "prefab.bone_roles"]
        assert roles and roles[0].get("lod") == "LOD0"

    def test_an_untyped_lod1_is_a_warning_not_an_error(self, seeded):
        """A regression that only breaks a LOD must be REPORTED -- but honestly.

        No decompiled reader resolves a LOD mesh prefab's rig:
        ObjectInterpolateSystem gets m_ProceduralBones via a vehicle's
        SubMesh.m_SubMesh, and VehicleInitializeSystem only reads the base
        vehicle's. So an untyped LOD1 rig is most likely inert data. Calling it
        an ERROR would be a precise-sounding guess; the real defect is the
        import, and it is reported on the LOD that animates.
        """
        root, write = seeded
        write("ENG", "ENG Mesh_aaa.Prefab", mesh_prefab(
            [bone("ENG_BogieFront", 15, 5.8)]))
        write("ENG", "ENG_LOD1 Mesh_bbb.Prefab", mesh_prefab(
            [bone("ENG_BogieFront", 0, 5.8)]))
        rep = pc.check("ENG", imported=root)
        assert not [f for f in rep.errors if f["code"] == "prefab.bone_roles"]
        warns = [f for f in rep.warnings if f["code"] == "prefab.bone_roles"]
        assert warns and warns[0].get("lod") == "LOD1"
        assert "probably inert" in warns[0]["message"]

    def test_a_carriage_prefab_is_not_expected_to_have_carriages(self, seeded):
        """A MU car is a consist MEMBER; m_Carriages on it is the error, not its absence."""
        root, write = seeded
        write("CAR", "CAR_000.Prefab", asset_prefab(
            "Game.Prefabs.MultipleUnitTrainCarPrefab", [], GOOD_STATS), cid="aa" * 16)
        rep = pc.check("CAR", imported=root)
        assert "prefab.consist_empty" not in [f["code"] for f in rep.warnings]


class TestBogieSigns:
    def test_same_side_bogies_are_an_error(self, seeded):
        root, write = seeded
        write("ENG", "ENG Mesh_aaa.Prefab", mesh_prefab([
            bone("ENG_RootBone", 0, 0),
            bone("ENG_BogieFront", 15, 5.8),
            bone("ENG_BogieRear", 15, 5.76),   # one character of sign
        ]))
        rep = pc.check("ENG", imported=root)
        assert "prefab.bogie_z_signs" in [f["code"] for f in rep.errors]

    def test_straddling_bogies_pass(self, seeded):
        root = _good_engine(seeded)
        rep = pc.check("ENG", imported=root)
        assert "prefab.bogie_z_signs" not in [f["code"] for f in rep.errors]

    def test_the_message_names_both_z_values(self, seeded):
        root, write = seeded
        write("ENG", "ENG Mesh_aaa.Prefab", mesh_prefab([
            bone("ENG_BogieFront", 15, 5.8), bone("ENG_BogieRear", 15, 5.76)]))
        rep = pc.check("ENG", imported=root)
        msg = next(f["message"] for f in rep.errors
                   if f["code"] == "prefab.bogie_z_signs")
        assert "+5.80" in msg and "+5.76" in msg


class TestConsistStats:
    """The live defect: the coach is the template's 320 km/h electric unit."""

    def test_a_faster_carriage_is_reported(self, seeded):
        root = _good_engine(seeded, coach_stats=BAD_STATS)
        rep = pc.check("ENG", imported=root)
        stats = [f for f in rep.errors if f["code"] == "prefab.consist_stats"]
        assert len(stats) == 1
        assert "86.4" in stats[0]["message"] and "320" in stats[0]["message"]

    def test_all_four_fields_are_named(self, seeded):
        root = _good_engine(seeded, coach_stats=BAD_STATS)
        msg = next(f["message"] for f in pc.check("ENG", imported=root).errors
                   if f["code"] == "prefab.consist_stats")
        for field in ("m_MaxSpeed", "m_EnergyType", "m_Acceleration", "m_Braking"):
            assert field in msg

    def test_agreeing_carriages_pass(self, seeded):
        root = _good_engine(seeded)
        rep = pc.check("ENG", imported=root)
        assert "prefab.consist_stats" not in [f["code"] for f in rep.errors]

    def test_an_unimported_member_warns_instead_of_silently_skipping(self, seeded):
        root, write = seeded
        write("ENG", "ENG Mesh_aaa.Prefab", mesh_prefab([bone("R", 0, 0)]))
        write("ENG", "ENG_000.Prefab", asset_prefab(
            "Game.Prefabs.MultipleUnitTrainFrontPrefab",
            [("bb" * 16, 2, 6, 6)], GOOD_STATS), cid="c9" * 16)
        rep = pc.check("ENG", imported=root)
        assert "prefab.member_unresolved" in [f["code"] for f in rep.warnings]


class TestConsistClass:
    def test_a_bool_field_reads_as_bool_not_missing(self):
        """Regression guard: _field() casts to float, so it returns None for `true`.

        Reading m_AddReversedEndCarriage with _field() made "absent" and "false" the
        same answer, which is the whole MU-vs-loco distinction -- the check would have
        silently passed every asset.
        """
        assert pc._bool_field('"m_AddReversedEndCarriage": true',
                              "m_AddReversedEndCarriage") is True
        assert pc._bool_field('"m_AddReversedEndCarriage": false',
                              "m_AddReversedEndCarriage") is False
        assert pc._bool_field('{"x":1}', "m_AddReversedEndCarriage") is None

    def test_mu_front_with_carriages_warns_about_the_reversed_engine(self, seeded):
        root = _good_engine(seeded)
        rep = pc.check("ENG", imported=root)
        assert "prefab.consist_class" in [f["code"] for f in rep.warnings]

    def test_a_front_with_reversed_false_does_not_warn(self, seeded):
        """The loco-hauled shape, on the MU front class.

        No vanilla prefab ships this combination -- EU_/NA_TrainPassengerEngine01 both
        leave the field true, and the cargo engines are TrainEnginePrefab which has no
        such field -- so it is not wrong, it is the unshipped branch of
        MultipleUnitTrainFrontPrefab.cs:52-56. It must produce no warning and one info
        line, because a warning here would pressure the next asset back into MU shape.
        """
        root = _good_engine(seeded)
        write = seeded[1]
        write("ENG", "ENG_000.Prefab", asset_prefab(
            "Game.Prefabs.MultipleUnitTrainFrontPrefab",
            [(COACH_CID, 2, 6, 6)], GOOD_STATS, add_reversed=False), cid="c9" * 16)
        rep = pc.check("ENG", imported=root)
        codes_warn = [f["code"] for f in rep.warnings]
        codes_info = [f["code"] for f in rep.findings if f["level"] == "INFO"]
        assert "prefab.consist_class" not in codes_warn
        assert "prefab.consist_class" in codes_info

    def test_a_loco_hauled_engine_does_not_warn(self, seeded):
        root, write = seeded
        write("ENG", "ENG Mesh_aaa.Prefab", mesh_prefab([bone("R", 0, 0)]))
        write("ENG", "ENG_000.Prefab", asset_prefab(
            "Game.Prefabs.TrainEnginePrefab",
            [(COACH_CID, 2, 6, 6)], GOOD_STATS), cid="c9" * 16)
        write("COACH", "COACH_000.Prefab", asset_prefab(
            "Game.Prefabs.MultipleUnitTrainCarPrefab", [], GOOD_STATS), cid=COACH_CID)
        rep = pc.check("ENG", imported=root)
        assert "prefab.consist_class" not in [f["code"] for f in rep.warnings]


class TestMissingPrefab:
    def test_no_deployed_prefab_says_so_and_does_not_crash(self, seeded):
        root, _ = seeded
        rep = pc.check("NOPE", imported=root)
        assert "prefab.missing" in [f["code"] for f in rep.errors]

    def test_the_missing_message_names_the_importer_as_the_cause(self, seeded):
        root, _ = seeded
        msg = next(f["message"] for f in pc.check("NOPE", imported=root).errors)
        assert "import" in msg.lower()


class TestNoMeshPrefab:
    def test_an_asset_without_a_rig_is_not_an_error(self, seeded):
        """A prop or a decal has no ProceduralAnimationProperties at all."""
        root, write = seeded
        write("PROP", "PROP_000.Prefab", asset_prefab(
            "Game.Prefabs.StaticObjectPrefab", [], GOOD_STATS), cid="aa" * 16)
        rep = pc.check("PROP", imported=root)
        assert rep.ok


class TestRealCorpus:
    """The gate's verdict on the asset that actually shipped the defects.

    Skipped when this machine has no import, so the suite stays portable; it is
    the only test here that reads a file this project did not generate.
    """

    def test_the_engine_registers_every_lod_on_disk(self):
        """This asserted the OPPOSITE until the LOD2 re-import landed.

        History worth keeping: the gate's first real catch was this asset
        shipping an LOD2 authored seven hours after the import, so
        LodProperties.m_LodMeshes held 1 entry against 2 LOD FBX on disk and the
        authored LOD2 was dead weight. tools/asset_reimport.py fixed that; the
        assertion now guards that it stays fixed, which is the same check pointed
        the other way.
        """
        if not os.path.isdir(pc.IMPORTED):
            pytest.skip("no CS2 ImportedData on this machine")
        if not pc.find_prefab("GOMP36PH"):
            pytest.skip("GOMP36PH not imported on this machine")
        rep = pc.check("GOMP36PH",
                       asset_dir=os.path.join(
                           os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                           "ProjectFiles", "GOMP36PH"))
        codes = [f["code"] for f in rep.errors]
        assert "prefab.lodmesh_count" not in codes, (
            "the LOD count regressed: re-run tools/asset_reimport.py run")

    def test_the_shipped_engine_has_two_typed_bogies(self):
        if not os.path.isdir(pc.IMPORTED):
            pytest.skip("no CS2 ImportedData on this machine")
        meshes = pc.find_mesh_prefabs("GOMP36PH")
        if not meshes:
            pytest.skip("GOMP36PH not imported on this machine")
        bones = pc._bones(open(meshes[0][1], encoding="utf-8-sig",
                               errors="replace").read())
        typed = [b for b in bones if b["type"] == 15]
        assert len(typed) == 2
        assert (typed[0]["z"] > 0) != (typed[1]["z"] > 0)


class TestSeedResolution:
    """A member's deployment is named after its SEED, not after the member.

    The three coach members ship from one seed (`gomp36ph_coach`) and deploy into
    a per-asset subdirectory of it, so lookup by asset name found nothing and
    `prefabcheck GOMP36PHCoach` answered `prefab.missing` -- a false negative on a
    live, working deployment. That is the worst shape a checker can fail in: it
    says the opposite of the truth, and the next reader concludes the asset was
    never imported rather than that the check cannot see it.

    `iterate.py` stage 1b is the caller that made this bite: it knows the asset
    it is iterating, not the seed that asset was imported as.
    """

    def _coach_under_seed(self, root, write):
        write("gomp36ph_coach", "GOMP36PHCoach Mesh_bbb.Prefab", mesh_prefab([
            bone("GOMP36PHCoach_RootBone", 0, 0.0),
            bone("GOMP36PHCoach_BogieFront", 15, 9.09),
        ]))
        write("gomp36ph_coach", "GOMP36PHCoach_000.Prefab", asset_prefab(
            "Game.Prefabs.MultipleUnitTrainCarPrefab", [], GOOD_STATS), cid="ab" * 16)

    def test_a_member_name_resolves_to_its_seed_directory(self, seeded):
        root, write = seeded
        self._coach_under_seed(root, write)
        pf = pc.find_prefab("GOMP36PHCoach", imported=root)
        assert pf is not None, (
            "a coach deployed under a seed directory was reported as never imported")
        assert "gomp36ph_coach" in pf

    def test_the_member_is_not_reported_missing(self, seeded):
        root, write = seeded
        self._coach_under_seed(root, write)
        rep = pc.check("GOMP36PHCoach", imported=root)
        assert "prefab.missing" not in [f["code"] for f in rep.errors]

    def test_an_exact_directory_match_still_wins(self, seeded):
        # No shadowing: when ImportedData/<name> exists, that is the deployment,
        # even if some other seed happens to hold a prefab with that prefix.
        root, write = seeded
        self._coach_under_seed(root, write)
        write("EXACT", "EXACT_000.Prefab", asset_prefab(
            "Game.Prefabs.MultipleUnitTrainCarPrefab", [], GOOD_STATS), cid="cd" * 16)
        assert pc._seed_for("EXACT", root) == "EXACT"

    def test_a_genuinely_absent_asset_still_says_missing(self, seeded):
        # The negative control: resolving seeds must not turn a real absence into
        # a pass. Nothing named this is deployed anywhere.
        root, write = seeded
        self._coach_under_seed(root, write)
        rep = pc.check("GOMP36PHBikeCoach", imported=root)
        assert "prefab.missing" in [f["code"] for f in rep.errors]

    def test_a_prefix_member_does_not_claim_its_neighbour(self, seeded):
        # `GOMP36PH` is a prefix of all three members. Resolving GOMP36PH must
        # never land on the coach's seed and call the engine deployed.
        root, write = seeded
        self._coach_under_seed(root, write)
        assert pc._seed_for("GOMP36PH", root) == "GOMP36PH"
        assert "prefab.missing" in [f["code"] for f in pc.check("GOMP36PH", imported=root).errors]
